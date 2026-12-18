import json

from swelsp_core.output_format import format_find_refs_error
from swelsp_core.output_format import format_find_refs_tree
from swelsp_core.output_format import format_outline_result
from swelsp_core.output_format import format_read_def_empty_result
from swelsp_core.output_format import format_read_def_fallback_note
from swelsp_core.output_format import format_read_def_grep_fallback


def test_format_read_def_empty_without_relative_path():
    out = format_read_def_empty_result("Thing", None)

    assert 'No definitions found for "Thing".' in out
    assert "Lookup note: no relative_path was provided." in out
    assert "Fallback: locate the defining file" in out
    assert "empty_reason=" not in out


def test_format_read_def_empty_ranks_candidates():
    out = format_read_def_empty_result(
        "Thign",
        "pkg/mod.py",
        [("Other", "Class"), ("Thing", "Class"), ("ThingFactory", "Function")],
    )

    assert "Closest symbols in pkg/mod.py:" in out
    assert out.index("Thing (Class)") < out.index("Other (Class)")


def test_format_read_def_empty_with_no_candidates():
    out = format_read_def_empty_result("Thing", "pkg/mod.py", [])

    assert "Lookup note: get_code_overview returned no candidates for this path." in out
    assert "No candidate symbols were returned by get_code_overview for this path." in out
    assert "broaden relative_path" in out
    assert "empty_reason=" not in out


def test_format_read_def_empty_classifies_glob_input():
    out = format_read_def_empty_result("parseOpt", "options.go", [], was_glob_stripped=True)

    assert "empty_reason=" not in out
    assert "auto-stripped" in out


def test_format_read_def_fallback_note():
    assert (
        format_read_def_fallback_note("Type/Method", "Method")
        == "Resolved language-specific qualified query 'Type/Method' to flat method name 'Method'."
    )


def test_format_outline_preserves_struct_object_and_module():
    out = format_outline_result(
        "src/syntax_mapping.rs",
        json.dumps({
            "Module": ["ignored_suffixes", "tests"],
            "Enum": ["MappingTarget"],
            "Struct": ["SyntaxMapping"],
            "Object": ["impl SyntaxMapping<'a>"],
        }),
        source_has_definitions=True,
    )

    assert "Symbols in src/syntax_mapping.rs:" in out
    assert "Module: ignored_suffixes, tests" in out
    assert "Enum: MappingTarget" in out
    assert "Struct: SyntaxMapping" in out
    assert "Object: impl SyntaxMapping<'a>" in out
    assert "Next: call read_def" in out
    assert "find_refs(name_path=<symbol>)" in out


def test_format_read_def_grep_fallback_suggests_overview_handoff():
    out = format_read_def_grep_fallback(
        "Thing",
        "src",
        json.dumps({"src/thing.py": ["> 12: class Thing:"]}),
    )

    assert "Text search results" in out
    assert out.startswith('No definitions found for "Thing" in the semantic index.')
    assert "not semantic definitions" in out
    assert "call get_code_overview(relative_path=<file>)" in out
    assert "then read_def on the intended name_path" in out
    assert "Use Read to view the full context" not in out


def test_format_find_refs_empty_has_fallback():
    out = format_find_refs_tree(
        {"name_path": "Thing"},
        "{}",
    )

    assert 'References for "Thing"' in out
    assert "scope=" not in out
    assert "defined at" not in out
    assert "No references were reported." in out
    assert "Fallback:" in out


def test_format_find_refs_keyword_filter_metadata():
    out = format_find_refs_tree(
        {"name_path": "lookup", "keyword_filter": "timeline,VersionedInterval"},
        json.dumps(
            {
                "__swelsp_meta__": {
                    "keyword_filter": ["timeline", "VersionedInterval"],
                    "total_before_filter": 23,
                    "total_after_filter": 1,
                },
                "references": {
                    "server/src/CachingClusteredClient.java": {
                        "Method": [
                            {
                                "name_path": "CachingClusteredClient/computeUncoveredIntervals",
                                "body_location": {"start_line": 470, "end_line": 502},
                                "content_around_reference": "476: lookup = timeline.lookup(interval)",
                                "body": "must not leak",
                            }
                        ]
                    }
                },
            }
        ),
    )

    assert 'References for "lookup" (filtered by keywords: timeline, VersionedInterval)' in out
    assert "Found 1 reference/definition location across 1 file (filtered from 23 total)." in out
    assert "[Method] CachingClusteredClient/computeUncoveredIntervals L471-L503" in out
    assert "477: lookup = timeline.lookup(interval)" in out
    assert "must not leak" not in out
    assert '"body"' not in out


def test_format_find_refs_keyword_filter_zero_match_is_successful_empty():
    out = format_find_refs_tree(
        {"name_path": "Stack/add_env_var", "keyword_filter": "environ"},
        json.dumps(
            {
                "__swelsp_meta__": {
                    "keyword_filter": ["environ"],
                    "total_before_filter": 7,
                    "total_after_filter": 0,
                },
                "references": {},
            }
        ),
    )

    assert 'References for "Stack/add_env_var" (filtered by keywords: environ)' in out
    assert "Found 0 reference/definition locations across 0 files (filtered from 7 total)." in out
    assert "No references matched keyword_filter." in out
    assert "target not found" not in out
    assert "Fallback:" not in out


def test_format_find_refs_success_mentions_keyword_filter_for_narrowing():
    out = format_find_refs_tree(
        {"name_path": "Thing"},
        json.dumps(
            {
                "pkg/mod.py": {
                    "Function": [
                        {
                            "name_path": "caller",
                            "body_location": {"start_line": 10, "end_line": 12},
                        }
                    ]
                }
            }
        ),
    )

    assert "Next: read relevant callers with parallel read_def" in out
    assert "keyword_filter=<keywords>" in out


def test_format_find_refs_symbol_not_found_error():
    out = format_find_refs_error(
        {"name_path": "remove_unused"},
        "Error executing tool: No symbol matching 'remove_unused' found",
    )

    assert "Reference lookup fallback: target not found" in out
    assert "Recommended next steps:" in out
    assert "bounded native search" not in out
    assert "get_code_overview/read_def" in out
    assert "retry find_refs" not in out
    assert "exact name_path" not in out
    assert "Backend " + "detail" not in out
    assert "Error executing tool" not in out
    assert "fallback_reason=" not in out


def test_format_find_refs_legacy_fallback_reason_is_naturalized():
    out = format_find_refs_error(
        {"name_path": "Widget/render"},
        """fallback_reason=reference_zero_refs
Symbol 'Widget/render' resolved, but no usage references were reported beyond its definition.
Resolved targets:
  - Widget/render (Method) at pkg/widget.py:L5
""",
    )

    assert out.startswith("Reference lookup fallback: no usage references")
    assert "Symbol 'Widget/render' resolved" in out
    assert "fallback_reason=" not in out


def test_format_find_refs_symbol_not_found_lists_similar_workspace_symbols():
    out = format_find_refs_error(
        {"name_path": "quotient"},
        """Error executing tool: ValueError - No symbol matching 'quotient' found. Similar workspace symbols:
[
  {
    "name_path": "ArithmeticPostAggregator/Ops/QUOTIENT",
    "kind": "EnumMember",
    "relative_path": "processing/src/main/java/org/apache/druid/query/aggregation/post/ArithmeticPostAggregator.java",
    "line": 91
  }
]""",
    )

    assert "Reference lookup fallback: target not found" in out
    assert "Similar workspace symbols:" in out
    assert "ArithmeticPostAggregator/Ops/QUOTIENT (EnumMember)" in out
    assert "ArithmeticPostAggregator.java:L91" in out
    assert "Recommended next steps:" in out
    assert "read_def" in out
    assert "bounded native search" not in out
    assert "retry find_refs" not in out
    assert "exact name_path" not in out
    assert "Backend " + "detail" not in out
    assert "ValueError" not in out
    assert "fallback_reason=" not in out


def test_format_find_refs_target_not_found_passthrough_replaces_old_retry_hint():
    out = format_find_refs_error(
        {"name_path": "quotient"},
        """Reference lookup fallback: target not found
Symbol 'quotient' was not resolved.
Similar workspace symbols:
  - ArithmeticPostAggregator/Ops/QUOTIENT (EnumMember) at processing/src/main/java/org/apache/druid/query/aggregation/post/ArithmeticPostAggregator.java:L91
Next: retry find_refs with one candidate's exact name_path.
""",
    )

    assert "Reference lookup fallback: target not found" in out
    assert "Similar workspace symbols:" in out
    assert "ArithmeticPostAggregator/Ops/QUOTIENT (EnumMember)" in out
    assert "Recommended next steps:" in out
    assert "read_def" in out
    assert "bounded native search" not in out
    assert "retry find_refs" not in out
    assert "exact name_path" not in out
    assert "fallback_reason=" not in out


def test_format_find_refs_unknown_backend_error_is_sanitized():
    out = format_find_refs_error(
        {"name_path": "Thing"},
        "Error executing tool: ValueError - unexpected backend failure",
    )

    assert "Reference lookup failed for 'Thing'." in out
    assert "internal error" in out
    assert "Error executing tool" not in out
    assert "ValueError" not in out
    assert "unexpected backend failure" not in out


def test_format_find_refs_ambiguous_error():
    out = format_find_refs_error(
        {"name_path": "go"},
        "Error executing tool: Found multiple 2 symbols matching 'go'. They are:",
    )

    assert "Reference lookup fallback: multiple target candidates" in out
    assert "exact candidate name_path" in out
    assert "older " + "backend" not in out
    assert "Backend " + "detail" not in out
    assert "Error executing tool" not in out
    assert "fallback_reason=" not in out
