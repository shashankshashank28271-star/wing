import asyncio
from datetime import datetime
from difflib import get_close_matches
import json
import os
import re
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode, urlparse
from typing import Any
import mss
import psutil
from config import BASE_DIR, settings
from core.schemas import ActionResult, RiskLevel
from core.security import SecurityManager


DEFAULT_CONTACTS = [
    {"name": "Yashas", "aliases": ["yashash", "yasas", "yashu", "yash"], "phone": ""},
    {"name": "Sandhya", "aliases": ["sandya", "sandia", "sandhyaa"], "phone": ""},
]


def _load_app_registry() -> list[dict[str, Any]]:
    registry_path = settings.data_dir / "apps.json"
    if not registry_path.exists():
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        default_path = BASE_DIR / "data" / "apps.json"
        registry_path.write_text(default_path.read_text(encoding="utf-8"), encoding="utf-8")

    entries = json.loads(registry_path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError(f"Invalid app registry file: {registry_path}")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ValueError("Each app registry entry must have a string 'name'.")
        if entry.get("kind") not in {"application", "settings", "website"}:
            raise ValueError(f"Invalid app registry kind for {entry['name']!r}.")
        aliases = entry.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases):
            raise ValueError(f"Aliases for {entry['name']!r} must be a list of strings.")
        if entry["kind"] == "website" and not isinstance(entry.get("url"), str):
            raise ValueError(f"Website target {entry['name']!r} must include a URL.")
        if entry["kind"] == "settings" and not isinstance(entry.get("uri"), str):
            raise ValueError(f"Settings target {entry['name']!r} must include a URI.")
        if entry["kind"] == "application" and not (
            isinstance(entry.get("key"), str) or isinstance(entry.get("path"), str)
        ):
            raise ValueError(f"Application target {entry['name']!r} needs a key or Start Menu path.")
    return entries


def _start_menu_targets() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []

    roots = (
        os.getenv("ProgramData"),
        os.getenv("APPDATA"),
    )
    targets: list[dict[str, Any]] = []
    for root in roots:
        if not root:
            continue
        start_menu = Path(root) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if not start_menu.is_dir():
            continue
        for shortcut in start_menu.rglob("*.lnk"):
            targets.append(
                {
                    "name": shortcut.stem,
                    "kind": "start_menu",
                    "path": str(shortcut),
                    "window_title": shortcut.stem,
                    "aliases": [],
                }
            )
    return targets


def _target_aliases(entry: dict[str, Any]) -> list[str]:
    return [entry["name"], *entry.get("aliases", [])]


def _unique_target(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    unique = {entry["name"].casefold(): entry for entry in entries}
    return next(iter(unique.values())) if len(unique) == 1 else None


def _match_target_in_catalog(raw_name: str, entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    cleaned = _clean_contact_name(raw_name)
    normalized = _normalize_contact_name(cleaned)
    phonetic = _phonetic_contact_name(cleaned)
    if not normalized:
        return None

    exact = [
        entry
        for entry in entries
        if any(_normalize_contact_name(alias) == normalized for alias in _target_aliases(entry))
    ]
    if exact:
        return _unique_target(exact)

    phonetic_matches = [
        entry
        for entry in entries
        if any(_phonetic_contact_name(alias) == phonetic for alias in _target_aliases(entry))
    ]
    if phonetic_matches:
        return _unique_target(phonetic_matches)

    for normalize in (_normalize_contact_name, _phonetic_contact_name):
        aliases: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            for alias in _target_aliases(entry):
                candidate = normalize(alias)
                if candidate:
                    aliases.setdefault(candidate, []).append(entry)
        candidate_name = normalize(cleaned)
        close = get_close_matches(candidate_name, list(aliases), n=1, cutoff=0.58)
        if close:
            resolved = _unique_target(aliases[close[0]])
            if resolved:
                return resolved
    return None


def _resolve_target_spec(raw_name: str) -> dict[str, Any] | None:
    entries = _load_app_registry()
    resolved = _match_target_in_catalog(raw_name, entries)
    if resolved:
        return resolved
    return _match_target_in_catalog(raw_name, _start_menu_targets())


def resolve_target_name(raw_name: str) -> str:
    resolved = _resolve_target_spec(raw_name)
    return resolved["name"] if resolved else _clean_contact_name(raw_name)


@dataclass(frozen=True)
class DirectCommandAction:
    kind: str
    value: str = ""
    browser: str | None = None
    target: dict[str, Any] | None = None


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


def _split_command_steps(command: str) -> list[str]:
    separator = re.compile(
        r"\s+(?:and|then)\s+(?="
        r"(?:open|launch|start|search|play|set|mute|unmute|turn|enable|disable|"
        r"text|message|msg|send|whatsapp)\b)",
        flags=re.IGNORECASE,
    )
    return [step.strip(" ,.") for step in separator.split(command.strip()) if step.strip(" ,.")]


def _parse_direct_action(command: str) -> DirectCommandAction | None:
    command = _strip_command_fillers(command)
    if not command:
        return None

    match = re.match(r"^(?:open|launch|start)\s+(.+?)\s+in\s+(.+?)\s*$", command, flags=re.IGNORECASE)
    if match:
        target = _resolve_target_spec(match.group(1))
        browser_target = _resolve_target_spec(match.group(2))
        if (
            target
            and target["kind"] == "website"
            and browser_target
            and browser_target.get("key") in {"brave", "chrome"}
        ):
            return DirectCommandAction(
                "open_website",
                target=target,
                browser=str(browser_target["key"]),
            )
        return None

    match = re.match(
        r"^(?:search|look\s+up|find)\s+(.+?)\s+(?:on|in)\s+(.+?)\s*$",
        command,
        flags=re.IGNORECASE,
    )
    if match:
        engine = _resolve_target_spec(match.group(2))
        if not engine or engine["name"].casefold() not in {"youtube", "google", "github"}:
            return None
        return DirectCommandAction(
            "search",
            value=match.group(1).strip(),
            browser=None,
            target=engine,
        )

    match = re.match(r"^play\s+(.+?)\s+on\s+(.+?)\s*$", command, flags=re.IGNORECASE)
    if match:
        engine = _resolve_target_spec(match.group(2))
        if not engine or engine["name"].casefold() != "youtube":
            return None
        return DirectCommandAction(
            "search",
            value=match.group(1).strip(),
            target=engine,
        )

    match = re.match(r"^(?:search|look\s+up|find)\s+(.+)$", command, flags=re.IGNORECASE)
    if match:
        return DirectCommandAction(
            "search",
            value=match.group(1).strip(),
            target={"name": "Google", "kind": "website"},
        )

    match = re.match(r"^(?:set\s+)?brightness\s+(?:to\s+)?(\d{1,3})\s*$", command, flags=re.IGNORECASE)
    if match:
        return DirectCommandAction("brightness", value=match.group(1))

    match = re.match(r"^(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*$", command, flags=re.IGNORECASE)
    if match:
        return DirectCommandAction("volume", value=match.group(1))

    match = re.match(r"^(mute|unmute)(?:\s+(?:the\s+)?volume)?\s*$", command, flags=re.IGNORECASE)
    if match:
        return DirectCommandAction("mute", value="true" if match.group(1).casefold() == "mute" else "false")

    if re.fullmatch(r"(?:ring|locate)\s+(?:my\s+)?(?:pc|computer|laptop)", command, flags=re.IGNORECASE):
        return DirectCommandAction("ring_computer")

    match = re.match(r"^(?:open|launch|start)\s+(.+)$", command, flags=re.IGNORECASE)
    if match:
        raw_target = match.group(1).strip()
        if raw_target.startswith(("http://", "https://")):
            return DirectCommandAction("open_website", value=raw_target)
        target = (
            _resolve_target_spec(settings.preferred_browser)
            if raw_target.casefold() in {"browser", "web browser"}
            else _resolve_target_spec(raw_target)
        )
        if target:
            return DirectCommandAction(
                "open_website" if target["kind"] == "website" else "open_application",
                target=target,
            )
    return None


def _audio_endpoint():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    speakers = AudioUtilities.GetSpeakers()
    interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def _set_system_mute(muted: bool) -> None:
    _audio_endpoint().SetMute(1 if muted else 0, None)


def _set_master_volume(percentage: int) -> None:
    _audio_endpoint().SetMasterVolumeLevelScalar(percentage / 100, None)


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

    def verify_foreground_window(self, expected_title: str, timeout: float = 4.0) -> bool:
        expected = expected_title.strip().casefold()
        if os.name != "nt" or not expected:
            return False

        import pygetwindow
        from pywinauto import Desktop

        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            active_title = (pygetwindow.getActiveWindowTitle() or "").strip()
            if expected in active_title.casefold():
                active_key = active_title.casefold()
                window_titles = [
                    (window.window_text() or "").casefold()
                    for window in Desktop(backend="uia").windows()
                ]
                if any(
                    title and (expected in title or title in active_key or active_key in title)
                    for title in window_titles
                ):
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    async def execute_command(
        self,
        command: str,
    ) -> tuple[list[str], ActionResult] | None:
        saved_contact = parse_save_whatsapp_contact_command(command)
        if saved_contact:
            return ["save_whatsapp_contact"], self.save_whatsapp_contact(*saved_contact)

        whatsapp_command = parse_whatsapp_command(command)
        if whatsapp_command:
            return ["send_whatsapp_message"], await self.send_whatsapp_message(*whatsapp_command)

        steps = _split_command_steps(command)
        actions: list[DirectCommandAction | tuple[str, tuple[str, str]]] = []
        current_browser = settings.preferred_browser
        for step in steps:
            whatsapp_step = parse_whatsapp_command(step)
            if whatsapp_step:
                actions.append(("whatsapp", whatsapp_step))
                continue
            action = _parse_direct_action(step)
            if action is None:
                return None
            if action.kind == "open_application" and action.target:
                app_key = action.target.get("key")
                if app_key in {"brave", "chrome"}:
                    current_browser = app_key
            if action.kind == "open_website" and action.browser:
                current_browser = action.browser
            elif action.kind in {"open_website", "search"}:
                action = DirectCommandAction(
                    kind=action.kind,
                    value=action.value,
                    browser=current_browser,
                    target=action.target,
                )
            actions.append(action)

        if not actions:
            return None

        results: list[ActionResult] = []
        tool_names: list[str] = []
        for action in actions:
            if isinstance(action, tuple):
                tool_names.append("send_whatsapp_message")
                result = await self.send_whatsapp_message(*action[1])
                results.append(result)
                if not result.success:
                    break
                continue

            if action.kind == "open_application":
                tool_names.append("open_application")
                target = action.target or {}
                results.append(await self.open_application(str(target.get("name", action.value))))
            elif action.kind == "open_website":
                tool_names.append("open_website")
                target = action.target or {}
                url = action.value or str(target.get("url", ""))
                browser = action.browser or current_browser
                results.append(await self.open_website(url, browser=browser))
            elif action.kind == "search":
                target = action.target or {}
                engine = str(target.get("name", "Google")).casefold()
                query_key = {"youtube": "search_query", "google": "q", "github": "q"}.get(engine, "q")
                base_url = {
                    "youtube": "https://www.youtube.com/results",
                    "google": "https://www.google.com/search",
                    "github": "https://github.com/search",
                }.get(engine, "https://www.google.com/search")
                search_url = f"{base_url}?{urlencode({query_key: action.value})}"
                tool_names.append("search_browser")
                results.append(await self.open_website(search_url, browser=action.browser or current_browser))
            elif action.kind == "brightness":
                tool_names.append("set_display_brightness")
                results.append(await self.set_display_brightness(int(action.value)))
            elif action.kind == "volume":
                tool_names.append("set_system_volume")
                results.append(await self.set_system_volume(int(action.value)))
            elif action.kind == "mute":
                tool_names.append("set_volume_mute")
                results.append(await self.set_volume_mute(action.value == "true"))
            elif action.kind == "ring_computer":
                tool_names.append("ring_computer")
                results.append(self.ring_computer())

            if results[-1].success is False:
                break

        completed = [result.message for result in results if result.message]
        success = len(results) == len(actions) and all(result.success for result in results)
        return tool_names, ActionResult(
            success=success,
            message=" ".join(completed),
            error=next((result.error for result in results if result.error), None),
        )

    def ring_computer(self) -> ActionResult:
        if os.name != "nt":
            return ActionResult(success=False, message="Computer ringing is only available on Windows.")
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except (OSError, RuntimeError) as exc:
            return ActionResult(success=False, message="Could not play the computer alert.", error=str(exc))
        return ActionResult(success=True, message="Playing an alert on this computer, Sir.")

    async def _authorize_local_action(
        self,
        action: str,
        description: str,
        parameters: dict[str, Any],
    ) -> bool:
        return await self.security.authorize(
            action=action,
            description=description,
            risk=RiskLevel.CONFIRM,
            parameters=parameters,
        )

    async def _launch_application_target(self, target: dict[str, Any]) -> ActionResult:
        name = str(target["name"])
        expected_title = str(target.get("window_title", name))
        try:
            if target["kind"] == "settings":
                os.startfile(target["uri"])
            elif target["kind"] == "start_menu":
                os.startfile(target["path"])
            elif target.get("launch_uri"):
                os.startfile(target["launch_uri"])
            elif target.get("key") == "whatsapp":
                os.startfile("whatsapp:")
            else:
                key = str(target.get("key", ""))
                candidates = settings.allowed_apps.get(key, [])
                if target.get("executable"):
                    candidates = [target["executable"], *candidates]
                if not candidates:
                    shortcut = next(
                        (
                            item
                            for item in _start_menu_targets()
                            if _normalize_contact_name(item["name"])
                            == _normalize_contact_name(name)
                        ),
                        None,
                    )
                    if shortcut:
                        os.startfile(shortcut["path"])
                    else:
                        return ActionResult(
                            success=False,
                            message=f"Application '{name}' is not installed or available in Start Menu.",
                        )
                else:
                    launched = False
                    for candidate in candidates:
                        try:
                            subprocess.Popen([candidate], shell=False)
                            launched = True
                            if key == "terminal":
                                executable = Path(candidate).name.casefold()
                                if "powershell" in executable:
                                    expected_title = "PowerShell"
                                elif executable in {"cmd.exe", "cmd"}:
                                    expected_title = "Command Prompt"
                            break
                        except FileNotFoundError:
                            continue
                    if not launched:
                        return ActionResult(
                            success=False,
                            message=f"Application '{name}' could not be launched.",
                        )
        except (OSError, ValueError) as exc:
            return ActionResult(success=False, message=f"Failed launching {name}.", error=str(exc))

        focused = await asyncio.to_thread(self.verify_foreground_window, expected_title, 4.0)
        if not focused:
            return ActionResult(
                success=False,
                message=f"Aborted: {name} did not focus in time, Sir.",
                error="FOREGROUND_FOCUS_TIMEOUT",
            )
        return ActionResult(success=True, message=f"Launched {name}, Sir.")

    async def set_display_brightness(self, percentage: int) -> ActionResult:
        if not 0 <= percentage <= 100:
            return ActionResult(success=False, message="Brightness must be between 0 and 100 percent.")
        approved = await self._authorize_local_action(
            "set_display_brightness",
            f"Set display brightness to {percentage} percent",
            {"percentage": percentage},
        )
        if not approved:
            return ActionResult(success=False, message="Display brightness change denied by Sir.")

        script = (
            "$methods = Get-CimInstance -Namespace root/WMI "
            "-ClassName WmiMonitorBrightnessMethods; "
            "if (-not $methods) { Write-Error 'No brightness controls found'; exit 1 }; "
            f"$methods | ForEach-Object {{ $_.WmiSetBrightness(1, {percentage}) | Out-Null }}"
        )
        try:
            completed = await asyncio.to_thread(
                subprocess.run,
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=12,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return ActionResult(success=False, message="Failed to set display brightness.", error=str(exc))
        if completed.returncode:
            return ActionResult(
                success=False,
                message="Failed to set display brightness.",
                error=(completed.stderr or completed.stdout).strip(),
            )
        return ActionResult(success=True, message=f"Set brightness to {percentage} percent, Sir.")

    async def set_system_volume(self, percentage: int) -> ActionResult:
        if not 0 <= percentage <= 100:
            return ActionResult(success=False, message="Volume must be between 0 and 100 percent.")
        approved = await self._authorize_local_action(
            "set_system_volume",
            f"Set system volume to {percentage} percent",
            {"percentage": percentage},
        )
        if not approved:
            return ActionResult(success=False, message="Volume change denied by Sir.")
        try:
            await asyncio.to_thread(_set_master_volume, percentage)
        except Exception as exc:
            return ActionResult(success=False, message="Failed to set system volume.", error=str(exc))
        return ActionResult(success=True, message=f"Set volume to {percentage} percent, Sir.")

    async def set_volume_mute(self, muted: bool) -> ActionResult:
        operation = "Mute" if muted else "Unmute"
        approved = await self._authorize_local_action(
            "set_volume_mute",
            f"{operation} system volume",
            {"muted": muted},
        )
        if not approved:
            return ActionResult(success=False, message=f"{operation} volume denied by Sir.")
        try:
            await asyncio.to_thread(_set_system_mute, muted)
        except Exception as exc:
            return ActionResult(success=False, message=f"Failed to {operation.lower()} system volume.", error=str(exc))
        return ActionResult(success=True, message=f"{operation}d volume, Sir.")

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
            import pyperclip
            from pywinauto import Desktop

            def require_whatsapp_foreground() -> None:
                if not self.verify_foreground_window("WhatsApp", timeout=4.0):
                    raise RuntimeError(
                        "Aborted: WhatsApp did not focus in time, Sir."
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
            require_whatsapp_foreground()
            search_edit.click_input()
            require_whatsapp_foreground()
            search_edit.set_edit_text("")
            require_whatsapp_foreground()
            search_edit.set_edit_text(contact)
            time.sleep(1.5)
            require_whatsapp_foreground()
            contact_item = _find_contact_list_item(window, contact)
            if contact_item is None:
                raise WhatsAppTargetVerificationError(_whatsapp_abort_message(contact))
            require_whatsapp_foreground()
            contact_item.click_input()
            time.sleep(0.7)
            require_whatsapp_foreground()
            require_verified_header(window)
            message_edit = _find_edit_control(window, "message")
            require_whatsapp_foreground()
            message_edit.click_input()
            require_whatsapp_foreground()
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
        requested = app_key.strip()
        if requested.casefold() == "browser":
            requested = settings.preferred_browser
        target = _resolve_target_spec(requested)
        if not target or target["kind"] not in {"application", "settings", "start_menu"}:
            return ActionResult(success=False, message=f"Application '{app_key}' was not found.")

        approved = await self._authorize_local_action(
            "open_application",
            f"Launch application: {target['name']}",
            {"app": target["name"]},
        )
        if not approved:
            return ActionResult(success=False, message="Application launch denied by Sir.")
        return await self._launch_application_target(target)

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

    async def open_website(self, url: str, browser: str | None = None) -> ActionResult:
        clean_url = url.strip()
        if not clean_url.startswith(("http://", "https://")):
            clean_url = f"https://{clean_url}"
        if not urlparse(clean_url).hostname:
            return ActionResult(success=False, message="A valid website URL is required.")

        browser_name = (browser or settings.preferred_browser).strip()
        browser_target = _resolve_target_spec(browser_name)
        if not browser_target or browser_target.get("key") not in {"brave", "chrome"}:
            return ActionResult(success=False, message=f"Unsupported browser: {browser_name}.")
        browser_key = str(browser_target["key"])
        candidates = settings.allowed_apps.get(browser_key, [])
        if not candidates:
            return ActionResult(success=False, message=f"{browser_target['name']} is not configured.")

        approved = await self._authorize_local_action(
            "open_website",
            f"Open URL in {browser_target['name']}: {clean_url}",
            {"url": clean_url, "browser": browser_target["name"]},
        )
        if not approved:
            return ActionResult(success=False, message="Browser navigation denied by Sir.")

        for candidate in candidates:
            try:
                subprocess.Popen([candidate, clean_url], shell=False)
                break
            except FileNotFoundError:
                continue
            except OSError as exc:
                return ActionResult(
                    success=False,
                    message=f"Failed launching {browser_target['name']}.",
                    error=str(exc),
                )
        else:
            return ActionResult(
                success=False,
                message=f"{browser_target['name']} could not be launched.",
                error="BROWSER_EXECUTABLE_NOT_FOUND",
            )

        focused = await asyncio.to_thread(
            self.verify_foreground_window,
            str(browser_target.get("window_title", browser_target["name"])),
            4.0,
        )
        if not focused:
            return ActionResult(
                success=False,
                message=f"Aborted: {browser_target['name']} did not focus in time, Sir.",
                error="FOREGROUND_FOCUS_TIMEOUT",
            )
        return ActionResult(success=True, message=f"Opened {clean_url} in {browser_target['name']}, Sir.")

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
