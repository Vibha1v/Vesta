from database import VestaDB
from memory_engine import MemoryEngine
import os
from dotenv import load_dotenv
import google.generativeai as genai

load_dotenv()
db = VestaDB()
memory_engine = MemoryEngine(chroma_dir='./data/chroma', flash_model=os.getenv('FLASH_MODEL'))
genai.configure(api_key=os.getenv('GEMINI_API_KEY'))

seniors = db.list_all_seniors()
vibhav = next((s for s in seniors if 'vibhav' in s['senior_name'].lower()), None)

if vibhav:
    with open('vibhav_story.txt', 'r') as f:
        text = f.read()
    result = memory_engine.ingest_text(text, vibhav['id'], vibhav['senior_name'])
    print(f"SUCCESS: Vesta learned {result['added']} new facts about {vibhav['senior_name']}.")
else:
    print('ERROR: Vibhav not found in database.')
