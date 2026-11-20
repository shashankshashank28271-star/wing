import importlib.util
import inspect
from pathlib import Path
from typing import Any, Callable
from config import BASE_DIR
from core.schemas import ActionResult

PLUGIN_REGISTRY: dict[str, dict[str, Any]] = {}


def wing_tool(name: str, description: str, parameters: dict[str, Any] | None = None):
    """Decorator to register any custom function in plugins/ as a WING AI tool."""
    schema = parameters or {"type": "object", "properties": {}}

    def decorator(func: Callable[..., Any]):
        PLUGIN_REGISTRY[name] = {
            "spec": {"name": name, "description": description, "parameters": schema},
            "handler": func,
        }
        return func

    return decorator


def load_all_plugins() -> list[str]:
    plugins_dir = BASE_DIR / "plugins"
    if not plugins_dir.exists():
        return []
    for file in sorted(plugins_dir.glob("*.py")):
        if file.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"plugins.{file.stem}", str(file))
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
    return list(PLUGIN_REGISTRY.keys())


async def run_plugin_tool(name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    entry = PLUGIN_REGISTRY.get(name)
    if not entry:
        return None
    fn = entry["handler"]
    try:
        out = await fn(**args) if inspect.iscoroutinefunction(fn) else fn(**args)
        if isinstance(out, ActionResult):
            return out.model_dump()
        return ActionResult(success=True, message=f"Plugin '{name}' executed.", data=out).model_dump()
    except Exception as exc:
        return ActionResult(success=False, message=f"Plugin '{name}' error.", error=str(exc)).model_dump()
