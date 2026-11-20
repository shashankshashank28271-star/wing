import asyncio
import os
from ddgs import DDGS
import httpx
from core.schemas import ActionResult


class WebIntelligence:
    async def search(self, query: str, max_results: int = 5) -> ActionResult:
        if not query.strip():
            return ActionResult(success=False, message="Empty search query.")

        serper_key = os.getenv("SERPER_API_KEY", "").strip()
        if serper_key and not serper_key.startswith("PASTE_"):
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.post(
                        "https://google.serper.dev/search",
                        headers={"X-API-KEY": serper_key, "Content-Type": "application/json"},
                        json={"q": query, "gl": "in", "num": max_results},
                    )
                    data = resp.json()
                    results = []
                    if data.get("answerBox"):
                        box = data["answerBox"]
                        results.append({
                            "title": box.get("title", "Google Direct Answer"),
                            "url": box.get("link", "https://www.google.com"),
                            "snippet": box.get("answer") or box.get("snippet", ""),
                        })
                    for item in data.get("organic", [])[:max_results]:
                        results.append({
                            "title": item.get("title", ""),
                            "url": item.get("link", ""),
                            "snippet": item.get("snippet", ""),
                        })
                    if results:
                        return ActionResult(
                            success=True,
                            message=f"Found {len(results)} live Google results for '{query}'.",
                            data={"query": query, "results": results},
                        )
            except Exception:
                pass

        def _ddg() -> list[dict[str, str]]:
            items = []
            with DDGS() as ddgs:
                for row in ddgs.text(query, max_results=max_results):
                    items.append({
                        "title": row.get("title", ""),
                        "url": row.get("href", ""),
                        "snippet": row.get("body", ""),
                    })
            return items

        try:
            results = await asyncio.to_thread(_ddg)
            return ActionResult(
                success=True,
                message=f"Found {len(results)} live web results for '{query}'.",
                data={"query": query, "results": results},
            )
        except Exception as exc:
            return ActionResult(success=False, message="Web search failed.", error=str(exc))
