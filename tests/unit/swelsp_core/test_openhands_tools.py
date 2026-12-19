"""Wiring of SWELSP into OpenHands.

These tests need the OpenHands SDK, which the main environment does not
include, so they are skipped by default. Run them in an environment that has
the SDK:

    PYTHONPATH=src python -m pytest tests/unit/swelsp_core/test_openhands_tools.py

They cover two failure modes that both look like success.
"""
import sys
from pathlib import Path

import pytest

pytest.importorskip("openhands.sdk")
from swelsp_core.adapters.openhands import tools as tools_mod


def test_tool_names_match_the_mcp_side():
    """The SDK derives names from class names; renaming a class silently renames the tool."""
    assert list(tools_mod.SWELSP_TOOL_FACTORIES) == [
        "swelsp_get_code_overview", "swelsp_read_def", "swelsp_find_refs"]


def test_observation_fills_content_not_just_output():
    """Empty content means no function_call_output for the Responses API: the next turn fails with 400.

    The tool returns normally and logs show a successful call, so only an assertion catches it.
    """
    obs = tools_mod.SwelspObservation.of("Symbols in x.py", "get_code_overview")
    assert obs.content, "content must not be empty"
    assert "".join(c.text for c in obs.to_llm_content) == "Symbols in x.py"


def test_sdk_discriminator_is_not_passed_through_as_a_tool_arg(monkeypatch):
    """The Action base class adds a `kind` field; passing it on would be an unknown SWELSP argument."""
    seen = {}

    def fake_call(tool, args, repo_hint="", socket_hint=""):
        seen["tool"], seen["args"] = tool, args
        seen["repo_hint"], seen["socket_hint"] = repo_hint, socket_hint
        return "ok"

    monkeypatch.setattr(tools_mod, "_call", fake_call)
    action = tools_mod.ReadDefAction(name_path_pattern="Foo", relative_path="a.py")
    tools_mod.ReadDefExecutor()(action)
    assert seen["tool"] == "read_def"
    assert seen["args"] == {"name_path_pattern": "Foo", "relative_path": "a.py"}, \
        "kind must be dropped, and show_all=None must not appear"


def test_descriptions_come_from_the_shared_native_source():
    from swelsp_core.native_desc import NATIVE_TOOL_DESCRIPTIONS

    for tool in (t for f in tools_mod.SWELSP_TOOL_FACTORIES.values() for t in f(None)):
        swelsp_name = tool.name.removeprefix("swelsp_")
        assert tool.description == NATIVE_TOOL_DESCRIPTIONS[swelsp_name], \
            "all harnesses must show the model the same tool descriptions"


def test_repo_binding_is_per_thread(tmp_path):
    import threading

    tools_mod.bind_repo(tmp_path)
    other = {}

    def in_other_thread():
        other["repo"] = tools_mod._current_repo()

    thread = threading.Thread(target=in_other_thread)
    thread.start()
    thread.join()
    assert tools_mod._current_repo() == str(tmp_path.resolve())
    assert other["repo"] != str(tmp_path.resolve()), "binding must not leak to another thread or repository"


def _sweqa_tool_utils():
    sweqa = Path(__file__).resolve().parents[3] / (
        "vendor/swe-pruner/downstream_eval/multi_turn/sweqa/openhands-qa")
    sys.path.insert(0, str(sweqa))
    return pytest.importorskip("tool_utils")


def test_annotated_bash_keeps_the_vanilla_tool_identity():
    """The annotated bash must keep the baseline tool name and description."""
    tool_utils = _sweqa_tool_utils()
    ours = tools_mod.annotated_bash(None)[0]
    theirs = tool_utils.origin_bash(None)[0]
    assert (ours.name, ours.description, ours.action_type) == \
           (theirs.name, theirs.description, theirs.action_type)
    assert type(ours.executor) is not type(theirs.executor), "executor should be wrapped"


def test_annotation_lands_where_the_model_actually_looks(tmp_path, monkeypatch):
    """Annotations must land in original_output.

    swe-pruner's BashObservation.to_llm_content renders `original_output` on
    the non-prune path, not `output` or the base-class `content`. Changing only
    output would keep the annotations in logs, never reaching the model.
    """
    tool_utils = _sweqa_tool_utils()
    (tmp_path / "mod.py").write_text(
        "class Calc:\n    def divide(self, a, b):\n        return a / b\n")
    monkeypatch.chdir(tmp_path)
    tools_mod.bind_repo(tmp_path)
    action = tool_utils.OriginBashAction(command='grep -rn "return a / b" .')
    obs = tools_mod.annotated_bash(None)[0].executor(action)
    seen = "".join(c.text for c in obs.to_llm_content)
    assert "::Calc/divide" in seen, "the model-visible content must include the enclosing symbol"


def test_grep_hook_switch_off_matches_vanilla_byte_for_byte(tmp_path, monkeypatch):
    tool_utils = _sweqa_tool_utils()
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n")
    monkeypatch.chdir(tmp_path)
    tools_mod.bind_repo(tmp_path)
    monkeypatch.setenv("SWELSP_OH_GREP_HOOK", "0")
    action = tool_utils.OriginBashAction(command='grep -rn "return 1" .')
    ours = tools_mod.annotated_bash(None)[0].executor(action)
    theirs = tool_utils.origin_bash(None)[0].executor(action)
    assert "".join(c.text for c in ours.to_llm_content) == \
           "".join(c.text for c in theirs.to_llm_content)
