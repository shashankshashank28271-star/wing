from datetime import datetime
import subprocess
from modules.plugin_loader import wing_tool
from core.schemas import ActionResult


@wing_tool(
    name="get_current_datetime",
    description="Get the exact current local date, day of the week, and time.",
)
def get_current_datetime() -> dict[str, str]:
    now = datetime.now()
    return {
        "date": now.strftime("%Y-%m-%d"),
        "day": now.strftime("%A"),
        "time": now.strftime("%I:%M:%S %p"),
    }


@wing_tool(
    name="control_laptop_power",
    description="Control laptop power state: lock screen, put laptop to sleep, restart, or shut down.",
    parameters={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["lock", "sleep", "restart", "shutdown", "cancel_shutdown"],
                "description": "Power action to perform on the laptop",
            }
        },
        "required": ["action"],
    },
)
def control_laptop_power(action: str) -> dict:
    act = action.strip().lower()
    if act == "lock":
        subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
        return ActionResult(success=True, message="Laptop locked, Sir.").model_dump()
    elif act == "sleep":
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        return ActionResult(success=True, message="Entering low-power sleep mode, Sir.").model_dump()
    elif act == "restart":
        subprocess.Popen(["shutdown", "/r", "/t", "10", "/c", "WING: System restart initiated by Sir Shashank"])
        return ActionResult(success=True, message="System restart scheduled in 10 seconds, Sir.").model_dump()
    elif act == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "10", "/c", "WING: System shutdown initiated by Sir Shashank"])
        return ActionResult(success=True, message="System shutdown scheduled in 10 seconds, Sir.").model_dump()
    elif act == "cancel_shutdown":
        subprocess.Popen(["shutdown", "/a"])
        return ActionResult(success=True, message="Pending system shutdown cancelled, Sir.").model_dump()
    return ActionResult(success=False, message=f"Unknown power action: {action}").model_dump()
