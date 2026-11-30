from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tomllib
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import MCPToolError, ToolContractError, ToolNotAllowed
from ..mcp.spec import ToolSpec, validate_tool_args, validate_tool_result

log = logging.getLogger("bb.mcp")


@dataclass
class ServerConfig:
    id: str
    command: str = sys.executable
    args: list[str] = field(default_factory=list)
    transport: str = "stdio"
    url: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    call_timeout: float = 60.0
    startup_timeout: float = 20.0
    max_concurrency: int = 8


def default_server_configs() -> list[ServerConfig]:
    return [
        ServerConfig(
            id="review-tools",
            command=sys.executable,
            args=["-m", "bb.servers.review_tools"],
        )
    ]


def load_mcp_config(path: str | Path) -> list[ServerConfig]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    servers = (data.get("mcp") or {}).get("servers") or {}
    configs: list[ServerConfig] = []
    for server_id, cfg in servers.items():
        configs.append(
            ServerConfig(
                id=server_id,
                command=cfg.get("command", sys.executable),
                args=list(cfg.get("args", [])),
                transport=cfg.get("transport", "stdio"),
                url=cfg.get("url"),
                env=dict(cfg.get("env", {})),
                call_timeout=float(cfg.get("call_timeout", 60.0)),
                startup_timeout=float(cfg.get("startup_timeout", 20.0)),
                max_concurrency=int(cfg.get("max_concurrency", 8)),
            )
        )
    return configs


class MCPManager:
    def __init__(
        self,
        configs: list[ServerConfig] | None = None,
        *,
        allow_write: bool = False,
    ) -> None:
        self.configs = configs if configs is not None else default_server_configs()
        self.allow_write = allow_write
        self._sessions: dict[str, Any] = {}
        self._stacks: dict[str, AsyncExitStack] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._timeouts: dict[str, float] = {}
        self.startup_errors: dict[str, str] = {}
        self.tool_catalog: dict[str, list[dict[str, Any]]] = {}
        self._started = False
        self._start_lock = asyncio.Lock()

    @property
    def server_ids(self) -> set[str]:
        return set(self._sessions)

    async def start(self) -> None:
        async with self._start_lock:
            if self._started:
                return
            self.startup_errors.clear()
            for cfg in self.configs:
                try:
                    await self._connect(cfg)
                    log.info(
                        "MCP server %s connected (%d tools)", cfg.id, len(self.tool_catalog.get(cfg.id, []))
                    )
                except Exception as exc:  # noqa: BLE001 - server availability is not fatal at startup
                    self.startup_errors[cfg.id] = repr(exc)
                    log.warning("MCP server %s failed to start: %r", cfg.id, exc)
            self._started = True

    async def _connect(self, cfg: ServerConfig) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        stack = AsyncExitStack()
        await stack.__aenter__()
        try:
            if cfg.transport != "stdio":
                raise MCPToolError(f"transport {cfg.transport!r} is not supported in v1")
            env = {**os.environ, **cfg.env}
            params = StdioServerParameters(command=cfg.command, args=list(cfg.args), env=env)
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await asyncio.wait_for(session.initialize(), timeout=cfg.startup_timeout)
            tools = await asyncio.wait_for(session.list_tools(), timeout=cfg.startup_timeout)
        except BaseException:
            await stack.aclose()
            raise
        self._sessions[cfg.id] = session
        self._stacks[cfg.id] = stack
        self._semaphores[cfg.id] = asyncio.Semaphore(max(1, cfg.max_concurrency))
        self._timeouts[cfg.id] = cfg.call_timeout
        self.tool_catalog[cfg.id] = [
            {"name": t.name, "description": t.description, "input_schema": t.inputSchema}
            for t in tools.tools
        ]

    async def call(self, spec: ToolSpec, args: Any, *, tracer=None) -> Any:
        if spec.side_effect == "write" and not self.allow_write:
            raise ToolNotAllowed(f"tool {spec.name!r} is a write tool; writes are disabled by default")
        session = self._sessions.get(spec.server)
        if session is None:
            detail = self.startup_errors.get(spec.server, "server is not connected")
            raise MCPToolError(f"MCP server {spec.server!r} unavailable: {detail}")
        # P0-2: enforce the input contract here, so both the LLM tool path and
        # the MCPToolEngine path pass through the same validation function.
        args = validate_tool_args(spec, args)
        semaphore = self._semaphores[spec.server]
        timeout = self._timeouts[spec.server]
        arguments = args.model_dump(mode="json") if hasattr(args, "model_dump") else dict(args)
        last_error: Exception | None = None
        for attempt in range(2):
            span_ctx = (
                tracer.span("mcp.tool_call", server=spec.server, tool=spec.tool)
                if tracer is not None
                else nullcontext(None)
            )
            try:
                async with semaphore:
                    with span_ctx:
                        result = await asyncio.wait_for(
                            session.call_tool(spec.tool, arguments=arguments),
                            timeout=timeout,
                        )
                data = _parse_tool_result(result)
                return validate_tool_result(spec, data)
            except (ToolContractError, ToolNotAllowed):
                raise
            except TimeoutError as exc:
                last_error = MCPToolError(f"MCP tool {spec.server}.{spec.tool} timed out after {timeout}s")
                last_error.__cause__ = exc
                if attempt == 0:
                    await asyncio.sleep(0.3)
                    continue
            except MCPToolError:
                raise
            except Exception as exc:  # noqa: BLE001 - transport failure: retry once
                last_error = MCPToolError(f"MCP tool {spec.server}.{spec.tool} failed: {exc!r}")
                last_error.__cause__ = exc
                if attempt == 0:
                    await asyncio.sleep(0.3)
                    continue
        assert last_error is not None
        raise last_error

    async def stop(self) -> None:
        async with self._start_lock:
            for server_id in list(self._stacks):
                try:
                    await self._stacks[server_id].aclose()
                except Exception as exc:  # noqa: BLE001
                    log.warning("error closing MCP server %s: %r", server_id, exc)
            self._stacks.clear()
            self._sessions.clear()
            self._semaphores.clear()
            self._timeouts.clear()
            self.tool_catalog.clear()
            self._started = False


def _parse_tool_result(result: Any) -> Any:
    if getattr(result, "isError", False) or getattr(result, "is_error", False):
        raise MCPToolError(f"MCP tool returned an error: {_result_text(result)[:500]}")
    structured = getattr(result, "structuredContent", None)
    if structured is None:
        structured = getattr(result, "structured_content", None)
    if structured is not None:
        return _unwrap_result(structured)
    text = _result_text(result).strip()
    if not text:
        return {}
    try:
        return _unwrap_result(json.loads(text))
    except json.JSONDecodeError:
        return {"text": text}


def _unwrap_result(data: Any) -> Any:
    if isinstance(data, dict) and set(data.keys()) == {"result"}:
        return data["result"]
    return data


def _result_text(result: Any) -> str:
    parts: list[str] = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "\n".join(parts)