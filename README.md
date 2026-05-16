# 🌟 Vesta: The Empathetic Family Historian

Vesta is a multi-user, AI-powered companion designed to bridge the generational gap for seniors. Built with **empathy, nostalgia, and safety** at its core, Vesta acts as a digital guardian that preserves life stories while providing proactive care through location-aware interactions and medication monitoring.

---

## ✨ Key Features

### 🧠 Nostalgic Memory Engine
Vesta doesn't just chat; she remembers. Using **RAG (Retrieval-Augmented Generation)** with ChromaDB, she ingests a senior's life story and uses those memories to anchor daily conversations, making every interaction feel deeply personal and heartfelt.

### 📍 Proactive Location Awareness
Integrated with **WhatsApp Location Sharing**, Vesta "notices" when a senior is near a place of significance. 
*   *Example*: "I see you're near UVCE College today! Does it bring back memories of your bridge-design days, Vishnu?"
*   Supports **Voice Responses** for a hands-free, natural experience.

### 💊 Intelligent Medication Monitor
A robust background service that tracks medication schedules for multiple seniors. 
*   **Proactive Reminders**: Sends WhatsApp alerts when it's time for a dose.
*   **Escalation Logic**: If a dose is missed, Vesta intelligently alerts the registered guardian.

### 🗣️ Multilingual & Multimodal
*   **Code-Switching Support**: Naturally mirrors the user's language style (English, Kannada, Hindi, Telugu).
*   **Voice-First**: Seamlessly handles voice notes with fast transcription (Gemini) and heartfelt TTS (gTTS).

---

## 🛠️ Tech Stack

*   **Backend**: FastAPI (Python)
*   **Intelligence**: Claude 3.5 Sonnet (via HelloAPI), Gemini 1.5 Flash
*   **Database**: ChromaDB (Vector Store), SQLite (User Profiles)
*   **Interface**: Twilio WhatsApp API
*   **Scheduling**: APScheduler

---

## 🚀 Getting Started

1.  **Clone & Install**:
    ```bash
    git clone https://github.com/dewernodecimal/Vesta.git
    pip install -r requirements.txt
    ```
2.  **Configure `.env`**:
    Add your API keys for OpenAI, Gemini, and Twilio.
3.  **Run the Platform**:
    ```bash
    python main.py
    ```

---

## 🛡️ Safety & Privacy
Vesta includes a strict safety protocol. If urgent keywords (pain, fall, dizzy) are detected in a voice note or message, Vesta immediately alerts the guardian and provides calm, supportive instructions to the senior.

---

*Made with ❤️ for the families who carry the torch of their history.*
