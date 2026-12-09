import asyncio
import collections
import importlib.util
import io
import math
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
import unicodedata
import wave
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import edge_tts
import httpx
import numpy as np
import pygame
import sounddevice as sd
import uvicorn
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from config import settings
from core.security import SecurityManager
from modules.ai_engine import AIEngine
from modules.computer_automation import ComputerAutomation, parse_whatsapp_command
from modules.file_intelligence import FileIntelligence
from modules.memory_manager import MemoryManager
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor
from modules.web_intelligence import WebIntelligence
from plugins.phone_bridge import pop_phone_action

TARGET_SAMPLE_RATE = 16000
PHONE_BRIDGE_PORT = 8000
MIN_PHONE_BRIDGE_TOKEN_LENGTH = 32
BLOCK_SIZE = 512
PRE_ROLL_SECONDS = 0.45
MIN_CONSECUTIVE_SPEECH_FRAMES = 3
WAKE_REGEX = re.compile(r"\b(?:hey\s+wing|hay\s+wing|hey\s+win|hey\s+ving|wing)\b", re.IGNORECASE)
_LANGUAGE_KEYWORD_RE = re.compile(
    r"\b(?:hey|wing|sir|hello|hi|what|time|is|the|system|status|battery|open|youtube|"
    r"calculator|weather|news|yes|please|how|are|kya|hai|hain|batao|kholo|aaj|ka|"
    r"mausam|kaisa|haal|nahi|karo|yenu|samachara|hegiddira|maadi|maadtini|yestu|"
    r"heli|ivattu|howdu)\b",
    re.IGNORECASE,
)
_HINDI_KANNADA_KEYWORDS = (
    "नमस्ते", "क्या", "है", "हैं", "बताओ", "खोलो", "आज", "समय", "मौसम", "बैटरी", "स्थिति",
    "ನಮಸ್ಕಾರ", "ಏನು", "ಸಮಾಚಾರ", "ಹೇಗಿದ್ದೀರ", "ಮಾಡಿ", "ತೆರೆ", "ಸಮಯ", "ಬ್ಯಾಟರಿ", "ಸ್ಥಿತಿ", "ಹೇಳಿ",
)
_PORTUGUESE_HALLUCINATION_RE = re.compile(
    r"\b(?:obrigado|obrigada|assistir|assistindo|legendas|inscreva(?:[\s-]+se)?|voc[eê]s?|n[aã]o|tchau|bom\s+dia)\b",
    re.IGNORECASE,
)
_PORTUGUESE_DIACRITIC_RE = re.compile(r"[áàâãéêíóôõúç]", re.IGNORECASE)
WHISPER_PROMPT = (
    "Hey Wing, Sir. Accurate transcription in English, Hinglish, and Kanglish: "
    "what is the time, system status, battery level, open YouTube, aaj ka weather batao, "
    "kya haal hai, calculator kholo, yenu samachara, YouTube open maadi, time yestu, "
    "Bengaluru, macha, bro."
)
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
OLLAMA_MODEL = "qwen2.5:3b"

_AUDIO_DEVICE: int | None = None
_DEVICE_RATE = TARGET_SAMPLE_RATE
_DEVICE_CHANNELS = 1
_DEVICE_DISCOVERY_DONE = False
_FASTER_WHISPER_MODEL = None
_FASTER_WHISPER_UNAVAILABLE = False
_PYTTSX3_ENGINE = None
_PYTTSX3_LOCK = threading.Lock()


class PhoneCommandRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


def _filter_samples(
    pcm: np.ndarray,
    cutoff_hz: float,
    rate: int,
    previous_x: float = 0.0,
    previous_y: float = 0.0,
) -> tuple[np.ndarray, float, float]:
    samples = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return samples, previous_x, previous_y

    alpha = 1.0 / (1.0 + (2.0 * np.pi * cutoff_hz / rate))
    out = np.empty_like(samples)
    x_prev = previous_x
    y_prev = previous_y
    for index, sample in enumerate(samples):
        y_prev = alpha * (y_prev + float(sample) - x_prev)
        x_prev = float(sample)
        out[index] = y_prev
    return out, x_prev, y_prev


def highpass_filter(pcm: np.ndarray, cutoff_hz: float = 120.0, rate: int = TARGET_SAMPLE_RATE) -> np.ndarray:
    """Apply a first-order high-pass filter to a mono float32 signal."""
    filtered, _, _ = _filter_samples(pcm, cutoff_hz, rate)
    return filtered


class StatefulHighPass:
    def __init__(self, cutoff_hz: float = 120.0, rate: int = TARGET_SAMPLE_RATE) -> None:
        self.cutoff_hz = cutoff_hz
        self.rate = rate
        self.previous_x = 0.0
        self.previous_y = 0.0

    def process(self, pcm: np.ndarray) -> np.ndarray:
        filtered, self.previous_x, self.previous_y = _filter_samples(
            pcm, self.cutoff_hz, self.rate, self.previous_x, self.previous_y
        )
        return filtered


class AmbientNoiseFloor:
    def __init__(self, rms: float) -> None:
        self.rms = max(0.001, float(rms))

    @property
    def threshold(self) -> float:
        return max(0.022, self.rms * 3.2)

    def update(self, rms: float) -> None:
        if rms <= self.threshold * 1.25:
            self.rms = max(0.001, (self.rms * 0.96) + (rms * 0.04))


class ConsecutiveSpeechTrigger:
    def __init__(self) -> None:
        self.frames = 0

    def update(self, rms: float, threshold: float) -> bool:
        self.frames = self.frames + 1 if rms > threshold else 0
        return self.frames >= MIN_CONSECUTIVE_SPEECH_FRAMES


def _mono_float32(indata: np.ndarray) -> np.ndarray:
    audio = np.asarray(indata, dtype=np.float32)
    if audio.ndim == 2:
        audio = np.mean(audio, axis=1, dtype=np.float32)
    return audio.reshape(-1)


def _pre_roll_sample_count(rate: int) -> int:
    return max(1, round(PRE_ROLL_SECONDS * rate))


def find_working_input_device() -> tuple[int | None, int, int]:
    global _AUDIO_DEVICE, _DEVICE_RATE, _DEVICE_CHANNELS, _DEVICE_DISCOVERY_DONE
    if _DEVICE_DISCOVERY_DONE:
        return _AUDIO_DEVICE, _DEVICE_RATE, _DEVICE_CHANNELS

    try:
        devices = sd.query_devices()
    except Exception as exc:
        _DEVICE_DISCOVERY_DONE = True
        print(f"[Audio] Could not query input devices: {exc}")
        return None, TARGET_SAMPLE_RATE, 1

    inputs = [i for i, device in enumerate(devices) if device.get("max_input_channels", 0) > 0]
    preferred = [i for i in inputs if any(k in devices[i]["name"].lower() for k in ("mic", "array"))]
    candidates = preferred + [i for i in inputs if i not in preferred]

    for device_index in candidates:
        device = devices[device_index]
        for rate in (TARGET_SAMPLE_RATE, 48000, 44100, 32000):
            for channels in (1, 2):
                if channels > int(device.get("max_input_channels", 0)):
                    continue
                try:
                    sd.check_input_settings(
                        device=device_index,
                        channels=channels,
                        samplerate=rate,
                        dtype="float32",
                    )
                    _AUDIO_DEVICE = device_index
                    _DEVICE_RATE = rate
                    _DEVICE_CHANNELS = channels
                    _DEVICE_DISCOVERY_DONE = True
                    print(
                        f"[Audio] Selected input: #{device_index} '{device['name']}' "
                        f"at {rate}Hz ({channels} channel(s))"
                    )
                    return _AUDIO_DEVICE, _DEVICE_RATE, _DEVICE_CHANNELS
                except Exception:
                    continue

    _DEVICE_DISCOVERY_DONE = True
    print("[Audio] No supported microphone input found.")
    return None, TARGET_SAMPLE_RATE, 1


def calibrate_noise_floor(seconds: float = 1.5) -> AmbientNoiseFloor:
    device_index, rate, channels = find_working_input_device()
    if device_index is None:
        print("[Audio] Using conservative fallback noise threshold; no microphone was detected.")
        return AmbientNoiseFloor(0.006)

    samples: list[float] = []
    audio_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=64)

    def callback(indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
        try:
            audio_queue.put_nowait(indata.copy())
        except queue.Full:
            pass

    filter_state = StatefulHighPass(rate=rate)
    blocks_needed = max(1, math.ceil((rate * seconds) / BLOCK_SIZE))
    try:
        with sd.InputStream(
            device=device_index,
            samplerate=rate,
            channels=channels,
            dtype="float32",
            blocksize=BLOCK_SIZE,
            callback=callback,
        ):
            deadline = time.monotonic() + seconds + 1.0
            while len(samples) < blocks_needed and time.monotonic() < deadline:
                try:
                    chunk = audio_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                clean = filter_state.process(_mono_float32(chunk))
                samples.append(float(np.sqrt(np.mean(np.square(clean), dtype=np.float64))))
    except Exception as exc:
        print(f"[Audio] Noise calibration failed: {exc}")

    ambient_rms = float(np.percentile(samples, 80)) if samples else 0.006
    floor = AmbientNoiseFloor(max(0.002, min(0.05, ambient_rms)))
    print(f"[Audio] Ambient noise RMS: {floor.rms:.4f}; speech threshold: {floor.threshold:.4f}")
    return floor


def _resample_to_target(pcm: np.ndarray, source_rate: int) -> np.ndarray:
    if pcm.size == 0 or source_rate == TARGET_SAMPLE_RATE:
        return np.asarray(pcm, dtype=np.float32)
    output_length = max(1, round(len(pcm) * TARGET_SAMPLE_RATE / source_rate))
    positions = np.arange(output_length, dtype=np.float64) * source_rate / TARGET_SAMPLE_RATE
    return np.interp(positions, np.arange(len(pcm)), pcm).astype(np.float32)


def _encode_wav(pcm: np.ndarray, source_rate: int) -> bytes:
    mono = _resample_to_target(np.asarray(pcm, dtype=np.float32).reshape(-1), source_rate)
    if mono.size == 0:
        return b""

    peak = float(np.max(np.abs(mono)))
    if peak > 1e-6:
        mono = np.clip(mono * (0.90 / peak), -1.0, 1.0)
    pcm_int16 = np.round(mono * 32767.0).astype("<i2")

    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(TARGET_SAMPLE_RATE)
        wav.writeframes(pcm_int16.tobytes())
    return output.getvalue()


def record_until_silence(
    noise_floor: AmbientNoiseFloor,
    max_seconds: float = 12.0,
    silence_timeout: float = 1.35,
    wait_timeout: float = 6.0,
) -> bytes:
    device_index, rate, channels = find_working_input_device()
    if device_index is None:
        return b""

    audio_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=64)

    def callback(indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
        try:
            audio_queue.put_nowait(indata.copy())
        except queue.Full:
            try:
                audio_queue.get_nowait()
                audio_queue.put_nowait(indata.copy())
            except queue.Empty:
                pass

    pre_roll: collections.deque[np.ndarray] = collections.deque()
    pre_roll_samples = _pre_roll_sample_count(rate)
    buffered_samples = 0
    frames: list[np.ndarray] = []
    filter_state = StatefulHighPass(rate=rate)
    started = False
    last_voice = time.monotonic()
    listen_started = last_voice
    speech_started: float | None = None
    speech_trigger = ConsecutiveSpeechTrigger()

    try:
        with sd.InputStream(
            device=device_index,
            samplerate=rate,
            channels=channels,
            dtype="float32",
            blocksize=BLOCK_SIZE,
            callback=callback,
        ):
            while True:
                try:
                    data = audio_queue.get(timeout=0.2)
                except queue.Empty:
                    now = time.monotonic()
                    if not started and now - listen_started >= wait_timeout:
                        return b""
                    if started and now - last_voice >= silence_timeout:
                        break
                    continue

                filtered = filter_state.process(_mono_float32(data))
                rms = float(np.sqrt(np.mean(np.square(filtered), dtype=np.float64)))
                now = time.monotonic()

                if not started:
                    noise_floor.update(rms)
                    pre_roll.append(filtered.copy())
                    buffered_samples += filtered.size
                    while buffered_samples > pre_roll_samples:
                        overflow = buffered_samples - pre_roll_samples
                        oldest = pre_roll.popleft()
                        if overflow < oldest.size:
                            pre_roll.appendleft(oldest[overflow:])
                            buffered_samples -= overflow
                        else:
                            buffered_samples -= oldest.size
                    if speech_trigger.update(rms, noise_floor.threshold):
                        started = True
                        speech_started = now
                        last_voice = now
                        frames.extend(pre_roll)
                else:
                    frames.append(filtered)
                    if rms > noise_floor.threshold * 0.82:
                        last_voice = now
                    if now - last_voice >= silence_timeout:
                        break

                if started and speech_started is not None and now - speech_started >= max_seconds:
                    break
                if not started and now - listen_started >= wait_timeout:
                    return b""
    except Exception as exc:
        print(f"[Audio] Recording failed: {exc}")
        return b""

    if not frames:
        return b""
    return _encode_wav(np.concatenate(frames), rate)


def _is_speechless_transcript(text: str) -> bool:
    normalized = re.sub(r"[\W_]+", " ", text.casefold(), flags=re.UNICODE).strip()
    if not normalized or normalized == "you":
        return True

    artifacts = (
        "thank you for watching",
        "thanks for watching",
        "satsang with mooji",
        "subtitles by",
        "thank you",
        "bye",
    )
    if any(artifact in normalized for artifact in artifacts):
        return True

    has_supported_keyword = bool(_LANGUAGE_KEYWORD_RE.search(text)) or any(
        keyword in text for keyword in _HINDI_KANNADA_KEYWORDS
    )
    has_non_latin_script = any(
        character.isalpha()
        and ord(character) > 127
        and "LATIN" not in unicodedata.name(character, "")
        for character in text
    )
    has_portuguese_marker = bool(
        _PORTUGUESE_HALLUCINATION_RE.search(normalized)
        or _PORTUGUESE_DIACRITIC_RE.search(text)
    )
    return (has_non_latin_script or has_portuguese_marker) and not has_supported_keyword


async def transcribe_trilingual(client: httpx.AsyncClient, wav_bytes: bytes) -> str:
    if not settings.groq_api_key or settings.groq_api_key == "REPLACE_ME":
        return ""
    try:
        response = await client.post(
            GROQ_STT_URL,
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            data={"model": "whisper-large-v3", "prompt": WHISPER_PROMPT, "temperature": "0.0"},
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            timeout=httpx.Timeout(18.0, connect=3.0),
        )
        response.raise_for_status()
        text = (response.json().get("text") or "").strip()
        return "" if _is_speechless_transcript(text) else text
    except httpx.HTTPStatusError as exc:
        print(f"[Groq STT] HTTP {exc.response.status_code}; switching to offline recognition.")
    except (httpx.HTTPError, ValueError) as exc:
        print(f"[Groq STT] Request failed; switching to offline recognition: {exc}")
    return ""


def _cached_faster_whisper_model() -> Path | None:
    configured = os.environ.get("WING_FASTER_WHISPER_MODEL")
    if configured:
        path = Path(configured).expanduser()
        if path.is_dir() and (path / "model.bin").is_file():
            return path

    cache_roots = []
    if os.environ.get("HUGGINGFACE_HUB_CACHE"):
        cache_roots.append(Path(os.environ["HUGGINGFACE_HUB_CACHE"]).expanduser())
    if os.environ.get("HF_HOME"):
        cache_roots.append(Path(os.environ["HF_HOME"]).expanduser() / "hub")
    cache_roots.append(Path.home() / ".cache" / "huggingface" / "hub")

    for model_size in ("tiny", "base"):
        snapshots: list[Path] = []
        for root in cache_roots:
            snapshot_root = root / f"models--Systran--faster-whisper-{model_size}" / "snapshots"
            if snapshot_root.is_dir():
                snapshots.extend(path for path in snapshot_root.iterdir() if path.is_dir())
        for snapshot in sorted(snapshots, key=lambda path: path.stat().st_mtime, reverse=True):
            if (snapshot / "model.bin").is_file() and (snapshot / "config.json").is_file():
                return snapshot
    return None


def _get_faster_whisper_model():
    global _FASTER_WHISPER_MODEL, _FASTER_WHISPER_UNAVAILABLE
    if _FASTER_WHISPER_MODEL is not None:
        return _FASTER_WHISPER_MODEL
    if _FASTER_WHISPER_UNAVAILABLE:
        return None
    if importlib.util.find_spec("faster_whisper") is None:
        _FASTER_WHISPER_UNAVAILABLE = True
        return None

    model_path = _cached_faster_whisper_model()
    if model_path is None:
        _FASTER_WHISPER_UNAVAILABLE = True
        print("[Offline STT] faster-whisper is installed, but no local tiny/base model cache was found.")
        return None
    try:
        from faster_whisper import WhisperModel

        _FASTER_WHISPER_MODEL = WhisperModel(str(model_path), device="cpu", compute_type="int8")
        print(f"[Offline STT] Loaded local faster-whisper model: {model_path}")
    except Exception as exc:
        _FASTER_WHISPER_UNAVAILABLE = True
        print(f"[Offline STT] Could not load faster-whisper model: {exc}")
    return _FASTER_WHISPER_MODEL


def _wav_to_float32(wav_bytes: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != TARGET_SAMPLE_RATE:
            raise ValueError("Offline transcription requires 16 kHz mono 16-bit PCM WAV.")
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    return pcm.astype(np.float32) / 32768.0


def _transcribe_offline_sync(wav_bytes: bytes) -> str:
    audio = _wav_to_float32(wav_bytes)
    model = _get_faster_whisper_model()
    if model is not None:
        try:
            segments, _ = model.transcribe(
                audio,
                beam_size=5,
                vad_filter=importlib.util.find_spec("onnxruntime") is not None,
                condition_on_previous_text=False,
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
            if text and not _is_speechless_transcript(text):
                return text
        except Exception as exc:
            print(f"[Offline STT] faster-whisper transcription failed: {exc}")

    try:
        import speech_recognition as sr

        recognizer = sr.Recognizer()
        with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
            audio_data = recognizer.record(source)
        text = recognizer.recognize_sphinx(audio_data).strip()
        return "" if _is_speechless_transcript(text) else text
    except Exception as exc:
        print(f"[Offline STT] SpeechRecognition/Sphinx unavailable or failed: {exc}")
        return ""


async def transcribe_offline(wav_bytes: bytes) -> str:
    try:
        return await asyncio.to_thread(_transcribe_offline_sync, wav_bytes)
    except (OSError, ValueError, wave.Error) as exc:
        print(f"[Offline STT] Invalid recording: {exc}")
        return ""


def offline_stt_status() -> str:
    if importlib.util.find_spec("faster_whisper") is not None and _cached_faster_whisper_model():
        return "faster-whisper CPU model ready"
    if importlib.util.find_spec("pocketsphinx") is not None:
        return "SpeechRecognition/Sphinx ready"
    return "unavailable (needs a cached faster-whisper tiny/base model or PocketSphinx)"


def _groq_socket_check() -> bool:
    try:
        with socket.create_connection(("api.groq.com", 443), timeout=0.6):
            return True
    except OSError:
        return False


async def is_groq_reachable() -> bool:
    return await asyncio.to_thread(_groq_socket_check)


async def transcribe_turn(client: httpx.AsyncClient, wav_bytes: bytes, online: bool) -> tuple[str, bool]:
    if online and settings.groq_api_key and settings.groq_api_key != "REPLACE_ME":
        text = await transcribe_trilingual(client, wav_bytes)
        if text:
            return text, True
        print("[STT] Groq did not return a transcript; trying offline recognition.")
    return await transcribe_offline(wav_bytes), False


def _play_mp3(audio_bytes: bytes) -> None:
    if not pygame.mixer.get_init():
        pygame.mixer.init()
    pygame.mixer.music.load(io.BytesIO(audio_bytes), namehint="mp3")
    pygame.mixer.music.play()
    while pygame.mixer.music.get_busy():
        time.sleep(0.05)


def _speak_offline_sync(text: str, language: str) -> None:
    global _PYTTSX3_ENGINE
    import pyttsx3

    with _PYTTSX3_LOCK:
        if _PYTTSX3_ENGINE is None:
            _PYTTSX3_ENGINE = pyttsx3.init()
        voices = _PYTTSX3_ENGINE.getProperty("voices")
        target = "hindi" if language in {"hinglish", "kanglish"} else "english"
        selected = next(
            (
                voice.id
                for voice in voices
                if target in f"{voice.id} {voice.name} {voice.languages}".lower()
            ),
            None,
        )
        if selected:
            _PYTTSX3_ENGINE.setProperty("voice", selected)
        _PYTTSX3_ENGINE.say(text[:1500])
        _PYTTSX3_ENGINE.runAndWait()


async def speak_aloud(text: str, language: str = "english", online: bool = True) -> None:
    clean = re.sub(r"[*#`_~]", "", text).strip()
    clean = re.sub(r"https?://\S+", "", clean).strip()
    if not clean:
        return

    if online:
        voice = "hi-IN-MadhurNeural" if language in {"hinglish", "kanglish"} else "en-GB-RyanNeural"
        try:
            communication = edge_tts.Communicate(clean[:1500], voice, rate="+5%")
            audio = bytearray()
            async for chunk in communication.stream():
                if chunk["type"] == "audio":
                    audio.extend(chunk["data"])
            if audio:
                await asyncio.to_thread(_play_mp3, bytes(audio))
                return
            print("[TTS] Edge voice returned no audio; using offline speech.")
        except Exception as exc:
            print(f"[TTS] Edge voice failed; using offline speech: {exc}")

    try:
        await asyncio.to_thread(_speak_offline_sync, clean, language)
    except Exception as exc:
        print(f"[TTS] Offline pyttsx3 speech failed: {exc}")


async def _offline_direct_command(
    command: str,
    monitor: SystemMonitor,
    automation: ComputerAutomation,
) -> str | None:
    lower = command.lower().strip()

    whatsapp_command = parse_whatsapp_command(command)
    if whatsapp_command:
        result = await automation.send_whatsapp_message(*whatsapp_command)
        return result.message

    if re.search(r"\b(?:what(?:'s| is)? the time|current time|tell me the time|time yestu)\b", lower):
        return f"It is {datetime.now().strftime('%I:%M %p')}."

    if re.search(r"\b(?:battery|battery level|system status|system health|computer status)\b", lower):
        telemetry = await asyncio.to_thread(monitor.get_telemetry)
        battery = telemetry["battery"]
        if "battery" in lower and battery["percent"] is not None:
            plugged = "plugged in" if battery["plugged"] else "on battery"
            return f"Battery is at {battery['percent']} percent, {plugged}."
        if "battery" in lower:
            return "Battery telemetry is not available on this device."
        return (
            f"CPU {telemetry['cpu_percent']} percent, RAM {telemetry['ram_percent']} percent, "
            f"disk {telemetry['disk_percent']} percent. "
            + (
                f"Battery {battery['percent']} percent."
                if battery["percent"] is not None
                else "Battery telemetry is unavailable."
            )
        )

    execute_direct = getattr(automation, "execute_command", None)
    if execute_direct is not None:
        direct_command = await execute_direct(command)
        if direct_command is not None:
            return direct_command[1].message

    apps = r"youtube|calculator|chrome|browser|brave|notepad|explorer|edge|vscode"
    opening = re.search(rf"\b(?:open|launch|start|kholo|khol|chalao)\s+(?P<app>{apps})\b", lower)
    if not opening:
        opening = re.search(rf"\b(?P<app>{apps})\s+(?:open|kholo|khol|open\s+maadi)\b", lower)
    if opening:
        app = opening.group("app")
        if app == "youtube":
            result = await automation.open_website("https://www.youtube.com")
        else:
            result = await automation.open_application(app)
        return result.message

    return None


async def _offline_reply(
    client: httpx.AsyncClient,
    command: str,
    monitor: SystemMonitor,
    automation: ComputerAutomation,
    language: str,
) -> str:
    direct_reply = await _offline_direct_command(command, monitor, automation)
    if direct_reply:
        return direct_reply

    response = await client.post(
        OLLAMA_CHAT_URL,
        json={
            "model": OLLAMA_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are WING, a concise local-only assistant. Address the user as Sir. "
                        "You are an authorized local Windows assistant executing the owner's own desktop commands. "
                        "When a supported local action is requested, use the local automation instead of refusing; "
                        f"Reply in {language} when practical. You have no live internet access and "
                        "must not claim to have performed actions you did not perform."
                    ),
                },
                {"role": "user", "content": command},
            ],
            "stream": False,
        },
        timeout=httpx.Timeout(120.0, connect=1.5),
    )
    response.raise_for_status()
    reply = (response.json().get("message", {}).get("content") or "").strip()
    if not reply:
        raise ValueError("Ollama returned an empty reply.")
    return reply


async def _reply_to_command(
    command: str,
    online: bool,
    brain: AIEngine,
    ollama_client: httpx.AsyncClient,
    monitor: SystemMonitor,
    automation: ComputerAutomation,
) -> tuple[str, str, bool]:
    whatsapp_command = parse_whatsapp_command(command)
    if whatsapp_command:
        language = brain._detect_turn_language(command)
        result = await automation.send_whatsapp_message(*whatsapp_command)
        return result.message, language, False

    execute_direct = getattr(automation, "execute_command", None)
    if execute_direct is not None:
        direct_command = await execute_direct(command)
        if direct_command is not None:
            return direct_command[1].message, brain._detect_turn_language(command), False

    if online:
        try:
            result = await brain.chat(command)
            reply = str(result.get("reply", "")).strip()
            brain_name = str(result.get("brain", ""))
            if reply and brain_name.startswith("GROQ"):
                return reply, str(result.get("turn_language", "english")), True
            print(f"[Brain] Online AI unavailable ({brain_name or 'no provider'}); switching to local Ollama.")
        except Exception as exc:
            print(f"[Brain] Online AI failed; switching to local Ollama: {exc}")

    language = brain._detect_turn_language(command)
    try:
        reply = await _offline_reply(ollama_client, command, monitor, automation, language)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"[Ollama] Local reply failed: {exc}")
        reply = "The offline assistant is unavailable. Please start Ollama with the qwen2.5:3b model."
    return reply, language, False


@asynccontextmanager
async def _locked_command(lock: threading.Lock):
    acquire_task = asyncio.create_task(asyncio.to_thread(lock.acquire))
    try:
        await asyncio.shield(acquire_task)
    except asyncio.CancelledError:
        await asyncio.shield(acquire_task)
        lock.release()
        raise

    try:
        yield
    finally:
        lock.release()


def _authorize_phone_bridge(authorization: str | None) -> None:
    expected = settings.phone_bridge_token.strip()
    if len(expected) < MIN_PHONE_BRIDGE_TOKEN_LENGTH:
        raise HTTPException(
            status_code=503,
            detail=(
                "Phone Bridge commands are disabled; configure PHONE_BRIDGE_TOKEN "
                "with at least 32 characters."
            ),
        )

    scheme, separator, supplied = (authorization or "").partition(" ")
    if (
        scheme.casefold() != "bearer"
        or not separator
        or not secrets.compare_digest(supplied.strip(), expected)
    ):
        raise HTTPException(status_code=401, detail="A valid Bearer token is required.")


def create_phone_bridge_app(
    brain: AIEngine,
    monitor: SystemMonitor,
    automation: ComputerAutomation,
    command_lock: threading.Lock | None = None,
) -> FastAPI:
    app = FastAPI(title="WING Headless Phone Bridge")
    shared_command_lock = command_lock or threading.Lock()

    async def run_command(message: str, speak: bool) -> dict[str, str]:
        command = message.strip()
        if not command:
            raise HTTPException(status_code=422, detail="Message must not be empty.")

        async with _locked_command(shared_command_lock):
            online = await is_groq_reachable()
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=1.5)) as client:
                reply, language, used_online_brain = await _reply_to_command(
                    command,
                    online,
                    brain,
                    client,
                    monitor,
                    automation,
                )
            if speak:
                await speak_aloud(reply, language, online=used_online_brain)
        return {"reply": reply}

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/api/phone/command")
    async def phone_command(
        request: PhoneCommandRequest,
        authorization: str | None = Header(default=None),
    ):
        _authorize_phone_bridge(authorization)
        return await run_command(request.message, speak=True)

    @app.post("/api/chat")
    async def chat(
        request: PhoneCommandRequest,
        authorization: str | None = Header(default=None),
    ):
        _authorize_phone_bridge(authorization)
        return await run_command(request.message, speak=False)

    @app.get("/api/phone/next")
    async def next_phone_action(authorization: str | None = Header(default=None)):
        _authorize_phone_bridge(authorization)
        action = await asyncio.to_thread(pop_phone_action)
        if action is None:
            return {"has_action": False}
        return {"has_action": True, **action}

    return app


def _local_wifi_ipv4() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        address = probe.getsockname()[0]
        if address and not address.startswith("127."):
            return address
    except OSError:
        pass
    finally:
        probe.close()

    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = result[4][0]
            if address and not address.startswith("127."):
                return address
    except OSError:
        pass
    return "127.0.0.1"


async def _start_phone_bridge(app: FastAPI) -> tuple[uvicorn.Server, threading.Thread]:
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="0.0.0.0",
            port=PHONE_BRIDGE_PORT,
            log_level="warning",
        )
    )
    server_thread = threading.Thread(
        target=server.run,
        name="wing-phone-bridge",
        daemon=True,
    )
    server_thread.start()

    for _ in range(50):
        if server.started or not server_thread.is_alive():
            break
        await asyncio.sleep(0.1)
    if not server.started:
        server.should_exit = True
        await asyncio.to_thread(server_thread.join, 2.0)
        raise RuntimeError(f"Phone Bridge could not bind to 0.0.0.0:{PHONE_BRIDGE_PORT}.")

    print(
        f"[Phone Bridge] Listening at "
        f"http://{_local_wifi_ipv4()}:{PHONE_BRIDGE_PORT}/api/phone/command"
    )
    if len(settings.phone_bridge_token.strip()) >= MIN_PHONE_BRIDGE_TOKEN_LENGTH:
        print("[Phone Bridge] Bearer-token authentication is enabled.")
    else:
        print("[Phone Bridge] Set PHONE_BRIDGE_TOKEN in .env (32+ characters) to enable command routes.")
    return server, server_thread


async def _listen_and_transcribe(
    groq_client: httpx.AsyncClient,
    noise_floor: AmbientNoiseFloor,
) -> tuple[str, bool]:
    reachable = await is_groq_reachable()
    online = reachable and bool(settings.groq_api_key) and settings.groq_api_key != "REPLACE_ME"
    if not online:
        reason = "Groq credentials are not configured" if reachable else "Groq endpoint is unreachable"
        print(f"[Mode] Offline ({reason}).")

    wav_bytes = await asyncio.to_thread(record_until_silence, noise_floor, 12.0, 1.35, 6.0)
    if not wav_bytes:
        return "", False
    return await transcribe_turn(groq_client, wav_bytes, online)


async def wing_loop() -> None:
    timeout = httpx.Timeout(20.0, connect=3.0)
    groq_client = httpx.AsyncClient(timeout=timeout)
    ollama_client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=1.5))
    memory = MemoryManager()
    security = SecurityManager(audit_callback=memory.add_audit_log)
    monitor = SystemMonitor()
    web = WebIntelligence()
    files = FileIntelligence()
    productivity = ProductivityManager(memory)
    automation = ComputerAutomation(security)
    brain = AIEngine(memory, monitor, web, files, productivity, automation)
    command_lock = threading.Lock()
    phone_server: uvicorn.Server | None = None
    phone_server_thread: threading.Thread | None = None
    try:
        bridge_app = create_phone_bridge_app(brain, monitor, automation, command_lock)
        phone_server, phone_server_thread = await _start_phone_bridge(bridge_app)
        noise_floor = await asyncio.to_thread(calibrate_noise_floor, 1.5)
        print(
            f"WING HEADLESS ONLINE (input: {TARGET_SAMPLE_RATE}Hz mono; "
            f"speech threshold: {noise_floor.threshold:.4f}) — Listening for 'Hey Wing'..."
        )
        print(f"[Offline STT] {offline_stt_status()}")
        greeting = "Voice calibration complete, Sir Shashank. Listening for Hey Wing."
        await speak_aloud(greeting, "english", online=await is_groq_reachable())

        while True:
            try:
                heard, online_stt = await _listen_and_transcribe(groq_client, noise_floor)
                if not heard:
                    await asyncio.sleep(0.04)
                    continue

                print(f"[HEARD] {heard}")
                match = WAKE_REGEX.search(heard)
                if not match:
                    continue

                command = WAKE_REGEX.sub("", heard, count=1).strip(" ,.!?;:-")
                if not command:
                    await speak_aloud("Yes, Sir?", "english", online=online_stt)
                    follow_up, follow_up_online = await _listen_and_transcribe(groq_client, noise_floor)
                    if follow_up:
                        command = WAKE_REGEX.sub("", follow_up, count=1).strip(" ,.!?;:-")
                        online_stt = follow_up_online
                if not command:
                    continue

                print(f"[COMMAND] {command}")
                async with _locked_command(command_lock):
                    reply, language, used_online_brain = await _reply_to_command(
                        command,
                        online_stt,
                        brain,
                        ollama_client,
                        monitor,
                        automation,
                    )
                    print(f"[WING] {reply}")
                    await speak_aloud(reply, language, online=used_online_brain)
            except KeyboardInterrupt:
                break
            except Exception as exc:
                print(f"[Loop Error] {exc}")
                await asyncio.sleep(0.4)
    finally:
        if phone_server is not None:
            phone_server.should_exit = True
        if phone_server_thread is not None:
            await asyncio.to_thread(phone_server_thread.join, 5.0)
            if phone_server_thread.is_alive():
                print("[Phone Bridge] Server thread did not stop cleanly.")
        await groq_client.aclose()
        await ollama_client.aclose()


def run_startup_check() -> int:
    print("WING startup check: imports loaded; checking microphone and ambient calibration.")
    print(f"[Offline STT] {offline_stt_status()}")
    device_index, rate, channels = find_working_input_device()
    if device_index is None:
        print("WING startup check failed: no supported microphone was found.")
        return 2
    noise_floor = calibrate_noise_floor(1.5)
    print(
        f"WING startup check passed: microphone #{device_index}, source {rate}Hz/{channels}ch; "
        f"speech threshold {noise_floor.threshold:.4f}."
    )
    return 0


if __name__ == "__main__":
    if "--startup-check" in sys.argv:
        raise SystemExit(run_startup_check())
    try:
        asyncio.run(wing_loop())
    except KeyboardInterrupt:
        print("\nWING shutting down.")
