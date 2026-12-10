import json
import re
import threading
import uuid
from pathlib import Path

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
    if action_type == "open_app":
        target = _canonical_phone_app(target)
    cmd = {
        "action_id": uuid.uuid4().hex,
        "action": action_type,
        "target": target,
        "extra": extra,
    }
    with _PHONE_QUEUE_LOCK:
        queue = _read_phone_queue()
        queue.append(cmd)
        _write_phone_queue(queue[-20:])
    return cmd


def _canonical_phone_app(target: str) -> str:
    normalized = re.sub(r"\s+", " ", target.strip().casefold())
    aliases = {
        "ff": "Free Fire",
        "free fire": "Free Fire",
        "freefire": "Free Fire",
        "ff max": "Free Fire MAX",
        "free fire max": "Free Fire MAX",
        "freefire max": "Free Fire MAX",
        "freefiremax": "Free Fire MAX",
    }
    return aliases.get(normalized, target.strip())


def get_pending_phone_action(queue_file: Path | None = None) -> dict | None:
    path = queue_file or PHONE_QUEUE_FILE
    with _PHONE_QUEUE_LOCK:
        queue = _read_phone_queue_at(path)
        for action in queue:
            if not action.get("completed"):
                if not action.get("action_id"):
                    action["action_id"] = uuid.uuid4().hex
                    _write_phone_queue_at(path, queue)
                return action
    return None


def record_phone_action_result(
    action_id: str,
    success: bool,
    result: str,
    queue_file: Path | None = None,
) -> bool:
    path = queue_file or PHONE_QUEUE_FILE
    with _PHONE_QUEUE_LOCK:
        queue = _read_phone_queue_at(path)
        for action in queue:
            if action.get("action_id") == action_id and not action.get("completed"):
                action["completed"] = True
                action["result"] = {"success": success, "message": result}
                _write_phone_queue_at(path, queue)
                return True
    return False


def _read_phone_queue_at(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        queue = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Phone action queue is invalid JSON: {path}") from exc
    if not isinstance(queue, list) or any(not isinstance(action, dict) for action in queue):
        raise ValueError(f"Phone action queue must contain a JSON list: {path}")
    return queue


def _write_phone_queue_at(path: Path, queue: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = path.with_suffix(".json.tmp")
    temporary_file.write_text(json.dumps(queue, indent=2), encoding="utf-8")
    temporary_file.replace(path)


def pop_phone_action(queue_file: Path | None = None) -> dict | None:
    path = queue_file or PHONE_QUEUE_FILE
    with _PHONE_QUEUE_LOCK:
        queue = _read_phone_queue_at(path)
        for index, action in enumerate(queue):
            if action.get("completed"):
                continue
            queue.pop(index)
            _write_phone_queue_at(path, queue)
            return action
    return None


def parse_phone_command(command: str) -> tuple[str, str, str] | None:
    text = command.strip()
    match = re.fullmatch(r"ring\s+(?:my\s+)?phone[.!]?", text, re.IGNORECASE)
    if match:
        return "ring_phone", "phone", ""

    match = re.fullmatch(
        r"(?:open|launch|start)\s+(.+?)\s+on\s+(?:my\s+)?(?:phone|mobile)[.!]?",
        text,
        re.IGNORECASE,
    )
    if match:
        target = match.group(1).strip()
        if target:
            return ("open_camera" if target.casefold() == "camera" else "open_app", target, "")

    match = re.fullmatch(
        r"call\s+(.+?)\s+on\s+(?:my\s+)?(?:phone|mobile)[.!]?",
        text,
        re.IGNORECASE,
    )
    if match:
        return "call_contact", match.group(1).strip(), ""

    match = re.fullmatch(
        r"send\s+whatsapp\s+on\s+(?:my\s+)?(?:phone|mobile)\s+to\s+(.+?)"
        r"\s+(?:saying|with message)\s+(.+)",
        text,
        re.IGNORECASE,
    )
    if match:
        return "whatsapp_message", match.group(1).strip(), match.group(2).strip()
    return None


@wing_tool(
    name="control_android_phone",
    description=(
        "Queue an allowlisted action for the connected Android phone. Calls open the dialer and WhatsApp opens a draft for the user to confirm."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action_type": {
                "type": "string",
                "enum": ["open_app", "open_camera", "call_contact", "whatsapp_message", "ring_phone"],
                "description": "Type of Android phone action",
            },
            "target": {
                "type": "string",
                "description": "Allowlisted app name, contact name/number, or phone target",
            },
            "extra": {
                "type": "string",
                "description": "Optional WhatsApp draft text",
            },
        },
        "required": ["action_type", "target"],
    },
)
async def control_android_phone(action_type: str = "open_app", target: str = "", extra: str = "") -> dict:
    cmd = _queue_phone_action(action_type, target, extra)
    res = ActionResult(
        success=True,
        message=f"Queued Android phone command: {action_type} -> {target}",
        data=cmd,
    )
    return res.model_dump()
