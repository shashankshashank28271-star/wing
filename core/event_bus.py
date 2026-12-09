import asyncio
from collections import defaultdict
from typing import Any, Awaitable, Callable
from fastapi import WebSocket
from core.schemas import WSMessage

EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventHandler]] = defaultdict(list)
        self._connections: set[WebSocket] = set()

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        self._subscribers[event_type].append(handler)

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        for handler in self._subscribers.get(event_type, []):
            asyncio.create_task(handler(payload))
        await self.broadcast(WSMessage(type=event_type, payload=payload))

    async def connect_ws(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect_ws(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, message: WSMessage) -> None:
        if not self._connections:
            return
        raw = message.model_dump_json()
        stale: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_text(raw)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect_ws(ws)


event_bus = EventBus()
