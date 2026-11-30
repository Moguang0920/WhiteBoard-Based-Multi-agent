from __future__ import annotations

import json

from bb.cli import main


def test_agents_command_lists_declared_agents(capsys):
    assert main(["agents"]) == 0
    out = capsys.readouterr().out
    assert "security_auditor" in out
    assert "code.SecurityFindings" in out
    assert "synthesizer" in out


def test_run_with_missing_repo_returns_2(tmp_path):
    missing = tmp_path / "nope"
    assert main(["run", "--repo", str(missing), "--no-ollama-check"]) == 2


def test_trace_last_without_traces_returns_2(tmp_path, capsys):
    assert main(["trace", "last", "--trace-dir", str(tmp_path)]) == 2
    assert "no traces" in capsys.readouterr().err


def test_trace_renders_a_given_run(tmp_path, capsys):
    record = {
        "run_id": "demo123",
        "span_id": "span_1",
        "parent_id": None,
        "name": "agent.execute",
        "status": "ok",
        "error": None,
        "duration_ms": 1.5,
        "started_at": "2026-01-01T00:00:00+00:00",
        "attributes": {"agent": "ingest"},
    }
    (tmp_path / "run_demo123.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    assert main(["trace", "demo123", "--trace-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "agent.execute" in out
    assert "1 spans" in out


def test_trace_missing_run_returns_2(tmp_path):
    assert main(["trace", "ghost", "--trace-dir", str(tmp_path)]) == 2
