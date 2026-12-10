"""Tool registry with per-agent allowlists enforced in code.

A model may *request* a tool, but the registry decides: the tool must be on the calling
agent's allowlist, its arguments must validate against the tool's input model, and it runs
under a timeout. Tools are read-only unless declared otherwise, and agents are never granted
tools that file, send or otherwise act outside the system (principle 12).
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from lexgraph.common.errors import LexGraphError


class ToolPermissionError(LexGraphError):
    """An agent requested a tool outside its allowlist."""


class ToolInvocationError(LexGraphError):
    """Invalid tool arguments, a tool timeout, or a tool failure."""


@dataclass(frozen=True, slots=True)
class ToolSpec[I: BaseModel, O: BaseModel]:
    name: str
    description: str
    input_model: type[I]
    output_model: type[O]
    handler: Callable[[I], Awaitable[O]]
    timeout_seconds: float = 30.0
    read_only: bool = True

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_model.model_json_schema(),
        }


class ToolRegistry:
    def __init__(
        self,
        tools: list[ToolSpec[Any, Any]],
        allowlists: Mapping[str, frozenset[str]],
    ) -> None:
        self._tools = {tool.name: tool for tool in tools}
        if len(self._tools) != len(tools):
            raise ValueError("duplicate tool names")
        for agent, names in allowlists.items():
            unknown = names - self._tools.keys()
            if unknown:
                raise ValueError(f"allowlist for {agent} names unknown tools {sorted(unknown)}")
            writers = [n for n in names if not self._tools[n].read_only]
            if writers:
                raise ValueError(f"agents may not hold write tools: {agent} -> {writers}")
        self._allowlists = dict(allowlists)

    def available(self, agent: str) -> list[dict[str, Any]]:
        return [self._tools[n].describe() for n in sorted(self._allowlists.get(agent, ()))]

    async def invoke(self, agent: str, name: str, arguments: Mapping[str, Any]) -> BaseModel:
        if name not in self._allowlists.get(agent, frozenset()):
            raise ToolPermissionError(f"agent {agent!r} may not call tool {name!r}")
        tool = self._tools[name]
        try:
            parsed = tool.input_model.model_validate(dict(arguments))
        except ValidationError as error:
            raise ToolInvocationError(
                f"{name}: invalid arguments: {error.error_count()} errors"
            ) from error
        try:
            async with asyncio.timeout(tool.timeout_seconds):
                result = await tool.handler(parsed)
        except TimeoutError as error:
            raise ToolInvocationError(f"{name}: timed out after {tool.timeout_seconds}s") from error
        validated: BaseModel = tool.output_model.model_validate(result)
        return validated
