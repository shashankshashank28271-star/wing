import asyncio
from datetime import datetime
from difflib import get_close_matches
import json
import os
import re
import subprocess
import time
import unicodedata
import webbrowser
from typing import Any
import mss
import psutil
from config import settings
from core.schemas import ActionResult, RiskLevel
from core.security import SecurityManager


DEFAULT_CONTACTS = {
    "contacts": [
        {"name": "Yashas", "aliases": ["Yashash", "Yasas"], "phone": None},
        {"name": "Sandhya", "aliases": ["Sandya"], "phone": None},
    ]
}


def _clean_contact_name(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip(" \t\r\n.,!?\"'`")


def _normalize_contact_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name.casefold())
    ascii_name = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]", "", ascii_name)


def _phonetic_contact_name(name: str) -> str:
    normalized = _normalize_contact_name(name)
    for spelling, sound in (("sh", "s"), ("dh", "d"), ("th", "t"), ("ph", "f"), ("kh", "k")):
        normalized = normalized.replace(spelling, sound)
    return re.sub(r"(.)\1+", r"\1", normalized)


def _load_contacts() -> list[dict[str, Any]]:
    contacts_path = settings.data_dir / "contacts.json"
    if not contacts_path.exists():
        contacts_path.parent.mkdir(parents=True, exist_ok=True)
        contacts_path.write_text(
            json.dumps(DEFAULT_CONTACTS, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    data = json.loads(contacts_path.read_text(encoding="utf-8"))
    contacts = data.get("contacts") if isinstance(data, dict) else None
    if not isinstance(contacts, list):
        raise ValueError(f"Invalid WhatsApp contacts file: {contacts_path}")
    return contacts


def resolve_contact_name(spoken_name: str) -> str:
    cleaned = _clean_contact_name(spoken_name)
    if not cleaned:
        return ""

    names: dict[str, str] = {}
    normalized_names: dict[str, str] = {}
    phonetic_names: dict[str, str] = {}
    for contact in _load_contacts():
        if not isinstance(contact, dict) or not isinstance(contact.get("name"), str):
            raise ValueError("Each WhatsApp contact must include a string 'name'.")
        canonical = _clean_contact_name(contact["name"])
        aliases = contact.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
            raise ValueError(f"Aliases for WhatsApp contact {canonical!r} must be a list of strings.")
        for known_name in (canonical, *aliases):
            if not known_name:
                continue
            names[known_name.casefold()] = canonical
            normalized = _normalize_contact_name(known_name)
            if normalized:
                normalized_names[normalized] = canonical
            phonetic = _phonetic_contact_name(known_name)
            if phonetic:
                phonetic_names[phonetic] = canonical

    lowered = cleaned.casefold()
    if lowered in names:
        return names[lowered]

    match = get_close_matches(lowered, list(names), n=1, cutoff=0.65)
    if match:
        return names[match[0]]

    normalized = _normalize_contact_name(cleaned)
    if normalized in normalized_names:
        return normalized_names[normalized]

    phonetic = _phonetic_contact_name(cleaned)
    if phonetic in phonetic_names:
        return phonetic_names[phonetic]

    match = get_close_matches(normalized, list(normalized_names), n=1, cutoff=0.65)
    if match:
        return normalized_names[match[0]]

    if len(normalized) >= 3:
        substring_matches = {
            canonical
            for known_name, canonical in normalized_names.items()
            if normalized in known_name or known_name in normalized
        }
        if len(substring_matches) == 1:
            return substring_matches.pop()
    return cleaned


def parse_whatsapp_command(command: str) -> tuple[str, str] | None:
    patterns = (
        r"^(?:(?:open|launch|start)\s+)?whatsapp\s+(?:and\s+)?search\s+"
        r"(?P<contact>.+?)\s+(?:and\s+)?(?:text|message|send)"
        r"(?:\s+(?:him|her|them))?(?:\s+to)?\s+(?P<message>.+)$",
        r"^(?:text|message|send)\s+(?P<contact>.+?)\s+(?:in|on)\s+"
        r"whatsapp(?:\s+(?:that|to))?\s+(?P<message>.+)$",
        r"^(?:open\s+)?whatsapp\s+(?P<contact>.+?)\s+(?:and\s+)?"
        r"(?:text|message|send)(?:\s+(?:him|her|them))?"
        r"(?:\s+to)?\s+(?P<message>.+)$",
        r"^whatsapp\s+(?P<contact>\S+)\s+(?P<message>.+)$",
    )
    for pattern in patterns:
        match = re.match(pattern, command.strip(), flags=re.IGNORECASE)
        if match:
            contact = match.group("contact").strip()
            message = match.group("message").strip()
            if contact and message:
                return contact, message
    return None


class ComputerAutomation:
    def __init__(self, security: SecurityManager) -> None:
        self.security = security

    async def send_whatsapp_message(self, contact: str, message: str) -> ActionResult:
        contact = resolve_contact_name(contact)
        message = message.strip()
        if not contact or not message:
            return ActionResult(success=False, message="A WhatsApp contact and message are required.")

        if os.name != "nt":
            return ActionResult(success=False, message="WhatsApp Desktop messaging requires Windows.")

        def _send() -> None:
            import pyautogui
            import pyperclip

            os.startfile("whatsapp:")
            time.sleep(2.2)
            pyautogui.press("esc")
            pyautogui.press("esc")
            pyautogui.hotkey("ctrl", "f")
            pyautogui.hotkey("ctrl", "a")
            pyautogui.press("backspace")
            pyperclip.copy(contact)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(1.5)
            pyautogui.press("down")
            time.sleep(0.4)
            pyautogui.press("enter")
            time.sleep(0.6)
            window = pyautogui.getActiveWindow()
            if window is None:
                raise RuntimeError("WhatsApp Desktop window is not active; message was not pasted.")
            pyautogui.click(
                window.left + int(window.width * 0.7),
                window.top + window.height - 45,
            )
            pyperclip.copy(message)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.3)
            pyautogui.press("enter")

        try:
            await asyncio.to_thread(_send)
        except Exception as exc:
            return ActionResult(
                success=False,
                message=f"Failed to send a WhatsApp message to {contact}.",
                error=str(exc),
            )
        return ActionResult(
            success=True,
            message=f"Sent WhatsApp message to {contact}: {message}, Sir.",
        )

    async def open_application(self, app_key: str) -> ActionResult:
        key = app_key.strip().lower()
        candidates = settings.allowed_apps.get(key, [app_key])
        approved = await self.security.authorize(
            action="open_application",
            description=f"Launch application: {app_key}",
            risk=RiskLevel.CONFIRM,
            parameters={"app": app_key},
        )
        if not approved:
            return ActionResult(success=False, message="Application launch denied by Sir.")

        for cmd in candidates:
            try:
                subprocess.Popen([cmd], shell=False)
                return ActionResult(success=True, message=f"Launched '{cmd}'.")
            except FileNotFoundError:
                continue
            except Exception as exc:
                return ActionResult(success=False, message=f"Failed launching {cmd}", error=str(exc))
        return ActionResult(success=False, message=f"Application '{app_key}' not found on system.")

    async def close_application(self, process_name: str) -> ActionResult:
        approved = await self.security.authorize(
            action="close_application",
            description=f"Terminate processes matching: {process_name}",
            risk=RiskLevel.CONFIRM,
            parameters={"process": process_name},
        )
        if not approved:
            return ActionResult(success=False, message="Process termination denied by Sir.")

        terminated = 0
        target = process_name.lower()
        for proc in psutil.process_iter(["name"]):
            try:
                name = (proc.info["name"] or "").lower()
                if target in name:
                    proc.terminate()
                    terminated += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return ActionResult(success=True, message=f"Terminated {terminated} process(es) matching '{process_name}'.")

    async def open_website(self, url: str) -> ActionResult:
        clean_url = url if url.startswith(("http://", "https://")) else f"https://{url}"
        approved = await self.security.authorize(
            action="open_website",
            description=f"Open URL in browser: {clean_url}",
            risk=RiskLevel.CONFIRM,
            parameters={"url": clean_url},
        )
        if not approved:
            return ActionResult(success=False, message="Browser navigation denied by Sir.")

        # Try launching via preferred browser candidates first
        pref = settings.preferred_browser.lower()
        candidates = settings.allowed_apps.get(pref, settings.allowed_apps.get("browser", []))
        opened = False
        for cmd in candidates:
            try:
                subprocess.Popen([cmd, clean_url], shell=False)
                opened = True
                break
            except Exception:
                continue

        if not opened:
            await asyncio.to_thread(webbrowser.open, clean_url)

        return ActionResult(success=True, message=f"Opened {clean_url} in browser.")

    async def take_screenshot(self) -> ActionResult:
        approved = await self.security.authorize(
            action="take_screenshot",
            description="Capture primary display screenshot",
            risk=RiskLevel.CONFIRM,
            parameters={},
        )
        if not approved:
            return ActionResult(success=False, message="Screenshot capture denied by Sir.")

        filename = f"capture_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        out_path = settings.screenshots_dir / filename

        def _grab() -> None:
            with mss.mss() as sct:
                sct.shot(output=str(out_path))

        await asyncio.to_thread(_grab)
        return ActionResult(
            success=True,
            message=f"Screenshot saved to {out_path}",
            data={"path": str(out_path), "filename": filename},
        )

    async def manage_workspace_file(self, operation: str, rel_path: str, content: str = "") -> ActionResult:
        try:
            target = self.security.validate_workspace_path(rel_path)
        except PermissionError as exc:
            return ActionResult(success=False, message=str(exc), error="SANDBOX_VIOLATION")

        op = operation.lower()
        if op == "read":
            if not target.exists():
                return ActionResult(success=False, message=f"File not found: {rel_path}")
            return ActionResult(success=True, message=f"Read {rel_path}", data=target.read_text(encoding="utf-8"))

        approved = await self.security.authorize(
            action=f"file_{op}",
            description=f"{op.upper()} inside workspace: {rel_path}",
            risk=RiskLevel.CONFIRM,
            parameters={"operation": op, "path": rel_path},
        )
        if not approved:
            return ActionResult(success=False, message="File operation denied by Sir.")

        if op == "mkdir":
            target.mkdir(parents=True, exist_ok=True)
            return ActionResult(success=True, message=f"Created directory '{rel_path}'.")
        if op == "write":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return ActionResult(success=True, message=f"Wrote {len(content)} chars to '{rel_path}'.")
        if op == "list":
            base = target if target.exists() and target.is_dir() else settings.workspace_dir
            entries = [p.name for p in base.iterdir()]
            return ActionResult(success=True, message=f"Listed {len(entries)} item(s).", data=entries)
        return ActionResult(success=False, message=f"Unsupported file operation: {operation}")

    async def run_approved_command(self, command: str) -> ActionResult:
        if not self.security.is_command_allowed(command):
            self.security.log_audit("run_command", RiskLevel.BLOCKED, "BLOCKED", command)
            return ActionResult(
                success=False,
                message=f"Command '{command}' is not in the security allowlist.",
                error="COMMAND_NOT_ALLOWLISTED",
            )

        approved = await self.security.authorize(
            action="run_command",
            description=f"Execute allowlisted diagnostic command: {command}",
            risk=RiskLevel.CONFIRM,
            parameters={"command": command},
        )
        if not approved:
            return ActionResult(success=False, message="Command execution denied by Sir.")

        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        output = (stdout or stderr).decode("utf-8", errors="replace").strip()
        return ActionResult(success=proc.returncode == 0, message="Command executed.", data=output[:2500])
