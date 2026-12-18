import json
import subprocess

from swelsp_core import runtime


def test_read_def_empty_result_includes_reason_and_candidates(monkeypatch, tmp_path):
    mod = tmp_path / "pkg" / "mod.py"
    mod.parent.mkdir()
    mod.write_text("class Thing:\n    pass\n")

    def fake_run_serena(args, timeout=90):
        if args[0] == "find_symbol":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="[]", stderr="")
        if args[0] == "search_for_pattern":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="{}", stderr="")
        if args[0] == "get_symbols_overview":
            return subprocess.CompletedProcess(
                args=args,
                returncode=0,
                stdout=json.dumps({"Class": ["Thing"]}),
                stderr="",
            )
        raise AssertionError(args)

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "pkg/mod.py", "name_path": "Thign"},
    )

    assert result.returncode == 0
    assert "Lookup note: this symbol was not found in the language-server index." in result.stdout
    assert "Closest symbols in pkg/mod.py" in result.stdout
    assert "Thing" in result.stdout
    assert "empty_reason=" not in result.stdout


def test_get_code_overview_empty_overview_on_source_with_definitions_is_explained(monkeypatch, tmp_path):
    mod = tmp_path / "pkg" / "mod.py"
    mod.parent.mkdir()
    mod.write_text("def helper():\n    return 1\n")

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="{}\n", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg/mod.py"})

    assert result.returncode == 0
    # python is now covered by the tree-sitter walkers, so the AST
    # fallback recovers real symbols instead of a placeholder message.
    assert "Function: helper" in result.stdout
    assert "Note: AST-based overview fallback was used" in result.stdout
    assert "pkg/mod.py" in result.stdout
    assert "empty_reason=" not in result.stdout


def test_get_code_overview_empty_overview_without_symbols_has_guidance(monkeypatch, tmp_path):
    mod = tmp_path / "pkg" / "data.py"
    mod.parent.mkdir()
    mod.write_text("VALUE = 1\n")

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="{}\n", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "pkg/data.py"})

    assert result.returncode == 0
    assert "No symbols found in 'pkg/data.py'." in result.stdout
    assert "Try a different source file" in result.stdout
    assert "empty_reason=" not in result.stdout


def test_get_code_overview_success_is_model_formatted_and_preserves_structs(monkeypatch, tmp_path):
    mod = tmp_path / "src" / "syntax_mapping.rs"
    mod.parent.mkdir()
    mod.write_text("struct SyntaxMapping;\nimpl SyntaxMapping {}\n")

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({
                "Module": ["tests"],
                "Enum": ["MappingTarget"],
                "Struct": ["SyntaxMapping"],
                "Object": ["impl SyntaxMapping<'a>"],
            }),
            stderr="",
        )

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)

    result = runtime.run_tool("get_code_overview", {"relative_path": "src/syntax_mapping.rs"})

    assert result.returncode == 0
    assert result.stdout.startswith("Symbols in src/syntax_mapping.rs:")
    assert "Struct: SyntaxMapping" in result.stdout
    assert "Object: impl SyntaxMapping<'a>" in result.stdout
    assert not result.stdout.lstrip().startswith("{")


def test_get_code_overview_java_empty_lsp_uses_structural_fallback(monkeypatch, tmp_path):
    mod = tmp_path / "src" / "pkg" / "MultiFieldQueryParser.java"
    mod.parent.mkdir(parents=True)
    mod.write_text(
        "package pkg;\n"
        "public class MultiFieldQueryParser extends QueryParser {\n"
        "  public MultiFieldQueryParser(String[] fields) {\n"
        "    super(fields[0]);\n"
        "  }\n"
        "  public Query parse(String q) {\n"
        "    return super.parse(q);\n"
        "  }\n"
        "}\n"
    )

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="{}\n", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    monkeypatch.setattr(
        runtime,
        "structural_outline_json",
        lambda relative_path, file_path: json.dumps(
            {"Class": [{"MultiFieldQueryParser": {"Method": ["MultiFieldQueryParser", "parse"]}}]}
        ) + "\n",
    )

    result = runtime.run_tool("get_code_overview", {"relative_path": "src/pkg/MultiFieldQueryParser.java"})

    assert result.returncode == 0
    assert result.stdout.startswith("Symbols in src/pkg/MultiFieldQueryParser.java:")
    assert "Class: MultiFieldQueryParser" in result.stdout
    assert "Method: MultiFieldQueryParser, parse" in result.stdout
    assert "Note: AST-based overview fallback was used" in result.stdout
    assert "source=tree_sitter_fallback" not in result.stdout
    assert "overview_empty_lsp_gap" not in result.stdout


def test_get_code_overview_java_empty_lsp_keeps_gap_hint_when_structural_unavailable(monkeypatch, tmp_path):
    mod = tmp_path / "src" / "pkg" / "MultiFieldQueryParser.java"
    mod.parent.mkdir(parents=True)
    mod.write_text(
        "package pkg;\n"
        "public class MultiFieldQueryParser extends QueryParser {\n"
        "  public Query parse(String q) {\n"
        "    return super.parse(q);\n"
        "  }\n"
        "}\n"
    )

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="{}\n", stderr="")

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    monkeypatch.setattr(runtime, "structural_outline_json", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime, "structural_symbols_for_file", lambda *_args, **_kwargs: [])

    result = runtime.run_tool("get_code_overview", {"relative_path": "src/pkg/MultiFieldQueryParser.java"})

    assert result.returncode == 0
    assert "AST-based overview fallback for 'src/pkg/MultiFieldQueryParser.java'." in result.stdout
    assert "source=tree_sitter_fallback" not in result.stdout
    assert "empty_reason=" not in result.stdout


def test_read_def_java_empty_lsp_does_not_use_structural_body_fallback(monkeypatch, tmp_path):
    mod = tmp_path / "src" / "pkg" / "MultiFieldQueryParser.java"
    mod.parent.mkdir(parents=True)
    mod.write_text(
        "package pkg;\n"
        "public class MultiFieldQueryParser extends QueryParser {\n"
        "  public MultiFieldQueryParser(String[] fields) {\n"
        "    super(fields[0]);\n"
        "  }\n"
        "  public Query parse(String q) {\n"
        "    return super.parse(q);\n"
        "  }\n"
        "}\n"
    )

    def fake_run_serena(args, timeout=90):
        if args[0] == "find_symbol":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="[]", stderr="")
        if args[0] == "get_symbols_overview":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="{}", stderr="")
        if args[0] == "search_for_pattern":
            return subprocess.CompletedProcess(
                args=args,
                returncode=0,
                stdout=json.dumps({
                    "src/pkg/MultiFieldQueryParser.java": [
                        "    >  2:public class MultiFieldQueryParser extends QueryParser {"
                    ]
                }),
                stderr="",
            )
        raise AssertionError(args)

    monkeypatch.setenv("SERENA_CWD", str(tmp_path))
    monkeypatch.setattr(runtime, "_run_serena", fake_run_serena)

    result = runtime.run_tool(
        "read_def",
        {"relative_path": "src/pkg/MultiFieldQueryParser.java", "name_path_pattern": "MultiFieldQueryParser"},
    )

    assert result.returncode == 0
    assert 'Symbol "MultiFieldQueryParser" not found in LSP index. Text search results:' in result.stdout
    assert "public class MultiFieldQueryParser extends QueryParser" in result.stdout
    assert "Definitions for" not in result.stdout
