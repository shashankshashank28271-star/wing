from datetime import datetime
from modules.plugin_loader import wing_tool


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
