from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from .ids import new_id
from .visibility import Public, Visibility

_REGISTRY: dict[str, type[BaseModel]] = {}
_CLASS_TO_TYPE: dict[type[BaseModel], str] = {}


def artifact(_cls: type[BaseModel] | None = None, *, name: str | None = None):
    """Register a Pydantic model as a blackboard artifact type."""

    def wrap(cls: type[BaseModel]) -> type[BaseModel]:
        tname = name or f"{cls.__module__}.{cls.__qualname__}"
        existing = _REGISTRY.get(tname)
        if existing is not None and existing is not cls:
            raise ValueError(f"artifact type {tname!r} is already registered to {existing!r}")
        _REGISTRY[tname] = cls
        _CLASS_TO_TYPE[cls] = tname
        cls.__artifact_type__ = tname
        return cls

    if _cls is not None:
        return wrap(_cls) 
    return wrap


def type_name_of(payload_or_cls: BaseModel | type[BaseModel]) -> str:
    cls = payload_or_cls if isinstance(payload_or_cls, type) else type(payload_or_cls)
    tname = _CLASS_TO_TYPE.get(cls) or getattr(cls, "__artifact_type__", None)
    if tname is None:
        raise ValueError(
            f"{cls.__module__}.{cls.__qualname__} is not registered. Decorate it with @artifact."
        )
    return tname


def model_class(type_name: str) -> type[BaseModel] | None:
    return _REGISTRY.get(type_name)


@dataclass(frozen=True, slots=True)
class Artifact:
    id: str
    type: str
    payload: BaseModel
    produced_by: str
    run_id: str
    tags: frozenset[str] = frozenset()
    visibility: Visibility = field(default_factory=Public)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def make_artifact(
    payload: BaseModel,
    produced_by: str,
    run_id: str,
    *,
    tags: frozenset[str] | set[str] | None = None,
    visibility: Visibility | None = None,
) -> Artifact:
    return Artifact(
        id=new_id("art_"),
        type=type_name_of(payload),
        payload=payload,
        produced_by=produced_by,
        run_id=run_id,
        tags=frozenset(tags or ()),
        visibility=visibility or Public(),
    )


@artifact(name="bb.AgentFailed")
class AgentFailed(BaseModel):
    agent: str
    error_type: str
    message: str
    input_ids: list[str] = Field(default_factory=list)


def artifact_summary(a: Artifact, *, payload_chars: int = 30000) -> dict[str, Any]:
    try:
        payload = a.payload.model_dump_json()
    except Exception:
        payload = repr(a.payload)
    if len(payload) > payload_chars:
        payload = payload[:payload_chars] + "...[truncated]"
    return {
        "id": a.id,
        "type": a.type,
        "produced_by": a.produced_by,
        "tags": sorted(a.tags),
        "payload": payload,
    }