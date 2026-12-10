import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen
from contextlib import asynccontextmanager
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import BASE_DIR, settings
from core.event_bus import event_bus
from core.schemas import WSMessage
from core.security import SecurityManager
from modules.ai_engine import AIEngine
from modules.computer_automation import ComputerAutomation
from modules.file_intelligence import FileIntelligence
from modules.memory_manager import MemoryManager
from modules.native_voice_listener import NativeVoiceListener
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor
from modules.voice_engine import VoiceEngine
from modules.web_intelligence import WebIntelligence

memory_mgr = MemoryManager()
security_mgr = SecurityManager(
    audit_callback=lambda action, risk, status, detail: memory_mgr.add_audit_log(
        action, status, detail, risk
    )
)
sys_monitor = SystemMonitor()
web_intel = WebIntelligence()
file_intel = FileIntelligence()
prod_mgr = ProductivityManager(memory_mgr)
comp_auto = ComputerAutomation(security_mgr)
voice_eng = VoiceEngine()
voice_listener = NativeVoiceListener(voice_eng)
ai_eng = AIEngine(memory_mgr, sys_monitor, web_intel, file_intel, prod_mgr, comp_auto)
logger = logging.getLogger(__name__)
_SERVER_INSTANCE_ID = secrets.token_hex(8)
_PHONE_DISCOVERY_PORT = 38454
_PHONE_DISCOVERY_REQUEST = b"WING_DISCOVER_V1"


async def telemetry_loop() -> None:
    while True:
        try:
            data = sys_monitor.get_telemetry()
            data["wifi_online"] = await ai_eng.is_wifi_online()
            await event_bus.broadcast(WSMessage(type="TELEMETRY_UPDATE", payload=data))
        except Exception:
            pass
        await asyncio.sleep(2.5)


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
    return "127.0.0.1"


def _local_ipv4_for_peer(peer_address: str) -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((peer_address, _PHONE_DISCOVERY_PORT))
        address = probe.getsockname()[0]
        if address and not address.startswith("127."):
            return address
    except OSError:
        pass
    finally:
        probe.close()
    return _local_wifi_ipv4()


def _phone_discovery_loop(stop_event: threading.Event) -> None:
    token = settings.phone_bridge_token.strip()
    if len(token) < 32:
        logger.warning("Phone discovery disabled because the bridge token is not configured.")
        return

    discovery_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        discovery_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        discovery_socket.bind(("0.0.0.0", _PHONE_DISCOVERY_PORT))
        discovery_socket.settimeout(0.75)
        while not stop_event.is_set():
            try:
                payload, peer = discovery_socket.recvfrom(128)
            except socket.timeout:
                continue
            except OSError:
                if not stop_event.is_set():
                    logger.exception("Phone discovery socket failed.")
                return
            if payload != _PHONE_DISCOVERY_REQUEST:
                continue
            address = _local_ipv4_for_peer(peer[0])
            if address.startswith("127."):
                continue
            server_url = f"http://{address}:{settings.port}"
            signature = hmac.new(token.encode("utf-8"), server_url.encode("utf-8"), hashlib.sha256).hexdigest()
            discovery_socket.sendto(f"{server_url}|{signature}".encode("ascii"), peer)
    except OSError:
        logger.exception("Could not start phone discovery on UDP port %s.", _PHONE_DISCOVERY_PORT)
    finally:
        discovery_socket.close()


def _require_loopback_request(request: Request) -> None:
    host = request.client.host if request.client else ""
    try:
        is_local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_local = False
    if not is_local:
        raise HTTPException(status_code=403, detail="Native microphone controls are limited to this computer.")


def _existing_wing_server() -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{settings.port}/health", timeout=1) as response:
            payload = json.load(response)
            return response.status == 200 and isinstance(payload, dict) and payload.get("status") == "ok"
    except (OSError, URLError, ValueError, TimeoutError):
        return False


def _ensure_phone_bridge_token() -> str:
    configured = settings.phone_bridge_token.strip()
    if configured:
        return configured

    token_file = settings.data_dir / "phone_bridge_token"
    if token_file.exists():
        persisted = token_file.read_text(encoding="utf-8").strip()
        if len(persisted) >= 32:
            return persisted

    token = secrets.token_urlsafe(32)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    token_file.write_text(token, encoding="utf-8")
    return token


def _live_source_version() -> str:
    sources = [BASE_DIR / "main.py"]
    for folder in (BASE_DIR / "modules", BASE_DIR / "frontend"):
        if folder.is_dir():
            sources.extend(
                path for path in folder.rglob("*")
                if path.is_file() and path.suffix.lower() in {".py", ".html", ".js", ".css"}
            )

    digest = hashlib.sha256()
    for path in sorted(sources):
        if not path.is_file():
            continue
        relative = path.relative_to(BASE_DIR).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(path.read_bytes())
    digest.update(_SERVER_INSTANCE_ID.encode("ascii"))
    return digest.hexdigest()[:16]


def _adb_executable() -> str | None:
    located = shutil.which("adb")
    if located:
        return located

    sdk_roots = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk"),
    ]
    for root in sdk_roots:
        if root:
            executable = os.path.join(root, "platform-tools", "adb.exe")
            if os.path.isfile(executable):
                return executable
    return None


def _connected_adb_devices() -> list[str]:
    adb = _adb_executable()
    if not adb:
        return []
    result = subprocess.run(
        [adb, "devices"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if result.returncode:
        logger.warning("ADB device discovery failed: %s", result.stderr.strip())
        return []
    return [
        fields[0]
        for line in result.stdout.splitlines()[1:]
        if len(fields := line.split()) >= 2 and fields[1] == "device"
    ]


def _reverse_adb_port(serial: str) -> bool:
    adb = _adb_executable()
    if not adb:
        return False
    try:
        result = subprocess.run(
            [adb, "-s", serial, "reverse", "tcp:8000", "tcp:8000"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning("Could not establish ADB reverse for %s: %s", serial, error)
        return False
    if result.returncode:
        logger.warning("ADB reverse failed for %s: %s", serial, result.stderr.strip())
        return False
    logger.debug("ADB reverse tunnel active for USB device %s on port 8000.", serial)
    return True


async def _adb_reverse_loop() -> None:
    while True:
        try:
            devices = await asyncio.to_thread(_connected_adb_devices)
            for serial in devices:
                await asyncio.to_thread(_reverse_adb_port, serial)
        except (OSError, subprocess.TimeoutExpired) as error:
            logger.warning("ADB USB bridge check failed: %s", error)
        await asyncio.sleep(5)


def _authorize_phone_bridge(authorization: str | None) -> None:
    expected = settings.phone_bridge_token.strip()
    if len(expected) < 32:
        raise HTTPException(
            status_code=503,
            detail="Phone Bridge commands are disabled; configure PHONE_BRIDGE_TOKEN with at least 32 characters.",
        )

    scheme, separator, supplied = (authorization or "").partition(" ")
    if (
        scheme.casefold() != "bearer"
        or not separator
        or not secrets.compare_digest(supplied.strip(), expected)
    ):
        raise HTTPException(status_code=401, detail="A valid Bearer token is required.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not settings.phone_bridge_token.strip():
        settings.phone_bridge_token = _ensure_phone_bridge_token()
    bridge_token = settings.phone_bridge_token.strip()
    print(f"[Phone Bridge] USB Server URL: http://127.0.0.1:{settings.port}")
    print(f"[Phone Bridge] Wi-Fi Server URL: http://{_local_wifi_ipv4()}:{settings.port}")
    if len(bridge_token) >= 32:
        print("[Phone Bridge] Bearer Token: stored locally; value redacted.")
    else:
        print("[Phone Bridge] Configure PHONE_BRIDGE_TOKEN (32+ characters) to enable Android commands.")
    task = asyncio.create_task(telemetry_loop())
    adb_task = asyncio.create_task(_adb_reverse_loop())
    discovery_stop = threading.Event()
    discovery_thread = threading.Thread(
        target=_phone_discovery_loop,
        args=(discovery_stop,),
        name="wing-phone-discovery",
        daemon=True,
    )
    discovery_thread.start()
    try:
        yield
    finally:
        task.cancel()
        adb_task.cancel()
        discovery_stop.set()
        discovery_thread.join(timeout=2)


app = FastAPI(title="WING Core", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "frontend")), name="static")


@app.middleware("http")
async def disable_live_hud_caching(request, call_next):
    response = await call_next(request)
    if request.url.path in {"/", "/phone"} or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response


class ChatRequest(BaseModel):
    message: str


class TTSRequest(BaseModel):
    text: str
    language: str = "auto"


class ModeRequest(BaseModel):
    mode: str


class LanguageRequest(BaseModel):
    language: str


class PhoneResultRequest(BaseModel):
    action_id: str
    success: bool
    result: str = ""


class VoiceToggleRequest(BaseModel):
    enabled: bool


def _activity_log_payload() -> dict:
    return {
        "logs": memory_mgr.get_recent_logs(),
        "tasks": prod_mgr.list_tasks(),
        "memories": memory_mgr.get_all_memories(),
    }


async def _publish_activity_log() -> None:
    try:
        payload = await asyncio.to_thread(_activity_log_payload)
        await event_bus.publish("ACTIVITY_LOG", payload)
    except Exception as error:
        logger.error("Could not publish activity log (%s).", type(error).__name__)


def _schedule_activity_log() -> None:
    asyncio.create_task(_publish_activity_log())


@app.get("/")
async def serve_hud():
    return FileResponse(str(BASE_DIR / "frontend" / "index.html"))


@app.get("/health")
async def health_check():
    return {"status": "ok"}


@app.get("/api/version")
async def live_source_version():
    return {"version": _live_source_version()}


@app.get("/api/status")
async def status_endpoint():
    return {
        "status": "ok",
        "ai_mode": settings.ai_mode,
        "active_brain": ai_eng.active_brain,
        "wifi_online": await ai_eng.is_wifi_online(),
        "telemetry": sys_monitor.get_telemetry(),
    }


@app.get("/api/phone/status")
async def phone_status_endpoint(authorization: str | None = Header(default=None)):
    _authorize_phone_bridge(authorization)
    return {
        "status": "ok",
        "ai_mode": settings.ai_mode,
        "active_brain": ai_eng.active_brain,
        "wifi_online": await ai_eng.is_wifi_online(),
        "telemetry": sys_monitor.get_telemetry(),
    }


@app.get("/phone")
async def serve_phone():
    return FileResponse(str(BASE_DIR / "frontend" / "phone.html"))


@app.get("/api/bootstrap")
async def get_bootstrap_state():
    return {
        "assistant_name": settings.assistant_name,
        "ai_mode": settings.ai_mode,
        "active_brain": ai_eng.active_brain,
        "language": settings.language,
        "wake_words": settings.wake_words,
        "telemetry": sys_monitor.get_telemetry(),
        "tasks": prod_mgr.list_tasks(),
        "notes": prod_mgr.list_notes(),
        "documents": file_intel.list_documents(),
        "memories": memory_mgr.get_all_memories(),
        "logs": memory_mgr.get_recent_logs(),
    }


@app.post("/api/mode")
async def set_ai_mode(req: ModeRequest):
    mode = req.mode.strip().lower()
    if mode in ("auto", "online", "offline", "hybrid"):
        settings.ai_mode = "auto" if mode == "hybrid" else mode
    return {"ai_mode": settings.ai_mode}


@app.post("/api/language")
async def set_language(req: LanguageRequest):
    lang = req.language.strip().lower()
    if lang in ("auto", "hindi", "english"):
        settings.language = lang
    return {"language": settings.language}


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    try:
        result = await ai_eng.chat(req.message)
    except Exception as error:
        error_type = type(error).__name__
        logger.error("Chat command failed (%s).", error_type)
        memory_mgr.add_audit_log("chat_command", "ERROR", f"Processing failed ({error_type}).")
        _schedule_activity_log()
        raise HTTPException(status_code=500, detail="Command failed; see the activity log.") from error
    memory_mgr.add_audit_log(
        "chat_command",
        "RESULT",
        ", ".join(result.get("tools_used", [])) or "Assistant response",
    )
    _schedule_activity_log()
    return {
        "reply": result["reply"],
        "tools_used": result["tools_used"],
        "brain": result["brain"],
        "language": result.get("language", settings.language),
        "turn_language": result.get("turn_language", "english"),
    }


@app.post("/api/stt")
async def stt_endpoint(audio: UploadFile = File(...), language: str = Form("auto")):
    raw = await audio.read()
    res = await voice_eng.transcribe(raw, audio.filename or "speech.webm", audio.content_type or "audio/webm", language)
    return res.model_dump()


@app.post("/api/voice/toggle")
async def toggle_native_voice(req: VoiceToggleRequest, request: Request):
    _require_loopback_request(request)
    try:
        return await asyncio.to_thread(voice_listener.set_enabled, req.enabled)
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/voice/listen")
async def get_native_voice_result(request: Request):
    _require_loopback_request(request)
    return voice_listener.pop_result()


@app.post("/api/tts")
async def tts_endpoint(req: TTSRequest):
    res = await voice_eng.synthesize(req.text, req.language)
    return res.model_dump()


@app.post("/api/files/upload")
async def upload_file(file: UploadFile = File(...)):
    raw = await file.read()
    res = file_intel.save_uploaded_document(file.filename or "document.txt", raw)
    return {"result": res.model_dump(), "documents": file_intel.list_documents()}


@app.post("/api/tasks/{task_id}/complete")
async def complete_task(task_id: int):
    res = prod_mgr.complete_task(task_id)
    return {"result": res.model_dump(), "tasks": prod_mgr.list_tasks()}


@app.delete("/api/memory/{key}")
async def delete_memory(key: str):
    memory_mgr.delete_memory(key)
    return {"memories": memory_mgr.get_all_memories()}


@app.get("/api/phone/next")
async def get_next_phone_action(authorization: str | None = Header(default=None)):
    _authorize_phone_bridge(authorization)
    from plugins.phone_bridge import pop_phone_action

    action = pop_phone_action(settings.data_dir / "phone_actions.json")
    return {"has_action": action is not None, **(action or {})}


@app.get("/api/phone/pending")
async def get_pending_phone_action(authorization: str | None = Header(default=None)):
    _authorize_phone_bridge(authorization)
    from plugins.phone_bridge import get_pending_phone_action

    action = get_pending_phone_action(settings.data_dir / "phone_actions.json")
    return {"has_action": action is not None, "action": action}


@app.post("/api/phone/result")
async def post_phone_action_result(
    req: PhoneResultRequest,
    authorization: str | None = Header(default=None),
):
    _authorize_phone_bridge(authorization)
    from plugins.phone_bridge import record_phone_action_result

    recorded = record_phone_action_result(
        req.action_id,
        req.success,
        req.result,
        settings.data_dir / "phone_actions.json",
    )
    if not recorded:
        raise HTTPException(status_code=404, detail="Phone command was not found or was already completed.")
    return {"status": "recorded", "action_id": req.action_id}


@app.post("/api/phone/command")
async def phone_voice_command(
    req: ChatRequest,
    authorization: str | None = Header(default=None),
):
    _authorize_phone_bridge(authorization)
    try:
        result = await ai_eng.chat(req.message)
        phone_action = None
        if "control_android_phone" not in result.get("tools_used", []):
            from plugins.phone_bridge import pop_phone_action

            phone_action = pop_phone_action(settings.data_dir / "phone_actions.json")
    except Exception as error:
        error_type = type(error).__name__
        logger.error("Phone command failed (%s).", error_type)
        memory_mgr.add_audit_log("phone_command", "ERROR", f"Processing failed ({error_type}).")
        _schedule_activity_log()
        raise HTTPException(status_code=500, detail="Phone command failed; see the activity log.") from error
    memory_mgr.add_audit_log(
        "phone_command",
        "RESULT",
        ", ".join(result.get("tools_used", [])) or "Assistant response",
    )
    _schedule_activity_log()
    return {
        "reply": result["reply"],
        "language": result.get("turn_language", "english"),
        "audio_base64": None,
        "phone_action": phone_action,
    }

@app.websocket("/ws")
async def websocket_hub(ws: WebSocket):
    await event_bus.connect_ws(ws)
    try:
        while True:
            raw = await ws.receive_json()
            if raw.get("type") == "SECURITY_DECISION":
                payload = raw.get("payload", {})
                security_mgr.resolve_challenge(
                    payload.get("request_id", ""), bool(payload.get("approved", False))
                )
    except WebSocketDisconnect:
        event_bus.disconnect_ws(ws)


if __name__ == "__main__":
    webview_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    speech_feature_flag = "--disable-features=msSpeechRecognitionServiceUseCetoService"
    if speech_feature_flag not in webview_args:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(
            part for part in (webview_args, speech_feature_flag) if part
        )
    import webview
    import uvicorn

    server = None
    server_thread = None
    if not _existing_wing_server():
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=settings.host,
                port=settings.port,
                reload=False,
                log_level="info",
            )
        )
        server_thread = threading.Thread(target=server.run, name="wing-api", daemon=True)
        server_thread.start()
        startup_deadline = time.monotonic() + 15
        while not server.started and server_thread.is_alive() and time.monotonic() < startup_deadline:
            time.sleep(0.1)
        if not server.started:
            existing_server = _existing_wing_server()
            server.should_exit = True
            server_thread.join(timeout=5)
            if not existing_server:
                raise RuntimeError(f"WING API did not start on {settings.host}:{settings.port}.")
            server = None
            server_thread = None

    window = webview.create_window(
        "WING",
        f"http://127.0.0.1:{settings.port}",
        width=1480,
        height=920,
        min_size=(960, 640),
        background_color="#040f15",
    )
    try:
        webview.start(icon=str(BASE_DIR / "wing.ico"))
    finally:
        if server is not None and server_thread is not None:
            server.should_exit = True
            server_thread.join(timeout=10)
