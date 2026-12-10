import base64
import re
import edge_tts
from openai import AsyncOpenAI
from config import settings
from core.schemas import ActionResult


class VoiceEngine:
    ENGLISH_VOICE = "en-GB-RyanNeural"      # British Male (WING JARVIS)
    INDIAN_VOICE = "hi-IN-MadhurNeural"     # Indian Male (Accurate Hinglish)
    KANNADA_VOICE = "kn-IN-GaganNeural"     # Kannada Male (Accurate Kanglish)
    STT_MODEL = "whisper-large-v3"
    NORMALIZER_MODEL = "openai/gpt-oss-20b"

    def _strip_non_latin(self, text: str) -> str:
        return re.sub(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\u0900-\u097F\u0C80-\u0CFF]+", "", text).strip()

    def _prepare_tts_text(self, text: str) -> str:
        clean = re.sub(r"[*#`_~]", "", text).strip()
        clean = re.sub(r"https?://\S+", "", clean).strip()
        return self._strip_non_latin(clean)

    async def normalize_trilingual(self, raw_text: str) -> str:
        text = raw_text.strip()
        if not text or not settings.groq_api_key or settings.groq_api_key == "REPLACE_ME":
            return self._strip_non_latin(text)

        try:
            client = AsyncOpenAI(api_key=settings.groq_api_key, base_url=settings.groq_base_url, timeout=6.0)
            resp = await client.chat.completions.create(
                model=self.NORMALIZER_MODEL,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are a speech-to-text phonetic repair filter for an Indian user in Bengaluru speaking English, Hinglish (Hindi+English), or Kanglish (Kannada+English) to an AI named WING.\n"
                            "Rules:\n"
                            "1. Convert ANY Hindi, Kannada, or Urdu script into clean Roman English letters (Hinglish or Kanglish).\n"
                            "2. Fix Indian-accented voice mishearings (e.g., 'ving' -> 'WING', 'yen samachara' -> 'en samachara', 'heg idira' -> 'hegiddira', 'kya hal hai' -> 'kya haal hai', 'call Q later' -> 'calculator').\n"
                            "3. NEVER translate between English, Hinglish, and Kanglish—preserve the exact language spoken.\n"
                            "4. Output ONLY the repaired Roman-script sentence."
                        ),
                    },
                    {"role": "user", "content": text},
                ],
                temperature=0.0,
                max_tokens=160,
                extra_body={"reasoning_effort": "low"},
            )
            cleaned = (resp.choices[0].message.content or "").strip().strip('"')
            cleaned = self._strip_non_latin(cleaned)
            return cleaned or self._strip_non_latin(text)
        except Exception:
            return self._strip_non_latin(text)

    async def transcribe(self, audio_bytes: bytes, filename: str = "speech.webm", mime_type: str = "audio/webm", language_hint: str = "auto") -> ActionResult:
        if not audio_bytes or len(audio_bytes) < 500:
            return ActionResult(success=False, message="Audio clip too short.")
        if not settings.groq_api_key or settings.groq_api_key == "REPLACE_ME":
            return ActionResult(success=False, message="Groq API key missing.")

        clean_mime = (mime_type or "audio/webm").split(";")[0].strip() or "audio/webm"
        clean_name = "speech.webm" if "webm" in clean_mime else "speech.wav"

        try:
            client = AsyncOpenAI(api_key=settings.groq_api_key, base_url=settings.groq_base_url, timeout=18.0)
            resp = await client.audio.transcriptions.create(
                file=(clean_name, audio_bytes, clean_mime),
                model=self.STT_MODEL,
                prompt="Hey WING, Sir. En samachara, hegiddira, system status heli, calculator open maadi. Kya haal hai, aaj ka news batao.",
                temperature=0.0,
            )
            raw_text = (resp.text or "").strip()
            if raw_text.lower().strip(".!,?") in {"", "you", "thank you", "thanks for watching", "bye"}:
                return ActionResult(success=False, message="No clear speech detected.")

            accurate_text = await self.normalize_trilingual(raw_text)
            if not accurate_text:
                return ActionResult(success=False, message="Could not decode speech clearly.")

            return ActionResult(success=True, message="Transcribed accurately.", data={"text": accurate_text})
        except Exception as exc:
            err_short = str(exc).splitlines()[0][:120]
            return ActionResult(success=False, message=f"STT error: {err_short}", error=str(exc))

    async def synthesize(self, text: str, language: str = "english") -> ActionResult:
        clean_text = self._prepare_tts_text(text)
        if not clean_text:
            return ActionResult(success=False, message="Empty text for TTS.")

        lang = str(language).lower()
        if lang == "kanglish":
            selected_voice = self.KANNADA_VOICE
        elif lang == "hinglish":
            selected_voice = self.INDIAN_VOICE
        else:
            selected_voice = self.ENGLISH_VOICE

        for _ in range(2):
            try:
                communicate = edge_tts.Communicate(clean_text[:1800], selected_voice, rate="+10%")
                audio_chunks = bytearray()
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        audio_chunks.extend(chunk["data"])
                if audio_chunks:
                    b64_audio = base64.b64encode(bytes(audio_chunks)).decode("ascii")
                    return ActionResult(
                        success=True,
                        message="Synthesized speech.",
                        data={"audio_base64": b64_audio, "mime_type": "audio/mpeg", "voice": selected_voice},
                    )
            except Exception:
                continue

        return ActionResult(success=False, message="Neural voice unavailable.")
