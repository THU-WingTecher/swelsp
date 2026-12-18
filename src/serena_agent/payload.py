"""Normalize metadata from the pinned external Serena fork."""
import json


def normalize_upstream_metadata(output):
    """Translate the fork's top-level metadata key without rewriting code bodies."""
    if not isinstance(output, str):
        return output
    try:
        data = json.loads(output)
    except (ValueError, TypeError):
        return output
    # External pinned protocol; this spelling is not a public SWELSP identifier.
    old_key = "__symcli_meta__"
    if not isinstance(data, dict) or old_key not in data:
        return output
    legacy = data.pop(old_key)
    data.setdefault("__swelsp_meta__", legacy)
    return json.dumps(data, ensure_ascii=False)
