"""MCP 描述与 native toolcall 文案必须保持一致。

漂移在这里失败,而不是等到两个 harness 的实验结论对不上才发现。
"""
import ast
import os
from pathlib import Path

import pytest

from swelsp_core.native_desc import NATIVE_PARAM_DESCRIPTIONS, NATIVE_TOOL_DESCRIPTIONS

NATIVE_FILE = (Path(__file__).resolve().parents[3] / "vendor" / "mini-swe-agent" / "src"
               / "minisweagent" / "models" / "utils" / "swelsp_native_toolcall.py")


def _native_tools() -> dict:
    ns = {"_schema": lambda p, r: {"type": "object", "properties": p, "required": r}}
    for node in ast.parse(NATIVE_FILE.read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SWELSP_NATIVE_TOOLS":
            exec(compile(ast.Module([node], []), "<native>", "exec"), ns)
            return {t["function"]["name"]: t["function"] for t in ns["SWELSP_NATIVE_TOOLS"]}
    raise AssertionError("SWELSP_NATIVE_TOOLS not found")


@pytest.mark.skipif(not NATIVE_FILE.exists(), reason="vendored mini-swe-agent absent")
@pytest.mark.parametrize("name", sorted(NATIVE_TOOL_DESCRIPTIONS))
def test_mirror_matches_native(name):
    fn = _native_tools()[name]
    assert NATIVE_TOOL_DESCRIPTIONS[name] == fn["description"], (
        f"{name} 的镜像描述与 native 已漂移 — 更新 swelsp_core/native_desc.py")
    props = fn["parameters"]["properties"]
    for arg, desc in NATIVE_PARAM_DESCRIPTIONS[name].items():
        assert desc == props[arg]["description"], f"{name}.{arg} 参数描述漂移"


def test_env_gate_off_by_default(monkeypatch):
    monkeypatch.delenv("SWELSP_MCP_DESC_FORMAT", raising=False)
    from swelsp_core.spec import mcp_tools
    tools = {t["name"]: t for t in mcp_tools()}
    gco = tools.get("get_code_overview")
    assert gco is not None
    assert gco["description"] != NATIVE_TOOL_DESCRIPTIONS["get_code_overview"], (
        "默认不应改变现有 MCP 消费者(如 Claude Code)看到的描述")
