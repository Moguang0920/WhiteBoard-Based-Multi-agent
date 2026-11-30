from __future__ import annotations

from bb.tracing import Tracer, read_trace, render_trace


def test_nested_spans_record_parent_links(tmp_path):
    path = tmp_path / "run_x.jsonl"
    tracer = Tracer(path, "run_x")

    with tracer.span("outer", agent="a") as outer_id:
        with tracer.span("inner", agent="b") as inner_id:
            pass

    spans = read_trace(path)
    assert len(spans) == 2
    by_name = {s["name"]: s for s in spans}
    assert by_name["inner"]["parent_id"] == outer_id
    assert by_name["inner"]["span_id"] == inner_id
    assert by_name["outer"]["parent_id"] is None


def test_failed_span_is_marked_as_error(tmp_path):
    path = tmp_path / "run_e.jsonl"
    tracer = Tracer(path, "run_e")

    try:
        with tracer.span("boom"):
            raise RuntimeError("kaboom")
    except RuntimeError:
        pass

    span = read_trace(path)[0]
    assert span["status"] == "error"
    assert "kaboom" in span["error"]


def test_event_is_written_with_attributes(tmp_path):
    path = tmp_path / "run_v.jsonl"
    tracer = Tracer(path, "run_v")
    tracer.event("llm.usage", prompt_tokens=3, model="fake/model")

    record = read_trace(path)[0]
    assert record["name"] == "llm.usage"
    assert record["attributes"]["prompt_tokens"] == 3
    assert record["duration_ms"] == 0.0


def test_long_attribute_values_are_truncated(tmp_path):
    path = tmp_path / "run_t.jsonl"
    Tracer(path, "run_t").event("big", blob="x" * 5000)

    value = read_trace(path)[0]["attributes"]["blob"]
    assert value.endswith("...[truncated]")
    assert len(value) < 5000


def test_render_trace_indents_children(tmp_path):
    path = tmp_path / "run_r.jsonl"
    tracer = Tracer(path, "run_r")
    with tracer.span("outer", agent="a"):
        with tracer.span("inner"):
            pass

    lines = render_trace(read_trace(path)).splitlines()
    assert lines[0].startswith("- outer")
    assert lines[1].startswith("  - inner")


def test_read_trace_on_missing_file_returns_empty(tmp_path):
    assert read_trace(tmp_path / "nope.jsonl") == []
