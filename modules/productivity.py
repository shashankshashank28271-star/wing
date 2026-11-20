import asyncio
from datetime import datetime, timedelta
from typing import Any
from core.event_bus import event_bus
from core.schemas import ActionResult
from modules.memory_manager import MemoryManager


class ProductivityManager:
    def __init__(self, memory: MemoryManager) -> None:
        self.memory = memory
        self._active_timers: dict[str, asyncio.Task] = {}

    def add_task(self, title: str, due_at: str | None = None, category: str = "task") -> ActionResult:
        now = datetime.now().isoformat()
        cur = self.memory.conn.execute(
            "INSERT INTO tasks (title, category, due_at, completed, created_at) VALUES (?, ?, ?, 0, ?)",
            (title.strip(), category, due_at, now),
        )
        self.memory.conn.commit()
        return ActionResult(
            success=True,
            message=f"Added {category}: '{title}'",
            data={"id": cur.lastrowid, "title": title, "due_at": due_at},
        )

    def complete_task(self, task_id: int) -> ActionResult:
        cur = self.memory.conn.execute("UPDATE tasks SET completed = 1 WHERE id = ?", (task_id,))
        self.memory.conn.commit()
        return ActionResult(success=cur.rowcount > 0, message=f"Task #{task_id} marked complete.")

    def list_tasks(self) -> list[dict[str, Any]]:
        rows = self.memory.conn.execute(
            "SELECT id, title, category, due_at, completed FROM tasks ORDER BY completed ASC, id DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def add_note(self, title: str, content: str) -> ActionResult:
        now = datetime.now().isoformat()
        self.memory.conn.execute(
            "INSERT INTO notes (title, content, created_at) VALUES (?, ?, ?)",
            (title.strip(), content.strip(), now),
        )
        self.memory.conn.commit()
        return ActionResult(success=True, message=f"Saved note '{title}'.")

    def list_notes(self) -> list[dict[str, Any]]:
        rows = self.memory.conn.execute("SELECT id, title, content, created_at FROM notes ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]

    async def start_timer(self, label: str, seconds: int) -> ActionResult:
        seconds = max(1, min(seconds, 86400))
        end_time = (datetime.now() + timedelta(seconds=seconds)).strftime("%H:%M:%S")

        async def _countdown() -> None:
            await asyncio.sleep(seconds)
            self._active_timers.pop(label, None)
            await event_bus.publish(
                "TIMER_ALERT",
                {"label": label, "message": f"Sir, timer '{label}' has completed."},
            )

        if label in self._active_timers:
            self._active_timers[label].cancel()
        self._active_timers[label] = asyncio.create_task(_countdown())
        return ActionResult(
            success=True,
            message=f"Timer '{label}' set for {seconds}s (completes at {end_time}).",
            data={"label": label, "seconds": seconds, "ends_at": end_time},
        )

    def get_summary(self) -> dict[str, Any]:
        tasks = self.list_tasks()
        pending = [t for t in tasks if not t["completed"]]
        completed = [t for t in tasks if t["completed"]]
        return {
            "pending_count": len(pending),
            "completed_count": len(completed),
            "pending_tasks": pending[:10],
            "active_timers": list(self._active_timers.keys()),
            "notes_count": len(self.list_notes()),
        }
