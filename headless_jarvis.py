import asyncio
import collections
import io
import os
import re
import time
import wave
import edge_tts
import numpy as np
import pygame
import sounddevice as sd
import httpx
from config import settings
from core.security import SecurityManager
from modules.ai_engine import AIEngine
from modules.computer_automation import ComputerAutomation
from modules.file_intelligence import FileIntelligence
from modules.memory_manager import MemoryManager
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor
from modules.web_intelligence import WebIntelligence

SAMPLE_RATE = 16000
BLOCK_SIZE = 512
PRE_ROLL_BLOCKS = 12  # ~0.38s buffer before speech starts so "Hey" is never clipped
WAKE_REGEX = re.compile(
    r"\b(?:hey|hay|hi|he|ok|okay)?\s*(?:wing|win|ving|ring|wink|whim|weing)\b",
    re.IGNORECASE,
)
WHISPER_PROMPT = (
    "Hey Wing, Sir. Indian English, Hinglish, and Kanglish voice commands: "
    "kya haal hai, aaj ka weather batao, system status heli, YouTube open maadi, "
    "calculator kholo, macha, bro, Bengaluru, Jarvis."
)


def calibrate_noise_floor(seconds: float = 1.0) -> float:
    """Measure ambient room/fan noise on startup and set an adaptive speech threshold."""
    samples: list[float] = []
    blocks = max(1, int((SAMPLE_RATE * seconds) / BLOCK_SIZE))
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE) as stream:
        for _ in range(blocks):
            data, _ = stream.read(BLOCK_SIZE)
            samples.append(float(np.sqrt(np.mean(np.square(data)))))
    ambient = float(np.percentile(samples, 85)) if samples else 0.01
    return max(0.012, min(0.06, ambient * 2.4))


def record_until_silence(
    threshold: float,
    max_seconds: float = 11.0,
    silence_timeout: float = 1.25,
    wait_timeout: float = 5.0,
) -> bytes:
    """Capture 16kHz mono WAV with a pre-speech ring buffer so initial syllables are preserved."""
    pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=PRE_ROLL_BLOCKS)
    frames: list[np.ndarray] = []
    started = False
    last_voice = time.time()
    start_time = time.time()

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE) as stream:
        while True:
            data, _ = stream.read(BLOCK_SIZE)
            rms = float(np.sqrt(np.mean(np.square(data))))
            now = time.time()

            if not started:
                pre_roll.append(data.copy())
                if rms > threshold:
                    started = True
                    last_voice = now
                    frames.extend(pre_roll)
                elif (now - start_time) > wait_timeout:
                    return b""
            else:
                frames.append(data.copy())
                if rms > (threshold * 0.85):
                    last_voice = now
                if (now - last_voice) > silence_timeout:
                    break

            if (now - start_time) > max_seconds:
                break

    if len(frames) < 8:
        return b""

    pcm = np.concatenate(frames, axis=0)
    peak = float(np.max(np.abs(pcm)))
    if peak > 0.01:
        pcm = np.clip(pcm * (0.85 / peak), -1.0, 1.0)
    pcm_int16 = (pcm * 32767).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_int16.tobytes())
    return buf.getvalue()


async def transcribe_trilingual(client: httpx.AsyncClient, wav_bytes: bytes) -> str:
    """Transcribe WAV audio with Groq Whisper tuned for Indian English, Hinglish, and Kanglish."""
    resp = await client.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        files={"file": ("speech.wav", wav_bytes, "audio/wav")},
        data={
            "model": "whisper-large-v3-turbo",
            "prompt": WHISPER_PROMPT,
            "temperature": "0.0",
        },
    )
    if resp.status_code != 200:
        print(f"[STT API Error {resp.status_code}] {resp.text[:160]}")
        return ""
    text = (resp.json().get("text") or "").strip()
    if text.lower().strip(".!?, ") in ("", "you", "thank you", "thanks for watching", "bye", "subtitles by"):
        return ""
    return text


async def speak_aloud(text: str, language: str = "english") -> None:
    """Synthesize and play male JARVIS voice natively through laptop speakers."""
    clean = re.sub(r"[*#`_~]", "", text).strip()
    clean = re.sub(r"https?://\S+", "", clean).strip()
    if not clean:
        return

    voice = "hi-IN-MadhurNeural" if str(language).lower() in ("hinglish", "kanglish") else "en-GB-RyanNeural"
    tmp_mp3 = settings.data_dir / "jarvis_reply.mp3"

    def _play_sync(path: str) -> None:
        if not pygame.mixer.get_init():
            pygame.mixer.init()
        pygame.mixer.music.load(path)
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            time.sleep(0.06)
        pygame.mixer.music.unload()

    try:
        comm = edge_tts.Communicate(clean[:1500], voice, rate="+5%")
        await comm.save(str(tmp_mp3))
        await asyncio.to_thread(_play_sync, str(tmp_mp3))
    except Exception as exc:
        print(f"[TTS Error] {exc}")


async def jarvis_loop() -> None:
    groq_client = httpx.AsyncClient(timeout=30.0, headers={"Authorization": f"Bearer {settings.groq_api_key}"})
    memory = MemoryManager()
    security = SecurityManager(audit_callback=memory.add_audit_log)
    monitor = SystemMonitor()
    web = WebIntelligence()
    files = FileIntelligence()
    prod = ProductivityManager(memory)
    auto = ComputerAutomation(security)
    brain = AIEngine(memory, monitor, web, files, prod, auto)

    threshold = await asyncio.to_thread(calibrate_noise_floor, 1.0)
    print(f"WING HEADLESS JARVIS ONLINE (Noise threshold: {threshold:.4f}) â€” Listening for 'Hey Wing'...")
    await speak_aloud("All systems calibrated and online, Sir. Listening for Hey Wing.", "english")

    while True:
        try:
            wav_bytes = await asyncio.to_thread(record_until_silence, threshold, 10.0, 1.2, 5.0)
            if not wav_bytes:
                await asyncio.sleep(0.04)
                continue

            heard = await transcribe_trilingual(groq_client, wav_bytes)
            if not heard:
                continue

            print(f"[HEARD] {heard}")
            match = WAKE_REGEX.search(heard)
            if not match:
                continue

            command = WAKE_REGEX.sub("", heard, count=1).strip(" ,.!?;:-")
            if not command:
                await speak_aloud("Yes Sir?", "english")
                follow_wav = await asyncio.to_thread(record_until_silence, threshold, 12.0, 1.4, 6.0)
                if follow_wav:
                    command = await transcribe_trilingual(groq_client, follow_wav)

            if not command:
                continue

            print(f"[COMMAND] {command}")
            result = await brain.chat(command)
            reply = result["reply"]
            lang = result.get("turn_language", "english")
            print(f"[WING] {reply}")
            await speak_aloud(reply, lang)

        except KeyboardInterrupt:
            break
        except Exception as exc:
            print(f"[Loop Error] {exc}")
            await asyncio.sleep(0.4)


if __name__ == "__main__":
    asyncio.run(jarvis_loop())
