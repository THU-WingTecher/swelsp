"""swelsp 的三个语义工具，接到 OpenHands SDK 上。

三个 harness 的接入形状各不相同，这里是第三种：

    miniswe    native toolcall schema（harness 自己解析 <tool_call>）
    opencode   MCP server + PATH shim
    OpenHands  **进程内注册 ToolDefinition** —— 不需要 MCP，也不需要 shim

所以这个文件只做两件事：把 swelsp 的三个工具包成 Action/Observation/Executor，
以及解决"哪个仓库"的问题。工具描述一律取自
`swelsp_core.native_desc.NATIVE_TOOL_DESCRIPTIONS`——三个 harness 给模型看的
必须是同一套文案，否则三方对比里"工具描述"就成了未受控变量。

**并发注意**：`swelsp_core.runtime` 从 `SERENA_CWD` 读目标仓库，那是进程级
环境变量，而 SWE-QA 的 main.py 可以开 `CONCURRENT_WORKERS>1` 个线程、每个线程
跑不同仓库的题。所以每次调用都在锁里换 env 再换回来。锁把 bridge 调用串行化，
是明知的代价：换成并发写同一个 env 等于随机把 A 仓库的问题问到 B 仓库上。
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

# 当前对话绑定的仓库与 bridge。main.py 是"一个 repo 多道题"，所以按 repo 设一次即可。
_binding = threading.local()
_env_lock = threading.Lock()



# repo 绝对路径 -> 该 repo 的 bridge socket。批量跑时由 runner 在起 bridge 后登记，
# 之后每个对话按自己的 workspace 自动取对应的 socket。
_repo_sockets: dict[str, str] = {}


def register_repo_socket(repo_path: str | Path, serena_socket: str) -> None:
    _repo_sockets[str(Path(repo_path).resolve())] = serena_socket


def bind_repo(repo_path: str | Path, serena_socket: Optional[str] = None) -> None:
    """把后续的 swelsp 调用绑到某个仓库（每道题开跑前调一次）。"""
    repo = str(Path(repo_path).resolve())
    _binding.repo = repo
    _binding.socket = (serena_socket or _repo_sockets.get(repo)
                       or os.environ.get("SERENA_SOCKET", ""))


def _current_repo() -> str:
    return getattr(_binding, "repo", "") or os.getcwd()


socketless_calls = 0


def resolve_binding(repo_hint: str = "", socket_hint: str = "") -> tuple[str, str]:
    """定出这次调用该用哪个仓库、哪个 bridge。

    **为什么不能只靠 thread-local**:SDK 在执行器线程里跑工具调用,而绑定是在
    建对话的线程里做的,跨线程 thread-local 就是空的 —— 实测 v4-flash 72 次
    语义调用里 64 次拿不到 SERENA_SOCKET、v4-pro 56/58 次失败,而工具照样返回
    "结果"(只是退化成了无 LSP 的路径),没有一处报错。所以真正的绑定挂在
    **执行器实例**上(每个对话一个),下面几级只是兜底:

        1. 执行器实例上的显式绑定(create() 时从 conv_state.workspace 取)
        2. thread-local(单题脚本里 bind_repo() 设的,同线程才有)
        3. 按仓库路径从 _repo_sockets 回查(批量跑时 runner 登记过)
        4. 环境变量 SERENA_SOCKET
    """
    global socketless_calls
    repo = repo_hint or getattr(_binding, "repo", "") or os.getcwd()
    repo = str(Path(repo).resolve())
    socket = (socket_hint or getattr(_binding, "socket", "")
              or _repo_sockets.get(repo) or os.environ.get("SERENA_SOCKET", ""))
    if not socket:
        # 绝不静默:没有 socket 的语义调用会退化成非 LSP 路径,结果看着像成功
        socketless_calls += 1
        print(f"[swelsp] WARNING: 语义调用没有 socket(repo={repo});"
              f" 已累计 {socketless_calls} 次,结果不可信", flush=True)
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
        except Exception as exc:  # 工具坏掉不该打死整道题
            return f"swelsp {tool} failed: {type(exc).__name__}: {exc}"
        finally:
            for key, value in (("SERENA_CWD", prev_cwd), ("SERENA_SOCKET", prev_sock)):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    return result.text or "(no output)"


class SwelspObservation(Observation):
    """工具输出。

    **必须填基类的 `content`**：SDK 走 `to_llm_content`（由 `content` 拼出）
    序列化成 Responses API 的 `function_call_output`。只填自定义字段的话
    content 为空，那一轮的 function_call 就没有配对的 output，下一次请求
    直接 400 "No tool output found for function call fc_…"，而且工具本身
    看起来调用成功——是个静默失败。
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
        # 绑定跟着执行器实例走,不放 thread-local:SDK 在别的线程里调工具。
        self.repo = repo
        self.socket = socket

    def __call__(self, action, conversation=None) -> SwelspObservation:  # noqa: ARG002
        # `kind` 是 SDK 给 Action 基类加的判别字段，不是工具参数——透传过去
        # swelsp 会当成未知参数。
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
    """三个工具形状相同，只差 Action/Executor/描述。

    工具名由 SDK 从类名推导（`__init_subclass__` 里 camel→snake，去掉 `_tool`
    后缀），所以类名必须写实：`SwelspReadDefTool` → `swelsp_read_def`，与
    opencode MCP 侧的工具名对齐。名字不能靠构造参数改，也不能事后改 __name__。
    """

    swelsp_name: ClassVar[str] = ""
    _action_type: ClassVar[type] = Action
    _executor_cls: ClassVar[type] = _Executor

    @classmethod
    def create(cls, conv_state=None, executor: Optional[ToolExecutor] = None
               ) -> Sequence[ToolDefinition]:
        # conv_state 带着 workspace：**每个对话都按它重绑一次**，不能只在未绑定
        # 时兜底——批量跑是线程池，一个线程会先后处理不同仓库的题，留着上一题的
        # 绑定就会拿 A 仓库的索引回答 B 仓库的问题，而且不报错。
        workspace = getattr(getattr(conv_state, "workspace", None), "working_dir", None)
        if workspace:
            bind_repo(workspace)
        # 把仓库与 socket 定死在执行器实例上,这样工具在哪个线程被调都不影响。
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
    """swe-pruner 的 Bash 工具 + grep 命中行的符号归属注解。

    **拿的就是他们那个工具对象，只把执行器换成包了一层的**：工具名、描述、
    Action 类型全部原样。自己新建一个 ToolDefinition 的话，类名会推导出
    `annotated_bash` 这个新工具名——模型在 swelsp 臂看到的工具名就和
    vanilla/pruner 臂不一样了，对比里凭空多一个没人声明的变量。

    注解本身与 miniswe / opencode 共用 `swelsp_core.hooks.grep`；
    `SWELSP_OH_GREP_HOOK=0` 关闭。注解失败一律返回原观察。
    """
    from tool_utils import origin_bash

    # 注解的根目录也不能靠 thread-local:bash 工具同样在执行器线程里被调,
    # 取到空的仓库路径就会静默地一条注解都不产。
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
                # 模型实际看到的是 `original_output`：swe-pruner 的
                # BashObservation.to_llm_content 在非 prune 路径下渲染的是它，
                # 不是 `output`,更不是基类的 `content`。只改 output 的话注解
                # 全在日志里、一个字也到不了模型——静默失败。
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


# 键是 SDK 推导出的工具名（类名 camel→snake，去 _tool 后缀）——register_tool
# 与 Tool(name=...) 必须用它，否则注册名与工具名对不上。
SWELSP_TOOL_FACTORIES = {
    SwelspGetCodeOverviewTool.name: swelsp_get_code_overview,
    SwelspReadDefTool.name: swelsp_read_def,
    SwelspFindRefsTool.name: swelsp_find_refs,
}


def register_swelsp_tools(only: "List[str] | None" = None) -> List[str]:
    """在 main.py 的 register_tool("Bash", ...) 旁边调一次，返回工具名。

    only: 只注册这些工具(短名 read_def/find_refs/get_code_overview 或全名
    swelsp_*)，用于消融臂。None = 全部三个。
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
