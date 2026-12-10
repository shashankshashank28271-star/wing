import io
import json
import sys
import wave
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import numpy as np
from core.schemas import ActionResult, RiskLevel
from core.security import SecurityManager
import headless_wing
import modules.computer_automation as computer_automation
from headless_wing import (
    AmbientNoiseFloor,
    ConsecutiveSpeechTrigger,
    MIN_CONSECUTIVE_SPEECH_FRAMES,
    StatefulHighPass,
    WAKE_REGEX,
    _encode_wav,
    _is_speechless_transcript,
    _pre_roll_sample_count,
    create_phone_bridge_app,
    highpass_filter,
    transcribe_turn,
)
from modules.file_intelligence import FileIntelligence
from modules.memory_manager import MemoryManager
from modules.plugin_loader import load_all_plugins, run_plugin_tool
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor


def _install_fake_whatsapp_uia(monkeypatch, events, header_name="Yashas", update_header=True):
    class FakeControl:
        def __init__(self, name, control_type, bounds, on_click=None):
            self.element_info = SimpleNamespace(
                name=name,
                control_type=control_type,
                automation_id=name.casefold(),
            )
            self._bounds = bounds
            self._on_click = on_click

        def rectangle(self):
            return SimpleNamespace(
                left=self._bounds[0],
                top=self._bounds[1],
                right=self._bounds[2],
                bottom=self._bounds[3],
            )

        def click_input(self):
            events.append(("uia_click", self.element_info.control_type, self.element_info.name))
            if self._on_click:
                self._on_click()

        def set_edit_text(self, text):
            events.append(("uia_set", self.element_info.name, text))

    class FakeWindow:
        def __init__(self):
            self.header = FakeControl(header_name, "Text", (400, 60, 600, 100))
            self.search = FakeControl("Search", "Edit", (40, 100, 300, 140))
            self.message = FakeControl("Message", "Edit", (400, 700, 950, 760))
            self.items = []
            for name in ("Yashas", "Sandhya"):
                item = FakeControl(
                    name,
                    "ListItem",
                    (40, 150, 300, 190),
                    on_click=lambda selected=name: setattr(self.header, "element_info", SimpleNamespace(
                        name=selected if update_header else header_name,
                        control_type="Text",
                    )),
                )
                self.items.append(item)

        def window_text(self):
            return "WhatsApp"

        def rectangle(self):
            return SimpleNamespace(left=0, top=0, right=1000, bottom=800)

        def descendants(self, control_type=None):
            if control_type == "Edit":
                return [self.search, self.message]
            if control_type == "ListItem":
                return self.items
            if control_type is None:
                return [self.header, *self.items, self.search, self.message]
            return []

    window = FakeWindow()
    pywinauto = ModuleType("pywinauto")
    pywinauto.Desktop = lambda backend: SimpleNamespace(windows=lambda: [window])
    monkeypatch.setitem(sys.modules, "pywinauto", pywinauto)
    return window


def test_system_telemetry():
    mon = SystemMonitor()
    data = mon.get_telemetry()
    assert "cpu_percent" in data
    assert data["ram_total_gb"] > 0
    assert isinstance(data["top_processes"], list)


def test_headless_voice_filter_wake_variants_and_preroll():
    rate = 16000
    time_axis = np.arange(rate, dtype=np.float32) / rate
    hum = np.sin(2 * np.pi * 60 * time_axis)
    voice = np.sin(2 * np.pi * 300 * time_axis)
    filtered_hum = highpass_filter(hum, cutoff_hz=120, rate=rate)
    filtered_voice = highpass_filter(voice, cutoff_hz=120, rate=rate)

    assert np.sqrt(np.mean(filtered_hum**2)) < np.sqrt(np.mean(hum**2)) * 0.6
    assert np.sqrt(np.mean(filtered_voice**2)) > np.sqrt(np.mean(voice**2)) * 0.8
    assert _pre_roll_sample_count(rate) == round(0.45 * rate)
    for phrase in ("Hey Wing", "hay wing", "HEY WIN", "hey ving", "wing"):
        assert WAKE_REGEX.search(phrase)

    stateful = StatefulHighPass(rate=rate)
    split = rate // 2
    chunked = np.concatenate((stateful.process(hum[:split]), stateful.process(hum[split:])))
    assert np.allclose(chunked, highpass_filter(hum, rate=rate))


def test_audio_wav_is_normalized_mono_16khz_pcm():
    source = np.array([0.1, -0.25, 0.5, -0.75], dtype=np.float32)
    encoded = _encode_wav(source, 16000)

    with wave.open(io.BytesIO(encoded), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        decoded = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    assert np.max(np.abs(decoded)) == round(0.9 * 32767)


def test_noise_floor_adapts_to_quiet_ambient_changes():
    floor = AmbientNoiseFloor(0.005)
    original = floor.rms
    assert floor.threshold == 0.022
    floor.update(original * 1.2)
    assert floor.rms > original
    assert MIN_CONSECUTIVE_SPEECH_FRAMES == 3


def test_speech_trigger_requires_three_consecutive_frames():
    trigger = ConsecutiveSpeechTrigger()
    assert trigger.update(0.03, 0.022) is False
    assert trigger.update(0.03, 0.022) is False
    assert trigger.update(0.03, 0.022) is True
    assert trigger.update(0.01, 0.022) is False


@pytest.mark.parametrize(
    "transcript, ignored",
    [
        ("", True),
        ("Thank you for watching!", True),
        ("thanks for watching", True),
        ("Satsang with Mooji", True),
        ("subtitles by", True),
        ("You", True),
        ("你好", True),
        ("நன்றி", True),
        ("Obrigado por assistir", True),
        ("Olá, tudo bem?", True),
        ("你好, what time is it?", False),
        ("Olá Sir", False),
        ("क्या समय है", False),
        ("ಏನು ಸಮಾಚಾರ", False),
        ("Inscreva-se no canal", True),
    ],
)
def test_hallucination_filter(transcript, ignored):
    assert _is_speechless_transcript(transcript) is ignored


@pytest.mark.asyncio
async def test_groq_transcription_failure_switches_to_offline(monkeypatch):
    monkeypatch.setattr(headless_wing.settings, "groq_api_key", "test-key")

    async def failed_online(client, wav_bytes):
        return ""

    async def offline_result(wav_bytes):
        return "offline transcript"

    monkeypatch.setattr(headless_wing, "transcribe_trilingual", failed_online)
    monkeypatch.setattr(headless_wing, "transcribe_offline", offline_result)

    transcript, used_online = await transcribe_turn(object(), b"wav", online=True)
    assert transcript == "offline transcript"
    assert used_online is False


def test_security_sandbox_and_allowlist():
    sec = SecurityManager()
    assert sec.is_command_allowed("git status") is True
    assert sec.is_command_allowed("rm -rf /") is False

    safe_path = sec.validate_workspace_path("notes/plan.md")
    assert "workspace" in str(safe_path)

    with pytest.raises(PermissionError):
        sec.validate_workspace_path("../../outside_secret.txt")


def test_whatsapp_contact_name_fuzzy_resolution(tmp_path, monkeypatch):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)

    assert computer_automation.resolve_contact_name("yashash") == ("Yashas", "")
    assert computer_automation.resolve_contact_name("yasas") == ("Yashas", "")
    assert computer_automation.resolve_contact_name("sandya") == ("Sandhya", "")
    assert computer_automation.resolve_contact_name("New Contact") == ("New Contact", "")
    assert (tmp_path / "contacts.json").exists()


@pytest.mark.parametrize(
    ("raw_name", "resolved"),
    [
        ("brve", "Brave"),
        ("vscod", "VS Code"),
        ("utube", "YouTube"),
        ("bluetooth", "Bluetooth"),
    ],
)
def test_universal_target_registry_resolves_aliases_and_typos(tmp_path, monkeypatch, raw_name, resolved):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)

    assert computer_automation.resolve_target_name(raw_name) == resolved
    assert (tmp_path / "apps.json").exists()


def test_target_registry_falls_back_to_start_menu_shortcuts(tmp_path, monkeypatch):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    monkeypatch.setattr(
        computer_automation,
        "_start_menu_targets",
        lambda: [
            {
                "name": "My Installed Editor",
                "kind": "start_menu",
                "path": "C:\\Start Menu\\My Installed Editor.lnk",
                "window_title": "My Installed Editor",
                "aliases": [],
            }
        ],
    )

    assert computer_automation.resolve_target_name("my installed editor") == "My Installed Editor"


@pytest.mark.parametrize(
    "command",
    ["save contact Mira +91 98765 43210", "add whatsapp contact Mira +91 98765 43210"],
)
@pytest.mark.asyncio
async def test_ai_engine_saves_whatsapp_contact_without_provider(tmp_path, monkeypatch, command):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    automation = computer_automation.ComputerAutomation(SimpleNamespace())
    brain = headless_wing.AIEngine(None, None, None, None, None, automation)

    async def unexpected_provider_probe():
        raise AssertionError("Contact-save commands must be routed before provider selection.")

    monkeypatch.setattr(brain, "is_wifi_online", unexpected_provider_probe)
    result = await brain.chat(command)

    assert result["tools_used"] == ["save_whatsapp_contact"]
    assert result["reply"] == "Saved WhatsApp contact Mira."
    assert computer_automation.resolve_contact_name("Mira") == ("Mira", "+919876543210")


@pytest.mark.asyncio
async def test_whatsapp_direct_command_uses_uia_contact_and_header_verification(monkeypatch, tmp_path):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    events = []
    clipboard = ModuleType("pyperclip")
    clipboard.copy = lambda text: events.append(("copy", text))
    gui = ModuleType("pyautogui")
    gui.hotkey = lambda *keys: events.append(("hotkey", *keys))
    gui.press = lambda key: events.append(("press", key))
    window_tools = ModuleType("pygetwindow")
    window_tools.getActiveWindowTitle = lambda: "WhatsApp"

    _install_fake_whatsapp_uia(monkeypatch, events)
    monkeypatch.setitem(sys.modules, "pyperclip", clipboard)
    monkeypatch.setitem(sys.modules, "pyautogui", gui)
    monkeypatch.setitem(sys.modules, "pygetwindow", window_tools)
    monkeypatch.setattr(
        computer_automation.os,
        "startfile",
        lambda uri: events.append(("start", uri)),
        raising=False,
    )
    monkeypatch.setattr(computer_automation.time, "sleep", lambda duration: events.append(("sleep", duration)))
    automation = computer_automation.ComputerAutomation(SimpleNamespace())

    reply = await headless_wing._offline_direct_command(
        "open whatsapp and search yashas and text him to come minecraft",
        object(),
        automation,
    )

    assert reply == "Sent WhatsApp message to Yashas: come minecraft, Sir."
    assert events == [
        ("start", "whatsapp:"),
        ("sleep", 2.0),
        ("uia_click", "Edit", "Search"),
        ("uia_set", "Search", ""),
        ("uia_set", "Search", "Yashas"),
        ("sleep", 1.5),
        ("uia_click", "ListItem", "Yashas"),
        ("sleep", 0.7),
        ("uia_click", "Edit", "Message"),
        ("copy", "come minecraft"),
        ("hotkey", "ctrl", "v"),
        ("sleep", 0.3),
        ("press", "enter"),
    ]


@pytest.mark.asyncio
async def test_whatsapp_direct_phone_link_uses_saved_number(monkeypatch, tmp_path):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    (tmp_path / "contacts.json").write_text(
        json.dumps(
            [{"name": "Yashas", "aliases": ["yash"], "phone": "+91 (98765) 43210"}]
        ),
        encoding="utf-8",
    )
    events = []
    gui = ModuleType("pyautogui")
    gui.press = lambda key: events.append(("press", key))
    window_tools = ModuleType("pygetwindow")
    window_tools.getActiveWindowTitle = lambda: "WhatsApp"
    clipboard = ModuleType("pyperclip")
    clipboard.copy = lambda text: events.append(("copy", text))
    _install_fake_whatsapp_uia(monkeypatch, events)
    monkeypatch.setitem(sys.modules, "pyautogui", gui)
    monkeypatch.setitem(sys.modules, "pygetwindow", window_tools)
    monkeypatch.setitem(sys.modules, "pyperclip", clipboard)
    monkeypatch.setattr(
        computer_automation.os,
        "startfile",
        lambda uri: events.append(("start", uri)),
        raising=False,
    )
    monkeypatch.setattr(computer_automation.time, "sleep", lambda delay: events.append(("sleep", delay)))
    automation = computer_automation.ComputerAutomation(SimpleNamespace())

    result = await automation.send_whatsapp_message("Yash", "Hi, Sandhya!")

    assert result.success is True
    assert result.message == "Sent WhatsApp message to Yashas: Hi, Sandhya!, Sir."
    launch_uris = [event[1] for event in events if event[0] == "start"]
    assert parse_qs(urlparse(launch_uris[0]).query) == {"phone": ["919876543210"]}
    launch_uri = launch_uris[1]
    parsed_uri = urlparse(launch_uri)
    assert parsed_uri.scheme == "whatsapp"
    assert parsed_uri.netloc == "send"
    assert parse_qs(parsed_uri.query) == {
        "phone": ["919876543210"],
        "text": ["Hi, Sandhya!"],
    }
    assert events == [
        ("start", "whatsapp://send?phone=919876543210"),
        ("sleep", 2.5),
        ("start", launch_uri),
        ("sleep", 2.5),
        ("press", "enter"),
    ]


@pytest.mark.parametrize("phone", ["", "+919876543210"])
@pytest.mark.asyncio
async def test_whatsapp_does_not_send_when_another_window_is_foreground(
    monkeypatch,
    tmp_path,
    phone,
):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    (tmp_path / "contacts.json").write_text(
        json.dumps([{"name": "Yashas", "aliases": [], "phone": phone}]),
        encoding="utf-8",
    )
    events = []
    gui = ModuleType("pyautogui")
    gui.press = lambda key: events.append(("press", key))
    window_tools = ModuleType("pygetwindow")
    window_tools.getActiveWindowTitle = lambda: "Notepad"
    clipboard = ModuleType("pyperclip")
    clipboard.copy = lambda text: events.append(("copy", text))
    monkeypatch.setitem(sys.modules, "pyautogui", gui)
    monkeypatch.setitem(sys.modules, "pygetwindow", window_tools)
    monkeypatch.setitem(sys.modules, "pyperclip", clipboard)
    monkeypatch.setattr(
        computer_automation.os,
        "startfile",
        lambda uri: events.append(("start", uri)),
        raising=False,
    )
    monkeypatch.setattr(computer_automation.time, "sleep", lambda delay: None)
    automation = computer_automation.ComputerAutomation(SimpleNamespace())
    monkeypatch.setattr(automation, "verify_foreground_window", lambda expected_title, timeout=4.0: False)

    result = await automation.send_whatsapp_message("Yashas", "Hello")

    assert result.success is False
    assert result.message == "Aborted: WhatsApp did not focus in time, Sir."
    assert ("press", "enter") not in events
    assert ("copy", "Hello") not in events


@pytest.mark.asyncio
async def test_whatsapp_aborts_when_uia_header_does_not_match_contact(monkeypatch, tmp_path):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    events = []
    gui = ModuleType("pyautogui")
    gui.press = lambda key: events.append(("press", key))
    gui.hotkey = lambda *keys: events.append(("hotkey", *keys))
    window_tools = ModuleType("pygetwindow")
    window_tools.getActiveWindowTitle = lambda: "WhatsApp"
    clipboard = ModuleType("pyperclip")
    clipboard.copy = lambda text: events.append(("copy", text))
    _install_fake_whatsapp_uia(monkeypatch, events, header_name="Sandhya", update_header=False)
    monkeypatch.setitem(sys.modules, "pyautogui", gui)
    monkeypatch.setitem(sys.modules, "pygetwindow", window_tools)
    monkeypatch.setitem(sys.modules, "pyperclip", clipboard)
    monkeypatch.setattr(
        computer_automation.os,
        "startfile",
        lambda uri: events.append(("start", uri)),
        raising=False,
    )
    monkeypatch.setattr(computer_automation.time, "sleep", lambda delay: None)
    automation = computer_automation.ComputerAutomation(SimpleNamespace())

    result = await automation.send_whatsapp_message("Yashas", "Do not send")

    assert result.success is False
    assert result.message == "Aborted: Could not verify chat header for Yashas in WhatsApp, Sir."
    assert result.error == "WHATSAPP_TARGET_UNVERIFIED"
    assert ("copy", "Do not send") not in events
    assert ("press", "enter") not in events


@pytest.mark.asyncio
async def test_ai_engine_routes_whatsapp_without_calling_provider(monkeypatch):
    sent = []

    class FakeAutomation:
        async def send_whatsapp_message(self, contact, message):
            sent.append((contact, message))
            return ActionResult(
                success=True,
                message=f"Sent WhatsApp message to {contact}: {message}, Sir.",
            )

    brain = headless_wing.AIEngine(None, None, None, None, None, FakeAutomation())

    async def unexpected_provider_probe():
        raise AssertionError("WhatsApp commands must be routed before provider selection.")

    monkeypatch.setattr(brain, "is_wifi_online", unexpected_provider_probe)
    result = await brain.chat("open whatsapp and search yashas and text him to come minecraft")

    assert sent == [("yashas", "come minecraft")]
    assert result["tools_used"] == ["send_whatsapp_message"]
    assert result["brain"] == "LOCAL AUTOMATION"
    assert result["reply"] == "Sent WhatsApp message to yashas: come minecraft, Sir."


@pytest.mark.asyncio
async def test_ai_engine_routes_system_status_without_calling_provider(monkeypatch):
    telemetry = {"cpu_percent": 12, "ram_percent": 35, "disk_percent": 44}
    brain = headless_wing.AIEngine(
        None,
        SimpleNamespace(get_telemetry=lambda: telemetry),
        None,
        None,
        None,
        SimpleNamespace(),
    )

    async def unexpected_provider_probe():
        raise AssertionError("System status must be handled locally.")

    monkeypatch.setattr(brain, "is_wifi_online", unexpected_provider_probe)
    result = await brain.chat("show system status")

    assert result["tools_used"] == ["get_system_status"]
    assert result["brain"] == "LOCAL AUTOMATION"
    assert "CPU 12 percent" in result["reply"]


@pytest.mark.asyncio
async def test_headless_routes_whatsapp_before_online_brain():
    sent = []

    class FakeBrain:
        def _detect_turn_language(self, command):
            return "english"

        async def chat(self, command):
            raise AssertionError("WhatsApp commands must not be sent to the online brain.")

    class FakeAutomation:
        async def send_whatsapp_message(self, contact, message):
            sent.append((contact, message))
            return SimpleNamespace(message="Message sent.")

    reply, language, used_online = await headless_wing._reply_to_command(
        "whatsapp yashas come minecraft",
        True,
        FakeBrain(),
        object(),
        object(),
        FakeAutomation(),
    )

    assert sent == [("Yashas", "come minecraft")]
    assert (reply, language, used_online) == ("Message sent.", "english", False)


@pytest.mark.asyncio
async def test_headless_routes_browser_commands_before_online_brain():
    class FakeBrain:
        def _detect_turn_language(self, command):
            return "english"

        async def chat(self, command):
            raise AssertionError("Browser commands must not be sent to the online brain.")

    class FakeAutomation:
        async def execute_command(self, command):
            assert command == "open brave and search flask tutorial"
            return ["open_application", "search_browser"], ActionResult(
                success=True,
                message="Opened Brave. Opened search results.",
            )

    result = await headless_wing._reply_to_command(
        "open brave and search flask tutorial",
        True,
        FakeBrain(),
        object(),
        object(),
        FakeAutomation(),
    )

    assert result == ("Opened Brave. Opened search results.", "english", False)


@pytest.mark.asyncio
async def test_security_blocked_action():
    sec = SecurityManager()
    allowed = await sec.authorize("wipe_disk", "Destructive operation", RiskLevel.BLOCKED, {})
    assert allowed is False


def test_memory_and_productivity():
    mem = MemoryManager()
    mem.set_memory("test_operator_pref", "dark_mode")
    items = mem.get_all_memories()
    assert any(m["key"] == "test_operator_pref" and m["value"] == "dark_mode" for m in items)
    assert mem.delete_memory("test_operator_pref") is True

    prod = ProductivityManager(mem)
    res = prod.add_task("Verify WING core build")
    assert res.success is True
    assert prod.complete_task(res.data["id"]).success is True


def test_file_intelligence():
    fi = FileIntelligence()
    up = fi.save_uploaded_document("unit_test_doc.txt", b"WING architecture uses FastAPI, Groq, and Ollama.")
    assert up.success is True
    search = fi.search_documents("Groq", "unit_test_doc.txt")
    assert len(search.data) == 1
    assert "Groq" in search.data[0]["excerpt"]


@pytest.mark.asyncio
async def test_plugin_architecture():
    loaded = load_all_plugins()
    assert "get_current_datetime" in loaded
    assert "lookup_word" in loaded
    assert "play_youtube" in loaded
    assert "control_android_phone" in loaded

    res = await run_plugin_tool("get_current_datetime", {})
    assert res["success"] is True
    assert "date" in res["data"]

    phone_res = await run_plugin_tool("control_android_phone", {"action_type": "open_app", "target": "WhatsApp"})
    assert phone_res["success"] is True


def test_health_and_phone_command_endpoints(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import main

    calls = []

    async def fake_chat(message):
        calls.append(message)
        return {
            "reply": "Ready, Sir.",
            "turn_language": "english",
            "tools_used": [],
            "brain": "OFFLINE",
        }

    monkeypatch.setattr(main.ai_eng, "chat", fake_chat)
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    token = "p" * 32
    monkeypatch.setattr(main.settings, "phone_bridge_token", token)
    action = {"action": "open_app", "target": "YouTube", "extra": ""}
    (tmp_path / "phone_actions.json").write_text(json.dumps([action]), encoding="utf-8")

    with TestClient(main.app) as client:
        health = client.get("/health")
        phone = client.post(
            "/api/phone/command",
            json={"message": "Open YouTube"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert phone.status_code == 200
    assert phone.json() == {
        "reply": "Ready, Sir.",
        "language": "english",
        "audio_base64": None,
        "phone_action": action,
    }
    assert calls == ["Open YouTube"]


@pytest.mark.parametrize("route", ["/api/chat", "/api/phone/command"])
def test_command_failures_return_visible_error_and_audit_entry(monkeypatch, route):
    from fastapi.testclient import TestClient
    import main

    token = "e" * 32

    async def fail_chat(_message):
        raise RuntimeError("private internal error")

    monkeypatch.setattr(main.ai_eng, "chat", fail_chat)
    monkeypatch.setattr(main.settings, "phone_bridge_token", token)
    headers = {"Authorization": f"Bearer {token}"} if route == "/api/phone/command" else None
    with TestClient(main.app) as client:
        response = client.post(route, json={"message": "test command"}, headers=headers)

    assert response.status_code == 500
    assert "see the activity log" in response.json()["detail"]
    assert any(
        entry["action"] == ("phone_command" if route == "/api/phone/command" else "chat_command")
        and entry["status"] == "ERROR"
        for entry in main.memory_mgr.get_recent_logs()
    )


@pytest.mark.parametrize("route", ["/api/chat", "/api/phone/command"])
def test_main_whatsapp_routes_bypass_llm(monkeypatch, route):
    from fastapi.testclient import TestClient
    import main

    sent = []

    class FakeAutomation:
        async def send_whatsapp_message(self, contact, message):
            sent.append((contact, message))
            return ActionResult(
                success=True,
                message=f"Sent WhatsApp message to {contact}: {message}, Sir.",
            )

    brain = headless_wing.AIEngine(None, None, None, None, None, FakeAutomation())

    async def unexpected_provider_probe():
        raise AssertionError("WhatsApp commands must be routed before provider selection.")

    async def fake_synthesize(text, language):
        return SimpleNamespace(success=True, data={"audio_base64": "YXVkaW8="})

    token = "m" * 32
    monkeypatch.setattr(main.settings, "phone_bridge_token", token)
    monkeypatch.setattr(main, "ai_eng", brain)
    monkeypatch.setattr(brain, "is_wifi_online", unexpected_provider_probe)
    monkeypatch.setattr(main.voice_eng, "synthesize", fake_synthesize)

    with TestClient(main.app) as client:
        response = client.post(
            route,
            json={"message": "open whatsapp and search yashas and text him to come minecraft"},
            headers={"Authorization": f"Bearer {token}"} if route == "/api/phone/command" else None,
        )

    assert response.status_code == 200
    assert sent == [("yashas", "come minecraft")]
    assert response.json()["reply"] == "Sent WhatsApp message to yashas: come minecraft, Sir."
    if route == "/api/phone/command":
        assert response.json()["audio_base64"] is None


@pytest.mark.parametrize("route", ["/api/chat", "/api/phone/command"])
@pytest.mark.parametrize("mode", ["auto", "online", "offline"])
def test_main_routes_browser_commands_before_provider_selection(monkeypatch, tmp_path, route, mode):
    from fastapi.testclient import TestClient
    import main

    calls = []

    async def open_application(target):
        calls.append(("app", target))
        return ActionResult(success=True, message=f"Opened {target}.")

    async def open_website(url, browser=None):
        calls.append(("url", url, browser))
        return ActionResult(success=True, message=f"Opened {url}.")

    async def unexpected_provider_probe():
        raise AssertionError("Browser commands must be routed before provider selection.")

    async def fake_synthesize(text, language):
        return SimpleNamespace(success=True, data={"audio_base64": "YXVkaW8="})

    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    token = "n" * 32
    monkeypatch.setattr(main.settings, "phone_bridge_token", token)
    (tmp_path / "phone_actions.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(main.settings, "ai_mode", mode)
    monkeypatch.setattr(main.comp_auto, "open_application", open_application)
    monkeypatch.setattr(main.comp_auto, "open_website", open_website)
    monkeypatch.setattr(main.ai_eng, "is_wifi_online", unexpected_provider_probe)
    monkeypatch.setattr(main.voice_eng, "synthesize", fake_synthesize)

    with TestClient(main.app) as client:
        response = client.post(
            route,
            json={"message": "open brave and search flask tutorial"},
            headers={"Authorization": f"Bearer {token}"} if route == "/api/phone/command" else None,
        )

    assert response.status_code == 200
    assert calls == [
        ("app", "Brave"),
        ("url", "https://www.google.com/search?q=flask+tutorial", "brave"),
    ]
    assert response.json()["reply"].startswith("Opened Brave. Opened https://www.google.com/search?")
    if route == "/api/phone/command":
        assert response.json()["audio_base64"] is None


def test_main_exposes_status_and_authenticated_phone_bridge(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    token = "s" * 32
    monkeypatch.setattr(main.settings, "phone_bridge_token", token)
    monkeypatch.setattr(main.sys_monitor, "get_telemetry", lambda: {"cpu_percent": 1})

    async def online():
        return True

    monkeypatch.setattr(main.ai_eng, "is_wifi_online", online)
    with TestClient(main.app) as client:
        health = client.get("/health")
        status = client.get("/api/status")
        unauthenticated = client.get("/api/phone/status")
        unauthorized_queue = client.get("/api/phone/next")
        phone_status = client.get(
            "/api/phone/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        phone_queue = client.get(
            "/api/phone/next",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert health.status_code == 200
    assert status.status_code == 200
    assert status.json()["telemetry"] == {"cpu_percent": 1}
    assert status.json()["wifi_online"] is True
    assert unauthenticated.status_code == 401
    assert unauthorized_queue.status_code == 401
    assert phone_status.status_code == 200
    assert phone_status.json()["status"] == "ok"
    assert phone_queue.status_code == 200


def test_main_live_version_tracks_source_edits_and_disables_hud_cache(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import main

    frontend = tmp_path / "frontend"
    modules = tmp_path / "modules"
    frontend.mkdir()
    modules.mkdir()
    (tmp_path / "main.py").write_text("version = 1", encoding="utf-8")
    (frontend / "index.html").write_text("<h1>one</h1>", encoding="utf-8")
    (modules / "automation.py").write_text("version = 1", encoding="utf-8")
    monkeypatch.setattr(main, "BASE_DIR", tmp_path)

    with TestClient(main.app) as client:
        first_version = client.get("/api/version").json()["version"]
        hud = client.get("/")
        (frontend / "index.html").write_text("<h1>two</h1>", encoding="utf-8")
        second_version = client.get("/api/version").json()["version"]

    assert first_version != second_version
    assert hud.headers["cache-control"] == "no-store, no-cache, must-revalidate"


def test_main_finds_connected_adb_devices_and_sets_reverse_port(monkeypatch):
    import main

    commands = []
    monkeypatch.setattr(main, "_adb_executable", lambda: "adb.exe")

    def fake_run(command, **kwargs):
        commands.append(command)
        if command[-1] == "devices":
            return SimpleNamespace(
                returncode=0,
                stdout="List of devices attached\nusb-serial\tdevice\nusb-offline\toffline\n",
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(main.subprocess, "run", fake_run)

    assert main._connected_adb_devices() == ["usb-serial"]
    assert main._reverse_adb_port("usb-serial") is True
    assert commands[-1] == [
        "adb.exe", "-s", "usb-serial", "reverse", "tcp:8000", "tcp:8000"
    ]


def test_main_mode_endpoint_accepts_hybrid_as_auto(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    with TestClient(main.app) as client:
        response = client.post("/api/mode", json={"mode": "hybrid"})

    assert response.status_code == 200
    assert response.json() == {"ai_mode": "auto"}


def test_phone_bridge_generates_and_persists_a_strong_token(monkeypatch, tmp_path):
    import main

    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    monkeypatch.setattr(main.settings, "phone_bridge_token", "")

    token = main._ensure_phone_bridge_token()

    assert len(token) >= 32
    assert (tmp_path / "phone_bridge_token").read_text(encoding="utf-8") == token


@pytest.mark.parametrize(
    ("command", "contact", "message"),
    [
        (
            "open whatsapp and search yashash and text him to come minecraft",
            "Yashas",
            "come minecraft",
        ),
        ("send sandya on whatsapp to come minecraft", "Sandhya", "come minecraft"),
        ("whatsapp Yashas come minecraft", "Yashas", "come minecraft"),
        ("bro text yashash come minecraft", "Yashas", "come minecraft"),
        ("whatsapp sandya tell her im coming", "Sandhya", "im coming"),
        ("send msg to yasas on wp saying join fast", "Yashas", "join fast"),
    ],
)
@pytest.mark.parametrize("mode", ["auto", "online", "offline"])
def test_main_chat_sends_whatsapp_directly_in_all_modes(
    monkeypatch,
    tmp_path,
    command,
    contact,
    message,
    mode,
):
    from fastapi.testclient import TestClient
    import main

    events = []
    clipboard = ModuleType("pyperclip")
    clipboard.copy = lambda text: events.append(("copy", text))
    gui = ModuleType("pyautogui")
    gui.hotkey = lambda *keys: events.append(("hotkey", *keys))
    gui.press = lambda key: events.append(("press", key))
    window_tools = ModuleType("pygetwindow")
    window_tools.getActiveWindowTitle = lambda: "WhatsApp"

    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    (tmp_path / "contacts.json").write_text(
        json.dumps(
            [
                {"name": "Yashas", "aliases": ["yashash", "yasas", "yash"], "phone": ""},
                {"name": "Sandhya", "aliases": ["sandya", "sandia"], "phone": ""},
            ]
        ),
        encoding="utf-8",
    )
    _install_fake_whatsapp_uia(monkeypatch, events)
    monkeypatch.setitem(sys.modules, "pyperclip", clipboard)
    monkeypatch.setitem(sys.modules, "pyautogui", gui)
    monkeypatch.setitem(sys.modules, "pygetwindow", window_tools)
    monkeypatch.setattr(
        computer_automation.os,
        "startfile",
        lambda uri: events.append(("start", uri)),
        raising=False,
    )
    monkeypatch.setattr(
        computer_automation.time,
        "sleep",
        lambda duration: events.append(("sleep", duration)),
    )
    monkeypatch.setattr(main.settings, "ai_mode", mode)

    async def unexpected_provider_probe():
        raise AssertionError("WhatsApp commands must be routed before provider selection.")

    async def unexpected_confirmation(*args, **kwargs):
        raise AssertionError("WhatsApp sends must not require another confirmation.")

    monkeypatch.setattr(main.ai_eng, "is_wifi_online", unexpected_provider_probe)
    monkeypatch.setattr(main.comp_auto.security, "authorize", unexpected_confirmation)

    with TestClient(main.app) as client:
        response = client.post("/api/chat", json={"message": command})

    assert response.status_code == 200
    assert response.json()["reply"] == f"Sent WhatsApp message to {contact}: {message}, Sir."
    assert response.json()["tools_used"] == ["send_whatsapp_message"]
    assert events == [
        ("start", "whatsapp:"),
        ("sleep", 2.0),
        ("uia_click", "Edit", "Search"),
        ("uia_set", "Search", ""),
        ("uia_set", "Search", contact),
        ("sleep", 1.5),
        ("uia_click", "ListItem", contact),
        ("sleep", 0.7),
        ("uia_click", "Edit", "Message"),
        ("copy", message),
        ("hotkey", "ctrl", "v"),
        ("sleep", 0.3),
        ("press", "enter"),
    ]


@pytest.mark.parametrize(
    ("command", "expected_url", "expected_browser", "expected_targets"),
    [
        (
            "open brave and search flask tutorial",
            "https://www.google.com/search?q=flask+tutorial",
            "brave",
            ["Brave", None],
        ),
        (
            "open chrome then search playwright python",
            "https://www.google.com/search?q=playwright+python",
            "chrome",
            ["Chrome", None],
        ),
        (
            "search minecraft builds on youtube",
            "https://www.youtube.com/results?search_query=minecraft+builds",
            "chrome",
            [None],
        ),
        (
            "search pywinauto on github",
            "https://github.com/search?q=pywinauto",
            "chrome",
            [None],
        ),
        (
            "play lo-fi beats on youtube",
            "https://www.youtube.com/results?search_query=lo-fi+beats",
            "chrome",
            [None],
        ),
        (
            "open utube",
            "https://www.youtube.com",
            "chrome",
            [None],
        ),
        (
            "open youtube in brave",
            "https://www.youtube.com",
            "brave",
            [None],
        ),
        (
            "open youtube in chorme",
            "https://www.youtube.com",
            "chrome",
            [None],
        ),
        (
            "search lo-fi beats on utube",
            "https://www.youtube.com/results?search_query=lo-fi+beats",
            "chrome",
            [None],
        ),
    ],
)
@pytest.mark.asyncio
async def test_browser_commands_build_direct_urls_and_preserve_step_order(
    monkeypatch,
    tmp_path,
    command,
    expected_url,
    expected_browser,
    expected_targets,
):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    monkeypatch.setattr(computer_automation.settings, "preferred_browser", "chrome")
    events = []
    automation = computer_automation.ComputerAutomation(SimpleNamespace())

    async def open_application(target):
        events.append(("app", target))
        return ActionResult(success=True, message=f"Opened {target}.")

    async def open_website(url, browser=None):
        events.append(("url", url, browser))
        return ActionResult(success=True, message=f"Opened {url}.")

    monkeypatch.setattr(automation, "open_application", open_application)
    monkeypatch.setattr(automation, "open_website", open_website)

    direct = await automation.execute_command(command)

    assert direct is not None
    _, result = direct
    assert result.success is True
    assert [event[1] for event in events if event[0] == "app"] == [
        target for target in expected_targets if target is not None
    ]
    assert [event for event in events if event[0] == "url"] == [
        ("url", expected_url, expected_browser)
    ]
    if expected_targets[0] is not None:
        assert events[0] == ("app", expected_targets[0])


@pytest.mark.asyncio
async def test_ring_pc_command_routes_to_local_alert(monkeypatch):
    automation = computer_automation.ComputerAutomation(SimpleNamespace())
    calls = []

    def ring_computer():
        calls.append("ring")
        return ActionResult(success=True, message="Playing an alert on this computer.")

    monkeypatch.setattr(automation, "ring_computer", ring_computer)
    direct = await automation.execute_command("ring PC")

    assert direct is not None
    assert direct[0] == ["ring_computer"]
    assert direct[1].success is True
    assert calls == ["ring"]


@pytest.mark.asyncio
@pytest.mark.parametrize("browser", ["brave", "chrome"])
async def test_open_website_uses_the_requested_browser_executable(monkeypatch, browser):
    events = []

    class FakeSecurity:
        async def authorize(self, **kwargs):
            return True

    automation = computer_automation.ComputerAutomation(FakeSecurity())
    monkeypatch.setattr(
        computer_automation.subprocess,
        "Popen",
        lambda args, shell: events.append((args, shell)),
    )
    monkeypatch.setattr(automation, "verify_foreground_window", lambda expected_title, timeout=4.0: True)

    result = await automation.open_website("https://youtube.com", browser=browser)

    assert result.success is True
    assert events == [
        (
            [
                computer_automation.settings.allowed_apps[browser][0],
                "https://youtube.com",
            ],
            False,
        )
    ]


@pytest.mark.asyncio
async def test_multi_step_system_controls_execute_in_order(monkeypatch, tmp_path):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    events = []
    automation = computer_automation.ComputerAutomation(SimpleNamespace())

    async def brightness(value):
        events.append(("brightness", value))
        return ActionResult(success=True, message=f"Brightness set to {value}.")

    async def mute(value):
        events.append(("mute", value))
        return ActionResult(success=True, message=f"Muted: {value}.")

    monkeypatch.setattr(automation, "set_display_brightness", brightness)
    monkeypatch.setattr(automation, "set_volume_mute", mute)

    direct = await automation.execute_command("set brightness to 70 and mute volume")

    assert direct is not None
    assert direct[0] == ["set_display_brightness", "set_volume_mute"]
    assert direct[1].success is True
    assert events == [("brightness", 70), ("mute", True)]


@pytest.mark.asyncio
async def test_browser_context_is_applied_at_each_chain_step(monkeypatch, tmp_path):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    events = []
    automation = computer_automation.ComputerAutomation(SimpleNamespace())

    async def open_application(target):
        events.append(("app", target))
        return ActionResult(success=True, message=target)

    async def open_website(url, browser=None):
        events.append(("web", url, browser))
        return ActionResult(success=True, message=url)

    monkeypatch.setattr(automation, "open_application", open_application)
    monkeypatch.setattr(automation, "open_website", open_website)

    direct = await automation.execute_command(
        "open brave then search flask tutorial then open chrome then search playwright"
    )

    assert direct is not None
    assert direct[1].success is True
    assert events == [
        ("app", "Brave"),
        ("web", "https://www.google.com/search?q=flask+tutorial", "brave"),
        ("app", "Chrome"),
        ("web", "https://www.google.com/search?q=playwright", "chrome"),
    ]


@pytest.mark.asyncio
async def test_app_launch_aborts_when_foreground_verification_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(computer_automation.settings, "data_dir", tmp_path)
    events = []

    class FakeSecurity:
        async def authorize(self, **kwargs):
            return True

    automation = computer_automation.ComputerAutomation(FakeSecurity())
    monkeypatch.setattr(
        computer_automation.subprocess,
        "Popen",
        lambda args, shell: events.append((args, shell)),
    )
    monkeypatch.setattr(automation, "verify_foreground_window", lambda expected_title, timeout=4.0: False)

    result = await automation.open_application("brve")

    assert events
    assert result.success is False
    assert result.message == "Aborted: Brave did not focus in time, Sir."
    assert result.error == "FOREGROUND_FOCUS_TIMEOUT"


@pytest.mark.parametrize("online", [True, False])
def test_headless_phone_bridge_health_and_command_routes(monkeypatch, online):
    from fastapi.testclient import TestClient

    test_token = "t" * 32
    monkeypatch.setattr(headless_wing.settings, "phone_bridge_token", test_token)
    spoken = []
    routed_paths = []

    async def reachable():
        return online

    class FakeBrain:
        async def chat(self, command):
            routed_paths.append(("online", command))
            return {
                "reply": "online reply",
                "brain": "GROQ (ONLINE)",
                "turn_language": "english",
            }

        def _detect_turn_language(self, command):
            return "english"

    async def fake_offline_reply(client, command, monitor, automation, language):
        routed_paths.append(("offline", command))
        return "offline reply"

    async def fake_speak(text, language, online=True):
        spoken.append((text, language, online))

    monkeypatch.setattr(headless_wing, "is_groq_reachable", reachable)
    monkeypatch.setattr(headless_wing, "_offline_reply", fake_offline_reply)
    monkeypatch.setattr(headless_wing, "speak_aloud", fake_speak)

    app = create_phone_bridge_app(FakeBrain(), object(), object())
    headers = {"Authorization": f"Bearer {test_token}"}
    with TestClient(app) as client:
        health = client.get("/health")
        phone = client.post(
            "/api/phone/command",
            json={"message": "What is the time?"},
            headers=headers,
        )
        chat = client.post(
            "/api/chat",
            json={"message": "What is the time?"},
            headers=headers,
        )

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    expected_reply = "online reply" if online else "offline reply"
    assert phone.status_code == 200
    assert phone.json() == {"reply": expected_reply}
    assert chat.status_code == 200
    assert chat.json() == {"reply": expected_reply}
    expected_path = "online" if online else "offline"
    assert routed_paths == [(expected_path, "What is the time?")] * 2
    assert spoken == [(expected_reply, "english", online)]


@pytest.mark.parametrize("token", ["", "too-short"])
def test_headless_phone_bridge_rejects_commands_without_strong_token(monkeypatch, token):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(headless_wing.settings, "phone_bridge_token", token)
    app = create_phone_bridge_app(None, None, None)
    with TestClient(app) as client:
        response = client.post("/api/phone/command", json={"message": "What is the time?"})

    assert response.status_code == 503


def test_phone_bridge_action_queue_roundtrip(monkeypatch, tmp_path):
    from plugins import phone_bridge

    monkeypatch.setattr(phone_bridge, "PHONE_QUEUE_FILE", tmp_path / "phone_actions.json")
    assert phone_bridge.pop_phone_action() is None

    action = phone_bridge._queue_phone_action("open_app", "YouTube")
    assert phone_bridge.pop_phone_action() == action
    assert phone_bridge.pop_phone_action() is None


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("ff", "Free Fire"),
        ("free fire", "Free Fire"),
        ("freefire", "Free Fire"),
        ("ff max", "Free Fire MAX"),
    ],
)
def test_phone_bridge_canonicalizes_free_fire_aliases(monkeypatch, tmp_path, alias, expected):
    from plugins import phone_bridge

    monkeypatch.setattr(phone_bridge, "PHONE_QUEUE_FILE", tmp_path / "phone_actions.json")
    action = phone_bridge._queue_phone_action("open_app", alias)

    assert action["target"] == expected


@pytest.mark.asyncio
async def test_voice_engine_uses_local_transcription_without_groq(monkeypatch):
    from config import settings
    from modules.voice_engine import VoiceEngine

    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(
        VoiceEngine,
        "_transcribe_local",
        lambda _cls, _audio, _filename: "Open Calculator",
    )
    result = await VoiceEngine().transcribe(b"x" * 500)

    assert result.success is True
    assert result.data["text"] == "Open Calculator"


def test_native_voice_endpoints_are_loopback_only_and_expose_results(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    class FakeVoiceListener:
        def set_enabled(self, enabled):
            return {"enabled": enabled, "error": None}

        def pop_result(self):
            return {
                "enabled": True,
                "result": {"success": True, "text": "Open Calculator"},
                "error": None,
            }

    monkeypatch.setattr(main, "voice_listener", FakeVoiceListener())
    with TestClient(main.app, client=("127.0.0.1", 50000)) as client:
        enabled = client.post("/api/voice/toggle", json={"enabled": True})
        result = client.get("/api/voice/listen")
    with TestClient(main.app, client=("192.168.1.25", 50000)) as remote_client:
        remote = remote_client.post("/api/voice/toggle", json={"enabled": True})

    assert enabled.json() == {"enabled": True, "error": None}
    assert result.json()["result"]["text"] == "Open Calculator"
    assert remote.status_code == 403


def test_phone_pending_action_requires_auth_and_records_result(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import main

    token = "p" * 32
    action = {
        "action_id": "test-action",
        "action": "open_app",
        "target": "YouTube",
        "extra": "",
    }
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    monkeypatch.setattr(main.settings, "phone_bridge_token", token)
    (tmp_path / "phone_actions.json").write_text(json.dumps([action]), encoding="utf-8")

    with TestClient(main.app) as client:
        unauthorized = client.get("/api/phone/pending")
        pending = client.get(
            "/api/phone/pending",
            headers={"Authorization": f"Bearer {token}"},
        )
        recorded = client.post(
            "/api/phone/result",
            json={"action_id": "test-action", "success": True, "result": "Opened YouTube."},
            headers={"Authorization": f"Bearer {token}"},
        )
        empty = client.get(
            "/api/phone/pending",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert unauthorized.status_code == 401
    assert pending.json() == {"has_action": True, "action": action}
    assert recorded.json() == {"status": "recorded", "action_id": "test-action"}
    assert empty.json() == {"has_action": False, "action": None}


@pytest.mark.asyncio
async def test_phone_target_command_queues_without_provider(monkeypatch, tmp_path):
    from modules.ai_engine import AIEngine
    from plugins import phone_bridge

    monkeypatch.setattr(phone_bridge, "PHONE_QUEUE_FILE", tmp_path / "phone_actions.json")
    engine = AIEngine(None, None, None, None, None, object())

    async def unexpected_provider_probe():
        raise AssertionError("Phone-targeted allowlisted commands should not call an LLM.")

    monkeypatch.setattr(engine, "is_wifi_online", unexpected_provider_probe)
    result = await engine.chat("open camera on phone")

    assert result["tools_used"] == ["control_android_phone"]
    assert result["brain"] == "PHONE QUEUE"
    assert phone_bridge.get_pending_phone_action()["action"] == "open_camera"
