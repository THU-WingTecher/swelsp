"""Tests for find_refs output shaping."""
import json
import subprocess


def test_find_refs_formats_serena_json_as_agent_tree(monkeypatch, tmp_path):
    from swelsp_core import runtime

    payload = {
        "pkg/mod.py": {
            "Function": [
                {
                    "name_path": "caller_one",
                    "body_location": {"start_line": 10, "end_line": 20},
                    "content_around_reference": "10: def caller_one():\n11:     return Thing()",
                }
            ],
            "Method": [
                {
                    "name_path": "Client/build",
                    "body_location": {"start_line": 30, "end_line": 35},
                    "content_around_reference": "31: self.value = Thing()",
                }
            ],
        },
        "tests/test_mod.py": {
            "Function": [
                {
                    "name_path": "test_thing",
                    "body_location": {"start_line": 4, "end_line": 8},
                    "content_around_reference": "5: assert Thing()",
                }
            ]
        },
    }

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Thing"},
    )

    assert result.returncode == 0
    out = result.stdout
    assert 'References for "Thing"' in out
    assert 'scope=' not in out
    assert "defined at" not in out
    assert "Found 3 reference/definition locations across 2 files." in out
    assert "Symbol callers: caller_one(pkg/mod.py:12)" in out
    assert "Client/build(pkg/mod.py:32)" in out
    assert "pkg" in out
    assert "mod.py (2 refs)" in out
    assert "[Function] caller_one L11-L21" in out
    assert "[Method] Client/build L31-L36" in out
    assert "tests" in out
    assert "test_mod.py (1 ref)" in out
    assert "6: assert Thing()" in out
    assert "Next: read relevant callers with parallel read_def" in out
    assert "keyword_filter=<keywords>" in out
    assert "Definitions are included when the language server reports them." in out
    assert "content_around_reference" not in out


def test_find_refs_truncates_many_refs_per_file(monkeypatch, tmp_path):
    from swelsp_core import runtime

    payload = {
        "pkg/mod.py": {
            "Function": [
                {
                    "name_path": "caller_one",
                    "body_location": {"start_line": 1, "end_line": 2},
                },
                {
                    "name_path": "caller_two",
                    "body_location": {"start_line": 3, "end_line": 4},
                },
            ]
        }
    }

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setenv("SWELSP_FIND_REFS_MAX_PER_FILE", "1")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Thing"},
    )

    assert result.returncode == 0
    assert "[Function] caller_one L2-L3" in result.stdout
    assert "caller_two" not in result.stdout
    assert "... (1 more refs)" in result.stdout


def test_reference_lookup_preserves_explicit_file_scope(monkeypatch, tmp_path):
    from swelsp_core import runtime

    commands = []

    def fake_run(*args, **kwargs):
        commands.append(args[0])
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="{}", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"relative_path": "pkg/thing.py", "name_path": "Thing"},
    )

    assert result.returncode == 0
    assert commands
    assert "find_referencing_symbols" in commands[0]
    assert "--name_path Thing" in commands[0]
    assert "--relative_path pkg/thing.py" in commands[0]


def test_find_refs_forwards_keyword_filter(monkeypatch, tmp_path):
    from swelsp_core import runtime

    commands = []

    def fake_run(*args, **kwargs):
        commands.append(args[0])
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="{}", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {
            "relative_path": "pkg/thing.py",
            "name_path": "Client.lookup",
            "keyword_filter": "timeline,VersionedInterval",
        },
    )

    assert result.returncode == 0
    assert commands
    assert "find_referencing_symbols" in commands[0]
    assert "--name_path Client/lookup" in commands[0]
    assert "--keyword_filter timeline,VersionedInterval" in commands[0]
    assert "--relative_path pkg/thing.py" in commands[0]


def test_find_refs_normalizes_ruby_namespace_and_retries_suffix_on_miss(monkeypatch, tmp_path):
    from swelsp_core import runtime

    shell_commands = []
    retry_calls = []
    retry_timeouts = []
    payload = {
        "lib/fluent/plugin/in_tail.rb": {
            "Method": [
                {
                    "name_path": "TailInput/start_watchers",
                    "body_location": {"start_line": 100, "end_line": 150},
                    "content_around_reference": "123: stop_watchers(targets_info)",
                }
            ]
        }
    }

    def fake_run(*args, **kwargs):
        shell_commands.append(args[0])
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout="Error executing tool: ValueError - No symbol matching 'Fluent/Plugin/TailInput/stop_watchers' found",
            stderr="",
        )

    def fake_run_serena(args, timeout=90):
        retry_calls.append(args)
        retry_timeouts.append(timeout)
        if args[args.index("--name_path") + 1] == "Plugin/TailInput/stop_watchers":
            return subprocess.CompletedProcess(
                args=args,
                returncode=0,
                stdout="Error executing tool: ValueError - No symbol matching 'Plugin/TailInput/stop_watchers' found",
                stderr="",
            )
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Fluent::Plugin::TailInput.stop_watchers"},
    )

    assert result.returncode == 0
    assert "--name_path Fluent/Plugin/TailInput/stop_watchers" in shell_commands[0]
    assert retry_calls == [
        ["find_referencing_symbols", "--name_path", "Plugin/TailInput/stop_watchers"],
        ["find_referencing_symbols", "--name_path", "TailInput/stop_watchers"],
    ]
    assert retry_timeouts == [90, 90]
    assert "Reference lookup fallback" not in result.stdout
    assert "TailInput/start_watchers" in result.stdout


def test_find_refs_normalizes_hash_method_and_preserves_absolute_prefix():
    from swelsp_core.runtime import _find_refs_name_path_candidates, _normalize_name_path

    assert _normalize_name_path("/Root//Fluent::Plugin::TailInput#stop_watchers/") == (
        "/Root/Fluent/Plugin/TailInput/stop_watchers"
    )
    assert _normalize_name_path("Fluent::Plugin::TailInput.stop_watchers") == (
        "Fluent/Plugin/TailInput/stop_watchers"
    )
    assert _find_refs_name_path_candidates("Fluent::Plugin::TailInput#stop_watchers") == [
        "Fluent/Plugin/TailInput/stop_watchers",
        "Plugin/TailInput/stop_watchers",
        "TailInput/stop_watchers",
    ]


def test_find_refs_counts_unique_non_comment_call_sites(monkeypatch, tmp_path):
    from swelsp_core import runtime

    payload = {
        "lib/fluent/plugin/in_tail.rb": {
            "Method": [
                {
                    "name_path": "TailInput/start_watchers",
                    "body_location": {"start_line": 100, "end_line": 150},
                    "content_around_reference": "123: stop_watchers(targets_info)",
                },
                {
                    "name_path": "TailInput/start_watchers",
                    "body_location": {"start_line": 100, "end_line": 150},
                    "content_around_reference": "123: stop_watchers(targets_info)",
                },
                {
                    "name_path": "TailInput/shutdown",
                    "body_location": {"start_line": 700, "end_line": 730},
                    "content_around_reference": "795: # stop_watchers is handled during shutdown",
                },
                {
                    "name_path": "TailInput/stop_watchers",
                    "body_location": {"start_line": 160, "end_line": 190},
                    "content_around_reference": "160: def stop_watchers(targets_info)",
                },
                {
                    "name_path": "TailInput/diagnose",
                    "body_location": {"start_line": 500, "end_line": 520},
                    "content_around_reference": "510: TailInput handles this elsewhere",
                },
                {
                    "name_path": "TailInput/refresh_watchers",
                    "body_location": {"start_line": 200, "end_line": 230},
                    "content_around_reference": "218: stop_watchers(@tails)",
                },
                {
                    "name_path": "TailInput/call_stop_watchers_fast",
                    "body_location": {"start_line": 240, "end_line": 260},
                    "content_around_reference": "244: call_stop_watchers_fast()",
                },
            ]
        }
    }

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("find_refs", {"name_path": "TailInput/stop_watchers"})

    assert result.returncode == 0
    assert "Found 2 reference/definition locations across 1 file." in result.stdout
    assert "Symbol callers: TailInput/start_watchers(lib/fluent/plugin/in_tail.rb:124)" in result.stdout
    assert "TailInput/refresh_watchers(lib/fluent/plugin/in_tail.rb:219)" in result.stdout
    assert "TailInput/start_watchers" in result.stdout
    assert "TailInput/refresh_watchers" in result.stdout
    assert "TailInput/shutdown" not in result.stdout
    assert "TailInput/stop_watchers L161-L191" not in result.stdout
    assert "TailInput/diagnose" not in result.stdout
    assert "TailInput/call_stop_watchers_fast" not in result.stdout


def test_find_refs_counts_c_deref_call_site_not_star_comment(monkeypatch, tmp_path):
    from swelsp_core import runtime

    payload = {
        "src/mod.c": {
            "Function": [
                {
                    "name_path": "caller",
                    "body_location": {"start_line": 40, "end_line": 50},
                    "content_around_reference": "42: *result = stop_watchers(targets_info);",
                },
                {
                    "name_path": "comment_block",
                    "body_location": {"start_line": 60, "end_line": 70},
                    "content_around_reference": "63:  * stop_watchers is described here",
                },
            ]
        }
    }

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("find_refs", {"name_path": "TailInput/stop_watchers"})

    assert result.returncode == 0
    assert "Found 1 reference/definition location across 1 file." in result.stdout
    assert "caller(src/mod.c:43)" in result.stdout
    assert "comment_block" not in result.stdout


def test_find_refs_formats_keyword_filter_wrapper(monkeypatch, tmp_path):
    from swelsp_core import runtime

    payload = {
        "__swelsp_meta__": {
            "keyword_filter": ["timeline"],
            "total_before_filter": 4,
            "total_after_filter": 1,
        },
        "references": {
            "pkg/mod.py": {
                "Function": [
                    {
                        "name_path": "caller_one",
                        "body_location": {"start_line": 10, "end_line": 20},
                        "content_around_reference": "11: return timeline.lookup(interval)",
                    }
                ]
            }
        },
    }

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "lookup", "keyword_filter": "timeline"},
    )

    assert result.returncode == 0
    assert 'References for "lookup" (filtered by keywords: timeline)' in result.stdout
    assert "Found 1 reference/definition location across 1 file (filtered from 4 total)." in result.stdout
    assert "12: return timeline.lookup(interval)" in result.stdout


def test_find_refs_empty_result_includes_fallback(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="{}", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Thing"},
    )

    assert result.returncode == 0
    assert "No references were reported." in result.stdout
    assert "Fallback:" in result.stdout


def test_find_refs_symbol_not_found_fallback_is_actionable(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=1,
            stdout="",
            stderr="Error executing tool: No symbol matching 'remove_unused' found",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "remove_unused"},
    )

    assert result.returncode != 0
    assert "Reference lookup fallback: target not found" in result.stderr
    assert "Recommended next steps:" in result.stderr
    assert "bounded native search" not in result.stderr
    assert "get_code_overview/read_def" in result.stderr
    assert "retry find_refs" not in result.stderr
    assert "exact name_path" not in result.stderr
    assert "Error executing tool" not in result.stderr
    assert "fallback_reason=" not in result.stderr


def test_find_refs_stdout_backend_error_is_formatted_as_fallback(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout="""Error executing tool: ValueError - No symbol matching 'quotient' found. Similar workspace symbols:
[
  {
    "name_path": "ArithmeticPostAggregator/Ops/QUOTIENT",
    "kind": "EnumMember",
    "relative_path": "processing/src/main/java/org/apache/druid/query/aggregation/post/ArithmeticPostAggregator.java",
    "line": 91
  }
]""",
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "quotient"},
    )

    assert result.returncode != 0
    assert "Reference lookup fallback: target not found" in result.stderr
    assert "ArithmeticPostAggregator/Ops/QUOTIENT (EnumMember)" in result.stderr
    assert "Recommended next steps:" in result.stderr
    assert "read_def" in result.stderr
    assert "bounded native search" not in result.stderr
    assert "retry find_refs" not in result.stderr
    assert "exact name_path" not in result.stderr
    assert "Error executing tool" not in result.stderr
    assert "Error executing tool" not in result.stderr
    assert "ValueError" not in result.stderr
    assert "fallback_reason=" not in result.stderr


def test_find_refs_stdout_generic_backend_exception_is_sanitized(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout="Error executing tool: ValueError - injected backend failure",
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Thing"},
    )

    assert result.returncode != 0
    assert "Reference lookup failed for 'Thing'." in result.stderr
    assert "internal error" in result.stderr
    assert "Error executing tool" not in result.stderr
    assert "ValueError" not in result.stderr
    assert result.stdout == ""


def test_find_refs_v2_fallback_stdout_is_model_visible(monkeypatch, tmp_path):
    from swelsp_core import runtime

    v2_output = """Reference lookup fallback: no usage references
Symbol 'Widget/render' resolved, but no usage references were reported beyond its definition.
Resolved targets:
  - Widget/render (Method) at pkg/widget.py:L5
Broadened candidate targets:
  - Widget/renderAll (Method) at pkg/widget.py:L20
Next: if one candidate is the intended target, retry find_refs with that exact name_path.
"""

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=v2_output,
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Widget/render"},
    )

    assert result.returncode == 0
    assert result.stdout == v2_output
    assert "Reference lookup fallback: no usage references" in result.stdout
    assert "Broadened candidate targets:" in result.stdout
    assert 'find_refs target="' not in result.stdout
    assert "fallback_reason=" not in result.stdout
    assert "Backend " + "detail" not in result.stdout


def test_find_refs_v2_fallback_stderr_is_promoted_to_stdout(monkeypatch, tmp_path):
    from swelsp_core import runtime

    v2_output = """Reference lookup fallback: target not found
Symbol 'quotient' was not resolved.
Similar workspace symbols:
  - ArithmeticPostAggregator/Ops/QUOTIENT (EnumMember) at processing/src/main/java/org/apache/druid/query/aggregation/post/ArithmeticPostAggregator.java:L91
Next: retry find_refs with one candidate's exact name_path.
"""

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=1,
            stdout="",
            stderr=v2_output,
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "quotient"},
    )

    assert result.returncode != 0
    assert "Reference lookup fallback: target not found" in result.stderr
    assert "Similar workspace symbols:" in result.stderr
    assert "Recommended next steps:" in result.stderr
    assert "read_def" in result.stderr
    assert "bounded native search" not in result.stderr
    assert "retry find_refs" not in result.stderr
    assert "exact name_path" not in result.stderr
    assert result.stdout == ""
    assert "fallback_reason=" not in result.stderr


def test_find_refs_multiple_symbol_backend_text_is_not_tool_error(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout="Error executing tool: ValueError - Found multiple 2 symbols matching 'useCssVars'. They are: []",
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "useCssVars"},
    )

    assert result.returncode != 0
    assert "Reference lookup fallback: multiple target candidates" in result.stderr
    assert "exact candidate name_path" in result.stderr
    assert "older " + "backend" not in result.stderr
    assert "Error executing tool" not in result.stderr
    assert "ValueError" not in result.stderr
    assert "fallback_reason=" not in result.stderr


def test_find_refs_timeout_is_returned_as_sanitized_fallback(monkeypatch, tmp_path):
    from swelsp_core import runtime

    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=300)

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_refs",
        {"name_path": "Thing"},
    )

    assert result.returncode != 0
    assert "Reference lookup fallback: semantic backend timed out" in result.stderr
    assert "References for 'Thing' were not collected before the timeout." in result.stderr
    assert "relative_path to scope" not in result.stderr
    assert "swelsp_runner" not in result.stderr
    assert result.stdout == ""


def test_legacy_find_symbol_references_is_rejected(monkeypatch, tmp_path):
    from swelsp_core import runtime

    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=json.dumps({
                "pkg/mod.py": {
                    "Function": [
                        {
                            "name_path": "caller",
                            "body_location": {"start_line": 0, "end_line": 1},
                        }
                    ]
                }
            }),
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool(
        "find_symbol_references",
        {"relative_path": "pkg/thing.py", "name_path": "Thing"},
    )

    assert result.returncode == 2
    assert "unknown tool" in result.stderr
    assert "find_refs" in result.stderr
    assert calls == []


