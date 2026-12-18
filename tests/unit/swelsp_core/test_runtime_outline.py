import json
import subprocess


def test_get_code_overview_directory_falls_back_to_listing_with_next_step_hint(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("directory outline fallback should not call Serena")

    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "alpha.py").write_text("class Alpha:\n    pass\n")
    (tmp_path / "pkg" / "notes.txt").write_text("notes\n")

    monkeypatch.delenv("SWELSP_OUTLINE_INLINE", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert result.stderr == ""
    assert "Directory overview fallback for 'pkg':" in result.stdout
    assert "fallback=directory_ls" not in result.stdout
    assert "[dir] pkg/sub/" in result.stdout
    assert "[file] pkg/alpha.py" in result.stdout
    assert "Next: pick one listed source file and call get_code_overview(relative_path=<source file>)" in result.stdout
    assert "choose a source file above" not in result.stdout


def test_get_code_overview_directory_fallback_recurses_two_levels_by_default(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("directory outline fallback should not call Serena")

    (tmp_path / "pkg" / "feature" / "deep").mkdir(parents=True)
    (tmp_path / "pkg" / "feature" / "handler.py").write_text("def handle():\n    pass\n")
    (tmp_path / "pkg" / "feature" / "deep" / "leaf.py").write_text("def leaf():\n    pass\n")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.delenv("SWELSP_OUTLINE_DIR_MAX_DEPTH", raising=False)
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert "[dir] pkg/feature/" in result.stdout
    assert "  [dir] pkg/feature/deep/" in result.stdout
    assert "  [file] pkg/feature/handler.py (.py)" in result.stdout
    assert "pkg/feature/deep/leaf.py" not in result.stdout
    assert "depth limit reached; call get_code_overview(relative_path='pkg/feature/deep')" in result.stdout


def test_get_code_overview_directory_fallback_can_expand_three_levels(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("directory outline fallback should not call Serena")

    (tmp_path / "pkg" / "feature" / "deep").mkdir(parents=True)
    (tmp_path / "pkg" / "feature" / "deep" / "leaf.py").write_text("def leaf():\n    pass\n")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setenv("SWELSP_OUTLINE_DIR_MAX_DEPTH", "3")
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert "    [file] pkg/feature/deep/leaf.py (.py)" in result.stdout
    assert "depth limit reached" not in result.stdout


def test_get_code_overview_directory_fallback_skips_noise_dirs(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("directory outline fallback should not call Serena")

    (tmp_path / "pkg" / "node_modules" / "leftpad").mkdir(parents=True)
    (tmp_path / "pkg" / "node_modules" / "leftpad" / "index.js").write_text("module.exports = 1\n")
    (tmp_path / "pkg" / "src").mkdir(parents=True)
    (tmp_path / "pkg" / "src" / "main.js").write_text("export function main() {}\n")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert "node_modules" not in result.stdout
    assert "[dir] pkg/src/" in result.stdout
    assert "pkg/src/main.js (.js)" in result.stdout
    assert "... 1 noise directories skipped" in result.stdout


def test_get_code_overview_directory_fallback_reports_file_cap(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("directory outline fallback should not call Serena")

    (tmp_path / "pkg").mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / "pkg" / name).write_text("def f():\n    pass\n")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setenv("SWELSP_OUTLINE_DIR_MAX_FILES", "1")
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert "[file] pkg/a.py (.py)" in result.stdout
    assert "pkg/b.py" not in result.stdout
    assert "pkg/c.py" not in result.stdout
    assert "... 2 more files omitted" in result.stdout


def test_get_code_overview_directory_fallback_applies_to_inline_mode_with_next_step_hint(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("directory outline fallback should not call Serena")

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "alpha.py").write_text("class Alpha:\n    pass\n")

    monkeypatch.setenv("SWELSP_OUTLINE_INLINE", "1")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert result.stderr == ""
    assert "Directory overview fallback for 'pkg':" in result.stdout
    assert "fallback=directory_ls" not in result.stdout
    assert "[file] pkg/alpha.py" in result.stdout


def test_get_code_overview_missing_path_suggests_recovery(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fail_run(*args, **kwargs):
        raise AssertionError("missing path validation should not call Serena")

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "alpha.py").write_text("class Alpha:\n    pass\n")

    monkeypatch.delenv("SWELSP_OUTLINE_INLINE", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg/missing.py"})

    assert result.returncode == 2
    assert "path_not_found: relative_path='pkg/missing.py'" in result.stderr
    assert "call get_code_overview(relative_path='pkg')" not in result.stderr


def test_get_code_overview_large_output_compacts_to_classes(monkeypatch, tmp_path):
    from swelsp_core import runtime

    outline_json = json.dumps(
        {
            "Class": [f"Class{i}" for i in range(5)],
            "Function": [f"helper_{i}" for i in range(20)],
        }
    )
    calls = []

    def fake_run(cmd, *args, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=outline_json, stderr="")

    (tmp_path / "big.py").write_text("class Class0:\n    pass\n\ndef helper_0():\n    pass\n")

    monkeypatch.delenv("SWELSP_OUTLINE_INLINE", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setenv("SWELSP_OUTLINE_COMPACT_MAX_CHARS", "120")
    monkeypatch.setenv("SWELSP_OUTLINE_COMPACT_MAX_SYMBOLS", "3")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "big.py"})

    assert result.returncode == 0
    assert calls
    assert "get_symbols_overview" in calls[0]
    assert "compact view; original outline too large" in result.stdout
    assert "Class: Class0" in result.stdout
    assert "Class: Class2" in result.stdout
    assert "... 2 more classes omitted" in result.stdout
    assert "Omitted 20 non-class symbols." in result.stdout
    assert "Function:" not in result.stdout
    assert "helper_0" not in result.stdout
    assert "Next: pick one listed Class and call read_def" in result.stdout
    assert "find_refs(name_path=<symbol>)" in result.stdout
