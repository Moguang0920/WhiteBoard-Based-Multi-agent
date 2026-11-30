from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Public:
    pass


@dataclass(frozen=True, slots=True)
class Private:
    agents: frozenset[str]


Visibility = Public | Private


def can_read(agent_name: str, visibility: Visibility) -> bool:
    if isinstance(visibility, Public):
        return True
    return agent_name in visibility.agents


def visibility_to_json(visibility: Visibility) -> dict:
    if isinstance(visibility, Public):
        return {"kind": "public"}
    return {"kind": "private", "agents": sorted(visibility.agents)}


def visibility_from_json(data: dict) -> Visibility:
    
    if  data.get("kind") == "public":
        return Public()
    if data.get("kind") == "private":
        return Private(frozenset(data.get("agents", [])))
    raise ValueError(f"unknown visibility kind: {data.get('kind')!r}")