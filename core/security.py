import asyncio
import uuid
from pathlib import Path
from typing import Any
from config import settings
from core.event_bus import event_bus
from core.schemas import RiskLevel, SecurityChallenge


class SecurityManager:
    def __init__(self, audit_callback=None) -> None:
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._audit_callback = audit_callback

    def log_audit(self, action: str, risk: RiskLevel, status: str, detail: str) -> None:
        if self._audit_callback:
            self._audit_callback(action, risk.value, status, detail)

    def validate_workspace_path(self, target_path: str) -> Path:
        base = settings.workspace_dir.resolve()
        candidate = (base / target_path).resolve() if not Path(target_path).is_absolute() else Path(target_path).resolve()
        if base not in candidate.parents and candidate != base:
            raise PermissionError(f"Access denied outside authorized workspace: {candidate}")
        return candidate

    def is_command_allowed(self, command: str) -> bool:
        normalized = " ".join(command.strip().lower().split())
        return normalized in {c.lower() for c in settings.allowed_commands}

    async def authorize(
        self,
        action: str,
        description: str,
        risk: RiskLevel,
        parameters: dict[str, Any],
        timeout: float = 45.0,
    ) -> bool:
        if risk == RiskLevel.BLOCKED:
            self.log_audit(action, risk, "BLOCKED", description)
            return False

        if risk == RiskLevel.SAFE or not settings.require_confirmation:
            self.log_audit(action, risk, "AUTO_APPROVED", description)
            return True

        req_id = str(uuid.uuid4())[:8]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending[req_id] = fut

        challenge = SecurityChallenge(
            request_id=req_id,
            action=action,
            description=description,
            risk_level=risk,
            parameters=parameters,
        )
        await event_bus.publish("SECURITY_PROMPT", challenge.model_dump())

        try:
            approved = await asyncio.wait_for(fut, timeout=timeout)
            status = "OPERATOR_APPROVED" if approved else "OPERATOR_DENIED"
            self.log_audit(action, risk, status, description)
            return approved
        except asyncio.TimeoutError:
            self.log_audit(action, risk, "TIMEOUT_DENIED", description)
            await event_bus.publish("SECURITY_EXPIRED", {"request_id": req_id})
            return False
        finally:
            self._pending.pop(req_id, None)

    def resolve_challenge(self, request_id: str, approved: bool) -> bool:
        fut = self._pending.get(request_id)
        if fut and not fut.done():
            fut.set_result(approved)
            return True
        return False
