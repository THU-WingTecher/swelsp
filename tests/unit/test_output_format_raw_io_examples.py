import json

from swelsp_core.output_format import format_find_refs_error
from swelsp_core.output_format import format_outline_result


def test_sharkdp_bat_outline_keeps_struct_object_module():
    """Raw I/O example: sharkdp__bat-2650, src/syntax_mapping.rs."""
    raw = json.dumps({
        "Module": ["ignored_suffixes", "tests"],
        "Enum": ["MappingTarget"],
        "Struct": ["SyntaxMapping"],
        "Object": ["impl SyntaxMapping<'a>"],
    })

    out = format_outline_result(
        "src/syntax_mapping.rs",
        raw,
        source_has_definitions=True,
    )

    assert "Module: ignored_suffixes, tests" in out
    assert "Struct: SyntaxMapping" in out
    assert "Object: impl SyntaxMapping<'a>" in out
    assert not out.lstrip().startswith("{")


def test_gohugo_outline_keeps_go_structs_alongside_methods():
    """Raw I/O example: gohugoio__hugo-12448, hugo_sites_build.go."""
    raw = json.dumps({
        "Method": ["Build", "initSites", "processFiles"],
        "Struct": ["pathChange"],
    })

    out = format_outline_result(
        "hugolib/hugo_sites_build.go",
        raw,
        source_has_definitions=True,
    )

    assert "Method: Build, initSites, processFiles" in out
    assert "Struct: pathChange" in out


def test_astral_ruff_find_refs_wrong_file_error_gets_fallback():
    """Raw I/O example: astral-sh__ruff-15309, symbol defined in fixes.rs not strings.rs."""
    out = format_find_refs_error(
        {
            "name_path": "remove_unused_positional_arguments_from_format_call",
            "relative_path": "crates/ruff_linter/src/rules/pyflakes/rules/strings.rs",
        },
        "Error executing tool: No symbol matching 'remove_unused_positional_arguments_from_format_call' found",
    )

    assert "Reference lookup fallback: target not found" in out
    assert "Recommended next steps:" in out
    assert "bounded native search" not in out
    assert "get_code_overview/read_def" in out
    assert "retry find_refs" not in out
    assert "exact name_path" not in out
    assert "Backend " + "detail" not in out
    assert "fallback_reason=" not in out
