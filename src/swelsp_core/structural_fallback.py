"""Tree-sitter backed structural fallback for source outlines.

This module is deliberately syntax-only.  It does not try to replace LSP
semantic lookup; it only recovers single-file structure when LSP outline data is
empty or unavailable.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


@dataclass
class StructuralSymbol:
    name: str
    kind: str
    start_line: int
    end_line: int
    parent: str | None = None

    @property
    def name_path(self) -> str:
        return f"{self.parent}/{self.name}" if self.parent else self.name


_EXTENSION_TO_LANGUAGE = {
    ".java": "java",
    ".rb": "ruby",
    ".rake": "ruby",
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
}

# Generic walker tables: container node types establish a new
# name_path scope; function node types record a symbol without opening a
# scope for further nesting (nested defs still walk with the new parent).
_GENERIC_NODE_TABLES: dict[str, dict[str, str]] = {
    "python": {
        "class_definition": "Class",
        "function_definition": "Function",
    },
    "javascript": {
        "class_declaration": "Class",
        "function_declaration": "Function",
        "method_definition": "Method",
        "generator_function_declaration": "Function",
        # CommonJS repos (axios) define nearly everything as NAMED
        # function expressions (module.exports = function httpAdapter(..)),
        # which the declaration-only table missed — every match degraded
        # to 'outside any symbol'. Anonymous expressions have no name node
        # and are skipped by _generic_node_name returning None.
        "function_expression": "Function",
        "generator_function": "Function",
    },
    "typescript": {
        "class_declaration": "Class",
        "abstract_class_declaration": "Class",
        "interface_declaration": "Interface",
        "enum_declaration": "Enum",
        "function_declaration": "Function",
        "method_definition": "Method",
        "module_declaration": "Module",
        "function_expression": "Function",
    },
    "tsx": {
        "class_declaration": "Class",
        "interface_declaration": "Interface",
        "enum_declaration": "Enum",
        "function_declaration": "Function",
        "method_definition": "Method",
        "function_expression": "Function",
    },
    "go": {
        "function_declaration": "Function",
        "method_declaration": "Method",
        "type_spec": "Class",
    },
    "rust": {
        "function_item": "Function",
        "struct_item": "Struct",
        "enum_item": "Enum",
        "trait_item": "Interface",
        "impl_item": "Class",
        "mod_item": "Module",
    },
    "php": {
        "class_declaration": "Class",
        "interface_declaration": "Interface",
        "trait_declaration": "Class",
        "function_definition": "Function",
        "method_declaration": "Method",
    },
    "c": {
        "function_definition": "Function",
        "struct_specifier": "Struct",
        "enum_specifier": "Enum",
    },
    "cpp": {
        "function_definition": "Function",
        "class_specifier": "Class",
        "struct_specifier": "Struct",
        "enum_specifier": "Enum",
        "namespace_definition": "Module",
    },
    "csharp": {
        "class_declaration": "Class",
        "interface_declaration": "Interface",
        "struct_declaration": "Struct",
        "enum_declaration": "Enum",
        "method_declaration": "Method",
        "constructor_declaration": "Method",
        "namespace_declaration": "Module",
    },
}

# kinds that open a nesting scope for name_path chaining
_GENERIC_CONTAINER_KINDS = {"Class", "Struct", "Interface", "Enum", "Module"}

_TYPE_NODE_KINDS = {
    "class_declaration": "Class",
    "interface_declaration": "Interface",
    "enum_declaration": "Enum",
    "record_declaration": "Record",
}

_FUNCTION_NODE_KINDS = {
    "method_declaration": "Method",
    "constructor_declaration": "Method",
}

_TYPE_NODE_TYPES = frozenset(_TYPE_NODE_KINDS)
_FUNCTION_NODE_TYPES = frozenset(_FUNCTION_NODE_KINDS)

_IDENTIFIER_NODE_TYPES = {
    "identifier",
    "type_identifier",
}


@lru_cache(maxsize=8)
def _get_parser(language: str) -> Any | None:
    try:
        import tree_sitter_language_pack as tslp
    except ImportError:
        return None
    try:
        return tslp.get_parser(language)
    except (LookupError, ValueError, ImportError):
        return None


def _language_for_path(relative_path: str) -> str | None:
    return _EXTENSION_TO_LANGUAGE.get(Path(relative_path).suffix.lower())


def _node_name(node: Any) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return name_node.text.decode("utf-8", errors="replace")
    for child in node.children:
        if child.type in _IDENTIFIER_NODE_TYPES:
            return child.text.decode("utf-8", errors="replace")
    return None


def _walk_java(node: Any, symbols: list[StructuralSymbol], parent: str | None = None) -> None:
    node_type = node.type
    if node_type in _TYPE_NODE_TYPES:
        name = _node_name(node)
        if not name:
            return
        symbol = StructuralSymbol(
            name=name,
            kind=_TYPE_NODE_KINDS[node_type],
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            parent=parent,
        )
        symbols.append(symbol)
        for child in node.children:
            _walk_java(child, symbols, symbol.name_path)
        return

    if node_type in _FUNCTION_NODE_TYPES and parent:
        name = _node_name(node)
        if name:
            symbols.append(
                StructuralSymbol(
                    name=name,
                    kind=_FUNCTION_NODE_KINDS[node_type],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent=parent,
                )
            )

    for child in node.children:
        _walk_java(child, symbols, parent)


_RUBY_TYPE_KINDS = {
    "class": "Class",
    "module": "Module",
    "singleton_class": "Class",
}

_RUBY_FUNCTION_KINDS = {
    "method": "Method",
    "singleton_method": "Method",
}


def _ruby_node_name(node: Any) -> str | None:
    for child in node.children:
        if child.type == "constant":
            return child.text.decode("utf-8", errors="replace")
        if child.type in ("identifier", "setter"):
            return child.text.decode("utf-8", errors="replace")
        if child.type == "scope_resolution":
            return child.text.decode("utf-8", errors="replace")
    return None


def _walk_ruby(node: Any, symbols: list[StructuralSymbol], parent: str | None = None) -> None:
    node_type = node.type
    if node_type in _RUBY_TYPE_KINDS:
        name = _ruby_node_name(node)
        if not name:
            for child in node.children:
                _walk_ruby(child, symbols, parent)
            return
        symbol = StructuralSymbol(
            name=name,
            kind=_RUBY_TYPE_KINDS[node_type],
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            parent=parent,
        )
        symbols.append(symbol)
        for child in node.children:
            _walk_ruby(child, symbols, symbol.name_path)
        return

    if node_type in _RUBY_FUNCTION_KINDS and parent:
        name = _ruby_node_name(node)
        if name:
            symbols.append(
                StructuralSymbol(
                    name=name,
                    kind=_RUBY_FUNCTION_KINDS[node_type],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent=parent,
                )
            )

    for child in node.children:
        _walk_ruby(child, symbols, parent)


def _generic_node_name(node: Any, language: str) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return name_node.text.decode("utf-8", errors="replace")
    if language == "rust" and node.type == "impl_item":
        type_node = node.child_by_field_name("type")
        if type_node is not None:
            return type_node.text.decode("utf-8", errors="replace")
    if language in ("c", "cpp") and node.type == "function_definition":
        # descend through declarator nesting to the identifier
        decl = node.child_by_field_name("declarator")
        while decl is not None:
            if decl.type in ("identifier", "field_identifier", "qualified_identifier"):
                return decl.text.decode("utf-8", errors="replace")
            nxt = decl.child_by_field_name("declarator")
            if nxt is None:
                for child in decl.children:
                    if child.type in ("identifier", "field_identifier", "qualified_identifier"):
                        return child.text.decode("utf-8", errors="replace")
                return None
            decl = nxt
    for child in node.children:
        if child.type in _IDENTIFIER_NODE_TYPES or child.type == "field_identifier":
            return child.text.decode("utf-8", errors="replace")
    return None


def _make_generic_walker(language: str, table: dict[str, str]):
    def walk(node: Any, symbols: list[StructuralSymbol], parent: str | None = None) -> None:
        kind = table.get(node.type)
        if kind is not None:
            name = _generic_node_name(node, language)
            if name:
                symbol = StructuralSymbol(
                    name=name,
                    kind=kind,
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    parent=parent,
                )
                symbols.append(symbol)
                child_parent = symbol.name_path if kind in _GENERIC_CONTAINER_KINDS or kind in ("Function", "Method") else parent
                for child in node.children:
                    walk(child, symbols, child_parent)
                return
        for child in node.children:
            walk(child, symbols, parent)

    return walk


_WALKERS = {
    "java": _walk_java,
    "ruby": _walk_ruby,
}
_WALKERS.update({lang: _make_generic_walker(lang, table) for lang, table in _GENERIC_NODE_TABLES.items()})


def structural_symbols_for_file(relative_path: str, file_path: Path) -> list[StructuralSymbol]:
    language = _language_for_path(relative_path)
    if language is None:
        return []
    walker = _WALKERS.get(language)
    if walker is None:
        return []
    parser = _get_parser(language)
    if parser is None:
        return []
    try:
        source = file_path.read_bytes()
    except OSError:
        return []
    tree = parser.parse(source)
    symbols: list[StructuralSymbol] = []
    walker(tree.root_node, symbols)
    return symbols


def _outline_json(symbols: list[StructuralSymbol]) -> dict[str, list[Any]]:
    by_parent: dict[str | None, list[StructuralSymbol]] = {}
    for symbol in symbols:
        by_parent.setdefault(symbol.parent, []).append(symbol)

    def children_for(parent: str) -> dict[str, list[Any]]:
        grouped: dict[str, list[Any]] = {}
        for child in by_parent.get(parent, []):
            nested = children_for(child.name_path)
            value: Any = {child.name: nested} if nested else child.name
            grouped.setdefault(child.kind, []).append(value)
        return grouped

    outline: dict[str, list[Any]] = {}
    for symbol in by_parent.get(None, []):
        nested = children_for(symbol.name_path)
        value: Any = {symbol.name: nested} if nested else symbol.name
        outline.setdefault(symbol.kind, []).append(value)
    return outline


def structural_outline_json(relative_path: str, file_path: Path) -> str | None:
    symbols = structural_symbols_for_file(relative_path, file_path)
    if not symbols:
        return None
    return json.dumps(_outline_json(symbols), ensure_ascii=False) + "\n"
