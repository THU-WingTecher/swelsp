import pytest

from swelsp_core.structural_fallback import structural_outline_json
from swelsp_core.structural_fallback import structural_symbols_for_file


def test_java_tree_sitter_outline_extracts_class_constructor_and_method(tmp_path):
    try:
        import tree_sitter_language_pack  # noqa: F401
    except ImportError:
        pytest.skip("tree-sitter-language-pack is not installed")

    src = tmp_path / "MultiFieldQueryParser.java"
    src.write_text(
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

    symbols = structural_symbols_for_file("src/pkg/MultiFieldQueryParser.java", src)

    assert [(s.kind, s.name_path, s.start_line, s.end_line) for s in symbols] == [
        ("Class", "MultiFieldQueryParser", 2, 9),
        ("Method", "MultiFieldQueryParser/MultiFieldQueryParser", 3, 5),
        ("Method", "MultiFieldQueryParser/parse", 6, 8),
    ]
    assert structural_outline_json("src/pkg/MultiFieldQueryParser.java", src) == (
        '{"Class": [{"MultiFieldQueryParser": {"Method": ["MultiFieldQueryParser", "parse"]}}]}\n'
    )


def test_ruby_tree_sitter_outline_extracts_module_class_methods(tmp_path):
    try:
        import tree_sitter_language_pack  # noqa: F401
    except ImportError:
        pytest.skip("tree-sitter-language-pack is not installed")

    src = tmp_path / "out_forward.rb"
    src.write_text(
        "module Fluent\n"
        "  module Plugin\n"
        "    class ForwardOutput < Output\n"
        "      class Node\n"
        "        def initialize(sender)\n"
        "          @sender = sender\n"
        "        end\n"
        "\n"
        "        def close\n"
        "        end\n"
        "      end\n"
        "\n"
        "      def start\n"
        "        super\n"
        "      end\n"
        "    end\n"
        "  end\n"
        "end\n"
    )

    symbols = structural_symbols_for_file("lib/fluent/plugin/out_forward.rb", src)

    assert [(s.kind, s.name_path) for s in symbols] == [
        ("Module", "Fluent"),
        ("Module", "Fluent/Plugin"),
        ("Class", "Fluent/Plugin/ForwardOutput"),
        ("Class", "Fluent/Plugin/ForwardOutput/Node"),
        ("Method", "Fluent/Plugin/ForwardOutput/Node/initialize"),
        ("Method", "Fluent/Plugin/ForwardOutput/Node/close"),
        ("Method", "Fluent/Plugin/ForwardOutput/start"),
    ]
