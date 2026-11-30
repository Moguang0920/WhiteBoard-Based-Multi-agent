from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from ..errors import ToolContractError


@dataclass(frozen=True)
class ToolSpec:
    """A typed binding between an LLM-visible tool and an MCP tool.

    `input` / `output` are Pydantic contracts. The LLM sees the JSON schema
    generated from `input`; the MCP result is validated by `output` before it
    enters the model context.
    """

    name: str
    server: str
    tool: str
    input: type[BaseModel] | None = None
    output: type[BaseModel] | None = None
    side_effect: Literal["read", "write"] = "read"
    description: str = ""


def openai_tool_definition(spec: ToolSpec) -> dict[str, Any]:
    params = spec.input.model_json_schema() if spec.input is not None else {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description or spec.tool,
            "parameters": params,
        },
    }


def validate_tool_args(
    spec: ToolSpec, raw: str | dict[str, Any] | BaseModel
) -> BaseModel | dict[str, Any]:
    """Normalize and validate tool arguments against the tool's input contract.

    Accepts three shapes: a JSON string, a dict, or an already-instantiated
    Pydantic model. When `spec.input` is declared, the result is always a
    validated instance of that model (or a `ToolContractError`). This is the
    single validation function shared by both the LLM tool path and the
    `MCPToolEngine` path (see P0-2).
    """
    if spec.input is None:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ToolContractError(f"{spec.name}: arguments are not valid JSON: {exc}") from exc
        return raw
    if isinstance(raw, spec.input):
        return raw
    if isinstance(raw, BaseModel):
        raw = raw.model_dump()
    elif isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ToolContractError(f"{spec.name}: arguments are not valid JSON: {exc}") from exc
    try:
        return spec.input.model_validate(raw)
    except Exception as exc:
        raise ToolContractError(f"{spec.name}: arguments violate {spec.input.__name__}: {exc}") from exc


def validate_tool_result(spec: ToolSpec, data: Any) -> Any:
    if spec.output is None:
        return data
    if isinstance(data, spec.output):
        return data
    try:
        return spec.output.model_validate(data)
    except Exception as exc:
        raise ToolContractError(f"{spec.name}: result violates {spec.output.__name__}: {exc}") from exc