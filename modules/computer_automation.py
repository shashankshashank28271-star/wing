import asyncio
from datetime import datetime
from difflib import get_close_matches
import json
import os
import re
import subprocess
import time
import unicodedata
from urllib.parse import urlencode
import webbrowser
from typing import Any
import mss
import psutil
from config import settings
from core.schemas import ActionResult, RiskLevel
from core.security import SecurityManager


DEFAULT_CONTACTS = [
    {"name": "Yashas", "aliases": ["yashash", "yasas", "yashu", "yash"], "phone": ""},
    {"name": "Sandhya", "aliases": ["sandya", "sandia", "sandhyaa"], "phone": ""},
]


def _clean_contact_name(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip(" \t\r\n.,!?\"'`")


def _normalize_contact_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name.casefold())
    ascii_name = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]", "", ascii_name)


def _phonetic_contact_name(name: str) -> str:
    normalized = _normalize_contact_name(name)
    for spelling, sound in (("ph", "f"), ("th", "t"), ("kh", "k")):
        normalized = normalized.replace(spelling, sound)
    normalized = normalized.replace("h", "")
    for spelling, sound in (("aa", "a"), ("ee", "i"), ("oo", "u")):
        normalized = normalized.replace(spelling, sound)
    return re.sub(r"(.)\1+", r"\1", normalized)


def _consonant_contact_name(name: str) -> str:
    return re.sub(r"[aeiou]", "", _phonetic_contact_name(name))


def _normalize_phone_number(phone: str) -> str:
    value = phone.strip()
    digits = re.sub(r"\D", "", value)
    if not digits:
        return ""
    return ("+" if value.startswith("+") else "") + digits


def _load_contacts() -> list[dict[str, Any]]:
    contacts_path = settings.data_dir / "contacts.json"
    if not contacts_path.exists():
        contacts_path.parent.mkdir(parents=True, exist_ok=True)
        contacts_path.write_text(
            json.dumps(DEFAULT_CONTACTS, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    data = json.loads(contacts_path.read_text(encoding="utf-8"))
    contacts = data.get("contacts") if isinstance(data, dict) else data
    if not isinstance(contacts, list):
        raise ValueError(f"Invalid WhatsApp contacts file: {contacts_path}")
    for contact in contacts:
        if not isinstance(contact, dict) or not isinstance(contact.get("name"), str):
            raise ValueError("Each WhatsApp contact must include a string 'name'.")
        aliases = contact.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
            raise ValueError(f"Aliases for WhatsApp contact {contact['name']!r} must be a list of strings.")
        phone = contact.get("phone", "")
        if phone is not None and not isinstance(phone, str):
            raise ValueError(f"Phone number for WhatsApp contact {contact['name']!r} must be a string.")
    return contacts


def resolve_contact_name(raw_name: str) -> tuple[str, str]:
    cleaned = _clean_contact_name(raw_name)
    if not cleaned:
        return "", ""

    exact_names: dict[str, tuple[str, str]] = {}
    phonetic_names: dict[str, list[tuple[str, str]]] = {}
    consonant_names: dict[str, list[tuple[str, str]]] = {}
    normalized_names: dict[str, list[tuple[str, str]]] = {}
    for contact in _load_contacts():
        if not isinstance(contact, dict) or not isinstance(contact.get("name"), str):
            raise ValueError("Each WhatsApp contact must include a string 'name'.")
        canonical = _clean_contact_name(contact["name"])
        aliases = contact.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
            raise ValueError(f"Aliases for WhatsApp contact {canonical!r} must be a list of strings.")
        phone_value = contact.get("phone", "")
        if phone_value is None:
            phone_value = ""
        if not isinstance(phone_value, str):
            raise ValueError(f"Phone number for WhatsApp contact {canonical!r} must be a string.")
        phone = _normalize_phone_number(phone_value)
        resolved = (canonical, phone)
        for known_name in (canonical, *aliases):
            if not known_name:
                continue
            exact_names[known_name.casefold()] = resolved
            normalized = _normalize_contact_name(known_name)
            if normalized:
                normalized_names.setdefault(normalized, []).append(resolved)
            phonetic = _phonetic_contact_name(known_name)
            if phonetic:
                phonetic_names.setdefault(phonetic, []).append(resolved)
            consonant = _consonant_contact_name(known_name)
            if consonant:
                consonant_names.setdefault(consonant, []).append(resolved)

    lowered = cleaned.casefold()
    if lowered in exact_names:
        return exact_names[lowered]

    phonetic = _phonetic_contact_name(cleaned)
    consonant = _consonant_contact_name(cleaned)
    normalized = _normalize_contact_name(cleaned)

    for candidate_map, candidate_key in (
        (phonetic_names, phonetic),
        (consonant_names, consonant),
        (normalized_names, normalized),
    ):
        matches = candidate_map.get(candidate_key, [])
        unique_matches = set(matches)
        if len(unique_matches) == 1:
            return unique_matches.pop()

    if len(normalized) >= 3:
        substring_matches = {
            contact
            for known_name, contacts in normalized_names.items()
            if normalized in known_name or known_name in normalized
            for contact in contacts
        }
        if len(substring_matches) == 1:
            return substring_matches.pop()

    match = get_close_matches(phonetic, list(phonetic_names), n=1, cutoff=0.58)
    if match:
        unique_matches = set(phonetic_names[match[0]])
        if len(unique_matches) == 1:
            return unique_matches.pop()
    return cleaned, ""


def _strip_command_fillers(value: str) -> str:
    value = re.sub(r"^(?:(?:bro|please|kindly|hey|wing)\b[\s,:-]*)+", "", value, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", value).strip(" \t\r\n.,!?")


def _clean_whatsapp_message(message: str) -> str:
    message = message.lstrip()
    message = re.sub(
        r"^(?:(?:that|saying|say|to|him|her|them|msg|message)\b[\s,:-]*)+",
        "",
        message,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", message).strip(" \t\r\n.,!?")


def _known_contact_prefix(text: str) -> tuple[str, str] | None:
    lowered = text.casefold()
    matches: list[tuple[str, str]] = []
    for contact in _load_contacts():
        aliases = [contact["name"], *contact.get("aliases", [])]
        for alias in aliases:
            candidate = _clean_contact_name(alias)
            if lowered == candidate.casefold() or lowered.startswith(candidate.casefold() + " "):
                matches.append((candidate, text[len(candidate):].strip()))
    if not matches:
        return None
    return max(matches, key=lambda match: len(match[0]))


def _split_contact_message(text: str) -> tuple[str, str] | None:
    text = _strip_command_fillers(text)
    if not text:
        return None

    action = re.search(r"\b(?:text|message|msg|send|tell|say)\b", text, flags=re.IGNORECASE)
    if action and action.start() > 0:
        contact = text[:action.start()].strip()
        message = _clean_whatsapp_message(text[action.end():])
        if contact and message:
            return contact, message

    known_prefix = _known_contact_prefix(text)
    if known_prefix:
        contact, remainder = known_prefix
    else:
        pieces = text.split(maxsplit=1)
        if len(pieces) != 2:
            return None
        contact, remainder = pieces

    message = _clean_whatsapp_message(remainder)
    if contact and message:
        return contact, message
    return None


def parse_whatsapp_command(command: str) -> tuple[str, str] | None:
    command = _strip_command_fillers(command)
    if not command:
        return None

    patterns = (
        r"^(?:(?:open|launch|start)\s+)?whatsapp\s+(?:and\s+)?search\s+"
        r"(?P<contact>.+?)\s+(?:and\s+)?(?:text|message|msg|send)"
        r"(?:\s+(?:him|her|them))?(?:\s+to)?\s+(?P<message>.+)$",
        r"^(?:text|message|msg|send)(?:\s+msg)?\s+(?:to\s+)?"
        r"(?P<contact>.+?)\s+(?:in|on)\s+(?:whatsapp|wp)"
        r"(?:\s+(?:that|to|saying|say))?\s+(?P<message>.+)$",
        r"^(?:open\s+)?whatsapp\s+(?P<contact>.+?)\s+(?:and\s+)?"
        r"(?:text|message|msg|send)(?:\s+(?:him|her|them))?"
        r"(?:\s+to)?\s+(?P<message>.+)$",
    )
    for pattern in patterns:
        match = re.match(pattern, command, flags=re.IGNORECASE)
        if match:
            contact = _clean_contact_name(match.group("contact"))
            message = _clean_whatsapp_message(match.group("message"))
            if contact and message:
                return contact, message

    whatsapp_prefix = re.match(r"^(?:open\s+)?(?:whatsapp|wp)\s+(.+)$", command, flags=re.IGNORECASE)
    if whatsapp_prefix:
        return _split_contact_message(whatsapp_prefix.group(1))

    action_prefix = re.match(
        r"^(?:text|message|msg|send)(?:\s+msg)?\s+(?:to\s+)?(.+)$",
        command,
        flags=re.IGNORECASE,
    )
    if action_prefix:
        return _split_contact_message(action_prefix.group(1))
    return None


class WhatsAppTargetVerificationError(RuntimeError):
    pass


def _whatsapp_abort_message(contact: str) -> str:
    return f"Aborted: Could not verify chat header for {contact} in WhatsApp, Sir."


def _control_name(control: Any) -> str:
    return str(getattr(getattr(control, "element_info", None), "name", "") or "")


def _control_bounds(control: Any) -> tuple[int, int, int, int]:
    rect = control.rectangle()
    return rect.left, rect.top, rect.right, rect.bottom


def _window_size(window: Any) -> tuple[int, int, int, int]:
    rect = window.rectangle()
    return rect.left, rect.top, rect.right, rect.bottom


def _get_whatsapp_window(desktop: Any, active_title: str) -> Any:
    candidates = [
        window
        for window in desktop.windows()
        if "whatsapp" in window.window_text().casefold()
    ]
    exact_active = [
        window
        for window in candidates
        if window.window_text().casefold() == active_title.casefold()
    ]
    if len(exact_active) == 1:
        return exact_active[0]
    if len(candidates) == 1:
        return candidates[0]
    raise RuntimeError("Could not uniquely identify the active WhatsApp Desktop window.")


def _find_edit_control(window: Any, purpose: str) -> Any:
    edits = window.descendants(control_type="Edit")
    keywords = ("search", "find") if purpose == "search" else ("message", "compose")
    named = []
    for edit in edits:
        info = getattr(edit, "element_info", None)
        identity = " ".join(
            (
                _control_name(edit),
                str(getattr(info, "automation_id", "") or ""),
            )
        ).casefold()
        if any(keyword in identity for keyword in keywords):
            named.append(edit)
    if len(named) == 1:
        return named[0]

    left, top, right, bottom = _window_size(window)
    width = right - left
    height = bottom - top
    if purpose == "search":
        spatial = [
            edit
            for edit in edits
            if _control_bounds(edit)[0] < left + width * 0.4
            and _control_bounds(edit)[1] < top + height * 0.35
        ]
    else:
        spatial = [
            edit
            for edit in edits
            if _control_bounds(edit)[0] > left + width * 0.2
            and _control_bounds(edit)[1] > top + height * 0.6
        ]
    if len(spatial) == 1:
        return spatial[0]
    raise RuntimeError(f"Could not uniquely identify the WhatsApp {purpose} control.")


def _find_contact_list_item(window: Any, contact: str) -> Any:
    target = _normalize_contact_name(contact)
    items = window.descendants(control_type="ListItem")
    exact = [
        item
        for item in items
        if _normalize_contact_name(_control_name(item)) == target
    ]
    if len(exact) == 1:
        return exact[0]

    matching = [
        item
        for item in items
        if target and target in _normalize_contact_name(_control_name(item))
    ]
    if len(matching) == 1:
        return matching[0]
    return None


def _chat_header_matches(window: Any, contact: str) -> bool:
    target = _normalize_contact_name(contact)
    left, top, right, bottom = _window_size(window)
    header_left = left + int((right - left) * 0.25)
    header_bottom = top + int((bottom - top) * 0.28)
    for control in window.descendants():
        info = getattr(control, "element_info", None)
        control_type = str(getattr(info, "control_type", "") or "")
        if control_type not in {"Text", "Button", "TabItem", "Pane"}:
            continue
        name = _normalize_contact_name(_control_name(control))
        if not target or target not in name:
            continue
        control_left, control_top, _, _ = _control_bounds(control)
        if control_left >= header_left and control_top <= header_bottom:
            return True
    return False


def parse_save_whatsapp_contact_command(command: str) -> tuple[str, str] | None:
    match = re.match(
        r"^(?:save\s+contact|add\s+whatsapp\s+contact)\s+"
        r"(?P<name>.+?)\s+(?P<phone>\+?\d[\d\s().-]*)$",
        command.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    name = _clean_contact_name(match.group("name"))
    phone = _normalize_phone_number(match.group("phone"))
    if not name or not phone:
        return None
    return name, phone


class ComputerAutomation:
    def __init__(self, security: SecurityManager) -> None:
        self.security = security

    def save_whatsapp_contact(self, name: str, phone: str) -> ActionResult:
        cleaned_name = _clean_contact_name(name)
        normalized_phone = _normalize_phone_number(phone)
        if not cleaned_name or not normalized_phone:
            return ActionResult(success=False, message="A WhatsApp contact name and phone number are required.")

        contacts_path = settings.data_dir / "contacts.json"
        try:
            contacts = _load_contacts()
            matching_contact = next(
                (
                    contact
                    for contact in contacts
                    if contact["name"].casefold() == cleaned_name.casefold()
                    or any(
                        alias.casefold() == cleaned_name.casefold()
                        for alias in contact.get("aliases", [])
                    )
                ),
                None,
            )
            if matching_contact is None:
                contacts.append({"name": cleaned_name, "aliases": [], "phone": normalized_phone})
            else:
                matching_contact["phone"] = normalized_phone
            contacts_path.write_text(
                json.dumps(contacts, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except (OSError, ValueError, TypeError) as exc:
            return ActionResult(
                success=False,
                message=f"Failed to save WhatsApp contact {cleaned_name}.",
                error=str(exc),
            )
        return ActionResult(success=True, message=f"Saved WhatsApp contact {cleaned_name}.")

    async def send_whatsapp_message(self, contact: str, message: str) -> ActionResult:
        contact, phone = resolve_contact_name(contact)
        message = message.strip()
        if not contact or not message:
            return ActionResult(success=False, message="A WhatsApp contact and message are required.")

        if os.name != "nt":
            return ActionResult(success=False, message="WhatsApp Desktop messaging requires Windows.")

        def _send() -> None:
            import pyautogui
            import pygetwindow
            from pywinauto import Desktop

            def require_whatsapp_foreground() -> None:
                for _ in range(20):
                    title = pygetwindow.getActiveWindowTitle() or ""
                    if "whatsapp" in title.casefold():
                        return
                    time.sleep(0.1)
                raise RuntimeError(
                    "WhatsApp Desktop is not the active foreground window; message was not sent."
                )

            def whatsapp_window(desktop: Any) -> Any:
                active_title = pygetwindow.getActiveWindowTitle() or ""
                if "whatsapp" not in active_title.casefold():
                    raise RuntimeError(
                        "WhatsApp Desktop is not the active foreground window; message was not sent."
                    )
                return _get_whatsapp_window(desktop, active_title)

            def require_verified_header(window: Any) -> None:
                if not _chat_header_matches(window, contact):
                    raise WhatsAppTargetVerificationError(_whatsapp_abort_message(contact))

            if phone:
                phone_digits = re.sub(r"\D", "", phone)
                target_uri = "whatsapp://send?" + urlencode({"phone": phone_digits})
                os.startfile(target_uri)
                time.sleep(2.5)
                require_whatsapp_foreground()
                window = whatsapp_window(Desktop(backend="uia"))
                require_verified_header(window)

                launch_uri = "whatsapp://send?" + urlencode({"phone": phone_digits, "text": message})
                os.startfile(launch_uri)
                time.sleep(2.5)
                require_whatsapp_foreground()
                window = whatsapp_window(Desktop(backend="uia"))
                require_verified_header(window)
                require_whatsapp_foreground()
                pyautogui.press("enter")
                return

            os.startfile("whatsapp:")
            time.sleep(2.0)
            require_whatsapp_foreground()
            desktop = Desktop(backend="uia")
            window = whatsapp_window(desktop)
            search_edit = _find_edit_control(window, "search")
            search_edit.click_input()
            search_edit.set_edit_text("")
            search_edit.set_edit_text(contact)
            time.sleep(1.5)
            require_whatsapp_foreground()
            contact_item = _find_contact_list_item(window, contact)
            if contact_item is None:
                raise WhatsAppTargetVerificationError(_whatsapp_abort_message(contact))
            contact_item.click_input()
            time.sleep(0.7)
            require_whatsapp_foreground()
            require_verified_header(window)
            message_edit = _find_edit_control(window, "message")
            message_edit.click_input()
            import pyperclip
            pyperclip.copy(message)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.3)
            require_whatsapp_foreground()
            pyautogui.press("enter")

        try:
            await asyncio.to_thread(_send)
        except WhatsAppTargetVerificationError as exc:
            return ActionResult(
                success=False,
                message=str(exc),
                error="WHATSAPP_TARGET_UNVERIFIED",
            )
        except RuntimeError as exc:
            return ActionResult(success=False, message=str(exc), error="WHATSAPP_FOREGROUND_CHECK_FAILED")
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
