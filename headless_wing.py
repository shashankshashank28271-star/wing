import asyncio
import collections
import io
import queue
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

TARGET_SAMPLE_RATE = 16000
BLOCK_SIZE = 512
PRE_ROLL_BLOCKS = 15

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

_AUDIO_DEVICE = None
_DEVICE_RATE = 16000
_DEVICE_CHANNELS = 1


def highpass_filter(pcm: np.ndarray, cutoff_hz: float = 120.0, rate: int = 16000) -> np.ndarray:
    """Remove low-frequency fan, hum, and AC noise."""
    if pcm.size < 4:
        return pcm
    rc = 1.0 / (2.0 * np.pi * cutoff_hz)
    dt = 1.0 / rate
    alpha = rc / (rc + dt)
    out = np.empty_like(pcm)
    out[0] = pcm[0]
    for i in range(1, len(pcm)):
        out[i] = alpha * (out[i - 1] + pcm[i] - pcm[i - 1])
    return out


def find_working_input_device() -> tuple[int | None, int, int]:
    global _AUDIO_DEVICE, _DEVICE_RATE, _DEVICE_CHANNELS
    if _AUDIO_DEVICE is not None:
        return _AUDIO_DEVICE, _DEVICE_RATE, _DEVICE_CHANNELS

    devices = sd.query_devices()
    all_inputs = [i for i, d in enumerate(devices) if d.get("max_input_channels", 0) > 0]
    phone_inputs = [i for i in all_inputs if "wo mic" in devices[i]["name"].lower()]
    laptop_mics = [i for i in all_inputs if i not in phone_inputs and any(k in devices[i]["name"].lower() for k in ["mic", "array"])]
    other_inputs = [i for i in all_inputs if i not in phone_inputs and i not in laptop_mics]

    for dev_idx in (phone_inputs + laptop_mics + other_inputs):
        d = devices[dev_idx]
        for rate in [16000, 48000, 44100]:
            for ch in [1, 2, int(d["max_input_channels"])]:
                q = queue.Queue()

                def _cb(indata, frames, time_info, status):
                    q.put(indata.copy())

                try:
                    stream = sd.InputStream(device=dev_idx, samplerate=rate, channels=ch, dtype="float32", callback=_cb)
                    stream.start()
                    time.sleep(0.08)
                    stream.stop()
                    stream.close()
                    if not q.empty():
                        _AUDIO_DEVICE = dev_idx
                        _DEVICE_RATE = rate
                        _DEVICE_CHANNELS = ch
                        print(f"[Audio] Selected input: #{dev_idx} '{d['name']}' at {rate}Hz ({ch} ch)")
                        return _AUDIO_DEVICE, _DEVICE_RATE, _DEVICE_CHANNELS
                except Exception:
                    pass

    print("[Audio] Warning: No active microphone input stream could be initialized.")
    return None, 16000, 1


def calibrate_noise_floor(seconds: float = 1.2) -> float:
    dev_idx, rate, ch = find_working_input_device()
    if dev_idx is None:
        return 0.015

    q = queue.Queue()

    def _cb(indata, frames, time_info, status):
        q.put(indata.copy())

    samples: list[float] = []
    total_blocks = max(1, int((rate * seconds) / BLOCK_SIZE))

    try:
        with sd.InputStream(device=dev_idx, samplerate=rate, channels=ch, dtype="float32", callback=_cb):
            start = time.time()
            while len(samples) < total_blocks and (time.time() - start) < (seconds + 1.0):
                try:
                    chunk = q.get(timeout=0.2)
                    mono = chunk[:, 0] if chunk.ndim > 1 else chunk
                    clean = highpass_filter(mono, cutoff_hz=120.0, rate=rate)
                    samples.append(float(np.sqrt(np.mean(np.square(clean)))))
                except queue.Empty:
                    break
    except Exception as exc:
        print(f"[Audio] Calibration warning: {exc}")
        return 0.015

    ambient = float(np.percentile(samples, 85)) if samples else 0.008
    return max(0.010, min(0.055, ambient * 2.5))


def record_until_silence(
    threshold: float,
    max_seconds: float = 12.0,
    silence_timeout: float = 1.35,
    wait_timeout: float = 6.0,
) -> bytes:
    dev_idx, rate, ch = find_working_input_device()
    if dev_idx is None:
        return b""

    q = queue.Queue()

    def _cb(indata, frames, time_info, status):
        q.put(indata.copy())

    pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=PRE_ROLL_BLOCKS)
    frames: list[np.ndarray] = []
    started = False
    last_voice = time.time()
    start_time = time.time()

    try:
        with sd.InputStream(device=dev_idx, samplerate=rate, channels=ch, dtype="float32", callback=_cb):
            while True:
                try:
                    data = q.get(timeout=0.2)
                except queue.Empty:
                    if (time.time() - start_time) > wait_timeout:
                        break
                    continue

                mono = data[:, 0] if data.ndim > 1 else data
                filtered = highpass_filter(mono, cutoff_hz=120.0, rate=rate)
                rms = float(np.sqrt(np.mean(np.square(filtered))))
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
    except Exception as exc:
        print(f"[Audio] Recording warning: {exc}")
        return b""

    if len(frames) < 10:
        return b""

    pcm = np.concatenate(frames, axis=0)

    # Resample to 16kHz if recorded at different sample rate
    if rate != TARGET_SAMPLE_RATE and pcm.size > 0:
        new_length = int(len(pcm) * TARGET_SAMPLE_RATE / rate)
        pcm = np.interp(np.linspace(0, len(pcm), new_length, endpoint=False), np.arange(len(pcm)), pcm)

    peak = float(np.max(np.abs(pcm)))
    if peak > 0.008:
        pcm = np.clip(pcm * (0.88 / peak), -1.0, 1.0)
    pcm_int16 = (pcm * 32767).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(TARGET_SAMPLE_RATE)
        wf.writeframes(pcm_int16.tobytes())
    return buf.getvalue()


async def transcribe_trilingual(client: httpx.AsyncClient, wav_bytes: bytes) -> str:
    try:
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
    except Exception as exc:
        print(f"[STT Exception] {exc}")
        return ""


async def speak_aloud(text: str, language: str = "english") -> None:
    clean = re.sub(r"[*#`_~]", "", text).strip()
    clean = re.sub(r"https?://\S+", "", clean).strip()
    if not clean:
        return

    lang = str(language).lower()
    if lang == "kanglish":
        voice = "kn-IN-GaganNeural"
    elif lang == "hinglish":
        voice = "hi-IN-MadhurNeural"
    else:
        voice = "en-GB-RyanNeural"

    def _play_in_memory(audio_bytes: bytes) -> None:
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            snd = pygame.mixer.Sound(io.BytesIO(audio_bytes))
            chan = snd.play()
            while chan and chan.get_busy():
                time.sleep(0.05)
        except Exception as e:
            print(f"[Audio Playback Warning] {e}")

    try:
        comm = edge_tts.Communicate(clean[:1500], voice, rate="+5%")
        chunks = bytearray()
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                chunks.extend(chunk["data"])
        if chunks:
            await asyncio.to_thread(_play_in_memory, bytes(chunks))
    except Exception as exc:
        print(f"[TTS Error] {exc}")


async def wing_loop() -> None:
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
    print(f"WING HEADLESS WING ONLINE (Noise threshold: {threshold:.4f}) — Listening for 'Hey Wing'...")

    try:
        from plugins.vision_tools import detect_user_presence
        presence = await detect_user_presence(save_snapshot=False)
        if presence.get("success") and presence.get("data", {}).get("detected"):
            user_label = presence["data"].get("recognized_user") or "Sir Shashank"
            print(f"[Biometric Vision] {user_label} detected at workstation.")
            await speak_aloud(f"Visual recognition confirmed. Welcome back, {user_label}. Systems are fully operational.", "english")
        else:
            await speak_aloud("Voice calibration complete, Sir Shashank. Listening for Hey Wing.", "english")
    except Exception:
        await speak_aloud("Voice calibration complete, Sir Shashank. Listening for Hey Wing.", "english")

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
    asyncio.run(wing_loop())
