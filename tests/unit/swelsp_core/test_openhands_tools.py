"""swelsp 接 OpenHands 的接线。

跑这些测试需要 openhands SDK，它只装在 SWE-QA 那个 venv 里，主 venv 没有——
所以默认 skip。在 SWE-QA venv 里跑：

    PYTHONPATH=src \\
      vendor/swe-pruner/downstream_eval/multi_turn/sweqa/.venv/bin/python -m pytest \\
      tests/unit/swelsp_core/test_openhands_tools.py

覆盖的是两个已经真实咬过人的坑，两个都是"看起来成功"的静默失败。
"""
import sys
from pathlib import Path

import pytest

pytest.importorskip("openhands.sdk")
from swelsp_core.adapters.openhands import tools as tools_mod


def test_tool_names_match_the_mcp_side():
    """名字由 SDK 从类名推导，改类名就会悄悄改掉模型看到的工具名。"""
    assert list(tools_mod.SWELSP_TOOL_FACTORIES) == [
        "swelsp_get_code_overview", "swelsp_read_def", "swelsp_find_refs"]


def test_observation_fills_content_not_just_output():
    """content 为空 = Responses API 收不到 function_call_output，下一轮 400。

    工具本身返回正常、日志里也能看到调用成功，所以这个坑只能靠断言拦。
    """
    obs = tools_mod.SwelspObservation.of("Symbols in x.py", "get_code_overview")
    assert obs.content, "content 不能为空"
    assert "".join(c.text for c in obs.to_llm_content) == "Symbols in x.py"


def test_sdk_discriminator_is_not_passed_through_as_a_tool_arg(monkeypatch):
    """Action 基类会加 `kind` 字段，透传给 swelsp 就成了未知参数。"""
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
        "kind 必须被剔掉，show_all=None 也不该出现"


def test_descriptions_come_from_the_shared_native_source():
    from swelsp_core.native_desc import NATIVE_TOOL_DESCRIPTIONS

    for tool in (t for f in tools_mod.SWELSP_TOOL_FACTORIES.values() for t in f(None)):
        swelsp_name = tool.name.removeprefix("swelsp_")
        assert tool.description == NATIVE_TOOL_DESCRIPTIONS[swelsp_name], \
            "三个 harness 必须给模型看同一套工具描述，否则三方对比多一个未受控变量"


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
    assert other["repo"] != str(tmp_path.resolve()), "绑定不能泄漏到别的线程/别的仓库"


def _sweqa_tool_utils():
    sweqa = Path(__file__).resolve().parents[3] / (
        "vendor/swe-pruner/downstream_eval/multi_turn/sweqa/openhands-qa")
    sys.path.insert(0, str(sweqa))
    return pytest.importorskip("tool_utils")


def test_annotated_bash_keeps_the_vanilla_tool_identity():
    """swelsp 臂的 bash 必须与 vanilla 臂同名同描述——否则对比多一个未声明变量。"""
    tool_utils = _sweqa_tool_utils()
    ours = tools_mod.annotated_bash(None)[0]
    theirs = tool_utils.origin_bash(None)[0]
    assert (ours.name, ours.description, ours.action_type) == \
           (theirs.name, theirs.description, theirs.action_type)
    assert type(ours.executor) is not type(theirs.executor), "执行器应已被包一层"


def test_annotation_lands_where_the_model_actually_looks(tmp_path, monkeypatch):
    """注解必须落到 original_output。

    swe-pruner 的 BashObservation.to_llm_content 在非 prune 路径下渲染的是
    `original_output`,不是 `output`,更不是基类的 `content`。只改 output 的话
    注解只存在于日志里,一个字也到不了模型——工具看起来完全正常。
    """
    tool_utils = _sweqa_tool_utils()
    (tmp_path / "mod.py").write_text(
        "class Calc:\n    def divide(self, a, b):\n        return a / b\n")
    monkeypatch.chdir(tmp_path)
    tools_mod.bind_repo(tmp_path)
    action = tool_utils.OriginBashAction(command='grep -rn "return a / b" .')
    obs = tools_mod.annotated_bash(None)[0].executor(action)
    seen = "".join(c.text for c in obs.to_llm_content)
    assert "::Calc/divide" in seen, "模型看到的内容里必须有符号归属"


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
