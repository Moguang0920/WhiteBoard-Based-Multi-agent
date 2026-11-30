from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .agent import AgentSpec
from .artifacts import Artifact
from .subscription import Subscription
from .visibility import can_read

BUFFER_CAP = 100


@dataclass
class Task:
    agent: AgentSpec
    subscription: Subscription
    artifacts: list[Artifact]


@dataclass
class SubState:
    buffers: dict[str, deque[Artifact]] = field(default_factory=dict)
    seen: dict[str, int] = field(default_factory=dict)
    filtered: dict[str, int] = field(default_factory=dict)
    dispatched: int = 0
    dropped: int = 0
    predicate_errors: int = 0
    visibility_skipped: int = 0
    self_skipped: int = 0


class Scheduler:
    """Event-driven type matcher. Runs single-threaded inside the orchestrator loop."""

    def __init__(self, specs: list[AgentSpec]):
        self.specs = specs
        self.index: dict[str, list[tuple[AgentSpec, Subscription]]] = {}
        self.states: dict[tuple[str, str], SubState] = {}
        self.agent_processed: dict[str, set[str]] = {s.name: set() for s in specs}
        for spec in specs:
            for sub in spec.subscriptions:
                for tname in sub.type_counts:
                    self.index.setdefault(tname, []).append((spec, sub))
                self.states[(spec.name, sub.id)] = SubState(
                    buffers={t: deque() for t in sub.type_counts},
                    seen={t: 0 for t in sub.type_counts},
                    filtered={t: 0 for t in sub.type_counts},
                )

    def on_artifact(self, a: Artifact) -> list[Task]:
        tasks: list[Task] = []
        for spec, sub in self.index.get(a.type, ()):
            st = self.states[(spec.name, sub.id)]
            processed = self.agent_processed[spec.name]
            if a.id in processed:
                continue
            st.seen[a.type] = st.seen.get(a.type, 0) + 1
            if a.produced_by == spec.name and not spec.allow_self_consume:
                st.self_skipped += 1
                continue
            if not can_read(spec.name, a.visibility):
                st.visibility_skipped += 1
                continue
            if sub.from_agents is not None and a.produced_by not in sub.from_agents:
                st.filtered[a.type] = st.filtered.get(a.type, 0) + 1
                continue
            if sub.tags is not None and not (sub.tags & a.tags):
                st.filtered[a.type] = st.filtered.get(a.type, 0) + 1
                continue
            if sub.where is not None:
                try:
                    if not sub.where(a.payload):
                        st.filtered[a.type] = st.filtered.get(a.type, 0) + 1
                        continue
                except Exception:
                    st.filtered[a.type] = st.filtered.get(a.type, 0) + 1
                    st.predicate_errors += 1
                    continue
            buf = st.buffers[a.type]
            buf.append(a)
            if len(buf) > BUFFER_CAP:
                buf.popleft()
                st.dropped += 1
            while True:
                picks = self._take(st, sub, processed)
                if picks is None:
                    break
                processed.update(x.id for x in picks)
                st.dispatched += 1
                tasks.append(Task(agent=spec, subscription=sub, artifacts=picks))
        return tasks

    def _take(self, st: SubState, sub: Subscription, processed: set[str]) -> list[Artifact] | None:
        picked: dict[str, list[Artifact]] = {}
        for tname, need in sub.type_counts.items():
            buf = st.buffers[tname]
            got: list[Artifact] = []
            while buf and len(got) < need:
                a = buf.popleft()
                if a.id in processed:
                    continue
                got.append(a)
            if len(got) < need:
                # Restore everything, including types picked before the miss,
                # otherwise a partial AND match permanently consumes artifacts.
                buf.extendleft(reversed(got))
                for prev_type, prev_got in picked.items():
                    st.buffers[prev_type].extendleft(reversed(prev_got))
                return None
            picked[tname] = got
        return [a for tname, _ in sub.type_counts.items() for a in picked[tname]]

    def explain(self, agent_name: str) -> list[str]:
        lines: list[str] = []
        for spec in self.specs:
            if spec.name != agent_name:
                continue
            if not spec.subscriptions:
                lines.append(f"{agent_name}: no subscriptions")
            for sub in spec.subscriptions:
                st = self.states[(spec.name, sub.id)]
                need = ", ".join(f"{t} x{n}" for t, n in sub.type_counts.items())
                parts = [f"subscription {sub.id[-6:]} needs [{need}]"]
                parts.append(f"seen={sum(st.seen.values())}")
                parts.append(f"dispatched={st.dispatched}")
                if st.self_skipped:
                    parts.append(f"self_skipped={st.self_skipped}")
                if st.visibility_skipped:
                    parts.append(f"visibility_skipped={st.visibility_skipped}")
                filtered = {t: n for t, n in st.filtered.items() if n}
                if filtered:
                    parts.append(f"filtered={filtered}")
                if st.predicate_errors:
                    parts.append(f"predicate_errors={st.predicate_errors}")
                buffered = {t: len(dq) for t, dq in st.buffers.items()}
                if any(buffered.values()):
                    parts.append(f"buffered={buffered}")
                if st.dropped:
                    parts.append(f"dropped={st.dropped}")
                if st.dispatched == 0:
                    parts.append("=> never triggered")
                lines.append("; ".join(parts))
        return lines or [f"{agent_name}: unknown agent"]