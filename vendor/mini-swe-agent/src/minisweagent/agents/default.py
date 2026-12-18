"""Basic agent class. See https://mini-swe-agent.com/latest/advanced/control_flow/ for visual explanation
or https://minimal-agent.com for a tutorial on the basic building principles.
"""

import json
import logging
import traceback
from pathlib import Path

from jinja2 import StrictUndefined, Template
from pydantic import BaseModel

from minisweagent import Environment, Model, __version__
from minisweagent.agents.trace_hook import AgentTraceHook
from minisweagent.exceptions import InterruptAgentFlow, LimitsExceeded
from minisweagent.utils.serialize import recursive_merge
import time
import os


class AgentConfig(BaseModel):
    """Check the config files in minisweagent/config for example settings."""

    system_template: str
    """Template for the system message (the first message)."""
    instance_template: str
    """Template for the first user message specifying the task (the second message overall)."""
    step_limit: int = 0
    """Maximum number of steps the agent can take."""
    cost_limit: float = 3.0
    """Stop agent after exceeding (!) this cost."""
    wall_clock_limit: float = float(os.getenv("MSWEA_WALL_CLOCK_LIMIT_S", "0"))
    """Stop the agent after this many seconds of wall-clock time (0 = off).

    The step and cost limits cannot bound elapsed time: a step that stalls in
    provider retries never increments either counter."""
    output_path: Path | None = None
    """Save the trajectory to this path."""
    trace_path: Path | None = None
    """Optional JSONL path for compact run/tool tracing."""
    trace_enabled: bool = False
    """When true, write trace events to trace_path or events.jsonl."""


class DefaultAgent:
    def __init__(self, model: Model, env: Environment, *, config_class: type = AgentConfig, **kwargs):
        """See the `AgentConfig` class for permitted keyword arguments."""
        # Use the model's frozen selection so tools, observations and system
        # cannot drift if the process environment changes after model creation.
        if getattr(model, "prompt_version", "current") == "legacy":
            from minisweagent.legacy_flash_data import SYSTEM_TEMPLATE

            kwargs = {**kwargs, "system_template": SYSTEM_TEMPLATE}
        self.config = config_class(**kwargs)
        self.messages: list[dict] = []
        self.model = model
        self.env = env
        self.extra_template_vars = {}
        self.logger = logging.getLogger("agent")
        self.cost = 0.0
        self.n_calls = 0
        self._started_at = time.time()
        trace_path = self.config.trace_path
        if trace_path is None and self.config.trace_enabled and self.config.output_path:
            trace_path = self.config.output_path.with_name("events.jsonl")
        self.trace_hook = AgentTraceHook.from_settings(trace_path, self.config.trace_enabled)

    def get_template_vars(self, **kwargs) -> dict:
        return recursive_merge(
            self.config.model_dump(),
            self.env.get_template_vars(),
            self.model.get_template_vars(),
            {"n_model_calls": self.n_calls, "model_cost": self.cost},
            self.extra_template_vars,
            kwargs,
        )

    def _render_template(self, template: str) -> str:
        return Template(template, undefined=StrictUndefined).render(**self.get_template_vars())

    def add_messages(self, *messages: dict) -> list[dict]:
        self.logger.debug(messages)  # set log level to debug to see
        self.messages.extend(messages)
        return list(messages)

    def handle_uncaught_exception(self, e: Exception) -> list[dict]:
        return self.add_messages(
            self.model.format_message(
                role="exit",
                content=str(e),
                extra={
                    "exit_status": type(e).__name__,
                    "submission": "",
                    "exception_str": str(e),
                    "traceback": traceback.format_exc(),
                },
            )
        )

    def run(self, task: str = "", **kwargs) -> dict:
        """Run step() until agent is finished. Returns dictionary with exit_status, submission keys."""
        self.extra_template_vars |= {"task": task, **kwargs}
        self.messages = []
        self.add_messages(
            self.model.format_message(role="system", content=self._render_template(self.config.system_template)),
            self.model.format_message(role="user", content=self._render_template(self.config.instance_template)),
        )
        self.trace_hook.emit(
            "init",
            task=task,
            agent_type=f"{self.__class__.__module__}.{self.__class__.__name__}",
            model_type=f"{self.model.__class__.__module__}.{self.model.__class__.__name__}",
            env_type=f"{self.env.__class__.__module__}.{self.env.__class__.__name__}",
        )
        while True:
            try:
                self.step()
            except InterruptAgentFlow as e:
                self.add_messages(*e.messages)
            except Exception as e:
                self.handle_uncaught_exception(e)
                raise
            finally:
                self.save(self.config.output_path)
            if self.messages[-1].get("role") == "exit":
                break
        self.trace_hook.emit("exit", **self.messages[-1].get("extra", {}))
        return self.messages[-1].get("extra", {})

    def step(self) -> list[dict]:
        """Query the LM, execute actions."""
        return self.execute_actions(self.query())

    def query(self) -> dict:
        """Query the model and return model messages. Override to add hooks."""
        if 0 < self.config.step_limit <= self.n_calls or 0 < self.config.cost_limit <= self.cost:
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "LimitsExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            )
        if 0 < self.config.wall_clock_limit <= (time.time() - self._started_at):
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "WallClockExceeded",
                    "extra": {"exit_status": "WallClockExceeded", "submission": ""},
                }
            )
        self.n_calls += 1
        message = self.model.query(self.messages)
        self.cost += message.get("extra", {}).get("cost", 0.0)
        self.add_messages(message)
        self.trace_hook.emit_model_response(n_calls=self.n_calls, cost=self.cost, message=message)
        return message

    def execute_actions(self, message: dict) -> list[dict]:
        """Execute actions in message, add observation messages, return them."""
        outputs = []
        for action in message.get("extra", {}).get("actions", []):
            self.trace_hook.emit_tool_use(action)
            try:
                output = self.env.execute(action)
            except InterruptAgentFlow as e:
                self.trace_hook.emit(
                    "tool_interrupt",
                    tool_name=action.get("tool_name") or "bash",
                    tool_call_id=action.get("tool_call_id"),
                    interrupt_type=type(e).__name__,
                )
                raise
            except Exception as e:
                self.trace_hook.emit(
                    "tool_exception",
                    tool_name=action.get("tool_name") or "bash",
                    tool_call_id=action.get("tool_call_id"),
                    exception_type=type(e).__name__,
                    exception=str(e),
                )
                raise
            self.trace_hook.emit_tool_result(action, output)
            outputs.append(output)
        return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))

    def serialize(self, *extra_dicts) -> dict:
        """Serialize agent state to a json-compatible nested dictionary for saving."""
        last_message = self.messages[-1] if self.messages else {}
        last_extra = last_message.get("extra", {})
        agent_data = {
            "info": {
                "model_stats": {
                    "instance_cost": self.cost,
                    "api_calls": self.n_calls,
                },
                "config": {
                    "agent": self.config.model_dump(mode="json"),
                    "agent_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                },
                "mini_version": __version__,
                "exit_status": last_extra.get("exit_status", ""),
                "submission": last_extra.get("submission", ""),
            },
            "messages": self.messages,
            "trajectory_format": "mini-swe-agent-1.1",
        }
        return recursive_merge(agent_data, self.model.serialize(), self.env.serialize(), *extra_dicts)

    def save(self, path: Path | None, *extra_dicts) -> dict:
        """Save the trajectory of the agent to a file if path is given. Returns full serialized data.
        You can pass additional dictionaries with extra data to be (recursively) merged into the output data.
        """
        data = self.serialize(*extra_dicts)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2))
        return data
