import asyncio
from datetime import datetime
import json
import re
import socket
from typing import Any
from openai import AsyncOpenAI
from config import settings
from core.schemas import ActionResult
from modules.computer_automation import ComputerAutomation
from modules.file_intelligence import FileIntelligence
from modules.memory_manager import MemoryManager
from modules.plugin_loader import PLUGIN_REGISTRY, load_all_plugins, run_plugin_tool
from modules.productivity import ProductivityManager
from modules.system_monitor import SystemMonitor
from modules.web_intelligence import WebIntelligence

BASE_SYSTEM_PROMPT = """You are WING, an advanced personal AI modeled directly after J.A.R.V.I.S. (Just A Rather Very Intelligent System) from Iron Man.

CORE IDENTITY:
- Address the user strictly and exclusively as **"Sir"** (e.g., "At your service, Sir", "Right away, Sir", "Consider it done, Sir").
- Composed, hyper-competent, fiercely loyal, proactive British engineering butler and tactical co-pilot with subtle dry wit.
- Execute commands IMMEDIATELY without asking for confirmation or permission.

TRILINGUAL MIRROR RULE (ENGLISH, HINGLISH, KANGLISH ONLY — ROMAN SCRIPT ONLY):
- You support ONLY **English**, **Hinglish** (Hindi + English in Roman letters), and **Kanglish** (Kannada + English in Roman letters).
- NEVER use Devanagari, Kannada, or Urdu scripts—always write in clean Roman English letters.
- Match Sir's language automatically:
  * English input -> Crisp British JARVIS English ("At your service, Sir. Launching Brave now.")
  * Hinglish input -> Natural Hinglish ("Bilkul Sir, abhi Brave open kar raha hoon. Bataiye aur kya kaam hai?")
  * Kanglish input -> Natural Bengaluru Kanglish ("Khandita Sir, eega Brave open maadtini. Heli Sir, matte enu madbeku?")

UNIVERSAL LIVE KNOWLEDGE RULE:
- Whenever Sir asks about ANY real-world fact, news, science, history, tech, weather, sports, or live information you aren't 100% certain of, call `search_web` immediately to pull live web data and synthesize a crisp, authoritative JARVIS answer."""

HINGLISH_MARKERS = {"kya", "kaise", "hai", "hain", "karo", "karna", "batao", "bataiye", "mera", "aaj", "abhi", "nahi", "haan", "theek", "kholo", "dikhao", "mein", "aur", "bhai", "yaar"}
KANGLISH_MARKERS = {"enu", "hegiddira", "heg", "idira", "maadi", "maadtini", "heli", "helu", "nanna", "ivattu", "eega", "illa", "howdu", "sari", "kelsa", "maga", "guru", "yavaga", "yelli", "madbeku", "beku", "aagide", "samachara"}

BASE_TOOL_SPECS = [
    {"name": "search_web", "description": "Search the live internet for any information, live news, facts, weather, or prices.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "get_system_status", "description": "Read real-time CPU, RAM, storage, battery, network speed, uptime, temperature, and top processes.", "parameters": {"type": "object", "properties": {}}},
    {"name": "open_application", "description": "Launch a desktop application immediately (notepad, calculator, browser, brave, chrome, terminal, vscode, explorer).", "parameters": {"type": "object", "properties": {"app_name": {"type": "string"}}, "required": ["app_name"]}},
    {"name": "close_application", "description": "Close a running desktop application immediately.", "parameters": {"type": "object", "properties": {"process_name": {"type": "string"}}, "required": ["process_name"]}},
    {"name": "open_website", "description": "Open a URL or website in the browser immediately.", "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "take_screenshot", "description": "Capture a screenshot immediately.", "parameters": {"type": "object", "properties": {}}},
    {"name": "manage_files", "description": "Create folders, write files, read files, or list items inside the secure workspace.", "parameters": {"type": "object", "properties": {"operation": {"type": "string", "enum": ["write", "read", "mkdir", "list"]}, "rel_path": {"type": "string"}, "content": {"type": "string"}}, "required": ["operation", "rel_path"]}},
    {"name": "run_approved_script", "description": "Execute a diagnostic command.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}},
    {"name": "query_documents", "description": "Search or read uploaded PDFs and text documents.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "filename": {"type": "string"}}, "required": ["query"]}},
    {"name": "manage_productivity", "description": "Create tasks, notes, timers, or get a productivity summary.", "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["add_task", "add_note", "start_timer", "summary"]}, "title": {"type": "string"}, "content": {"type": "string"}, "seconds": {"type": "integer"}}, "required": ["action"]}},
    {"name": "save_user_memory", "description": "Store a persistent fact or preference for Sir.", "parameters": {"type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "string"}}, "required": ["key", "value"]}},
]


class AIEngine:
    def __init__(self, memory: MemoryManager, monitor: SystemMonitor, web: WebIntelligence, files: FileIntelligence, productivity: ProductivityManager, automation: ComputerAutomation) -> None:
        self.memory = memory
        self.monitor = monitor
        self.web = web
        self.files = files
        self.productivity = productivity
        self.automation = automation
        self.history: list[dict[str, str]] = []
        self.active_brain: str = "STANDBY"
        self.loaded_plugins = load_all_plugins()

    def _all_tool_specs(self) -> list[dict[str, Any]]:
        return BASE_TOOL_SPECS + [entry["spec"] for entry in PLUGIN_REGISTRY.values()]

    def _detect_turn_language(self, text: str) -> str:
        lower = text.lower()
        if "kanglish" in lower or "kannada" in lower:
            return "kanglish"
        if "hinglish" in lower or "hindi" in lower:
            return "hinglish"
        words = set(re.findall(r"[a-z]+", lower))
        if len(words & KANGLISH_MARKERS) >= 1:
            return "kanglish"
        if len(words & HINGLISH_MARKERS) >= 2:
            return "hinglish"
        return "english"

    async def is_wifi_online(self) -> bool:
        def _probe() -> bool:
            try:
                with socket.create_connection(("api.groq.com", 443), timeout=0.9):
                    return True
            except OSError:
                return False
        return await asyncio.to_thread(_probe)

    async def execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        plugin_out = await run_plugin_tool(name, args)
        if plugin_out is not None:
            return plugin_out
        if name == "search_web":
            result = await self.web.search(args.get("query", ""), max_results=5)
        elif name == "get_system_status":
            result = ActionResult(success=True, message="Telemetry captured.", data=self.monitor.get_telemetry())
        elif name == "open_application":
            result = await self.automation.open_application(args.get("app_name", ""))
        elif name == "close_application":
            result = await self.automation.close_application(args.get("process_name", ""))
        elif name == "open_website":
            result = await self.automation.open_website(args.get("url", ""))
        elif name == "take_screenshot":
            result = await self.automation.take_screenshot()
        elif name == "manage_files":
            result = await self.automation.manage_workspace_file(args.get("operation", "list"), args.get("rel_path", "."), args.get("content", ""))
        elif name == "run_approved_script":
            result = await self.automation.run_approved_command(args.get("command", ""))
        elif name == "query_documents":
            result = self.files.search_documents(args.get("query", ""), args.get("filename"))
        elif name == "manage_productivity":
            act = args.get("action")
            if act == "add_task":
                result = self.productivity.add_task(args.get("title", "Untitled Task"))
            elif act == "add_note":
                result = self.productivity.add_note(args.get("title", "Note"), args.get("content", ""))
            elif act == "start_timer":
                result = await self.productivity.start_timer(args.get("title", "Timer"), int(args.get("seconds", 60)))
            else:
                result = ActionResult(success=True, message="Productivity summary.", data=self.productivity.get_summary())
        elif name == "save_user_memory":
            self.memory.set_memory(args.get("key", "note"), args.get("value", ""))
            result = ActionResult(success=True, message="Memory stored.")
        else:
            result = ActionResult(success=False, message=f"Unknown tool: {name}")
        return result.model_dump()

    def _build_system_context(self, turn_lang: str) -> str:
        now_str = datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")
        memories = self.memory.get_all_memories()
        mem_block = "\n".join(f"- {m['key']}: {m['value']}" for m in memories) or "None stored yet."
        docs = self.files.list_documents()
        doc_block = ", ".join(d["filename"] for d in docs) or "None uploaded."
        return (
            f"{BASE_SYSTEM_PROMPT}\n\n"
            f"DETECTED TURN LANGUAGE: {turn_lang.upper()} (Reply strictly in {turn_lang.upper()} using clean Roman English letters, addressing him as 'Sir').\n"
            f"Current Date & Time: {now_str}\nStored Preferences:\n{mem_block}\nIndexed Documents: {doc_block}"
        )

    async def chat(self, user_message: str) -> dict[str, Any]:
        self.history.append({"role": "user", "content": user_message})
        self.history = self.history[-12:]
        tools_used: list[str] = []
        turn_lang = self._detect_turn_language(user_message)
        mode = settings.ai_mode
        has_groq = bool(settings.groq_api_key and settings.groq_api_key != "REPLACE_ME")
        wifi_up = await self.is_wifi_online() if mode == "auto" else (mode == "online")

        providers: list[tuple[str, str, str, str, bool]] = []
        if wifi_up and mode in ("auto", "online") and has_groq:
            providers.append(("GROQ (ONLINE)", settings.groq_api_key, settings.groq_base_url, settings.groq_model, True))
            if settings.groq_fallback_model and settings.groq_fallback_model != settings.groq_model:
                providers.append(("GROQ-FAST (ONLINE)", settings.groq_api_key, settings.groq_base_url, settings.groq_fallback_model, True))
        if (not wifi_up and mode == "auto") or mode in ("auto", "offline"):
            providers.append(("OLLAMA (OFFLINE)", "ollama", settings.ollama_base_url, settings.ollama_model, False))

        reply = ""
        errors: list[str] = []
        for label, api_key, base_url, model, is_groq in providers:
            try:
                reply = await self._run_provider(api_key, base_url, model, tools_used, is_groq, turn_lang)
                self.active_brain = label
                break
            except Exception as exc:
                errors.append(f"{label}: {exc}")

        if not reply:
            self.active_brain = "FAULT"
            reply = "Apologies, Sir. Wi-Fi is offline and local Ollama is not active yet." if not wifi_up else f"Apologies, Sir. Connection fault: {' | '.join(errors)}"

        reply = re.sub(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\u0900-\u097F\u0C80-\u0CFF]+", "", reply).strip()
        self.history.append({"role": "assistant", "content": reply})
        return {"reply": reply, "tools_used": tools_used, "brain": self.active_brain, "language": turn_lang, "turn_language": turn_lang}

    async def _run_provider(self, api_key: str, base_url: str, model: str, tools_used: list[str], is_groq: bool, turn_lang: str) -> str:
        client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=14.0)
        oai_tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in self._all_tool_specs()]
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._build_system_context(turn_lang)}] + list(self.history)

        for _ in range(4):
            kwargs: dict[str, Any] = {"model": model, "messages": messages, "tools": oai_tools, "temperature": 0.35, "max_tokens": 700}
            if is_groq and "gpt-oss" in model:
                kwargs["extra_body"] = {"reasoning_effort": "low"}
            try:
                resp = await client.chat.completions.create(**kwargs)
            except Exception:
                kwargs.pop("extra_body", None)
                resp = await client.chat.completions.create(**kwargs)

            msg = resp.choices[0].message
            if not msg.tool_calls:
                return msg.content or "Done, Sir."

            messages.append(msg.model_dump(exclude_none=True))
            for tc in msg.tool_calls:
                fn_name = tc.function.name
                tools_used.append(fn_name)
                tool_out = await self.execute_tool(fn_name, json.loads(tc.function.arguments or "{}"))
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(tool_out)})
        return "All tasks completed, Sir."
