import asyncio
from collections import deque
import queue
import threading
from typing import Any

import numpy as np

from modules.voice_engine import VoiceEngine


class NativeVoiceListener:
    SAMPLE_RATE = 16_000
    BLOCK_SIZE = 1_600
    SILENCE_SAMPLES = int(SAMPLE_RATE * 0.8)
    MIN_UTTERANCE_SAMPLES = int(SAMPLE_RATE * 0.25)
    SPEECH_RMS_THRESHOLD = 0.012

    def __init__(self, voice_engine: VoiceEngine) -> None:
        self._voice_engine = voice_engine
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._audio_queue: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=3)
        self._results: deque[dict[str, Any]] = deque(maxlen=32)
        self._capture_thread: threading.Thread | None = None
        self._transcription_thread: threading.Thread | None = None
        self._enabled = False
        self._error = ""

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if not enabled:
            with self._lock:
                stop_event = self._stop
                audio_queue = self._audio_queue
                threads = (self._capture_thread, self._transcription_thread)
            stop_event.set()
            try:
                audio_queue.put_nowait(None)
            except queue.Full:
                pass
            for thread in threads:
                if thread and thread is not threading.current_thread():
                    thread.join(timeout=2)
            with self._lock:
                self._enabled = False
            return self.status()

        with self._lock:
            if self._capture_thread and self._capture_thread.is_alive():
                if self._enabled:
                    return {"enabled": True, "error": self._error or None}
                raise RuntimeError("The previous microphone session is still shutting down.")
            self._stop = threading.Event()
            self._ready.clear()
            self._error = ""
            self._results.clear()
            self._audio_queue = queue.Queue(maxsize=3)
            stop_event = self._stop
            audio_queue = self._audio_queue
            self._transcription_thread = threading.Thread(
                target=self._transcription_loop,
                args=(stop_event, audio_queue),
                name="wing-voice-transcription",
                daemon=True,
            )
            self._capture_thread = threading.Thread(
                target=self._capture_loop,
                args=(stop_event, audio_queue),
                name="wing-native-microphone",
                daemon=True,
            )
            self._transcription_thread.start()
            self._capture_thread.start()

        if not self._ready.wait(timeout=5):
            self.set_enabled(False)
            raise RuntimeError("Microphone listener did not become ready in time.")
        with self._lock:
            if self._error:
                error = self._error
                self._stop.set()
                raise RuntimeError(error)
            self._enabled = True
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"enabled": self._enabled, "error": self._error or None}

    def pop_result(self) -> dict[str, Any]:
        with self._lock:
            result = self._results.popleft() if self._results else None
            return {"enabled": self._enabled, "result": result, "error": self._error or None}

    def _capture_loop(self, stop_event: threading.Event, audio_queue: queue.Queue) -> None:
        try:
            import sounddevice as sd

            with sd.InputStream(
                samplerate=self.SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=self.BLOCK_SIZE,
            ) as stream:
                with self._lock:
                    self._enabled = True
                self._ready.set()
                utterance: list[np.ndarray] = []
                speaking = False
                silent_samples = 0

                while not stop_event.is_set():
                    block, _ = stream.read(self.BLOCK_SIZE)
                    audio = np.asarray(block[:, 0], dtype=np.float32).copy()
                    rms = float(np.sqrt(np.mean(np.square(audio))))
                    if rms >= self.SPEECH_RMS_THRESHOLD:
                        speaking = True
                        silent_samples = 0
                        utterance.append(audio)
                    elif speaking:
                        utterance.append(audio)
                        silent_samples += len(audio)
                        if silent_samples >= self.SILENCE_SAMPLES:
                            samples = np.concatenate(utterance)
                            if len(samples) >= self.MIN_UTTERANCE_SAMPLES:
                                try:
                                    audio_queue.put_nowait(samples)
                                except queue.Full:
                                    self._publish_error("Voice transcription queue is full; try again.")
                            utterance = []
                            speaking = False
                            silent_samples = 0
        except Exception as error:
            with self._lock:
                self._error = f"Microphone listener failed ({type(error).__name__}): {error}"
                self._enabled = False
        finally:
            self._ready.set()
            stop_event.set()
            try:
                audio_queue.put_nowait(None)
            except queue.Full:
                pass

    def _transcription_loop(self, stop_event: threading.Event, audio_queue: queue.Queue) -> None:
        while not stop_event.is_set():
            try:
                samples = audio_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if samples is None:
                return
            try:
                result = asyncio.run(self._voice_engine.transcribe_samples(samples, self.SAMPLE_RATE))
                if result.success:
                    text = result.data.get("text", "").strip()
                    if text:
                        self._append_result({"success": True, "text": text})
                else:
                    self._append_result({"success": False, "message": result.message})
            except Exception as error:
                self._append_result(
                    {"success": False, "message": f"Voice transcription failed ({type(error).__name__})."}
                )

    def _append_result(self, result: dict[str, Any]) -> None:
        with self._lock:
            self._results.append(result)

    def _publish_error(self, message: str) -> None:
        self._append_result({"success": False, "message": message})
