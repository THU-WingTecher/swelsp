import json
import subprocess

from swelsp_core import edit_impact_hook


def _post_edit_event(tmp_path):
    mod = tmp_path / "pkg" / "mod.py"
    mod.parent.mkdir()
    mod.write_text("def target():\n    return 2\n")
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Edit",
        "session_id": "s1",
        "tool_use_id": "u1",
        "cwd": str(tmp_path),
        "tool_input": {
            "file_path": str(mod),
            "old_string": "return 1",
            "new_string": "return 2",
        },
    }


def _fake_symbols_in_range(relative_path, start_line, end_line):
    assert relative_path == "pkg/mod.py"
    assert (start_line, end_line) == (2, 2)
    return {
        "symbols": [
            {
                "relative_path": "pkg/mod.py",
                "name_path": "target",
                "kind": "Function",
                "start_line": 1,
                "end_line": 2,
            }
        ]
    }


def _completed(payload, args):
    return subprocess.CompletedProcess(args=args, returncode=0, stdout=json.dumps(payload), stderr="")


def test_pre_edit_hook_is_noop(monkeypatch, tmp_path):
    event = _post_edit_event(tmp_path)
    event["hook_event_name"] = "PreToolUse"

    out = edit_impact_hook.handle_event(event)

    assert out is None


def test_post_edit_hook_reports_direct_affected_tests(monkeypatch, tmp_path):
    calls = []

    def fake_run_serena(args, timeout=20):
        calls.append(args)
        assert args == ["find_referencing_symbols", "--name_path", "target"]
        return _completed(
            {
                "pkg/mod.py": {
                    "Function": [
                        {
                            "name_path": "target",
                            "body_location": {"start_line": 0, "end_line": 2},
                            "content_around_reference": "1: def target():",
                        }
                    ]
                },
                "pkg/use.py": {
                    "Function": [
                        {
                            "name_path": "use_target",
                            "body_location": {"start_line": 9, "end_line": 12},
                            "content_around_reference": "11: target()",
                        }
                    ]
                },
                "tests/test_mod.py": {
                    "Function": [
                        {
                            "name_path": "test_target",
                            "body_location": {"start_line": 4, "end_line": 8},
                            "content_around_reference": "6: target()",
                        }
                    ]
                },
            },
            args,
        )

    monkeypatch.setattr(edit_impact_hook.runtime, "symbols_in_range", _fake_symbols_in_range)
    monkeypatch.setattr(edit_impact_hook.runtime, "_run_serena", fake_run_serena)

    out = edit_impact_hook.handle_event(_post_edit_event(tmp_path))

    assert calls == [["find_referencing_symbols", "--name_path", "target"]]
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "事后提醒：你刚改的函数被以下地方调用，请检查是否需要同步修改：" in text
    assert "use_target (Function) at pkg/use.py:L11" in text
    assert 'next_tool_suggestion: read_def(name_path_pattern="use_target", relative_path="pkg/use.py")' in text
    assert "    - target (Function) at pkg/mod.py" not in text
    assert "测试覆盖提示：以下测试直接引用你刚改的函数：" in text
    assert "depth=" not in text
    assert "BFS" not in text
    assert "test_target (Function) at tests/test_mod.py:L6" in text


def test_post_edit_hook_follows_source_callers_to_indirect_tests(monkeypatch, tmp_path):
    calls = []
    timeouts = []

    def fake_run_serena(args, timeout=20):
        calls.append(args)
        timeouts.append(timeout)
        name_path = args[2]
        if name_path == "target":
            return _completed(
                {
                    "pkg/use.py": {
                        "Function": [
                            {
                                "name_path": "use_target",
                                "body_location": {"start_line": 9, "end_line": 12},
                                "content_around_reference": "11: target()",
                            }
                        ]
                    }
                },
                args,
            )
        if name_path == "use_target":
            return _completed(
                {
                    "tests/test_mod.py": {
                        "Function": [
                            {
                                "name_path": "test_use_target",
                                "body_location": {"start_line": 20, "end_line": 24},
                                "content_around_reference": "22: use_target()",
                            }
                        ]
                    }
                },
                args,
            )
        return _completed({}, args)

    monkeypatch.setenv("SWELSP_EDIT_IMPACT_TEST_BFS_WALL_SECONDS", "3")
    monkeypatch.setattr(edit_impact_hook.runtime, "symbols_in_range", _fake_symbols_in_range)
    monkeypatch.setattr(edit_impact_hook.runtime, "_run_serena", fake_run_serena)

    out = edit_impact_hook.handle_event(_post_edit_event(tmp_path))

    assert calls == [
        ["find_referencing_symbols", "--name_path", "target"],
        ["find_referencing_symbols", "--name_path", "use_target"],
    ]
    assert timeouts[0] == 20
    assert 1 <= timeouts[1] <= 3
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "use_target (Function) at pkg/use.py:L11" in text
    assert 'next_tool_suggestion: read_def(name_path_pattern="use_target", relative_path="pkg/use.py")' in text
    assert "测试覆盖提示：以下测试通过调用方间接覆盖你刚改的函数：" in text
    assert "depth=" not in text
    assert "BFS" not in text
    assert "test_use_target (Function) at tests/test_mod.py:L22 via use_target" in text


def test_is_test_path_matches_rspec_spec_directory():
    assert edit_impact_hook._is_test_path("spec/spec_helper.rb")
    assert edit_impact_hook._is_test_path("lib/foo/spec/bar_spec.rb")
