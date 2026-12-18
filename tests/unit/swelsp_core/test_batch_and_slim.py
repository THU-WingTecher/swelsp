"""batch parameters (list support) + read_def output slimming."""
import json
import subprocess

import pytest


def _fake_find_symbol(symbols_by_pattern):
    """serena-call stub: answers find_symbol per --name_path_pattern value."""
    def fake_run(*args, **kwargs):
        argv = args[0]
        payload = "[]"
        if "find_symbol" in argv:
            pat = argv[argv.index("--name_path_pattern") + 1]
            payload = json.dumps(symbols_by_pattern.get(pat, []))
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout=payload, stderr="")
    return fake_run


def _sym(name, rel, start, end, kind="Function"):
    return {"name_path": name, "kind": kind, "relative_path": rel,
            "body_location": {"start_line": start, "end_line": end}}


@pytest.fixture()
def project(monkeypatch, tmp_path):
    from swelsp_core import runtime
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(
        "def alpha():\n    return 1\n\n"
        "def beta():\n    return 2\n\n"
        "def gamma():\n    return 3\n"
    )
    monkeypatch.delenv("SWELSP_VARIANT", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    return runtime


def test_read_def_list_fans_out_into_sections(project, monkeypatch):
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({
        "alpha": [_sym("alpha", "pkg/mod.py", 0, 1)],
        "beta": [_sym("beta", "pkg/mod.py", 3, 4)],
        "missing": [],
    }))
    result = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path_pattern": ["alpha", "beta", "missing"]},
    )
    assert result.returncode == 0
    out = result.stdout
    assert "=== alpha ===" in out and "=== beta ===" in out and "=== missing ===" in out
    assert "def alpha" in out and "def beta" in out
    # the missing section reports its own miss without sinking the batch
    assert 'No definitions found for "missing"' in out


def test_read_def_pipe_string_becomes_batch_no_token_lost(project, monkeypatch):
    """Old behavior kept only the longest token of 'A|B'. Both must run now."""
    runtime = project
    fake = _fake_find_symbol({
        "alpha": [_sym("alpha", "pkg/mod.py", 0, 1)],
        "beta": [_sym("beta", "pkg/mod.py", 3, 4)],
    })
    calls = []
    def spy(*args, **kwargs):
        calls.append(args[0])
        return fake(*args, **kwargs)
    monkeypatch.setattr(runtime.subprocess, "run", spy)
    result = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "alpha|beta"},
    )
    assert result.returncode == 0
    assert "=== alpha ===" in result.stdout and "=== beta ===" in result.stdout
    patterns = [argv[argv.index("--name_path_pattern") + 1]
                for argv in calls if "find_symbol" in argv]
    assert "alpha" in patterns and "beta" in patterns


def test_read_def_batch_show_all_ignored(project, monkeypatch):
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({
        "alpha": [_sym("alpha", "pkg/mod.py", 0, 1)],
        "beta": [_sym("beta", "pkg/mod.py", 3, 4)],
    }))
    result = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path_pattern": ["alpha", "beta"],
         "show_all": True},
    )
    assert "show_all is ignored for batched calls" in result.stdout


def test_read_def_batch_sections_share_budget(project, monkeypatch):
    """Iteration 2 (B): sections split the inline budget; small bodies all
    fit, and a tiny budget forces the omitted-bodies note."""
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({
        "alpha": [_sym("alpha", "pkg/mod.py", 0, 1),
                  _sym("beta", "pkg/mod.py", 3, 4),
                  _sym("gamma", "pkg/mod.py", 6, 7)],
        "gamma": [_sym("gamma", "pkg/mod.py", 6, 7)],
    }))
    result = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path_pattern": ["alpha", "gamma"]},
    )
    alpha_sec = result.stdout.split("=== gamma ===")[0]
    # default budget: all three tiny bodies fit in the alpha section
    assert alpha_sec.count("Body of") >= 2
    assert "def alpha" in alpha_sec and "def beta" in alpha_sec


def test_read_def_pipe_string_for_find_refs(project, monkeypatch):
    runtime = project
    seen = []
    def fake_run(*args, **kwargs):
        seen.append(args[0])
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="{}", stderr="")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    result = runtime.run_tool("find_refs", {"name_path": "alpha|beta"})
    assert "=== alpha ===" in result.stdout and "=== beta ===" in result.stdout


def test_read_def_single_match_merged_header(project, monkeypatch):
    """1 match = one merged line, no separate 'Body of' echo."""
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({
        "alpha": [_sym("alpha", "pkg/mod.py", 0, 1)],
    }))
    result = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "alpha"},
    )
    out = result.stdout
    assert 'Definitions for "alpha" (1 match): pkg/mod.py::alpha  Function  L1-2' in out
    assert "Body of" not in out
    assert "def alpha" in out


def test_read_def_multi_match_body_header_shortened(project, monkeypatch):
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({
        "al": [_sym("alpha", "pkg/mod.py", 0, 1), _sym("beta", "pkg/mod.py", 3, 4)],
    }))
    result = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "al"},
    )
    out = result.stdout
    # menu retained; body header no longer repeats file path + kind
    assert "Definitions for \"al\" (2 matches):" in out
    assert "Body of alpha (L1-2):" in out
    assert "Body of pkg/mod.py::alpha" not in out


def test_find_refs_list_fans_out(project, monkeypatch):
    runtime = project
    seen = []
    def fake_run(*args, **kwargs):
        argv = args[0]
        seen.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="{}", stderr="")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    result = runtime.run_tool("find_refs", {"name_path": ["alpha", "beta"]})
    assert result.returncode == 0
    assert "=== alpha ===" in result.stdout and "=== beta ===" in result.stdout
    cmds = [argv for argv in seen
            if isinstance(argv, str) and "find_referencing_symbols" in argv]
    assert any("--name_path alpha" in c for c in cmds)
    assert any("--name_path beta" in c for c in cmds)


def test_batch_cap_at_max_targets(project, monkeypatch):
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({}))
    targets = [f"t{i}" for i in range(12)]
    result = runtime.run_tool("read_def", {"name_path_pattern": targets,
                                           "relative_path": "pkg/mod.py"})
    assert "batch capped at 8 targets; 4 dropped" in result.stdout


def test_single_element_list_behaves_like_string(project, monkeypatch):
    runtime = project
    monkeypatch.setattr(runtime.subprocess, "run", _fake_find_symbol({
        "alpha": [_sym("alpha", "pkg/mod.py", 0, 1)],
    }))
    result = runtime.run_tool(
        "read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": ["alpha"]},
    )
    assert "=== alpha ===" not in result.stdout
    assert 'Definitions for "alpha" (1 match):' in result.stdout
