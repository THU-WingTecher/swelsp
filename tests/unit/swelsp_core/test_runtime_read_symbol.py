"""Test that read_def dispatches through Serena find_symbol."""
import json
import subprocess


def test_read_def_dispatches_to_serena_find_symbol(monkeypatch, tmp_path):
    """read_def(name_path=X) normalizes name_path to name_path_pattern
    and calls serena-call find_symbol with --include_body."""
    from swelsp_core import runtime

    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        result_json = json.dumps([{
            "name_path": "Thing",
            "kind": "Class",
            "relative_path": "pkg/mod.py",
            "body_location": {"start_line": 0, "end_line": 5},
        }])
        return subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=result_json, stderr=""
        )

    # Stub file resolution to avoid needing a real file.
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("class Thing:\n    pass\n")

    monkeypatch.delenv("SWELSP_VARIANT", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path": "Thing"},
    )

    assert result.returncode == 0
    assert calls
    first_args = calls[0][0][0]
    assert first_args[0] == "serena-call"
    assert first_args[1] == "find_symbol"
    assert "--name_path_pattern" in first_args
    # bodies are sliced locally from file text; the serena query is
    # names-only so broad patterns can't hit the serena answer-length cap.
    assert "--include_body" not in first_args
    assert "--max_answer_chars" in first_args
    pat_idx = first_args.index("--name_path_pattern")
    assert first_args[pat_idx + 1] == "Thing"
    assert "Next:" not in result.stdout
    assert "find_refs" not in result.stdout


def test_read_def_multi_match_next_step_prefers_exact_choice_then_read_def(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        result_json = json.dumps(
            [
                {
                    "name_path": "Thing",
                    "kind": "Class",
                    "relative_path": "pkg/thing.py",
                    "body_location": {"start_line": 0, "end_line": 5},
                },
                {
                    "name_path": "Other/Thing",
                    "kind": "Class",
                    "relative_path": "pkg/other.py",
                    "body_location": {"start_line": 0, "end_line": 5},
                },
            ]
        )
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=result_json, stderr="")

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "thing.py").write_text("class Thing:\n    pass\n")
    (tmp_path / "pkg" / "other.py").write_text("class Thing:\n    pass\n")

    monkeypatch.delenv("SWELSP_VARIANT", raising=False)
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("read_def", {"name_path_pattern": "Thing"})

    assert result.returncode == 0
    assert "Next:" not in result.stdout
    assert "find_refs" not in result.stdout


def test_read_def_does_not_probe_callers_even_when_legacy_env_is_enabled(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    symbol_json = json.dumps([{
        "name_path": "target",
        "kind": "Function",
        "relative_path": "pkg/mod.py",
        "body_location": {"start_line": 0, "end_line": 1},
    }])

    def fake_run_serena(args, timeout=90):
        calls.append(args)
        if args[0] == "find_symbol":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=symbol_json, stderr="")
        raise AssertionError(args)

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("def target():\n    pass\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setenv("SWELSP_READ_DEF_CALLER_WARNING", "1")
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool("read_def", {"relative_path": "pkg/mod.py", "name_path_pattern": "target"})

    assert result.returncode == 0
    assert "This symbol has" not in result.stdout
    assert "find_refs" not in result.stdout
    assert [call[0] for call in calls] == ["find_symbol"]


def test_name_path_to_name_path_pattern_for_read_def(monkeypatch, tmp_path):
    """run_tool accepts canonical read_def with legacy argument spelling."""
    from swelsp_core.runtime import _canonical_tool_name_and_args, normalize_args

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    tool_name, args = _canonical_tool_name_and_args(
        "read_def",
        {"name_path": "Foo.bar", "relative_path": "src/a.py"},
    )
    assert tool_name == "read_symbol"
    result = normalize_args(tool_name, args)
    assert "name_path_pattern" in result
    assert result["name_path_pattern"] == "Foo.bar"
    assert "name_path" not in result

    legacy_tool_name, _ = _canonical_tool_name_and_args("read_symbol", {})
    assert legacy_tool_name == "read_symbol"


def test_legacy_read_tool_names_are_rejected(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="[]", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    for name in ("read_symbol", "read_symbol_definition"):
        result = runtime.run_tool(name, {"relative_path": "pkg/mod.py", "name_path": "Thing"})
        assert result.returncode == 2
        assert "unknown tool" in result.stderr
        assert "read_def" in result.stderr

    assert calls == []


def test_read_def_go_does_not_drop_receiver(monkeypatch):
    from swelsp_core import runtime

    monkeypatch.setattr(runtime, "_read_def_outline_candidates", lambda _: [("Handle", "Method")])
    assert runtime._candidate_fallback_patterns("Other/Handle", "group.go") == []
    assert runtime._language_leaf_fallback("Other/Handle", "group.go") is None


def test_read_def_rust_impl_method_falls_back_to_leaf_method(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    method_json = json.dumps([{
        "name_path": "impl Printer for InteractivePrinter<'a>/print_line",
        "kind": "Method",
        "relative_path": "src/printer.rs",
        "body_location": {"start_line": 2, "end_line": 4},
    }])

    def fake_run(*args, **kwargs):
        cmd = args[0]
        calls.append(cmd)
        pattern = cmd[cmd.index("--name_path_pattern") + 1]
        if pattern == "impl Printer for InteractivePrinter/print_line":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="[]", stderr="")
        if pattern == "print_line":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=method_json, stderr="")
        raise AssertionError(f"unexpected command: {cmd}")

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "printer.rs").write_text(
        "trait Printer {}\n\n"
        "fn print_line() {\n"
        "    todo!();\n"
        "}\n"
    )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "read_def",
        {
            "relative_path": "src/printer.rs",
            "name_path_pattern": "impl Printer for InteractivePrinter/print_line",
        },
    )

    assert result.returncode == 0
    assert "Definitions for \"print_line\"" in result.stdout
    assert "Resolved language-specific qualified query" in result.stdout
    assert [cmd[1] for cmd in calls] == ["find_symbol", "find_symbol"]
    assert calls[-1][calls[-1].index("--name_path_pattern") + 1] == "print_line"


def test_read_def_glob_input_uses_bounded_substring_match(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    result_json = json.dumps([{
        "name_path": "parseOptTrue",
        "kind": "Function",
        "relative_path": "options.go",
        "body_location": {"start_line": 0, "end_line": 1},
    }])

    def fake_run(*args, **kwargs):
        cmd = args[0]
        calls.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=result_json, stderr="")

    (tmp_path / "options.go").write_text("func parseOptTrue() {}\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "options.go", "name_path_pattern": "parseOpt*"},
    )

    cmd = calls[0]
    assert result.returncode == 0
    assert cmd[cmd.index("--name_path_pattern") + 1] == "parseOpt"
    assert "--substring_matching" in cmd
    assert "Definitions for \"parseOpt\"" in result.stdout


def test_read_def_double_colon_and_keyword_inputs_are_normalized(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []

    def fake_run(*args, **kwargs):
        cmd = args[0]
        calls.append(cmd)
        pattern = cmd[cmd.index("--name_path_pattern") + 1]
        stdout = json.dumps([{
            "name_path": pattern,
            "kind": "Function",
            "relative_path": "src/lib.rs",
            "body_location": {"start_line": 0, "end_line": 1},
        }])
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("fn find_start_of_line() {}\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    runtime.run_tool("read_def", {"relative_path": "src/lib.rs", "name_path_pattern": "Router::with_state"})
    runtime.run_tool("read_def", {"relative_path": "src/lib.rs", "name_path_pattern": "fn find_start_of_line"})

    patterns = [cmd[cmd.index("--name_path_pattern") + 1] for cmd in calls]
    assert patterns == ["Router/with_state", "find_start_of_line"]


def test_read_def_not_found_uses_text_search_fallback(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    grep_json = json.dumps({"src/acl.c": ["> 1234: void aclSetUserCommand(client *c) {"]})

    def fake_run_serena(args, timeout=90):
        calls.append(args)
        if args[0] == "find_symbol":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="[]", stderr="")
        if args[0] == "get_symbols_overview":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="{}", stderr="")
        if args[0] == "search_for_pattern":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=grep_json, stderr="")
        raise AssertionError(args)

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "acl.c").write_text("void aclSetUserCommand(client *c) {}\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "src/acl.c", "name_path_pattern": "aclSetUserCommand"},
    )

    assert result.returncode == 0
    assert "Text search results" in result.stdout
    assert "not semantic definitions" in result.stdout
    assert "call get_code_overview(relative_path=<file>)" in result.stdout
    assert "then read_def on the intended name_path" in result.stdout
    assert "Use Read to view the full context" not in result.stdout
    assert [call[0] for call in calls] == ["find_symbol", "get_symbols_overview", "search_for_pattern"]


def test_read_def_candidate_fallback_matches_impl_generic_and_namespace_prefixes(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    outline_json = json.dumps({
        "Object": ["impl SyntaxMapping<'a>"],
        "Method": [{"impl SyntaxMapping<'a>": {"Method": ["get_syntax_for"]}}],
        "Class": [{"Builder": {"Method": ["get", "pluck"]}}],
        "Function": ["impl InnerLiterals/new"],
    })

    def fake_run_serena(args, timeout=90):
        calls.append(args)
        if args[0] == "find_symbol":
            pattern = args[args.index("--name_path_pattern") + 1]
            if pattern in {"SyntaxMapping/get_syntax_for", "Eloquent/Builder/get", "InnerLiterals/new"}:
                return subprocess.CompletedProcess(args=args, returncode=0, stdout="[]", stderr="")
            if pattern in {"impl SyntaxMapping<'a>/get_syntax_for", "Builder/get", "impl InnerLiterals/new"}:
                return subprocess.CompletedProcess(
                    args=args,
                    returncode=0,
                    stdout=json.dumps([{
                        "name_path": pattern,
                        "kind": "Method",
                        "relative_path": "src/sample.rs",
                        "body_location": {"start_line": 0, "end_line": 1},
                    }]),
                    stderr="",
                )
        if args[0] == "get_symbols_overview":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=outline_json, stderr="")
        raise AssertionError(args)

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "sample.rs").write_text("fn x() {}\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    for query, expected in [
        ("SyntaxMapping/get_syntax_for", "impl SyntaxMapping<'a>/get_syntax_for"),
        ("Eloquent/Builder/get", "Builder/get"),
        ("InnerLiterals::new", "impl InnerLiterals/new"),
    ]:
        result = runtime.run_tool("read_def", {"relative_path": "src/sample.rs", "name_path_pattern": query})
        assert result.returncode == 0
        assert f'Definitions for "{expected}"' in result.stdout
        assert "Resolved language-specific qualified query" in result.stdout


def test_read_def_candidate_fallback_handles_class_prefix_and_php_property(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    outline_json = json.dumps({
        "Class": ["OrderedSet"],
        "Property": [{"DatabaseManager": {"Property": ["$reconnector"]}}],
    })

    def fake_run_serena(args, timeout=90):
        calls.append(args)
        if args[0] == "find_symbol":
            pattern = args[args.index("--name_path_pattern") + 1]
            if pattern in {"Class/OrderedSet", "DatabaseManager/reconnector"}:
                return subprocess.CompletedProcess(args=args, returncode=0, stdout="[]", stderr="")
            if pattern in {"OrderedSet", "DatabaseManager/$reconnector"}:
                return subprocess.CompletedProcess(
                    args=args,
                    returncode=0,
                    stdout=json.dumps([{
                        "name_path": pattern,
                        "kind": "Property" if "$" in pattern else "Class",
                        "relative_path": "src/OrderedSet.js",
                        "body_location": {"start_line": 0, "end_line": 1},
                    }]),
                    stderr="",
                )
        if args[0] == "get_symbols_overview":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=outline_json, stderr="")
        raise AssertionError(args)

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "OrderedSet.js").write_text("class OrderedSet {}\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool("read_def", {"relative_path": "src/OrderedSet.js", "name_path_pattern": "Class/OrderedSet"})
    assert 'Definitions for "OrderedSet"' in result.stdout

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "src/OrderedSet.js", "name_path_pattern": "DatabaseManager/reconnector"},
    )
    assert 'Definitions for "DatabaseManager/$reconnector"' in result.stdout


def test_read_def_glob_miss_tries_text_fallback_terms(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []
    grep_json = json.dumps({"include/fmt/ranges.h": ["> 42: auto parse_format_spec(...)"]})

    def fake_run_serena(args, timeout=90):
        calls.append(args)
        if args[0] == "find_symbol":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="[]", stderr="")
        if args[0] == "get_symbols_overview":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="{}", stderr="")
        if args[0] == "search_for_pattern":
            pattern = args[args.index("--substring_pattern") + 1]
            if pattern == "parse_format_spec":
                return subprocess.CompletedProcess(args=args, returncode=0, stdout=grep_json, stderr="")
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="{}", stderr="")
        raise AssertionError(args)

    (tmp_path / "include" / "fmt").mkdir(parents=True)
    (tmp_path / "include" / "fmt" / "ranges.h").write_text("auto parse_format_spec();\n")
    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "include/fmt/ranges.h", "name_path_pattern": "formatter.*parse|parse_format_spec"},
    )

    assert result.returncode == 0
    assert "Text search results" in result.stdout
    assert "parse_format_spec" in result.stdout


def test_show_all_bodies_bounded_by_budget(monkeypatch, tmp_path):
    """show_all lists every match header but inlines bodies only up
    to SWELSP_READ_DEF_SHOW_ALL_BUDGET; the rest degrade to the omitted
    note with exact-name re-read guidance."""
    from swelsp_core import runtime

    body_line = "x = 1  # " + "p" * 90 + "\n"
    src = ("def f0():\n" + body_line * 40 + "\n") * 6
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(src)
    n_lines = 41
    matches = []
    for i in range(6):
        start = i * (n_lines + 1)
        matches.append({
            "name_path": f"f{i}", "kind": "Function", "relative_path": "pkg/mod.py",
            "body_location": {"start_line": start, "end_line": start + n_lines - 1},
        })

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=json.dumps(matches), stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setenv("SWELSP_READ_DEF_SHOW_ALL_BUDGET", "9000")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("read_def", {"name_path_pattern": "*f*", "show_all": True})

    assert result.returncode == 0
    out = result.stdout
    # every match header is still listed
    for i in range(6):
        assert f"pkg/mod.py::f{i}" in out
    # bodies are capped: some inlined, some omitted with the re-read note
    assert "Body of" in out
    assert "more implementation bodies omitted by budget" in out
    assert len(out) < 20000
