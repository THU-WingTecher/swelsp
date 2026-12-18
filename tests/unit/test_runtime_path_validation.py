from swelsp_core import runtime


def test_read_def_rejects_missing_relative_path_before_serena(monkeypatch, tmp_path):
    def fail_run(*_args, **_kwargs):
        raise AssertionError("serena-call should not run for invalid paths")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/missing.py", "name_path": "Thing"},
    )

    assert result.returncode == 2
    assert "path_not_found" in result.stderr
    assert "pkg/missing.py" in result.stderr


def test_get_code_overview_lists_directory_before_serena_with_next_step_hint(monkeypatch, tmp_path):
    def fail_run(*_args, **_kwargs):
        raise AssertionError("serena-call should not run for directory paths")

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "mod.py").write_text("class Thing:\n    pass\n")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fail_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg"})

    assert result.returncode == 0
    assert result.stderr == ""
    assert "Directory overview fallback for 'pkg':" in result.stdout
    assert "fallback=directory_ls" not in result.stdout
    assert "[file] pkg/mod.py" in result.stdout
