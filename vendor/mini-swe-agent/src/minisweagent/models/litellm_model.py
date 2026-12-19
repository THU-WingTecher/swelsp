import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import litellm
from pydantic import BaseModel

from minisweagent.prompt_version import resolve_prompt_version, legacy_native_descriptions
from minisweagent.models import GLOBAL_MODEL_STATS
from minisweagent.models.utils.actions_toolcall import (
    BASH_TOOL,
    format_toolcall_observation_messages,
    parse_toolcall_actions,
)
from minisweagent.models.utils.anthropic_utils import _reorder_anthropic_thinking_blocks
from minisweagent.models.utils.cache_control import set_cache_control
from minisweagent.models.utils.openai_multimodal import expand_multimodal_content
from minisweagent.models.utils.repo_map_native_toolcall import (
    parse_toolcall_actions_repo_map_native_mixed,
    with_repo_map_native_tools,
)
from minisweagent.models.utils.retry import retry
from minisweagent.models.utils.swelsp_native_toolcall import (
    parse_toolcall_actions_swelsp_native,
    parse_toolcall_actions_swelsp_native_mixed,
    swelsp_native_tool_list,
    with_swelsp_native_tools,
)
from minisweagent.models.utils.crg_native_toolcall import (
    CRG_NATIVE_TOOL_NAMES,
    parse_toolcall_actions_crg_native,
    with_crg_native_tools,
)
from minisweagent.models.utils.v15_combined_hyperlink_toolcall import (
    COMBINED_HYPERLINK_TOOL_LIST,
    parse_toolcall_actions_v15_combined_hyperlink,
)
from minisweagent.models.utils.v15_combined_hyperlink_toolcall import (
    v15_edit_opt_enabled as _v15_edit_opt_enabled,
)
from minisweagent.models.utils.v15_combined_hyperlink_toolcall import (
    v15_edit_opt_samefile_enabled as _v15_edit_opt_samefile_enabled,
)

logger = logging.getLogger("litellm_model")


def _parse_mixed_with_crg(
    tool_calls: list,
    *,
    format_error_template: str,
    fallback_parser,
) -> list[dict]:
    """Route CRG tool calls to the CRG parser, everything else to fallback."""
    if not tool_calls:
        return fallback_parser(tool_calls, format_error_template=format_error_template)
    actions: list[dict] = []
    for tool_call in tool_calls:
        name = tool_call.function.name
        if name in CRG_NATIVE_TOOL_NAMES:
            actions.extend(
                parse_toolcall_actions_crg_native(
                    [tool_call], format_error_template=format_error_template,
                )
            )
        else:
            actions.extend(
                fallback_parser(
                    [tool_call], format_error_template=format_error_template,
                )
            )
    return actions


def _merge_responses_choices(response):
    """Responses output items are one turn, not alternative completions.

    LiteLLM can split commentary and function calls into separate choices.
    mini-swe-agent consumes one assistant message, so retain both in choice zero.
    Usage is response-level and must not be summed across these choices.
    """
    if len(response.choices) < 2:
        return response
    first = response.choices[0]
    # Keep every field emitted by the Responses bridge, in output-item order.
    messages = [choice.message for choice in response.choices]
    for field in ("content", "reasoning_content"):
        values = [getattr(message, field, None) for message in messages]
        setattr(first.message, field, "\n".join(value for value in values if value) or None)
    for field in ("tool_calls", "reasoning_items", "annotations"):
        values = [item for message in messages for item in (getattr(message, field, None) or [])]
        setattr(first.message, field, values or None)
    first.finish_reason = "tool_calls" if first.message.tool_calls else response.choices[-1].finish_reason
    response.choices = [first]
    return response


class LitellmModelConfig(BaseModel):
    model_name: str
    """Model name. Highly recommended to include the provider in the model name, e.g., `anthropic/claude-sonnet-4-5-20250929`."""
    model_kwargs: dict[str, Any] = {}
    """Additional arguments passed to the API."""
    litellm_model_registry: Path | str | None = os.getenv("LITELLM_MODEL_REGISTRY_PATH")
    """Model registry for cost tracking and model metadata. See the local model guide (https://mini-swe-agent.com/latest/models/local_models/) for more details."""
    set_cache_control: Literal["default_end"] | None = None
    """Set explicit cache control markers, for example for Anthropic models"""
    cost_tracking: Literal["default", "ignore_errors"] = os.getenv("MSWEA_COST_TRACKING", "default")
    """Cost tracking mode for this model. Can be "default" or "ignore_errors" (ignore errors/missing cost info)"""
    format_error_template: str = "{{ error }}"
    """Template used when the LM's output is not in the expected format."""
    observation_template: str = (
        "{% if output.exception_info %}<exception>{{output.exception_info}}</exception>\n{% endif %}"
        "<returncode>{{output.returncode}}</returncode>\n<output>\n{{output.output}}</output>"
    )
    """Template used to render the observation after executing an action."""
    multimodal_regex: str = ""
    """Regex to extract multimodal content. Empty string disables multimodal processing."""
    swelsp_native_tools: bool = False
    """Expose native swelsp semantic navigation tools (get_code_overview, read_def, find_refs)."""
    crg_native_tools: bool = False
    """Expose CRG (code-review-graph) knowledge-graph tools (crg_get_minimal_context, crg_semantic_search, crg_query_graph)."""
    repo_map_native_tools: bool = False
    """Expose the native Aider repo_map navigation tool."""


class LitellmModel:
    abort_exceptions: list[type[Exception]] = [
        litellm.exceptions.UnsupportedParamsError,
        litellm.exceptions.NotFoundError,
        litellm.exceptions.PermissionDeniedError,
        litellm.exceptions.ContextWindowExceededError,
        litellm.exceptions.AuthenticationError,
        KeyboardInterrupt,
    ]

    def __init__(self, *, config_class: Callable = LitellmModelConfig, **kwargs):
        self.prompt_version = resolve_prompt_version()
        if self.prompt_version == "legacy":
            from minisweagent.legacy_flash_data import OBSERVATION_TEMPLATE

            kwargs = {**kwargs, "observation_template": OBSERVATION_TEMPLATE}
        self.config = config_class(**kwargs)
        if self.prompt_version == "legacy" and not self._swelsp_native_tools_enabled():
            raise ValueError("legacy Flash prompt requires swelsp_native_tools")
        if self.config.litellm_model_registry and Path(self.config.litellm_model_registry).is_file():
            litellm.utils.register_model(json.loads(Path(self.config.litellm_model_registry).read_text()))

    def _swelsp_native_tools_enabled(self) -> bool:
        return (
            self.config.swelsp_native_tools
            or os.getenv("MSWEA_SWELSP_NATIVE_TOOLS", "").strip().lower()
            in {
                "1",
                "true",
                "yes",
                "on",
            }
        )

    def _v15_edit_surface_enabled(self) -> bool:
        return _v15_edit_opt_enabled() or _v15_edit_opt_samefile_enabled()

    def _swelsp_native_env_enabled(self) -> bool:
        return os.getenv("MSWEA_SWELSP_NATIVE_TOOLS", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

    def _crg_native_tools_enabled(self) -> bool:
        return (
            self.config.crg_native_tools
            or os.getenv("MSWEA_CRG_NATIVE_TOOLS", "").strip().lower()
            in {
                "1",
                "true",
                "yes",
                "on",
            }
        )

    def _repo_map_native_tools_enabled(self) -> bool:
        return (
            self.config.repo_map_native_tools
            or os.getenv("MSWEA_REPO_MAP_NATIVE_TOOLS", "").strip().lower()
            in {
                "1",
                "true",
                "yes",
                "on",
            }
        )

    def _query(self, messages: list[dict[str, str]], **kwargs):
        if self._v15_edit_surface_enabled():
            # v15-edit-opt (canonical-of-record, V15_EDIT_OPT_REPORT.md):
            # 7-tool surface with hyper-linked read_symbol; bridge appends
            # POST_EDIT_CONTEXT after successful edits and SERENA_FAIL_PAYLOAD
            # on failed edits (forwarded by the pilot script).
            #   - edit_opt:        cross-file-only annotations.
            #   - edit_opt_samefile (the `hyperlink` experiment): full filter
            #                       — annotates same-file def-outside-body
            #                       refs in addition to cross-file.
            tools = COMBINED_HYPERLINK_TOOL_LIST
            if self._swelsp_native_tools_enabled():
                tools = with_swelsp_native_tools(tools)
        elif self._swelsp_native_tools_enabled():
            # native swe-agent swelsp surface. No MCP server; each
            # function call is translated into `swelsp_core.cli call <tool>`.
            # gated trace_analysis addition.
            tools = swelsp_native_tool_list()
        else:
            tools = [BASH_TOOL]
        if self._repo_map_native_tools_enabled():
            tools = with_repo_map_native_tools(tools)
        if self._crg_native_tools_enabled():
            tools = with_crg_native_tools(tools)
        if self.prompt_version == "legacy":
            tools = legacy_native_descriptions(tools)
        try:
            # make the per-request timeout explicit and tunable.
            # litellm's own default is 600s, which is long enough that a
            # stalled provider plus the retry ladder can hold a single step
            # for hours. model_kwargs still wins if a config sets `timeout`.
            call_kwargs = {
                "timeout": float(os.getenv("MSWEA_MODEL_TIMEOUT_S", "600")),
                **(self.config.model_kwargs | kwargs),
            }
            response = litellm.completion(
                model=self.config.model_name,
                messages=messages,
                tools=tools,
                **call_kwargs,
            )
            if call_kwargs.get("n", 1) == 1 and len(getattr(response, "choices", [])) > 1:
                # Reuse the pinned LiteLLM route decision, not a model-name guess.
                from litellm.main import responses_api_bridge_check

                model, provider, _, _ = litellm.get_llm_provider(
                    model=self.config.model_name,
                    custom_llm_provider=call_kwargs.get("custom_llm_provider"),
                )
                info, _ = responses_api_bridge_check(
                    model=model, custom_llm_provider=provider, tools=tools,
                    reasoning_effort=call_kwargs.get("reasoning_effort"),
                    web_search_options=call_kwargs.get("web_search_options"),
                )
                if info.get("mode") == "responses":
                    response = _merge_responses_choices(response)
            return response
        except litellm.exceptions.AuthenticationError as e:
            e.message += " You can permanently set your API key with `mini-extra config set KEY VALUE`."
            raise e

    def _prepare_messages_for_api(self, messages: list[dict]) -> list[dict]:
        prepared = [{k: v for k, v in msg.items() if k != "extra"} for msg in messages]
        prepared = _reorder_anthropic_thinking_blocks(prepared)
        return set_cache_control(prepared, mode=self.config.set_cache_control)

    def query(self, messages: list[dict[str, str]], **kwargs) -> dict:
        for attempt in retry(logger=logger, abort_exceptions=self.abort_exceptions):
            with attempt:
                self.transport_attempts = getattr(self, "transport_attempts", 0) + 1
                try:
                    response = self._query(self._prepare_messages_for_api(messages), **kwargs)
                except Exception as exc:
                    failures = getattr(self, "transport_failures", [])
                    failures.append({"attempt": self.transport_attempts,
                                     "instance_id": getattr(self,"instance_id",None),
                                     "error_type": type(exc).__name__,
                                     "status_code": getattr(exc, "status_code", None),
                                     "usage_unknown": True})
                    self.transport_failures = failures
                    raise
        cost_output = self._calculate_cost(response)
        GLOBAL_MODEL_STATS.add(cost_output["cost"])
        message = response.choices[0].message.model_dump()
        message["extra"] = {
            "actions": self._parse_actions(response),
            "response": response.model_dump(),
            **cost_output,
            "timestamp": time.time(),
        }
        return message

    def _calculate_cost(self, response) -> dict[str, float]:
        try:
            cost = litellm.cost_calculator.completion_cost(response, model=self.config.model_name)
            if cost <= 0.0:
                raise ValueError(f"Cost must be > 0.0, got {cost}")
        except Exception as e:
            cost = 0.0
            if self.config.cost_tracking != "ignore_errors":
                msg = (
                    f"Error calculating cost for model {self.config.model_name}: {e}, perhaps it's not registered? "
                    "You can ignore this issue from your config file with cost_tracking: 'ignore_errors' or "
                    "globally with export MSWEA_COST_TRACKING='ignore_errors'. "
                    "Alternatively check the 'Cost tracking' section in the documentation at "
                    "https://klieret.short.gy/mini-local-models. "
                    " Still stuck? Please open a github issue at https://github.com/SWE-agent/mini-swe-agent/issues/new/choose!"
                )
                logger.critical(msg)
                raise RuntimeError(msg) from e
        return {"cost": cost}

    def _parse_actions(self, response) -> list[dict]:
        """Parse tool calls from the response. Raises FormatError if unknown tool."""
        tool_calls = response.choices[0].message.tool_calls or []
        crg_enabled = self._crg_native_tools_enabled()
        repo_map_enabled = self._repo_map_native_tools_enabled()
        if self._v15_edit_surface_enabled():
            if self._swelsp_native_tools_enabled():
                base_parser = lambda tc, **kw: parse_toolcall_actions_swelsp_native_mixed(
                    tc,
                    format_error_template=kw.get("format_error_template", self.config.format_error_template),
                    fallback_parser=parse_toolcall_actions_v15_combined_hyperlink,
                )
            else:
                base_parser = parse_toolcall_actions_v15_combined_hyperlink
        elif self._swelsp_native_tools_enabled():
            base_parser = parse_toolcall_actions_swelsp_native
        else:
            base_parser = parse_toolcall_actions

        if repo_map_enabled:
            fallback_parser = base_parser
            base_parser = lambda tc, **kw: parse_toolcall_actions_repo_map_native_mixed(
                tc,
                format_error_template=kw.get("format_error_template", self.config.format_error_template),
                fallback_parser=fallback_parser,
            )

        if crg_enabled:
            return _parse_mixed_with_crg(
                tool_calls,
                format_error_template=self.config.format_error_template,
                fallback_parser=base_parser,
            )
        return base_parser(tool_calls, format_error_template=self.config.format_error_template)

    def format_message(self, **kwargs) -> dict:
        return expand_multimodal_content(kwargs, pattern=self.config.multimodal_regex)

    def format_observation_messages(
        self, message: dict, outputs: list[dict], template_vars: dict | None = None
    ) -> list[dict]:
        """Format execution outputs into tool result messages."""
        actions = message.get("extra", {}).get("actions", [])
        return format_toolcall_observation_messages(
            actions=actions,
            outputs=outputs,
            observation_template=self.config.observation_template,
            template_vars=template_vars,
            multimodal_regex=self.config.multimodal_regex,
        )

    def get_template_vars(self, **kwargs) -> dict[str, Any]:
        return self.config.model_dump()

    def serialize(self) -> dict:
        return {
            "info": {
                "config": {
                    "model": self.config.model_dump(mode="json"),
                    "model_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                    **({"prompt_version": "legacy"} if self.prompt_version == "legacy" else {}),
                },
            }
        }
