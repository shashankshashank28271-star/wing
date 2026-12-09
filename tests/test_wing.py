import pytest
from core.schemas import RiskLevel
from core.security import SecurityManager
from modules.file_intelligence import FileIntelligence
from modules.memory_manager import MemoryManager
from modules.plugin_loader import load_all_plugins, run_plugin_tool
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor


def test_system_telemetry():
    mon = SystemMonitor()
    data = mon.get_telemetry()
    assert "cpu_percent" in data
    assert data["ram_total_gb"] > 0
    assert isinstance(data["top_processes"], list)


def test_security_sandbox_and_allowlist():
    sec = SecurityManager()
    assert sec.is_command_allowed("git status") is True
    assert sec.is_command_allowed("rm -rf /") is False

    safe_path = sec.validate_workspace_path("notes/plan.md")
    assert "workspace" in str(safe_path)

    with pytest.raises(PermissionError):
        sec.validate_workspace_path("../../outside_secret.txt")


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
