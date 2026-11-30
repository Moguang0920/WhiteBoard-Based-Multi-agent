from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from .ids import new_id


@dataclass(frozen=True)
class Subscription:
    """Pure-data subscription compiled from the consumes() DSL.

    type_counts semantics:
      - {"A": 1, "B": 1} -> AND gate (at least one A and one B)
      - {"A": 2}         -> count gate (two A artifacts)
    Chaining .consumes() creates separate subscriptions (OR).
    """

    id: str
    type_counts: dict[str, int]
    where: Callable[[BaseModel], bool] | None = None
    from_agents: frozenset[str] | None = None
    tags: frozenset[str] | None = None


def new_subscription(
    type_names: list[str],
    *,
    where: Callable[[BaseModel], bool] | None = None,
    from_agents: set[str] | frozenset[str] | None = None,
    tags: set[str] | frozenset[str] | None = None,
) -> Subscription:
    counts: dict[str, int] = {}
    for t in type_names:
        counts[t] = counts.get(t, 0) + 1
    return Subscription(
        id=new_id("sub_"),
        type_counts=counts,
        where=where,
        from_agents=frozenset(from_agents) if from_agents else None,
        tags=frozenset(tags) if tags else None,
    )