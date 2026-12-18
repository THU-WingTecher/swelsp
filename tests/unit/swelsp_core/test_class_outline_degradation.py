"""read_def degrades a large Class/Struct body to its
member outline plus an escalation hint (Class+Struct, >10K rendered chars,
show_all=false, batched sections exempt)."""
import json
import subprocess

import pytest


HINT = ("This class is large (>10K chars). Showing outline only. "
        "Use read_def on specific methods from this outline instead of reading "
        "the entire class. Only pass show_all=true if you truly need every "
        "method body at once.")


def _sym(name, rel, start, end, kind="Class"):
    return {"name_path": name, "kind": kind, "relative_path": rel,
            "body_location": {"start_line": start, "end_line": end}}


@pytest.fixture()
def project(monkeypatch, tmp_path):
    """A file with one huge class (Big, 600 x ~40-char lines = >10K rendered)
    holding two methods, plus a huge standalone function."""
    from swelsp_core import runtime
    (tmp_path / "pkg").mkdir()
    body = ["class Big:"]
    body += [f"    x_{i} = 'padding value for line {i:04d}'" for i in range(300)]
    body += ["    def alpha(self):", "        return 1"]
    body += [f"    y_{i} = 'padding value for line {i:04d}'" for i in range(300)]
    body += ["    def beta(self):", "        return 2"]
    body += ["def huge_fn():"]
    body += [f"    z_{i} = 'padding value for line {i:04d}'" for i in range(400)]
    (tmp_path / "pkg" / "mod.py").write_text("\n".join(body) + "\n")
    monkeypatch.delenv("SWELSP_VARIANT", raising=False)
    monkeypatch.delenv("SWELSP_READ_DEF_CLASS_OUTLINE", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    # class Big spans lines 1..605; huge_fn starts right after
    return runtime, len(body)


def _fake_backend(monkeypatch, runtime, symbols_by_pattern, outline_members):
    """serena-call stub: find_symbol answers read_def, get_symbols_overview +
    deep find_symbol answer the outline helper."""
    def fake_run(*args, **kwargs):
        argv = args[0]
        payload = "[]"
        if isinstance(argv, list) and "find_symbol" in argv:
            pat = argv[argv.index("--name_path_pattern") + 1]
            if "--depth" in argv and argv[argv.index("--depth") + 1] == "16":
                payload = json.dumps(outline_members.get(pat, []))
            else:
                payload = json.dumps(symbols_by_pattern.get(pat, []))
        elif isinstance(argv, list) and "get_symbols_overview" in argv:
            payload = json.dumps({"pkg/mod.py": {"Class": [{"name_path": "Big", "kind": "Class"}]}})
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout=payload, stderr="")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)


def _big_outline_tree():
    """Deep find_symbol shape: children nested under their kind group key."""
    return {"Big": [{
        "name_path": "Big", "kind": "Class",
        "body_location": {"start_line": 0, "end_line": 604},
        "children": {"Method": [
            {"name": "alpha", "body_location": {"start_line": 301, "end_line": 302}},
            {"name": "beta", "body_location": {"start_line": 603, "end_line": 604}},
        ]},
    }]}


def test_large_class_degrades_to_outline_with_hint(project, monkeypatch):
    runtime, _ = project
    _fake_backend(monkeypatch, runtime,
                  {"Big": [_sym("Big", "pkg/mod.py", 0, 604)]},
                  _big_outline_tree())
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "Big"}).stdout
    assert 'Definitions for "Big" (1 match)' in out      # header still there
    assert "Outline of Big (L1-605, 605 lines):" in out  # outline replaces body
    assert "Big/alpha" in out and "Big/beta" in out
    assert HINT in out
    assert "padding value for line 0000" not in out      # body NOT inlined


def test_show_all_bypasses_degradation(project, monkeypatch):
    runtime, _ = project
    _fake_backend(monkeypatch, runtime,
                  {"Big": [_sym("Big", "pkg/mod.py", 0, 604)]},
                  _big_outline_tree())
    out = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path_pattern": "Big", "show_all": True}).stdout
    assert HINT not in out
    assert "Outline of Big" not in out
    assert "padding value for line 0000" in out          # full body inlined


def test_large_function_is_not_degraded(project, monkeypatch):
    runtime, total = project
    _fake_backend(monkeypatch, runtime,
                  {"huge_fn": [_sym("huge_fn", "pkg/mod.py", 605, total - 1, kind="Function")]},
                  {})
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "huge_fn"}).stdout
    assert HINT not in out and "Outline of" not in out
    assert "z_0 = 'padding value for line 0000'" in out


def test_batched_class_is_not_degraded(project, monkeypatch):
    runtime, total = project
    _fake_backend(monkeypatch, runtime,
                  {"Big": [_sym("Big", "pkg/mod.py", 0, 604)],
                   "huge_fn": [_sym("huge_fn", "pkg/mod.py", 605, total - 1, kind="Function")]},
                  _big_outline_tree())
    out = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path_pattern": ["Big", "huge_fn"]}).stdout
    assert "=== Big ===" in out
    assert HINT not in out and "Outline of Big" not in out


def test_env_gate_disables_degradation(project, monkeypatch):
    runtime, _ = project
    monkeypatch.setenv("SWELSP_READ_DEF_CLASS_OUTLINE", "0")
    _fake_backend(monkeypatch, runtime,
                  {"Big": [_sym("Big", "pkg/mod.py", 0, 604)]},
                  _big_outline_tree())
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "Big"}).stdout
    assert HINT not in out
    assert "padding value for line 0000" in out


def test_struct_also_degrades(project, monkeypatch):
    runtime, _ = project
    _fake_backend(monkeypatch, runtime,
                  {"Big": [_sym("Big", "pkg/mod.py", 0, 604, kind="Struct")]},
                  _big_outline_tree())
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "Big"}).stdout
    assert HINT in out and "Outline of Big" in out


def test_outline_drops_non_structural_members(project, monkeypatch):
    """Locals/properties would bury the member list (laravel's giant test class
    outlined 1231 rows / 132K chars before this filter)."""
    runtime, _ = project
    tree = {"Big": [{
        "name_path": "Big", "kind": "Class",
        "body_location": {"start_line": 0, "end_line": 604},
        "children": {
            "Method": [{"name": "alpha", "body_location": {"start_line": 301, "end_line": 302}}],
            "Variable": [
                {"name": f"x_{i}", "body_location": {"start_line": i + 1, "end_line": i + 1}}
                for i in range(300)
            ],
        },
    }]}
    _fake_backend(monkeypatch, runtime, {"Big": [_sym("Big", "pkg/mod.py", 0, 604)]}, tree)
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "Big"}).stdout
    assert "Big/alpha" in out
    assert "Big/x_0" not in out
    assert "(300 non-structural symbols omitted: variables/constants/properties)" in out


def test_outline_caps_member_rows(project, monkeypatch):
    runtime, _ = project
    tree = {"Big": [{
        "name_path": "Big", "kind": "Class",
        "body_location": {"start_line": 0, "end_line": 604},
        "children": {"Method": [
            {"name": f"m_{i}", "body_location": {"start_line": i + 1, "end_line": i + 1}}
            for i in range(250)
        ]},
    }]}
    _fake_backend(monkeypatch, runtime, {"Big": [_sym("Big", "pkg/mod.py", 0, 604)]}, tree)
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "Big"}).stdout
    assert "50 more members omitted" in out
    assert "Big/m_0" in out and "Big/m_249" not in out


def test_outline_unavailable_keeps_full_body(project, monkeypatch):
    """No information loss when the language server cannot outline the file."""
    runtime, _ = project
    _fake_backend(monkeypatch, runtime,
                  {"Big": [_sym("Big", "pkg/mod.py", 0, 604)]},
                  {})  # deep find_symbol returns [] -> helper returns None
    out = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "Big"}).stdout
    assert HINT not in out
    assert "padding value for line 0000" in out
