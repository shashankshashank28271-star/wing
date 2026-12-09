import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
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
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor
from modules.voice_engine import VoiceEngine
from modules.web_intelligence import WebIntelligence

memory_mgr = MemoryManager()
security_mgr = SecurityManager(audit_callback=memory_mgr.add_audit_log)
sys_monitor = SystemMonitor()
web_intel = WebIntelligence()
file_intel = FileIntelligence()
prod_mgr = ProductivityManager(memory_mgr)
comp_auto = ComputerAutomation(security_mgr)
voice_eng = VoiceEngine()
ai_eng = AIEngine(memory_mgr, sys_monitor, web_intel, file_intel, prod_mgr, comp_auto)


async def telemetry_loop() -> None:
    while True:
        try:
            data = sys_monitor.get_telemetry()
            data["wifi_online"] = await ai_eng.is_wifi_online()
            await event_bus.broadcast(WSMessage(type="TELEMETRY_UPDATE", payload=data))
        except Exception:
            pass
        await asyncio.sleep(2.5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(telemetry_loop())
    yield
    task.cancel()


app = FastAPI(title="WING Core", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "frontend")), name="static")


class ChatRequest(BaseModel):
    message: str


class TTSRequest(BaseModel):
    text: str
    language: str = "auto"


class ModeRequest(BaseModel):
    mode: str


class LanguageRequest(BaseModel):
    language: str


@app.get("/")
async def serve_hud():
    return FileResponse(str(BASE_DIR / "frontend" / "index.html"))


@app.get("/health")
async def health_check():
    return {"status": "ok"}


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
    if mode in ("auto", "online", "offline"):
        settings.ai_mode = mode
    return {"ai_mode": settings.ai_mode}


@app.post("/api/language")
async def set_language(req: LanguageRequest):
    lang = req.language.strip().lower()
    if lang in ("auto", "hindi", "english"):
        settings.language = lang
    return {"language": settings.language}


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    result = await ai_eng.chat(req.message)
    await event_bus.publish(
        "ACTIVITY_LOG",
        {
            "logs": memory_mgr.get_recent_logs(),
            "tasks": prod_mgr.list_tasks(),
            "memories": memory_mgr.get_all_memories(),
        },
    )
    return {
        "reply": result["reply"],
        "tools_used": result["tools_used"],
        "brain": result["brain"],
        "language": result.get("language", settings.language),
        "turn_language": result.get("turn_language", "english"),
    }


@app.post("/api/stt")
async def stt_endpoint(audio: UploadFile = File(...), language: str = Form("auto")):
    wifi_up = await ai_eng.is_wifi_online()
    if not wifi_up:
        return {"success": False, "offline": True, "message": "Offline mode: Ollama active."}
    raw = await audio.read()
    res = await voice_eng.transcribe(raw, audio.filename or "speech.webm", audio.content_type or "audio/webm", language)
    return res.model_dump()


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
async def get_next_phone_action():
    import json
    q_file = settings.data_dir / "phone_actions.json"
    if not q_file.exists():
        return {"has_action": False}
    try:
        queue = json.loads(q_file.read_text(encoding="utf-8"))
        if not queue:
            return {"has_action": False}
        cmd = queue.pop(0)
        q_file.write_text(json.dumps(queue, indent=2), encoding="utf-8")
        return {"has_action": True, **cmd}
    except Exception:
        return {"has_action": False}


@app.post("/api/phone/command")
async def phone_voice_command(req: ChatRequest):
    result = await ai_eng.chat(req.message)
    tts = await voice_eng.synthesize(result["reply"], result.get("turn_language", "english"))
    import json
    q_file = settings.data_dir / "phone_actions.json"
    phone_action = None
    if q_file.exists():
        try:
            queue = json.loads(q_file.read_text(encoding="utf-8"))
            if queue:
                phone_action = queue.pop(0)
                q_file.write_text(json.dumps(queue, indent=2), encoding="utf-8")
        except Exception:
            pass
    return {
        "reply": result["reply"],
        "language": result.get("turn_language", "english"),
        "audio_base64": tts.data.get("audio_base64") if tts.success else None,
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
    import uvicorn
    uvicorn.run("main:app", host=settings.host, port=settings.port, reload=False)
