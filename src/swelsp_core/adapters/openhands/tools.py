"""SWELSP's three semantic tools, registered with the OpenHands SDK.

Each harness integrates differently; this is the third shape:

    miniswe    native tool-call schema (the harness parses <tool_call>)
    opencode   MCP server + PATH shim
    OpenHands  **in-process ToolDefinition registration**; no MCP or shim needed

This file only wraps the three tools as Action/Observation/Executor and
decides which repository a call targets. Tool descriptions always come from
`swelsp_core.native_desc.NATIVE_TOOL_DESCRIPTIONS`: every harness must show
the model the same text, or the description becomes an uncontrolled variable
when comparing harnesses.

**Concurrency**: `swelsp_core.runtime` reads the target repository from the
process-wide `SERENA_CWD` environment variable, while SWE-QA's main.py can run
`CONCURRENT_WORKERS>1` threads on different repositories. Each call therefore
swaps the environment under a lock and restores it. Serializing bridge calls
is a deliberate cost; writing one environment concurrently would send
repository A's question to repository B.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import ClassVar, List, Optional, Sequence

from pydantic import Field

from openhands.sdk import Action, Observation, TextContent, ToolDefinition
from openhands.sdk.tool import ToolExecutor

from swelsp_core.native_desc import NATIVE_TOOL_DESCRIPTIONS
from swelsp_core.runtime import run_tool

# Repository and bridge bound to the current conversation. main.py runs many
# questions per repository, so one binding per repository is enough.
_binding = threading.local()
_env_lock = threading.Lock()



# Absolute repository path -> that repository's bridge socket. In batch runs the
# runner registers it after starting the bridge; each conversation then looks up
# the socket for its own workspace.
_repo_sockets: dict[str, str] = {}


def register_repo_socket(repo_path: str | Path, serena_socket: str) -> None:
    _repo_sockets[str(Path(repo_path).resolve())] = serena_socket


def bind_repo(repo_path: str | Path, serena_socket: Optional[str] = None) -> None:
    """Bind later SWELSP calls to a repository (call once before each question)."""
    repo = str(Path(repo_path).resolve())
    _binding.repo = repo
    _binding.socket = (serena_socket or _repo_sockets.get(repo)
                       or os.environ.get("SERENA_SOCKET", ""))


def _current_repo() -> str:
    return getattr(_binding, "repo", "") or os.getcwd()


socketless_calls = 0


def resolve_binding(repo_hint: str = "", socket_hint: str = "") -> tuple[str, str]:
    """Decide which repository and bridge this call uses.

    **Why thread-local alone is not enough**: the SDK runs tool calls on an
    executor thread, while binding happens on the thread that created the
    conversation, so a thread-local is empty there. Semantic calls then lose
    SERENA_SOCKET and silently fall back to the non-LSP path without any error.
    The real binding therefore lives on the **executor instance** (one per
    conversation); the remaining levels are fallbacks:

        1. explicit binding on the executor instance (from conv_state.workspace in create())
        2. thread-local (set by bind_repo() in single-question scripts; same thread only)
        3. lookup by repository path in _repo_sockets (registered by the batch runner)
        4. the SERENA_SOCKET environment variable
    """
    global socketless_calls
    repo = repo_hint or getattr(_binding, "repo", "") or os.getcwd()
    repo = str(Path(repo).resolve())
    socket = (socket_hint or getattr(_binding, "socket", "")
              or _repo_sockets.get(repo) or os.environ.get("SERENA_SOCKET", ""))
    if not socket:
        # Never silent: without a socket a semantic call falls back to the non-LSP
        # path, and its result looks like a success.
        socketless_calls += 1
        print(f"[swelsp] WARNING: semantic call has no socket (repo={repo});"
              f" {socketless_calls} so far, results are unreliable", flush=True)
    return repo, socket


def _call(tool: str, args: dict, repo_hint: str = "", socket_hint: str = "") -> str:
    repo, socket = resolve_binding(repo_hint, socket_hint)
    if not socket or not os.path.exists(socket):
        return (f"[swelsp] {tool} unavailable: bridge socket "
                f"{'not configured' if not socket else 'missing'}"
                ". Use bash grep/find to locate code instead.")
    with _env_lock:
        prev_cwd, prev_sock = os.environ.get("SERENA_CWD"), os.environ.get("SERENA_SOCKET")
        os.environ["SERENA_CWD"] = repo
        if socket:
            os.environ["SERENA_SOCKET"] = socket
        try:
            result = run_tool(tool, args)
        except Exception as exc:  # a broken tool must not abort the whole question
            return f"swelsp {tool} failed: {type(exc).__name__}: {exc}"
        finally:
            for key, value in (("SERENA_CWD", prev_cwd), ("SERENA_SOCKET", prev_sock)):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    return result.text or "(no output)"


class SwelspObservation(Observation):
    """Tool output.

    **The base-class `content` must be filled**: the SDK serializes it through
    `to_llm_content` into the Responses API `function_call_output`. With only
    custom fields, content is empty, the function_call has no matching output,
    and the next request fails with 400 "No tool output found for function call
    fc_…" while the tool call itself looks successful.
    """

    output: str
    tool: str = ""

    @classmethod
    def of(cls, output: str, tool: str) -> "SwelspObservation":
        return cls(content=[TextContent(text=output)], output=output, tool=tool)


class GetCodeOverviewAction(Action):
    relative_path: str = Field(description="Source file path, source directory, or repo "
                                           "root, relative to the project root.")


class ReadDefAction(Action):
    name_path_pattern: str | List[str] = Field(
        description="Symbol name pattern (glob-like). Pass a LIST to look up several "
                    "symbols in one call.")
    relative_path: Optional[str] = Field(
        default=None,
        description="Restrict the search to this file or directory whenever you can name "
                    "one — an unscoped pattern pulls in same-named, unrelated definitions.")
    show_all: Optional[bool] = Field(
        default=None,
        description="Only when you truly need every match's body at once; omit by default.")


class FindRefsAction(Action):
    name_path: str | List[str] = Field(
        description="Exact defining symbol name or name_path, preferably copied from "
                    "get_code_overview/read_def (e.g. 'MyParser/parse').")
    keyword_filter: Optional[str] = Field(
        default=None,
        description="Comma-separated keywords; keeps only references whose containing "
                    "symbol body contains every keyword.")


class _Executor(ToolExecutor):
    tool_name = ""

    def __init__(self, repo: str = "", socket: str = ""):
        # The binding lives on the executor instance, not in a thread-local: the
        # SDK calls tools on another thread.
        self.repo = repo
        self.socket = socket

    def __call__(self, action, conversation=None) -> SwelspObservation:  # noqa: ARG002
        # `kind` is the SDK's discriminator field on the Action base class, not a
        # tool argument; passing it through would be an unknown SWELSP argument.
        args = {k: v for k, v in action.model_dump().items()
                if v is not None and k not in Action.model_fields}
        return SwelspObservation.of(
            _call(self.tool_name, args, self.repo, self.socket), self.tool_name)


class GetCodeOverviewExecutor(_Executor):
    tool_name = "get_code_overview"


class ReadDefExecutor(_Executor):
    tool_name = "read_def"


class FindRefsExecutor(_Executor):
    tool_name = "find_refs"


class _SwelspTool(ToolDefinition):
    """The three tools share one shape; only Action, Executor and description differ.

    The SDK derives the tool name from the class name (camel -> snake in
    `__init_subclass__`, dropping the `_tool` suffix), so class names must be
    exact: `SwelspReadDefTool` -> `swelsp_read_def`, matching the OpenCode MCP
    tool names. The name cannot be set through constructor arguments or by
    changing __name__ afterwards.
    """

    swelsp_name: ClassVar[str] = ""
    _action_type: ClassVar[type] = Action
    _executor_cls: ClassVar[type] = _Executor

    @classmethod
    def create(cls, conv_state=None, executor: Optional[ToolExecutor] = None
               ) -> Sequence[ToolDefinition]:
        # conv_state carries the workspace: **rebind for every conversation**, not
        # only when unbound. Batch runs use a thread pool, so one thread handles
        # questions from different repositories in turn; a stale binding would
        # silently answer repository B's question from repository A's index.
        workspace = getattr(getattr(conv_state, "workspace", None), "working_dir", None)
        if workspace:
            bind_repo(workspace)
        # Pin repository and socket on the executor instance, so the calling
        # thread does not matter.
        repo, socket = resolve_binding(workspace or "")
        return [cls(
            description=NATIVE_TOOL_DESCRIPTIONS[cls.swelsp_name],
            action_type=cls._action_type,
            observation_type=SwelspObservation,
            executor=executor or cls._executor_cls(repo=repo, socket=socket),
        )]


class SwelspGetCodeOverviewTool(_SwelspTool):
    swelsp_name = "get_code_overview"
    _action_type = GetCodeOverviewAction
    _executor_cls = GetCodeOverviewExecutor


class SwelspReadDefTool(_SwelspTool):
    swelsp_name = "read_def"
    _action_type = ReadDefAction
    _executor_cls = ReadDefExecutor


class SwelspFindRefsTool(_SwelspTool):
    swelsp_name = "find_refs"
    _action_type = FindRefsAction
    _executor_cls = FindRefsExecutor


def annotated_bash(conv_state) -> List[ToolDefinition]:
    """swe-pruner's Bash tool plus enclosing-symbol annotations for grep hits.

    **This reuses their tool object and only wraps its executor**: tool name,
    description and Action type stay unchanged. A new ToolDefinition would
    derive the new name `annotated_bash`, so the model would see a different
    tool name than in the baseline configurations, adding an undeclared
    variable to the comparison.

    The annotation is shared with miniswe and opencode via
    `swelsp_core.hooks.grep`; `SWELSP_OH_GREP_HOOK=0` disables it. Any
    annotation failure returns the original observation.
    """
    from tool_utils import origin_bash

    # The annotation root cannot rely on a thread-local either: the bash tool
    # also runs on the executor thread, and an empty repository path would
    # silently produce no annotations.
    workspace = getattr(getattr(conv_state, "workspace", None), "working_dir", None)
    bound_repo, _ = resolve_binding(workspace or "")

    def annotating(inner: ToolExecutor) -> ToolExecutor:
        class _Annotating(ToolExecutor):
            def __call__(self, action, conversation=None):  # noqa: ARG002
                obs = inner(action, conversation)
                if os.environ.get("SWELSP_OH_GREP_HOOK", "1") == "0":
                    return obs
                try:
                    from swelsp_core.hooks.grep import annotate_text
                    annotated = annotate_text(obs.output, Path(bound_repo))
                except Exception:
                    return obs
                if annotated == obs.output:
                    return obs
                # The model sees `original_output`: swe-pruner's
                # BashObservation.to_llm_content renders it on the non-prune path,
                # not `output` or the base-class `content`. Changing only output
                # would leave the annotations in logs and never reach the model.
                return obs.model_copy(update={
                    "output": annotated,
                    "original_output": annotated,
                })

        return _Annotating()

    return [tool.model_copy(update={"executor": annotating(tool.executor)})
            for tool in origin_bash(conv_state)]


def swelsp_get_code_overview(conv_state) -> List[ToolDefinition]:
    return list(SwelspGetCodeOverviewTool.create(conv_state))


def swelsp_read_def(conv_state) -> List[ToolDefinition]:
    return list(SwelspReadDefTool.create(conv_state))


def swelsp_find_refs(conv_state) -> List[ToolDefinition]:
    return list(SwelspFindRefsTool.create(conv_state))


# Keys are the SDK-derived tool names (class name camel -> snake, without the
# _tool suffix); register_tool and Tool(name=...) must use them so the
# registered and tool names match.
SWELSP_TOOL_FACTORIES = {
    SwelspGetCodeOverviewTool.name: swelsp_get_code_overview,
    SwelspReadDefTool.name: swelsp_read_def,
    SwelspFindRefsTool.name: swelsp_find_refs,
}


def register_swelsp_tools(only: "List[str] | None" = None) -> List[str]:
    """Call once next to main.py's register_tool("Bash", ...); returns tool names.

    only: register only these tools (short names read_def/find_refs/
    get_code_overview or full swelsp_* names), for ablations. None = all three.
    """
    from openhands.sdk.tool import register_tool

    wanted = None
    if only is not None:
        wanted = {"swelsp_" + n.removeprefix("swelsp_") for n in only}
        unknown = wanted - set(SWELSP_TOOL_FACTORIES)
        if unknown:
            raise ValueError(f"unknown SWELSP tools: {sorted(unknown)}")
    names: List[str] = []
    for name, factory in SWELSP_TOOL_FACTORIES.items():
        if wanted is not None and name not in wanted:
            continue
        register_tool(name, factory)
        names.append(name)
    return names
