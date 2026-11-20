import asyncio
import collections
import io
import re
import time
import wave
import edge_tts
import httpx
import numpy as np
import pygame
import sounddevice as sd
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
PRE_ROLL_BLOCKS = 15  # ~0.48s pre-speech buffer so "Hey" is never clipped

WAKE_REGEX = re.compile(
    r"\b(?:hey|hay|hi|he|a|ok|okay)?\s*(?:wing|win|ving|ring|wink|whim|weing|bing)\b",
    re.IGNORECASE,
)

WHISPER_PROMPT = (
    "Hey Wing, Sir. Accurate Indian English, Hinglish, and Kanglish transcription: "
    "what is the time, system status, battery level, open YouTube, open Chrome, "
    "aaj ka weather batao, kya haal hai, calculator kholo, news batao, "
    "yenu samachara, YouTube open maadi, time yestu, Bengaluru, macha, bro."
)


def highpass_filter(pcm: np.ndarray, cutoff_hz: float = 120.0) -> np.ndarray:
    """Remove low-frequency laptop fan and AC hum below 120 Hz."""
    if pcm.size < 4:
        return pcm
    rc = 1.0 / (2.0 * np.pi * cutoff_hz)
    dt = 1.0 / SAMPLE_RATE
    alpha = rc / (rc + dt)
    out = np.empty_like(pcm)
    out[0] = pcm[0]
    for i in range(1, len(pcm)):
        out[i] = alpha * (out[i - 1] + pcm[i] - pcm[i - 1])
    return out


def calibrate_noise_floor(seconds: float = 1.2) -> float:
    """Measure ambient room/fan noise on startup after high-pass filtering."""
    samples: list[float] = []
    blocks = max(1, int((SAMPLE_RATE * seconds) / BLOCK_SIZE))
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE) as stream:
        for _ in range(blocks):
            data, _ = stream.read(BLOCK_SIZE)
            clean = highpass_filter(data[:, 0])
            samples.append(float(np.sqrt(np.mean(np.square(clean)))))
    ambient = float(np.percentile(samples, 85)) if samples else 0.008
    return max(0.010, min(0.055, ambient * 2.5))


def record_until_silence(
    threshold: float,
    max_seconds: float = 12.0,
    silence_timeout: float = 1.35,
    wait_timeout: float = 6.0,
) -> bytes:
    """Capture 16kHz mono WAV with pre-roll buffer and fan-noise filtering."""
    pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=PRE_ROLL_BLOCKS)
    frames: list[np.ndarray] = []
    started = False
    last_voice = time.time()
    start_time = time.time()

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK_SIZE) as stream:
        while True:
            data, _ = stream.read(BLOCK_SIZE)
            mono = highpass_filter(data[:, 0])
            rms = float(np.sqrt(np.mean(np.square(mono))))
            now = time.time()

            if not started:
                pre_roll.append(mono.copy())
                if rms > threshold:
                    started = True
                    last_voice = now
                    frames.extend(pre_roll)
                elif (now - start_time) > wait_timeout:
                    return b""
            else:
                frames.append(mono.copy())
                if rms > (threshold * 0.85):
                    last_voice = now
                if (now - last_voice) > silence_timeout:
                    break

            if (now - start_time) > max_seconds:
                break

    if len(frames) < 10:
        return b""

    pcm = np.concatenate(frames, axis=0)
    peak = float(np.max(np.abs(pcm)))
    if peak > 0.008:
        pcm = np.clip(pcm * (0.88 / peak), -1.0, 1.0)
    pcm_int16 = (pcm * 32767).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_int16.tobytes())
    return buf.getvalue()


async def transcribe_trilingual(client: httpx.AsyncClient, wav_bytes: bytes) -> str:
    """Transcribe WAV audio with Groq whisper-large-v3 tuned for English, Hinglish, and Kanglish."""
    resp = await client.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        files={"file": ("speech.wav", wav_bytes, "audio/wav")},
        data={
            "model": "whisper-large-v3",
            "prompt": WHISPER_PROMPT,
            "temperature": "0.0",
        },
    )
    if resp.status_code != 200:
        print(f"[STT Error {resp.status_code}] {resp.text[:160]}")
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
    groq_client = httpx.AsyncClient(
        timeout=30.0,
        headers={"Authorization": f"Bearer {settings.groq_api_key}"},
    )
    memory = MemoryManager()
    security = SecurityManager(audit_callback=memory.add_audit_log)
    monitor = SystemMonitor()
    web = WebIntelligence()
    files = FileIntelligence()
    prod = ProductivityManager(memory)
    auto = ComputerAutomation(security)
    brain = AIEngine(memory, monitor, web, files, prod, auto)

    threshold = await asyncio.to_thread(calibrate_noise_floor, 1.2)
    print(f"WING HEADLESS JARVIS ONLINE (Noise threshold: {threshold:.4f}) — Listening for 'Hey Wing'...")
    await speak_aloud("Voice calibration complete, Sir. Listening for Hey Wing.", "english")

    while True:
        try:
            wav_bytes = await asyncio.to_thread(record_until_silence, threshold, 12.0, 1.3, 6.0)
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
                follow_wav = await asyncio.to_thread(record_until_silence, threshold, 12.0, 1.5, 6.0)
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
