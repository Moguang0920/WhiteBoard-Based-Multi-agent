from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import BaseModel

from .context import ContextProvider, TriggeredContext
from .engine import Engine
from .mcp.spec import ToolSpec
from .subscription import Subscription, new_subscription


@dataclass
class AgentSpec:
    name: str
    description: str
    subscriptions: list[Subscription]
    publish_types: list[type[BaseModel]]
    engine: Engine
    tools: list[ToolSpec] = field(default_factory=list)
    context_provider: ContextProvider = field(default_factory=TriggeredContext)
    max_concurrency: int = 4
    max_retries: int = 1
    allow_self_consume: bool = False
    semaphore: asyncio.Semaphore = field(init=False)

    def __post_init__(self) -> None:
        self.semaphore = asyncio.Semaphore(max(1, self.max_concurrency))

    @property
    def subscribed_types(self) -> set[str]:
        """All artifact types this agent subscribes to (the read scope)."""
        types: set[str] = set()
        for sub in self.subscriptions:
            types.update(sub.type_counts)
        return types


class AgentBuilder:
    def __init__(self, name: str):
        self.name = name
        self._description = name
        self._subscriptions: list[Subscription] = []
        self._publish_types: list[type[BaseModel]] = []
        self._engine: Engine | None = None
        self._tools: list[ToolSpec] = []
        self._context: ContextProvider = TriggeredContext()
        self._max_concurrency = 4
        self._max_retries = 1
        self._allow_self_consume = False

    def description(self, text: str) -> AgentBuilder:
        self._description = text
        return self

    def consumes(
        self,
        *types: type[BaseModel],
        where: Callable[[BaseModel], bool] | None = None,
        from_agents: set[str] | None = None,
        tags: set[str] | None = None,
    ) -> AgentBuilder:
        from .artifacts import type_name_of

        if not types:
            raise ValueError("consumes() needs at least one artifact type")
        names = [type_name_of(t) for t in types]
        self._subscriptions.append(
            new_subscription(names, where=where, from_agents=from_agents, tags=tags)
        )
        return self

    def publishes(self, *types: type[BaseModel]) -> AgentBuilder:
        self._publish_types.extend(types)
        return self

    def engine(self, engine: Engine) -> AgentBuilder:
        self._engine = engine
        return self

    def tools(self, *specs: ToolSpec) -> AgentBuilder:
        self._tools.extend(specs)
        return self

    def context(self, provider: ContextProvider) -> AgentBuilder:
        self._context = provider
        return self

    def max_concurrency(self, n: int) -> AgentBuilder:
        self._max_concurrency = n
        return self

    def max_retries(self, n: int) -> AgentBuilder:
        self._max_retries = n
        return self

    def allow_self_consume(self, enabled: bool = True) -> AgentBuilder:
        self._allow_self_consume = enabled
        return self

    def build(self) -> AgentSpec:
        if not self._subscriptions:
            raise ValueError(f"agent {self.name!r} has no subscriptions")
        if not self._publish_types:
            raise ValueError(f"agent {self.name!r} publishes nothing")
        if self._engine is None:
            raise ValueError(f"agent {self.name!r} has no engine")
        tool_names = [t.name for t in self._tools]
        if len(tool_names) != len(set(tool_names)):
            raise ValueError(f"agent {self.name!r} has duplicate tool names")
        return AgentSpec(
            name=self.name,
            description=self._description,
            subscriptions=list(self._subscriptions),
            publish_types=list(self._publish_types),
            engine=self._engine,
            tools=list(self._tools),
            context_provider=self._context,
            max_concurrency=self._max_concurrency,
            max_retries=self._max_retries,
            allow_self_consume=self._allow_self_consume,
        )


def engine_requires_single_output(spec: AgentSpec) -> None:
    from .engines.llm import LLMEngine

    if isinstance(spec.engine, LLMEngine) and len(spec.publish_types) != 1:
        raise ValueError(f"agent {spec.name!r}: LLMEngine supports exactly one publish type")