import httpx
from core.schemas import ActionResult
from modules.plugin_loader import wing_tool


@wing_tool(
    name="lookup_word",
    description="Look up the definition, meaning, part of speech, and example usage of any English word.",
    parameters={
        "type": "object",
        "properties": {
            "word": {
                "type": "string",
                "description": "The English word to define",
            }
        },
        "required": ["word"],
    },
)
async def lookup_word(word: str) -> dict:
    clean_word = word.strip().lower()
    if not clean_word:
        return ActionResult(success=False, message="Empty word provided.").model_dump()

    url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{clean_word}"
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                entry = data[0] if isinstance(data, list) and data else {}
                phonetic = entry.get("phonetic", "")
                meanings = []
                for m in entry.get("meanings", [])[:3]:
                    pos = m.get("partOfSpeech", "")
                    defs = [d.get("definition") for d in m.get("definitions", [])[:2] if d.get("definition")]
                    examples = [d.get("example") for d in m.get("definitions", [])[:1] if d.get("example")]
                    meanings.append({
                        "part_of_speech": pos,
                        "definitions": defs,
                        "examples": examples,
                    })
                return ActionResult(
                    success=True,
                    message=f"Definition for '{clean_word}' retrieved.",
                    data={"word": clean_word, "phonetic": phonetic, "meanings": meanings},
                ).model_dump()
            elif resp.status_code == 404:
                return ActionResult(success=False, message=f"No dictionary entry found for '{clean_word}'.").model_dump()
            else:
                return ActionResult(success=False, message=f"Dictionary service returned status {resp.status_code}.").model_dump()
    except Exception as exc:
        return ActionResult(success=False, message=f"Error looking up '{clean_word}'.", error=str(exc)).model_dump()
