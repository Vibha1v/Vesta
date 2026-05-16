"""
VESTA — Memory Engine
=====================
Self-updating ChromaDB RAG wrapper with:
  - Hash-based deduplication
  - Dynamic learning from conversations
  - Cognitive puzzle generation
  - Voice note processing
  - Location context tracking
"""

import os
import json
import hashlib
import datetime
import logging
from typing import Optional

import chromadb
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.vectorstores import Chroma
from langchain_huggingface import HuggingFaceEmbeddings

import openai
from google import genai
from google.genai import types as genai_types

from prompts import (
    MEMORY_EXTRACTION_PROMPT,
    COGNITIVE_PUZZLE_PROMPT,
    VOICE_PROCESSING_PROMPT,
)

logger = logging.getLogger("vesta.memory")




class MemoryEngine:
    """ChromaDB-backed memory store with self-updating RAG capabilities."""

    def __init__(
        self,
        chroma_dir: str,
        embed_model: str = "all-MiniLM-L6-v2",
    ):
        self.chroma_dir = chroma_dir
        
        # Embedding function
        self.embedding_fn = HuggingFaceEmbeddings(model_name=embed_model)

        # ChromaDB persistent client
        self.chroma_client = chromadb.PersistentClient(path=chroma_dir)
        
        # AI client
        self.client = openai.OpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
            base_url=os.getenv("OPENAI_BASE_URL")
        )
        self.model = os.getenv("AI_MODEL", "gemini-1.5-flash")
        
        # Gemini (Keep for voice notes only)
        self.gemini_model = "gemini-flash-latest"
        g_key = os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEYS", "").split(",")[0]
        self.gemini_client = genai.Client(api_key=g_key) if g_key else None

        # Context trackers
        self._location_contexts: dict = {}
        self._cognitive_log: dict = {}

        logger.info("MemoryEngine multi-tenant mode active.")

    def get_vectorstore(self, senior_id: int):
        """Get the specific ChromaDB collection for a senior."""
        collection_name = f"senior_{senior_id}_memories"
        return Chroma(
            client=self.chroma_client,
            collection_name=collection_name,
            embedding_function=self.embedding_fn,
        )

    def count(self, senior_id: int) -> int:
        collection_name = f"senior_{senior_id}_memories"
        try:
            return self.chroma_client.get_collection(collection_name).count()
        except Exception:
            return 0

    # ------------------------------------------------------------------
    # Ingestion (Updated to require senior_id)
    # ------------------------------------------------------------------
    def ingest_text(
        self,
        text: str,
        senior_id: int,
        senior_name: str,
        doc_type: str = "life_story",
        chunk_size: int = 500,
        chunk_overlap: int = 80,
    ) -> dict:
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        chunks = splitter.split_text(text)
        vectorstore = self.get_vectorstore(senior_id)
        
        existing_ids = set()
        try:
            existing_ids = set(self.chroma_client.get_collection(f"senior_{senior_id}_memories").get()["ids"])
        except Exception:
            pass

        added = 0
        for chunk in chunks:
            cid = self._hash(chunk)
            if cid not in existing_ids:
                vectorstore.add_texts(
                    texts=[chunk],
                    metadatas=[{"senior_id": senior_id, "senior_name": senior_name, "type": doc_type}],
                    ids=[cid],
                )
                added += 1

        return {"total_chunks": len(chunks), "added": added}

    # ------------------------------------------------------------------
    # Core helpers
    # ------------------------------------------------------------------
    def _hash(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


    # ------------------------------------------------------------------
    # Retrieval (Updated for senior_id)
    # ------------------------------------------------------------------
    def search(self, query: str, senior_id: int, top_k: int = 5) -> list[str]:
        """Retrieve the top-k most relevant memory chunks for a specific senior."""
        vectorstore = self.get_vectorstore(senior_id)
        docs = vectorstore.similarity_search(
            query, k=top_k, filter={"senior_id": senior_id}
        )
        return [d.page_content for d in docs]

    def get_memory_block(self, query: str, senior_id: int, top_k: int = 5) -> str:
        """Returns a formatted string of retrieved memories."""
        memories = self.search(query, senior_id, top_k)
        return "\n\n".join(memories) if memories else "(No relevant memories found.)"

    # ------------------------------------------------------------------
    # Dynamic Learning (Updated for senior_id)
    # ------------------------------------------------------------------
    def update_memory(self, message: str, senior_id: int, senior_name: str) -> list[dict]:
        """Analyze a message for new facts and upsert them for a specific senior."""
        prompt = MEMORY_EXTRACTION_PROMPT.format(
            senior_name=senior_name, message=message
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}]
            )
            raw = response.choices[0].message.content.strip()
        except Exception as e:
            logger.error(f"Memory update extraction failed: {e}")
            return []

        # Strip markdown code fences
        import re
        raw = re.sub(r"^```json\s*|```$", "", raw, flags=re.MULTILINE).strip()

        try:
            facts = json.loads(raw)
        except json.JSONDecodeError:
            return []

        if not isinstance(facts, list):
            return []

        vectorstore = self.get_vectorstore(senior_id)
        existing_ids = set()
        try:
            existing_ids = set(self.chroma_client.get_collection(f"senior_{senior_id}_memories").get()["ids"])
        except Exception:
            pass

        stored = []
        for fact_obj in facts:
            fact_text = fact_obj.get("fact", "")
            category = fact_obj.get("category", "general")
            confidence = fact_obj.get("confidence", 0.5)

            if confidence < 0.4 or not fact_text:
                continue

            cid = self._hash(fact_text)
            if cid not in existing_ids:
                vectorstore.add_texts(
                    texts=[fact_text],
                    metadatas=[
                        {
                            "senior_id": senior_id,
                            "senior_name": senior_name,
                            "type": "dynamic_memory",
                            "category": category,
                            "source": "conversation",
                            "timestamp": datetime.datetime.now().isoformat(),
                        }
                    ],
                    ids=[cid],
                )
                stored.append(fact_obj)

        return stored

    # ------------------------------------------------------------------
    # Voice Note Processing
    # ------------------------------------------------------------------
    def process_voice_note(self, audio_bytes: bytes, senior_id: int, senior_name: str, mime_type: str = "audio/ogg") -> dict:
        """
        Process a voice note using Gemini's multimodal capabilities (audio-to-text).
        Then uses Claude for analysis.
        """
        if not self.client:
            return {"error": "Client not configured for voice notes."}

        # Step 1: Transcribe using Gemini
        try:
            transcription_resp = self.gemini_client.models.generate_content(
                model=self.gemini_model,
                contents=[
                    "Transcribe this voice message exactly as spoken. DO NOT translate. If the person speaks in Kannada, Telugu, Marathi, Hindi, or any other language, keep the transcription in that original language. Return only the transcription.",
                    genai_types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                ],
            )
            transcription = transcription_resp.text.strip()
        except Exception as e:
            logger.error(f"Voice transcription failed: {e}")
            return {"error": "Transcription failed"}

        # We skip the synchronous Claude analysis step because facts are already
        # extracted asynchronously in `process_multi_user_message`.
        # This prevents blocking the FastAPI event loop for 1-2 minutes.
        return {
            "transcription": transcription,
            "raw_transcription": transcription,
            "emotional_tone": "unknown",
            "facts_extracted": [],
            "safety_alert": False,
            "summary": transcription[:100],
        }

    # ------------------------------------------------------------------
    # Cognitive Puzzles
    # ------------------------------------------------------------------
    def generate_puzzle(self, senior_id: int, senior_name: str) -> Optional[dict]:
        """
        Generate a memory puzzle using stored memories.
        Returns: {"question": str, "options": list[str], "correct_index": int} or None.
        """
        memories = self.search("family friends events places", senior_id, top_k=8)
        if not memories:
            return None

        memory_block = "\n".join(memories)
        prompt = COGNITIVE_PUZZLE_PROMPT.format(
            senior_name=senior_name, memory_block=memory_block
        )

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}]
            )
            raw = response.choices[0].message.content.strip()
        except Exception as e:
            logger.error(f"Puzzle generation failed: {e}")
            return None

        import re
        raw = re.sub(r"^```json\s*|```$", "", raw, flags=re.MULTILINE).strip()

        try:
            puzzle = json.loads(raw)
            return puzzle
        except json.JSONDecodeError:
            logger.warning("Failed to generate puzzle: %s", raw[:200])
            return None

    def log_puzzle_result(
        self, senior_name: str, correct: bool, chose_unsure: bool = False
    ):
        """Log cognitive puzzle results for drift tracking."""
        if senior_name not in self._cognitive_log:
            self._cognitive_log[senior_name] = []

        self._cognitive_log[senior_name].append(
            {
                "date": datetime.datetime.now().isoformat(),
                "correct": correct,
                "chose_unsure": chose_unsure,
            }
        )

    def get_cognitive_score(self, senior_name: str, days: int = 7) -> dict:
        """
        Calculate cognitive drift score over the last N days.
        Returns: {"total": int, "correct": int, "unsure": int, "drift_alert": bool}
        """
        logs = self._cognitive_log.get(senior_name, [])
        cutoff = datetime.datetime.now() - datetime.timedelta(days=days)

        recent = [
            l
            for l in logs
            if datetime.datetime.fromisoformat(l["date"]) > cutoff
        ]

        total = len(recent)
        correct = sum(1 for l in recent if l["correct"])
        unsure = sum(1 for l in recent if l.get("chose_unsure", False))

        # Drift alert if >40% unsure or <50% correct over 7 days
        drift_alert = total >= 3 and (unsure / total > 0.4 or correct / total < 0.5)

        return {
            "total": total,
            "correct": correct,
            "unsure": unsure,
            "score_pct": round((correct / total * 100) if total else 0, 1),
            "drift_alert": drift_alert,
        }

    # ------------------------------------------------------------------
    # Location Context
    # ------------------------------------------------------------------
    def set_location_context(self, senior_name: str, location: str):
        """Flag that a senior has mentioned going somewhere."""
        self._location_contexts[senior_name] = {
            "location": location,
            "timestamp": datetime.datetime.now(),
        }
        logger.info("Location context set: %s → %s", senior_name, location)

    def get_pending_location_followup(self, senior_name: str, min_hours: float = 2.0, max_hours: float = 4.0) -> Optional[dict]:
        """
        Check if a location follow-up is due.
        Returns {"location": str, "hours_ago": float} or None.
        """
        ctx = self._location_contexts.get(senior_name)
        if not ctx:
            return None

        hours_ago = (datetime.datetime.now() - ctx["timestamp"]).total_seconds() / 3600
        if min_hours <= hours_ago <= max_hours:
            # Clear the context after generating follow-up
            location = ctx["location"]
            del self._location_contexts[senior_name]
            return {"location": location, "hours_ago": round(hours_ago, 1)}

        if hours_ago > max_hours:
            # Expired — clear it
            del self._location_contexts[senior_name]

        return None
