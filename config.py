import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass
class Settings:
    assistant_name: str = "WING"
    user_name: str = "Sir"
    ai_mode: str = os.getenv("AI_MODE", "auto").lower()
    language: str = "auto"
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str = "openai/gpt-oss-20b"
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
    wake_words: list[str] = field(default_factory=lambda: ["hey wing", "hay wing", "hey win", "hey ving", "wing"])
    default_voice: str = "en-GB-RyanNeural"
    host: str = os.getenv("HOST", "0.0.0.0")
    port: int = int(os.getenv("PORT", "8000"))
    require_confirmation: bool = False
    data_dir: Path = BASE_DIR / "data"
    workspace_dir: Path = BASE_DIR / "data" / "workspace"
    docs_dir: Path = BASE_DIR / "data" / "documents"
    screenshots_dir: Path = BASE_DIR / "data" / "screenshots"
    db_path: Path = BASE_DIR / "data" / "wing.db"
    allowed_apps: dict[str, list[str]] = field(default_factory=lambda: {
        "notepad": ["notepad.exe"],
        "calculator": ["calc.exe"],
        "browser": ["chrome", "brave", "msedge"],
        "brave": ["brave"],
        "chrome": ["chrome"],
        "terminal": ["cmd.exe", "wt.exe"],
        "vscode": ["code", "Code.exe"],
        "explorer": ["explorer.exe"],
    })
    allowed_commands: tuple[str, ...] = ("python --version", "git status", "ipconfig", "whoami", "hostname", "systeminfo")

    def ensure_directories(self) -> None:
        for path in (self.data_dir, self.workspace_dir, self.docs_dir, self.screenshots_dir):
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_directories()
