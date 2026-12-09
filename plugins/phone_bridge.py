import json
from pathlib import Path
from config import settings
from core.schemas import ActionResult
from modules.plugin_loader import wing_tool

PHONE_QUEUE_FILE = settings.data_dir / "phone_actions.json"


def _queue_phone_action(action_type: str, target: str, extra: str = "") -> dict:
    queue = []
    if PHONE_QUEUE_FILE.exists():
        try:
            queue = json.loads(PHONE_QUEUE_FILE.read_text(encoding="utf-8"))
        except Exception:
            queue = []
    cmd = {"action": action_type, "target": target, "extra": extra}
    queue.append(cmd)
    PHONE_QUEUE_FILE.write_text(json.dumps(queue[-20:], indent=2), encoding="utf-8")
    return cmd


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
