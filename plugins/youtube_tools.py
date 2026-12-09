import urllib.parse
from config import settings
from core.schemas import ActionResult
from modules.computer_automation import ComputerAutomation
from modules.plugin_loader import wing_tool
from core.security import SecurityManager


@wing_tool(
    name="play_youtube",
    description="Search and play a video or music on YouTube directly in Sir's browser.",
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Song name, artist, video title, or topic to play on YouTube",
            }
        },
        "required": ["query"],
    },
)
async def play_youtube(query: str) -> dict:
    if not query.strip():
        return ActionResult(success=False, message="Empty YouTube query.").model_dump()
    encoded = urllib.parse.quote(query.strip())
    url = f"https://www.youtube.com/results?search_query={encoded}"
    sec = SecurityManager()
    auto = ComputerAutomation(sec)
    res = await auto.open_website(url)
    return ActionResult(
        success=res.success,
        message=f"Playing '{query}' on YouTube in {settings.preferred_browser}.",
        data={"query": query, "url": url},
    ).model_dump()
