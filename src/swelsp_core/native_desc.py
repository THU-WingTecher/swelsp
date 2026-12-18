"""Native-toolcall tool descriptions, mirrored for the MCP surface.

The MCP server (opencode, Claude Code) and the mini-swe-agent native
toolcall path historically carried different wording for the same three
tools, so the two harnesses were not presenting the same tool semantics to
the model. Design decision: the MCP surface unifies onto the native
text. Gated by SWELSP_MCP_DESC_FORMAT=native so other MCP consumers keep
their current descriptions until they opt in.

These strings are a verbatim copy of SWELSP_NATIVE_TOOLS in
vendor/mini-swe-agent/.../swelsp_native_toolcall.py; the copy is asserted
against the original by tests/test_mcp_native_desc.py, so drift fails CI
rather than silently splitting the two harnesses again.
"""

NATIVE_TOOL_DESCRIPTIONS: dict[str, str] = {
    'get_code_overview': (
        'Outline a source file: its classes, functions, and methods with line r'
        'anges, no bodies. Use before reading any unseen file — copy a returned'
        ' symbol name straight into read_def(name_path_pattern=...).'
    ),
    'read_def': (
        "Locate a symbol's definition project-wide AND return its full numbered"
        ' source body in one call. LSP-grounded — resolves inheritance, re-expo'
        'rts, and aliases that text search cannot. Pass a LIST of names to read'
        " several symbols in one call. Use this, never grep 'class Foo'/'def fo"
        "o', to read definitions."
    ),
    'find_refs': (
        'List every true call site, import, or reference of a symbol project-wi'
        'de. LSP-grounded — no false positives from comments or strings, unlike'
        " grep 'foo('. Use for 'who calls this?' and signature refactors. Pass "
        'a LIST to look up several symbols in one call.'
    ),
}

NATIVE_PARAM_DESCRIPTIONS: dict[str, dict[str, str]] = {
    'get_code_overview': {
        'relative_path': (
            'Source file or directory relative to the project root. Prefer concrete'
            ' source files.'
        ),
    },
    'read_def': {
        'name_path_pattern': (
            "Symbol name or 'Class/method' path ('Class.method' also accepted). A L"
            'IST batches several reads — one section per name.'
        ),
        'relative_path': (
            'File or directory scope, relative to the project root. Pass it wheneve'
            'r you know where the symbol lives — it keeps same-named definitions el'
            'sewhere out of the result.'
        ),
        'show_all': (
            'By default many matches return a names-only list. show_all=true inline'
            "s every match's header and body up to an output budget — scope with re"
            'lative_path so more bodies fit.'
        ),
    },
    'find_refs': {
        'name_path': (
            "Exact symbol name or 'Class/method' path. A LIST batches several looku"
            'ps.'
        ),
        'keyword_filter': (
            'Optional comma-separated keywords; keep only callers whose body contai'
            'ns every keyword.'
        ),
    },
}
