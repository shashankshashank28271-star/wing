import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass
class Settings:
    assistant_name: str = os.getenv("ASSISTANT_NAME", "WING")
    user_name: str = os.getenv("USER_NAME", "Shashank")
    ai_mode: str = os.getenv("AI_MODE", "auto").lower()
    language: str = os.getenv("LANGUAGE", "auto")
    preferred_browser: str = os.getenv("PREFERRED_BROWSER", "brave")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    phone_bridge_token: str = os.getenv("PHONE_BRIDGE_TOKEN", "")
    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    groq_fallback_model: str = os.getenv("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
    wake_words: list[str] = field(default_factory=lambda: [w.strip() for w in os.getenv("WAKE_WORDS", "hey wing,wing,hay wing,hey win,hey ving").split(",") if w.strip()])
    default_voice: str = os.getenv("DEFAULT_VOICE", "en-GB-RyanNeural")
    host: str = os.getenv("HOST", "0.0.0.0")
    port: int = int(os.getenv("PORT", "8000"))
    require_confirmation: bool = os.getenv("REQUIRE_CONFIRMATION", "false").lower() in ("true", "1", "yes")
    data_dir: Path = BASE_DIR / "data"
    workspace_dir: Path = BASE_DIR / "data" / "workspace"
    docs_dir: Path = BASE_DIR / "data" / "documents"
    screenshots_dir: Path = BASE_DIR / "data" / "screenshots"
    db_path: Path = BASE_DIR / "data" / "wing.db"
    allowed_apps: dict[str, list[str]] = field(default_factory=lambda: {
        "notepad": ["notepad.exe"],
        "calculator": ["calc.exe"],
        "browser": [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "brave", "chrome", "msedge",
        ],
        "brave": [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            "brave",
        ],
        "chrome": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "chrome",
        ],
        "edge": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "msedge",
        ],
        "terminal": ["wt.exe", "powershell.exe", "cmd.exe"],
        "vscode": [
            r"C:\Users\ASUS\AppData\Local\Programs\Microsoft VS Code\Code.exe",
            "code", "Code.exe",
        ],
        "explorer": ["explorer.exe"],
    })
    allowed_commands: tuple[str, ...] = ("python --version", "git status", "ipconfig", "whoami", "hostname", "systeminfo")

    def ensure_directories(self) -> None:
        for path in (self.data_dir, self.workspace_dir, self.docs_dir, self.screenshots_dir):
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_directories()
