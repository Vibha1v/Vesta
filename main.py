"""
VESTA — Multi-User Platform
===========================
FastAPI backend supporting multiple seniors/guardians.
"""

import os
import re
import json
import uuid
import asyncio
import logging
import hashlib
import datetime
from typing import List, Optional
from contextlib import asynccontextmanager

import httpx
from gtts import gTTS
from langdetect import detect
from fastapi import FastAPI, Request, Response, BackgroundTasks, UploadFile, File, Form
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

import openai
from tenacity import retry, wait_exponential, stop_after_attempt, retry_if_exception_type

from memory_engine import MemoryEngine
from database import VestaDB
from meds_monitor import MedsMonitor
from prompts import SENIOR_SYSTEM_PROMPT, LOCATION_FOLLOWUP_PROMPT

load_dotenv()

# --- Config ---
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", None)
AI_MODEL = os.getenv("AI_MODEL", "gemini-1.5-flash")

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_NUMBER = os.getenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
MESSAGING_MODE = os.getenv("MESSAGING_MODE", "twilio").lower()


CHROMA_DIR = "./data/chroma"
STATE_DIR = "./data/state"
UPLOAD_DIR = "./data/uploads"
VOICE_OUTPUT_DIR = "./data/voice_outputs"
os.makedirs(VOICE_OUTPUT_DIR, exist_ok=True)

# --- Global Init ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("vesta.main")

# Suppress annoying third-party logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)

# OpenAI Client
logger.info("[BOOT] Connecting to AI Services...")
ai_client = openai.AsyncOpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)

logger.info("[BOOT] Initializing Database...")
db = VestaDB()

logger.info("[BOOT] Loading Memory Engine & AI Models (please wait)...")
memory_engine = MemoryEngine(chroma_dir=CHROMA_DIR)
scheduler = AsyncIOScheduler()

# Conversation context: {phone_number: list[dict]}
user_histories: dict = {}
MAX_HISTORY = 20

# Medication monitors: {senior_id: MedsMonitor}
med_monitors: dict = {}

# Active quizzes: {phone_number: puzzle_dict}
active_quizzes: dict = {}


# Dedup cache: prevents Twilio retry storms from firing multiple API calls
_recent_msgs: dict = {}  # {msg_key: timestamp}
_DEDUP_WINDOW = 60  # seconds


def _init_med_monitor(senior_id: int, senior_name: str, guardian_name: str):
    if senior_id not in med_monitors:
        med_monitors[senior_id] = MedsMonitor(
            state_dir=STATE_DIR,
            senior_id=senior_id,
            senior_name=senior_name,
            guardian_name=guardian_name,
        )


async def _ai_generate(system_prompt: str, user_message: str) -> str:
    """Generate content using OpenAI with proper role separation."""
    try:
        response = await ai_client.chat.completions.create(
            model=AI_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message}
            ],
            stop=["User:", "\nUser:", "User :"]
        )
        logger.info(f"AI Response: {response.choices[0].message.content.strip()[:50]}...")
        return response.choices[0].message.content.strip()
    except Exception as e:
        logger.error(f"AI Error: {e}")
        raise e



# Interview sessions: {session_id: {senior_id, senior_name, qa_pairs, current_question}}
interview_sessions: dict = {}

INTERVIEW_QUESTION_PROMPT = """You are a warm, empathetic life-story interviewer for an elderly person named {senior_name}.

GOAL: Generate a list of 10 creative, personal, and unique questions to help {senior_name} share their life memories.

WHAT YOU KNOW SO FAR (DO NOT ASK ABOUT THESE AGAIN):
{qa_history}

STRICT RULES:
1. Generate exactly 10 questions.
2. NEVER repeat a question or a topic already covered in the history above.
3. Be extremely specific and warm. Instead of "What was your childhood like?", ask "What was the name of the street {senior_name} grew up on, and what does it look like in their memory?"
4. Cover a variety of topics: Childhood street/neighbors, first job/boss, wedding/first love, proudest achievement, favorite food/recipe, a difficult moment they overcame, or a place they'd love to visit again.

Respond with ONLY a JSON array of 10 strings. Example:
["Question 1", "Question 2", ..., "Question 10"]"""



os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs("templates", exist_ok=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Boot a MedsMonitor for every already-registered senior
    logger.info("[BOOT] Setting up Medication Monitors...")
    for senior in db.list_all_seniors():
        _init_med_monitor(senior['id'], senior['senior_name'], senior['guardian_name'])

    logger.info("[BOOT] Starting Task Scheduler...")
    scheduler.add_job(check_all_medications, "interval", minutes=1)
    scheduler.add_job(check_all_escalations, "interval", minutes=5)
    
    scheduler.start()
    logger.info("VESTA Platform started with %d senior(s).", len(med_monitors))
    yield
    scheduler.shutdown()

app = FastAPI(lifespan=lifespan)
templates = Jinja2Templates(directory="templates")
app.mount("/voice", StaticFiles(directory=VOICE_OUTPUT_DIR), name="voice")

# ===========================================================================
# WHATSAPP WEBHOOK (MULTI-USER)
# ===========================================================================
@app.post("/webhook/whatsapp")
async def whatsapp_webhook(request: Request, background_tasks: BackgroundTasks):
    form = await request.form()
    from_number = form.get("From", "")
    body = form.get("Body", "").strip()

    # Dedup: ignore if same MessageSid seen within DEDUP_WINDOW seconds (Twilio retries)
    message_sid = form.get("MessageSid", "")
    import time
    now = time.time()
    
    # Use MessageSid if available, otherwise fallback to number + content hash
    if message_sid:
        msg_key = message_sid
    else:
        import hashlib as _hl
        msg_key = from_number + _hl.md5(body.encode()).hexdigest()

    if now - _recent_msgs.get(msg_key, 0) < _DEDUP_WINDOW:
        logger.info(f"Duplicate message ignored: {msg_key}")
        return Response(content="<Response></Response>", media_type="text/xml")
    _recent_msgs[msg_key] = now

    logger.info(f"Incoming from {from_number}: {body[:50] if body else '[Media Only]'}")

    profile = db.get_profile_by_phone(from_number)
    if not profile:
        welcome_msg = (
            "Welcome to VESTA! 🌟 I don't recognize this number yet.\n\n"
            "Please register your family dashboard here to begin: "
            "http://localhost:8000/"
        )
        await send_whatsapp(from_number, welcome_msg)
        return Response(content="<Response></Response>", media_type="text/xml")

    # --- Handle Voice Notes ---
    media_url = form.get("MediaUrl0")
    media_type = form.get("MediaContentType0", "")
    is_voice = False
    if media_url and "audio" in media_type:
        is_voice = True
        logger.info(f"Processing voice note from {from_number}: {media_url}")
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(media_url, auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN), follow_redirects=True)
                if resp.status_code == 200:
                    logger.info(f"Downloaded audio: {len(resp.content)} bytes")
                    voice_result = memory_engine.process_voice_note(
                        resp.content, profile['id'], profile['senior_name'], media_type
                    )
                    if "error" not in voice_result:
                        body = voice_result.get("transcription", "")
                        logger.info(f"Transcribed voice note ({profile['senior_name']}): {body}")
                    else:
                        logger.error(f"Voice engine error: {voice_result.get('error')}")
                        await send_whatsapp(from_number, "I heard your voice message but I'm having trouble listening to it right now. 💙")
                        return Response(content="<Response></Response>", media_type="text/xml")
                else:
                    logger.error(f"Failed to download media: {resp.status_code}")
                    await send_whatsapp(from_number, "I received your voice note but couldn't download it. 😔")
                    return Response(content="<Response></Response>", media_type="text/xml")
        except Exception as e:
            logger.exception(f"Exception in voice processing: {e}")
            await send_whatsapp(from_number, "I'm having a little trouble with my ears today! Could you try typing that for me? 💙")
            return Response(content="<Response></Response>", media_type="text/xml")

    # --- Handle Location Sharing ---
    lat = form.get("Latitude")
    lon = form.get("Longitude")
    if lat and lon:
        logger.info(f"Location received from {from_number}: {lat}, {lon}")
        # Reverse Geocode (Nominatim is free but needs a User-Agent)
        loc_name = "Unknown Location"
        try:
            async with httpx.AsyncClient() as client:
                geo_url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}"
                geo_resp = await client.get(geo_url, headers={"User-Agent": "VestaAI/1.0"})
                if geo_resp.status_code == 200:
                    loc_name = geo_resp.json().get("display_name", "Unknown Location")
        except Exception as e:
            logger.error(f"Geocoding failed: {e}")

        # Use the "Huge" Location Prompt
        memory_block = memory_engine.get_memory_block(loc_name, profile['id'], top_k=3)
        loc_prompt = LOCATION_FOLLOWUP_PROMPT.format(
            senior_name=profile['senior_name'],
            location_name=loc_name,
            lat=lat,
            lon=lon,
            time_str=datetime.datetime.now().strftime("%I:%M %p"),
            guardian_name=profile['guardian_name'],
            memory_block=memory_block
        )
        
        reply = await _ai_generate(SENIOR_SYSTEM_PROMPT.format(
            senior_name=profile['senior_name'],
            guardian_name=profile['guardian_name'],
            time_str=datetime.datetime.now().strftime("%I:%M %p"),
            day=datetime.datetime.now().strftime("%A"),
            date=datetime.datetime.now().strftime("%B %d, %Y"),
            period="day",
            routine_context="",
            medicine_context="",
            memory_block=memory_block
        ), loc_prompt)
        
        await send_whatsapp(from_number, reply)
        background_tasks.add_task(_send_voice_followup, from_number, reply)
        return Response(content="<Response></Response>", media_type="text/xml")

    # 1. Handle Active Quiz Response
    if from_number in active_quizzes:
        puzzle = active_quizzes.pop(from_number)
        reply = _handle_quiz_response(body, puzzle, profile)
        await send_whatsapp(from_number, reply)
        return Response(content="<Response></Response>", media_type="text/xml")

    # 2. Standard Message Processing
    if body.lower().startswith("simulate:"):
        sim_loc = body.split(":", 1)[1].strip()
        memory_block = memory_engine.get_memory_block(sim_loc, profile['id'], top_k=3)
        now = datetime.datetime.now()
        loc_prompt = LOCATION_FOLLOWUP_PROMPT.format(
            senior_name=profile['senior_name'],
            location_name=sim_loc,
            lat="0", lon="0",
            time_str=now.strftime("%I:%M %p"),
            guardian_name=profile['guardian_name'],
            memory_block=memory_block,
        )
        reply = await _ai_generate(SENIOR_SYSTEM_PROMPT.format(
            senior_name=profile['senior_name'],
            guardian_name=profile['guardian_name'],
            time_str=now.strftime("%I:%M %p"),
            day=now.strftime("%A"),
            date=now.strftime("%B %d, %Y"),
            period="day",
            routine_context="",
            medicine_context="",
            memory_block=memory_block,
        ), loc_prompt)
        await send_whatsapp(from_number, reply)
        background_tasks.add_task(_send_voice_followup, from_number, reply)
        return Response(content="<Response></Response>", media_type="text/xml")

    history = user_histories.get(from_number, [])
    reply = await process_multi_user_message(body, profile, history, background_tasks)

    if reply:
        history.append({"role": "user", "text": body})
        history.append({"role": "vesta", "text": reply})
        user_histories[from_number] = history[-MAX_HISTORY * 2:]

        # Always send text reply immediately — never block on voice generation
        await send_whatsapp(from_number, reply)

        # If voice note received, generate audio and send as a follow-up message in background
        if is_voice:
            background_tasks.add_task(_send_voice_followup, from_number, reply)

    return Response(content="<Response></Response>", media_type="text/xml")

# ===========================================================================
# DASHBOARD ENDPOINTS
# ===========================================================================
@app.get("/", response_class=HTMLResponse)
async def dashboard_home(request: Request):
    seniors = db.list_all_seniors()
    return templates.TemplateResponse("index.html", {"request": request, "seniors": seniors})

@app.post("/api/register")
async def register_api(
    guardian_phone: str = Form(...),
    senior_name: str = Form(...),
    guardian_name: str = Form(...)
):
    # Standardize phone number format
    clean_phone = guardian_phone.strip().replace(" ", "").replace("-", "")
    if not clean_phone.startswith("+"):
        clean_phone = f"+{clean_phone}"
    if not clean_phone.startswith("whatsapp:"):
        clean_phone = f"whatsapp:{clean_phone}"
    
    sid = db.register_senior(clean_phone, senior_name, guardian_name)
    _init_med_monitor(sid, senior_name, guardian_name)
    logger.info(f"Registered new senior: {senior_name} (ID: {sid})")
    return JSONResponse({"status": "success", "senior_id": sid})

@app.post("/api/interview/start")
async def interview_start(request: Request):
    data = await request.json()
    senior_id = int(data["senior_id"])
    profile = next((s for s in db.list_all_seniors() if s['id'] == senior_id), None)
    if not profile:
        return JSONResponse({"error": "Senior not found"}, status_code=404)

    senior_name = profile['senior_name']
    
    # 1. Fetch existing memories to inform the question batch
    existing_memories = memory_engine.get_memory_block("childhood family career hobbies memories", senior_id, top_k=15)
    prompt = INTERVIEW_QUESTION_PROMPT.format(senior_name=senior_name, qa_history=existing_memories)

    # 2. Generate the 10-question batch in ONE API call
    try:
        raw_json = await _ai_generate("You are a helpful assistant.", prompt)
        # Clean potential markdown fences
        raw_json = re.sub(r"```json\s*|```", "", raw_json).strip()
        questions = json.loads(raw_json)
        if not isinstance(questions, list): questions = []
    except Exception as e:
        logger.error(f"Batch question generation failed: {e}")
        questions = [
            f"What was the name of the street {senior_name} grew up on?",
            f"What was {senior_name}'s very first job?",
            f"Does {senior_name} have a favorite song or melody from their youth?",
            f"Who was {senior_name}'s best friend when they were ten years old?",
            f"What is a dish or meal that always reminds {senior_name} of home?"
        ]

    session_id = str(uuid.uuid4())
    interview_sessions[session_id] = {
        "senior_id": senior_id,
        "senior_name": senior_name,
        "qa_pairs": [],
        "pending_questions": questions,
    }

    first_q = questions[0] if questions else "Could you tell me a bit about your earliest childhood memory?"
    return JSONResponse({"session_id": session_id, "question": first_q, "done": False})


@app.post("/api/interview/submit")
async def interview_submit(request: Request):
    data = await request.json()
    session_id = data.get("session_id", "")
    answer = data.get("answer", "").strip()

    session = interview_sessions.get(session_id)
    if not session:
        return JSONResponse({"error": "Session not found"}, status_code=404)

    # Store answer for the question we JUST asked
    current_idx = len(session["qa_pairs"])
    current_q = session["pending_questions"][current_idx] if current_idx < len(session["pending_questions"]) else "Unknown Question"
    
    session["qa_pairs"].append({
        "question": current_q,
        "answer": answer if answer else "[Skipped]",
    })

    # Get next question from the pre-generated batch
    next_idx = len(session["qa_pairs"])
    if next_idx >= len(session["pending_questions"]):
        # All questions answered! Finalize.
        result = await _finalize_interview(session_id)
        return JSONResponse({"done": True, "memories_added": result.get("added", 0)})

    next_q = session["pending_questions"][next_idx]
    return JSONResponse({"done": False, "question": next_q})





async def _finalize_interview(session_id: str) -> dict:
    session = interview_sessions.pop(session_id)
    senior_id = session["senior_id"]
    senior_name = session["senior_name"]

    lines = [f"Life Story Interview — {senior_name}\n{'=' * 44}\n"]
    for pair in session["qa_pairs"]:
        lines.append(f"Q: {pair['question']}\nA: {pair['answer']}\n")

    compiled_text = "\n".join(lines)
    result = memory_engine.ingest_text(compiled_text, senior_id, senior_name, doc_type="interview")
    logger.info(f"Interview finalized for {senior_name}: {result}")
    return result


@app.post("/api/upload-story/{senior_id}")
async def upload_story(senior_id: int, file: UploadFile = File(...)):
    content = await file.read()
    text = content.decode("utf-8")
    profile = next((s for s in db.list_all_seniors() if s['id'] == senior_id), None)
    senior_name = profile['senior_name'] if profile else "Senior"
    result = memory_engine.ingest_text(text, senior_id, senior_name)
    return {"status": "ingested", **result}


@app.get("/api/status/{senior_id}")
async def senior_status(senior_id: int):
    profile = next((s for s in db.list_all_seniors() if s['id'] == senior_id), None)
    if not profile:
        return JSONResponse({"error": "Not found"}, status_code=404)

    monitor = med_monitors.get(senior_id)
    meds_report = monitor.get_daily_compliance() if monitor else None
    meds_ok = meds_report.get("all_confirmed", True) if meds_report else True

    cognitive = memory_engine.get_cognitive_score(profile['senior_name'])
    cog_alert = cognitive.get("drift_alert", False)

    overall = "safe" if (meds_ok and not cog_alert) else "warning"
    return JSONResponse({
        "status": overall,
        "meds_all_confirmed": meds_ok,
        "meds_report": meds_report,
        "cognitive": cognitive,
    })

# ===========================================================================
# HELPERS
# ===========================================================================
async def send_whatsapp(to: str, body: str, media_url: Optional[str] = None):
    if MESSAGING_MODE == "console":
        print("\n" + "="*50)
        print(f"📱 MOCK WHATSAPP TO: {to}")
        print(f"💬 BODY: {body}")
        if media_url:
            print(f"📁 MEDIA: {media_url}")
        print("="*50 + "\n")
        logger.info(f"Mock WhatsApp logged to console for {to}")
        return

    url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Messages.json"
    data = {"From": TWILIO_WHATSAPP_NUMBER, "To": to, "Body": body}
    if media_url:
        data["MediaUrl"] = media_url
        
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            url, 
            data=data, 
            auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        )
        if resp.status_code >= 400:
            logger.error(f"Twilio API Error ({resp.status_code}): {resp.text}")
        else:
            logger.info(f"WhatsApp sent successfully to {to}")

async def _send_voice_followup(to: str, text: str):
    """Generate TTS and send as a second message — called as a background task."""
    voice_url = await _generate_voice(text)
    if voice_url:
        await send_whatsapp(to, "🔊", media_url=voice_url)


async def _generate_voice(text: str) -> Optional[str]:
    """Generate TTS audio using gTTS (runs in thread to avoid blocking the event loop)."""
    ngrok_base = os.getenv("NGROK_URL", "").rstrip("/")
    if not ngrok_base:
        return None

    filename = f"reply_{uuid.uuid4().hex}.mp3"
    filepath = os.path.join(VOICE_OUTPUT_DIR, filename)

    # Detect language from script ranges first (fastest), then langdetect
    lang = 'en'
    if re.search(r'[\u0C80-\u0CFF]', text):
        lang = 'kn'
    elif re.search(r'[\u0900-\u097F]', text):
        lang = 'hi'
    elif re.search(r'[\u0C00-\u0C7F]', text):
        lang = 'te'
    else:
        try:
            lang = detect(text)
        except Exception:
            lang = 'en'

    def _blocking_tts():
        gTTS(text=text, lang=lang, slow=False).save(filepath)

    try:
        logger.info(f"Generating TTS (lang={lang}) in background thread\u2026")
        await asyncio.to_thread(_blocking_tts)
        return f"{ngrok_base}/voice/{filename}"
    except Exception as e:
        logger.error(f"gTTS failed: {e}")
        return None

async def check_all_medications():
    seniors = db.list_all_seniors()
    for senior_id, monitor in list(med_monitors.items()):
        profile = next((s for s in seniors if s['id'] == senior_id), None)
        if not profile:
            continue
        for reminder in monitor.get_due_reminders():
            await send_whatsapp(profile['guardian_phone'], reminder['message'])
            logger.info("Med reminder → %s: %s", profile['senior_name'], reminder['medication'])


async def check_all_escalations():
    seniors = db.list_all_seniors()
    for senior_id, monitor in list(med_monitors.items()):
        profile = next((s for s in seniors if s['id'] == senior_id), None)
        if not profile:
            continue
        for esc in monitor.get_escalations():
            await send_whatsapp(profile['guardian_phone'], esc['alert_message'])
            logger.warning("Escalation → %s: %s", profile['senior_name'], esc['medication'])

async def process_multi_user_message(
    message: str, profile: dict, history: list, background_tasks: BackgroundTasks
) -> str:
    senior_id = profile['id']
    senior_name = profile['senior_name']

    # --- Quiz Command ---
    if message.lower() in ["quiz", "test", "puzzle"]:
        puzzle = memory_engine.generate_puzzle(senior_id, senior_name)
        if puzzle:
            active_quizzes[profile['guardian_phone']] = puzzle # Currently set for guardian's phone in profile
            # If we want to send to the person who messaged:
            # active_quizzes[from_number] = puzzle
            
            # Formatting the quiz message
            q_text = f"🧠 *Memory Quiz for {senior_name}* 🧠\n\n{puzzle['question']}\n\n"
            for i, opt in enumerate(puzzle['options']):
                q_text += f"{chr(65+i)}) {opt}\n"
            q_text += "\n_Reply with A, B, or C_"
            return q_text
        return "I don't have enough memories yet to create a quiz! Tell me more about your life first. 😊"

    memory_block = memory_engine.get_memory_block(message, senior_id, top_k=3)
    history_text = "\n".join([f"{h['role']}: {h['text']}" for h in history])

    system_prompt = SENIOR_SYSTEM_PROMPT.format(
        senior_name=senior_name,
        guardian_name=profile['guardian_name'],
        time_str=datetime.datetime.now().strftime("%I:%M %p"),
        day=datetime.datetime.now().strftime("%A"),
        date=datetime.datetime.now().strftime("%B %d, %Y"),
        period="day",
        routine_context="",
        medicine_context="",
        memory_block=memory_block,
    )

    user_prompt = f"Recent History:\n{history_text}\n\nUser: {message}\n\nVesta:"

    try:
        reply = await _ai_generate(system_prompt, user_prompt)
        # Learn from the conversation without blocking the reply
        background_tasks.add_task(
            memory_engine.update_memory, message, senior_id, senior_name
        )
        return reply
    except Exception as e:
        logger.error(f"AI Error: {e}")
        return "Sorry, I'm a bit slow to respond right now. Please try again in a minute! 💙"


def _handle_quiz_response(body: str, puzzle: dict, profile: dict) -> str:
    ans = body.strip().upper()
    options_map = {"A": 0, "B": 1, "C": 2}
    
    if ans not in options_map:
        # Re-queue if invalid input
        active_quizzes[profile['guardian_phone']] = puzzle
        return "Please reply with just A, B, or C! 🧐"

    choice_idx = options_map[ans]
    is_correct = (choice_idx == puzzle['correct_index'])
    is_unsure = ("not sure" in puzzle['options'][choice_idx].lower())

    memory_engine.log_puzzle_result(profile['senior_name'], is_correct, is_unsure)

    if is_correct:
        return "✅ *Correct!* Your memory is sharp today. 🌟"
    elif is_unsure:
        return "That's okay! It's better to be honest. We'll keep practicing. 💙"
    else:
        correct_answer = puzzle['options'][puzzle['correct_index']]
        return f"❌ *Not quite!* The correct answer was: *{correct_answer}*. No worries, we'll try another one later! 😊"

# ===========================================================================
# ENTRY POINT
# ===========================================================================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
