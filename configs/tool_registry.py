"""Single source of truth for swelsp tool names, MCP mappings, and profile definitions.

All tool lists, rename mappings, and profile matrices are defined here.
Adapters and tests import from this module — no duplicated tool lists elsewhere.
"""

from swelsp_core.tool_manifest import (
    debug_tool_names,
    edit_tool_names,
    explore_tool_names,
    main_read_tool_names,
    manifest_tool_names,
)


# Native opencode tool names (bare canon), derived from Tool Manifest.
SWELSP_EXPLORE_TOOLS = list(explore_tool_names())
SWELSP_EDIT_TOOLS = list(edit_tool_names())
SWELSP_TOOLS = SWELSP_EXPLORE_TOOLS + SWELSP_EDIT_TOOLS
SWELSP_SUBAGENT_TOOLS = SWELSP_TOOLS

# Claude Code MCP tool names (mcp__swelsp__<spec-name>)
CC_TOOL_RENAME = {tool: f"mcp__swelsp__{tool}" for tool in SWELSP_TOOLS}

SWELSP_MCP_ALL = list(CC_TOOL_RENAME.values())

# OpenCode local MCP tool names (<server>_<tool-name>).
OC_MCP_SERVER_NAME = "swelsp"
OC_TOOL_RENAME = {tool: f"{OC_MCP_SERVER_NAME}_{tool}" for tool in SWELSP_TOOLS}
OC_SWELSP_MCP_TOOLS = list(OC_TOOL_RENAME.values())

# Claude Code MCP tools for explore.md frontmatter tools: line.
CC_EXPLORE_MCP_TOOLS = [
    CC_TOOL_RENAME[t] for t in explore_tool_names()
]
CC_EXPLORE_FRONTMATTER_TOOLS = ["Read", "Grep", "Glob", "Bash"] + CC_EXPLORE_MCP_TOOLS


class ToolProfile:
    """Tool access profiles for different agent roles."""

    NATIVE6_EXPLORE = SWELSP_EXPLORE_TOOLS
    NATIVE_EXPLORE_ONLY = list(explore_tool_names())
    MAIN_READ_TOOLS = list(main_read_tool_names())
    NATIVE_DEBUG = list(debug_tool_names()) + ["grep", "read", "bash"]
    NATIVE8_FULL = SWELSP_TOOLS

    @staticmethod
    def explore_allow():
        """Tools the explore subagent is allowed for navigation only."""
        return {t: "allow" for t in ToolProfile.NATIVE_EXPLORE_ONLY}

    @staticmethod
    def explore_deny():
        """Edit/trace tools intentionally kept out of explore."""
        denied = set(SWELSP_TOOLS) - set(ToolProfile.NATIVE_EXPLORE_ONLY)
        return {t: "deny" for t in denied}

    @staticmethod
    def debug_allow():
        """Tools the debug subagent is allowed for diagnosis and semantic edits."""
        return {t: "allow" for t in ToolProfile.NATIVE_DEBUG}

    @staticmethod
    def main_deny(allow: set[str] | None = None):
        """Tools denied on the main/build agent."""
        allow = allow or set()
        return {t: "deny" for t in SWELSP_TOOLS if t not in allow}

    @staticmethod
    def main_allow_all():
        """All current swelsp tools are available to the main/build agent."""
        return {t: "allow" for t in SWELSP_TOOLS}

    @staticmethod
    def main_hybrid_allow():
        """Backward-compatible name for the main/build swelsp allow set."""
        return set(SWELSP_TOOLS)

    @staticmethod
    def cc_disallowed():
        """MCP tool names hidden from Claude when explore navigation is enabled."""
        denied = ("trace_analysis", "edit_symbol", "replace_in_file")
        return [CC_TOOL_RENAME[t] for t in denied if t in CC_TOOL_RENAME]
