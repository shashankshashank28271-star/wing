from datetime import datetime
import os
import sqlite3
from typing import Any
import httpx
from config import settings


class MemoryManager:
    def __init__(self) -> None:
        self.db_path = settings.db_path
        self.sb_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
        self.sb_key = os.getenv("SUPABASE_KEY", "").strip()
        self.use_cloud = bool(self.sb_url and self.sb_key and not self.sb_url.startswith("PASTE_"))
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_db()

    def _headers(self) -> dict[str, str]:
        return {
            "apikey": self.sb_key,
            "Authorization": f"Bearer {self.sb_key}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        }

    def _init_db(self) -> None:
        self.conn.execute("CREATE TABLE IF NOT EXISTS memories (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, category TEXT NOT NULL, due_at TEXT, completed INTEGER DEFAULT 0, created_at TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL)")
        self.conn.commit()

    def set_memory(self, key: str, value: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        clean_key = key.strip().lower()
        self.conn.execute(
            "INSERT INTO memories (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (clean_key, value.strip(), now),
        )
        self.conn.commit()
        if self.use_cloud:
            try:
                httpx.post(
                    f"{self.sb_url}/rest/v1/wing_memory",
                    headers=self._headers(),
                    json={"key": clean_key, "value": value.strip(), "updated_at": now},
                    timeout=4.0,
                )
            except Exception:
                pass

    def get_all_memories(self) -> list[dict[str, str]]:
        if self.use_cloud:
            try:
                r = httpx.get(
                    f"{self.sb_url}/rest/v1/wing_memory?select=key,value,updated_at&order=updated_at.desc",
                    headers=self._headers(),
                    timeout=4.0,
                )
                if r.status_code == 200:
                    return r.json()
            except Exception:
                pass
        rows = self.conn.execute("SELECT key, value, updated_at FROM memories ORDER BY updated_at DESC").fetchall()
        return [{"key": r[0], "value": r[1], "updated_at": r[2]} for r in rows]

    def delete_memory(self, key: str) -> bool:
        clean_key = key.strip().lower()
        cur = self.conn.execute("DELETE FROM memories WHERE key = ?", (clean_key,))
        self.conn.commit()
        deleted = cur.rowcount > 0
        if self.use_cloud:
            try:
                httpx.delete(f"{self.sb_url}/rest/v1/wing_memory?key=eq.{clean_key}", headers=self._headers(), timeout=4.0)
            except Exception:
                pass
        return deleted

    def add_audit_log(self, action: str, status: str, detail: str, risk_level: str = "LOW") -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(audit_logs)")}
        if "risk_level" in columns:
            self.conn.execute(
                "INSERT INTO audit_logs (timestamp, action, risk_level, status, detail) VALUES (?, ?, ?, ?, ?)",
                (ts, action, risk_level, status, detail),
            )
        else:
            self.conn.execute(
                "INSERT INTO audit_logs (timestamp, action, status, detail) VALUES (?, ?, ?, ?)",
                (ts, action, status, detail),
            )
        self.conn.commit()

    def get_recent_logs(self, limit: int = 25) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT timestamp, action, status, detail FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"timestamp": r[0], "action": r[1], "status": r[2], "detail": r[3]} for r in rows]
