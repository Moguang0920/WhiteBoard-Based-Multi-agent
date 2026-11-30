from __future__ import annotations

from pydantic import BaseModel

from bb import CallableEngine, artifact
from bb.agent import AgentBuilder
from bb.artifacts import make_artifact
from bb.scheduler import Scheduler
from bb.visibility import Private


@artifact(name="t.A")
class A(BaseModel):
    n: int = 1


@artifact(name="t.B")
class B(BaseModel):
    n: int = 1


@artifact(name="t.Out")
class Out(BaseModel):
    n: int = 0


def _spec(name: str, consumes, publishes, *, allow_self_consume: bool = False, where=None):
    builder = AgentBuilder(name).consumes(*consumes, where=where).publishes(publishes).engine(
        CallableEngine(lambda inputs, ctx: [])
    )
    if allow_self_consume:
        builder.allow_self_consume()
    return builder.build()


def test_and_gate_waits_for_all_types_and_preserves_partial_buffer():
    scheduler = Scheduler([_spec("and", [A, B], Out)])
    a1 = make_artifact(A(n=1), "seed", "r")
    a2 = make_artifact(A(n=2), "seed", "r")
    assert scheduler.on_artifact(a1) == []
    assert scheduler.on_artifact(a2) == []
    b1 = make_artifact(B(n=10), "seed", "r")
    tasks = scheduler.on_artifact(b1)
    assert len(tasks) == 1
    assert [x.type for x in tasks[0].artifacts] == ["t.A", "t.B"]
    # the oldest A must have been restored, not lost
    assert tasks[0].artifacts[0].id == a1.id
    b2 = make_artifact(B(n=20), "seed", "r")
    tasks = scheduler.on_artifact(b2)
    assert len(tasks) == 1
    assert tasks[0].artifacts[0].id == a2.id


def test_count_gate_needs_repeated_type():
    scheduler = Scheduler([_spec("pair", [A, A], Out)])
    assert scheduler.on_artifact(make_artifact(A(), "seed", "r")) == []
    tasks = scheduler.on_artifact(make_artifact(A(), "seed", "r"))
    assert len(tasks) == 1
    assert len(tasks[0].artifacts) == 2


def test_processed_artifacts_are_not_dispatched_twice():
    scheduler = Scheduler([_spec("x", [A], Out)])
    a = make_artifact(A(), "seed", "r")
    assert len(scheduler.on_artifact(a)) == 1
    assert scheduler.on_artifact(a) == []


def test_self_trigger_is_blocked_unless_allowed_and_deduped():
    blocked = Scheduler([_spec("x", [A], Out)])
    own = make_artifact(A(), "x", "r")
    assert blocked.on_artifact(own) == []

    allowed = Scheduler([_spec("x", [A], Out, allow_self_consume=True)])
    assert len(allowed.on_artifact(own)) == 1
    assert allowed.on_artifact(own) == []


def test_private_visibility_and_predicate_filtering():
    scheduler = Scheduler([_spec("secretive", [A], Out, where=lambda payload: payload.n > 5)])
    private = make_artifact(A(n=9), "seed", "r", visibility=Private(frozenset({"someone_else"})))
    assert scheduler.on_artifact(private) == []
    visible = make_artifact(A(n=9), "seed", "r", visibility=Private(frozenset({"secretive"})))
    assert len(scheduler.on_artifact(visible)) == 1

    scheduler2 = Scheduler([_spec("pick", [A], Out, where=lambda payload: payload.n > 5)])
    assert scheduler2.on_artifact(make_artifact(A(n=1), "seed", "r")) == []
    assert len(scheduler2.on_artifact(make_artifact(A(n=6), "seed", "r"))) == 1


def test_from_agents_and_tags_filters():
    spec = (
        AgentBuilder("filtered")
        .consumes(A, from_agents={"good"}, tags={"keep"})
        .publishes(Out)
        .engine(CallableEngine(lambda inputs, ctx: []))
        .build()
    )
    scheduler = Scheduler([spec])
    assert scheduler.on_artifact(make_artifact(A(), "bad", "r", tags={"keep"})) == []
    assert scheduler.on_artifact(make_artifact(A(), "good", "r", tags={"other"})) == []
    assert len(scheduler.on_artifact(make_artifact(A(), "good", "r", tags={"keep"}))) == 1


def test_explain_reports_never_triggered():
    scheduler = Scheduler([_spec("idle", [A], Out)])
    lines = scheduler.explain("idle")
    assert any("never triggered" in line for line in lines)