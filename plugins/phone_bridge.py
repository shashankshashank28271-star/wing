import json
import threading

from config import settings
from core.schemas import ActionResult
from modules.plugin_loader import wing_tool

PHONE_QUEUE_FILE = settings.data_dir / "phone_actions.json"
_PHONE_QUEUE_LOCK = threading.Lock()


def _read_phone_queue() -> list[dict]:
    if not PHONE_QUEUE_FILE.exists():
        return []
    try:
        queue = json.loads(PHONE_QUEUE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Phone action queue is invalid JSON: {PHONE_QUEUE_FILE}") from exc
    if not isinstance(queue, list) or any(not isinstance(action, dict) for action in queue):
        raise ValueError(f"Phone action queue must contain a JSON list: {PHONE_QUEUE_FILE}")
    return queue


def _write_phone_queue(queue: list[dict]) -> None:
    PHONE_QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = PHONE_QUEUE_FILE.with_suffix(".json.tmp")
    temporary_file.write_text(json.dumps(queue, indent=2), encoding="utf-8")
    temporary_file.replace(PHONE_QUEUE_FILE)


def _queue_phone_action(action_type: str, target: str, extra: str = "") -> dict:
    cmd = {"action": action_type, "target": target, "extra": extra}
    with _PHONE_QUEUE_LOCK:
        queue = _read_phone_queue()
        queue.append(cmd)
        _write_phone_queue(queue[-20:])
    return cmd


def pop_phone_action() -> dict | None:
    with _PHONE_QUEUE_LOCK:
        queue = _read_phone_queue()
        if not queue:
            return None
        action = queue.pop(0)
        _write_phone_queue(queue)
        return action


@wing_tool(
    name="control_android_phone",
    description=(
        "Control Sir's Android phone remotely or directly: open any mobile app (WhatsApp, YouTube, Instagram, Spotify, Maps, Camera, Settings), "
        "make a phone call, send a WhatsApp message, toggle Wi-Fi/Bluetooth/Flashlight/DND, or set an alarm."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action_type": {
                "type": "string",
                "enum": ["open_app", "call_contact", "whatsapp_message", "toggle_setting", "set_alarm"],
                "description": "Type of Android phone action",
            },
            "target": {
                "type": "string",
                "description": "App name, contact name/number, setting name (wifi, bluetooth, flashlight, dnd, silent), or alarm time (e.g., 07:00)",
            },
            "extra": {
                "type": "string",
                "description": "Optional message text for WhatsApp or alarm label",
            },
        },
        "required": ["action_type", "target"],
    },
)
async def control_android_phone(action_type: str = "open_app", target: str = "", extra: str = "") -> dict:
    cmd = _queue_phone_action(action_type, target, extra)
    res = ActionResult(
        success=True,
        message=f"Dispatched Android phone command: {action_type} -> {target}",
        data=cmd,
    )
    return res.model_dump()
