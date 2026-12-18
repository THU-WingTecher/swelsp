"""zero-reference results get a bounded text-scan verification so a
silent LS recall gap (JDTLS on <release> 7 Maven projects, tsserver import
chains) cannot read as 'zero callers'."""
import subprocess


ZERO_REFS_TEXT = (
    "Reference lookup fallback: no usage references\n"
    "Symbol 'ISO8601Utils/parse' resolved, but no usage references were "
    "reported beyond its definition.\n"
)


def _run(monkeypatch, tmp_path, serena_stdout, rg_lines, name_path="ISO8601Utils/parse"):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=serena_stdout, stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    monkeypatch.setattr(runtime, "_run_rg_bounded", lambda rg_args, cap=12, timeout=3: rg_lines)
    return runtime.run_tool("find_refs", {"name_path": name_path})


def test_zero_refs_appends_text_scan_occurrences(monkeypatch, tmp_path):
    hits = [
        "gson/src/test/java/.../ISO8601UtilsTest.java:59:Date date = ISO8601Utils.parse(dateStr, new ParsePosition(0));",
        "gson/src/main/java/.../DefaultDateTypeAdapter.java:163:return ISO8601Utils.parse(s, new ParsePosition(0));",
    ]
    result = _run(monkeypatch, tmp_path, ZERO_REFS_TEXT, hits)
    assert result.returncode == 0
    assert "no usage references" in result.stdout
    assert "text scan finds 2 occurrence line(s) of 'ISO8601Utils.parse'" in result.stdout
    assert "ISO8601UtilsTest.java:59" in result.stdout
    assert "read the surrounding code" in result.stdout


def test_zero_refs_with_no_text_hits_is_unchanged(monkeypatch, tmp_path):
    result = _run(monkeypatch, tmp_path, ZERO_REFS_TEXT, [])
    assert result.returncode == 0
    assert "no usage references" in result.stdout
    assert "text scan" not in result.stdout


def test_target_not_found_does_not_text_scan(monkeypatch, tmp_path):
    from swelsp_core import runtime
    text = (
        "Reference lookup fallback: target not found\n"
        "Symbol 'Nope/x' was not resolved.\n"
    )
    def boom(rg_args, cap=12, timeout=3):
        raise AssertionError("text scan must not run for target-not-found")
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=text, stderr="")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    monkeypatch.setattr(runtime, "_run_rg_bounded", boom)
    result = runtime.run_tool("find_refs", {"name_path": "Nope/x"})
    assert result.returncode != 0
    assert "target not found" in result.stderr
