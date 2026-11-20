from datetime import datetime
from enum import Enum
from typing import Any, Optional
from pydantic import BaseModel, Field


class RiskLevel(str, Enum):
    SAFE = "SAFE"
    CONFIRM = "CONFIRM"
    BLOCKED = "BLOCKED"


class ActionResult(BaseModel):
    success: bool
    message: str
    data: Any = None
    error: Optional[str] = None


class WSMessage(BaseModel):
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())


class SecurityChallenge(BaseModel):
    request_id: str
    action: str
    description: str
    risk_level: RiskLevel
    parameters: dict[str, Any] = Field(default_factory=dict)
