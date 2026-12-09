import asyncio
from ddgs import DDGS
from core.schemas import ActionResult
from modules.plugin_loader import wing_tool


@wing_tool(
    name="get_top_news",
    description="Fetch live top headlines or breaking news on any topic (India, Bengaluru, tech, world, sports, business).",
    parameters={
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "Topic or region for news, e.g. 'India top headlines', 'Bengaluru', 'technology', 'world news'",
            },
            "max_results": {
                "type": "integer",
                "description": "Number of news headlines to retrieve (default: 5)",
            },
        },
    },
)
async def get_top_news(topic: str = "India top headlines", max_results: int = 5) -> dict:
    query = (topic or "India top headlines").strip()

    def _fetch_news() -> list[dict[str, str]]:
        articles = []
        with DDGS() as ddgs:
            for item in ddgs.news(query, max_results=max_results):
                articles.append({
                    "title": item.get("title", ""),
                    "source": item.get("source", ""),
                    "date": item.get("date", ""),
                    "url": item.get("url", ""),
                    "excerpt": item.get("body", ""),
                })
        return articles

    try:
        results = await asyncio.to_thread(_fetch_news)
        if not results:
            return ActionResult(success=False, message=f"No recent news found for '{query}'.").model_dump()
        return ActionResult(
            success=True,
            message=f"Retrieved {len(results)} live news headlines for '{query}'.",
            data={"topic": query, "headlines": results},
        ).model_dump()
    except Exception as exc:
        return ActionResult(success=False, message="Failed to fetch live news.", error=str(exc)).model_dump()
