"""Opt-in historical Flash request surface, selected once per model instance."""
import copy
import os


def resolve_prompt_version() -> str:
    version = os.getenv("MSWEA_PROMPT_VERSION", "current").strip().lower()
    if version not in {"current", "legacy"}:
        raise ValueError("MSWEA_PROMPT_VERSION must be current or legacy")
    return version


def legacy_native_descriptions(tools: list[dict]) -> list[dict]:
    """Replace only the three native definitions; preserve additions and order."""
    from minisweagent.legacy_flash_data import NATIVE_TOOLS

    historical = {tool["function"]["name"]: tool for tool in NATIVE_TOOLS}
    return [copy.deepcopy(historical.get(tool.get("function", {}).get("name"), tool)) for tool in tools]
