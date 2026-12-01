from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.request
from dataclasses import asdict
from pathlib import Path

from .artifacts import type_name_of
from .llm_settings import bootstrap_env


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - best effort on unusual streams
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    bootstrap_env()
    parser = argparse.ArgumentParser(prog="bb", description="Blackboard multi-agent framework")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="run the code review pipeline on a git repo")
    _add_review_args(run_p)
    run_p.add_argument("--json", action="store_true", help="print a machine-readable summary")
    run_p.add_argument("--no-ollama-check", action="store_true", help="skip the Ollama reachability warning")

    bench_p = sub.add_parser("bench", help="run the review and compare findings with expected.json")
    _add_review_args(bench_p)
    bench_p.add_argument("--expected", default="demo/expected.json")
    bench_p.add_argument("--min-recall", type=float, default=0.6)
    bench_p.add_argument("--no-ollama-check", action="store_true")

    agents_p = sub.add_parser("agents", help="list declared agents and their subscriptions")
    agents_p.add_argument("--mcp-config", default=None)

    mcp_p = sub.add_parser("mcp", help="start MCP servers and list their tools")
    mcp_p.add_argument("--mcp-config", default=None)
    mcp_p.add_argument("--allow-write", action="store_true")

    trace_p = sub.add_parser("trace", help="render a JSONL trace tree")
    trace_p.add_argument("run_id", nargs="?", default="last")
    trace_p.add_argument("--trace-dir", default=".bb/traces")

    web_p = sub.add_parser("web", help="start the local review console (browser UI)")
    web_p.add_argument("--host", default="127.0.0.1")
    web_p.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    if args.command == "run":
        return _cmd_run(args)
    if args.command == "bench":
        return _cmd_bench(args)
    if args.command == "agents":
        return _cmd_agents(args)
    if args.command == "mcp":
        return asyncio.run(_cmd_mcp(args))
    if args.command == "trace":
        return _cmd_trace(args)
    if args.command == "web":
        return _cmd_web(args)
    parser.error(f"unknown command {args.command!r}")
    return 2


def _add_review_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default="demo/repo", help="path to the git repository")
    parser.add_argument("--base", default="HEAD~1", help="base git ref")
    parser.add_argument("--head", default="HEAD", help="head git ref")
    parser.add_argument(
        "--worktree",
        action="store_true",
        help="review uncommitted changes: git diff <base> against the working tree "
        "(new files must be `git add`ed first)",
    )
    parser.add_argument("--model", default=None, help="LiteLLM model, default ollama/gemma4:12b")
    parser.add_argument("--store", default="sqlite://.bb/blackboard.db", help="memory:// or sqlite://path")
    parser.add_argument("--mcp-config", default=None, help="TOML file with [mcp.servers.<id>] entries")
    parser.add_argument("--reports-dir", default=".bb/reports")
    parser.add_argument("--timeout", type=float, default=None, help="hard run timeout in seconds")
    parser.add_argument("--allow-write-tools", action="store_true")


def _warn_ollama(model: str | None) -> None:
    name = model or os.environ.get("BB_MODEL", "ollama/gemma4:12b")
    if not name.startswith("ollama/"):
        return
    base = os.environ.get("OLLAMA_API_BASE", "http://localhost:11434").rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/api/tags", timeout=1.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = [m.get("name", "") for m in payload.get("models", [])]
        wanted = name.split("/", 1)[1].split(":")[0]
        if models and not any(m.split(":")[0] == wanted for m in models):
            print(
                f"warning: Ollama is reachable at {base}, but no local model matches {wanted!r}. "
                f"Available: {', '.join(models[:8])}",
                file=sys.stderr,
            )
    except Exception:
        print(
            f"warning: cannot reach Ollama at {base}. Start it with `ollama serve` and pull the model, "
            f"or pass --model.",
            file=sys.stderr,
        )


def _cmd_run(args) -> int:
    if not Path(args.repo).exists():
        print(f"error: repo not found: {args.repo}", file=sys.stderr)
        return 2
    if not args.no_ollama_check:
        _warn_ollama(args.model)
    from .apps.codereview import run_review

    print(
        f"bb: reviewing {args.base}..{args.head} in {Path(args.repo).resolve()} "
        f"(model={args.model or os.environ.get('BB_MODEL', 'ollama/gemma4:12b')}) ..."
    )
    try:
        outcome = asyncio.run(
            run_review(
                args.repo,
                args.base,
                "" if args.worktree else args.head,
                model=args.model,
                store=args.store,
                mcp_config=args.mcp_config,
                reports_dir=args.reports_dir,
                timeout=args.timeout,
                allow_write_tools=args.allow_write_tools,
            )
        )
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI must report, not traceback-dump
        print(f"error: {exc!r}", file=sys.stderr)
        return 1

    run = outcome.report
    review = outcome.review
    if args.json:
        print(
            json.dumps(
                {
                    "run": {
                        "run_id": run.run_id,
                        "status": run.status,
                        "steps": run.steps,
                        "artifacts": run.artifacts,
                        "duration_s": run.duration_s,
                        "tokens": run.tokens,
                        "cost_usd": run.cost_usd,
                        "tool_calls": run.tool_calls,
                        "tool_errors": run.tool_errors,
                        "failures": [f.__dict__ for f in run.failures],
                        "reason": run.reason,
                        "budget": asdict(run.budget) if run.budget else None,
                        "agents": {
                            name: {**asdict(stats), "total_tokens": stats.total_tokens}
                            for name, stats in run.agents.items()
                        },
                    },
                    "verdict": review.verdict if review else None,
                    "summary": review.summary if review else None,
                    "findings": [f.model_dump() for f in review.findings] if review else [],
                    "report_path": outcome.written[-1].path if outcome.written else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_outcome(outcome)
    if review is None:
        return 1
    return 0 if run.status in ("succeeded", "timed_out", "budget_exceeded") else 1


def _print_outcome(outcome) -> None:
    run = outcome.report
    review = outcome.review
    print(
        f"run {run.run_id}: {run.status} in {run.duration_s:.1f}s, steps={run.steps}, "
        f"artifacts={run.artifacts}, tokens={run.tokens['total']}, tool_calls={run.tool_calls}"
    )
    if run.agents:
        parts = []
        for name, stats in run.agents.items():
            part = f"{name} x{stats.executions}"
            if stats.failures:
                part += f" fail={stats.failures}"
            if stats.total_tokens:
                part += f" tok={stats.total_tokens}"
            parts.append(part)
        print(f"agents: {', '.join(parts)}")
    if run.budget is not None:
        b = run.budget
        print(
            f"budget: steps {b.steps}/{b.max_steps}, artifacts {b.artifacts}/{b.max_artifacts}, "
            f"tokens {b.tokens}/{b.max_tokens}, "
            f"agent-executions max {b.max_agent_executions}/{b.max_executions_per_agent}, "
            f"time {b.seconds:.1f}s/{b.max_seconds:.0f}s"
        )
    if run.reason:
        print(f"reason: {run.reason}")
    if run.failures:
        print("agent failures:")
        for failure in run.failures:
            print(f"  - {failure.agent} [{failure.error_type}]: {failure.message[:300]}")
    if review is None:
        print("no ReviewReport was produced (see failures above and `bb trace <run_id>`)")
        return
    print(f"verdict: {review.verdict}")
    print(f"summary: {review.summary}")
    for finding in review.findings:
        print(
            f"  - [{finding.severity}] {finding.category} {finding.file}:{finding.line_start} {finding.title}"
        )
    if outcome.written:
        print(f"report: {outcome.written[-1].path}")


def _cmd_bench(args) -> int:
    if not Path(args.expected).exists():
        print(f"error: expected file not found: {args.expected}", file=sys.stderr)
        return 2
    if not args.no_ollama_check:
        _warn_ollama(args.model)
    from .apps.codereview import run_review

    expected = json.loads(Path(args.expected).read_text(encoding="utf-8"))
    try:
        outcome = asyncio.run(
            run_review(
                args.repo,
                args.base,
                args.head,
                model=args.model,
                store=args.store,
                mcp_config=args.mcp_config,
                reports_dir=args.reports_dir,
                timeout=args.timeout,
                allow_write_tools=args.allow_write_tools,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc!r}", file=sys.stderr)
        return 1
    _print_outcome(outcome)
    review = outcome.review
    findings = review.findings if review else []
    matched = 0
    print("expected vs found:")
    for item in expected:
        category = item.get("category", "")
        file_name = Path(item.get("file", "")).name
        keywords = item.get("keywords") or ([item["keyword"]] if item.get("keyword") else [])
        hit = None
        for finding in findings:
            if category and finding.category != category:
                continue
            if file_name and Path(finding.file).name != file_name:
                continue
            text = f"{finding.title} {finding.rationale} {finding.suggestion}".lower()
            if keywords and not any(k.lower() in text for k in keywords):
                continue
            hit = finding
            break
        if hit is not None:
            matched += 1
            print(f"  HIT  {category:12s} {item.get('file', ''):15s} -> {hit.title}")
        else:
            print(f"  MISS {category:12s} {item.get('file', '')}")
    recall = matched / len(expected) if expected else 1.0
    print(f"recall: {matched}/{len(expected)} = {recall:.2f} (min {args.min_recall:.2f})")
    return 0 if recall >= args.min_recall else 1


def _cmd_agents(args) -> int:
    from .apps.codereview.agents import build_board

    board = build_board(store="memory://", mcp_config=args.mcp_config)
    specs = board.compile()
    print(f"{'agent':18s} {'engine':16s} {'consumes':48s} publishes")
    for spec in specs:
        consumes = ", ".join(
            f"{t} x{n}" if n > 1 else t for sub in spec.subscriptions for t, n in sub.type_counts.items()
        )
        publishes = ", ".join(type_name_of(t) for t in spec.publish_types)
        extra = f" tools={[t.name for t in spec.tools]}" if spec.tools else ""
        print(f"{spec.name:18s} {type(spec.engine).__name__:16s} {consumes:48s} {publishes}{extra}")
    return 0


async def _cmd_mcp(args) -> int:
    from .mcp.manager import MCPManager, default_server_configs, load_mcp_config

    configs = load_mcp_config(args.mcp_config) if args.mcp_config else default_server_configs()
    manager = MCPManager(configs, allow_write=args.allow_write)
    await manager.start()
    connected = bool(manager.server_ids)
    try:
        for cfg in configs:
            ok = cfg.id in manager.server_ids
            detail = "" if ok else f" error={manager.startup_errors.get(cfg.id)}"
            print(f"server {cfg.id}: {'connected' if ok else 'unavailable'}{detail}")
            for tool in manager.tool_catalog.get(cfg.id, []):
                description = (tool.get("description") or "").splitlines()[0][:100]
                print(f"  - {tool['name']}: {description}")
    finally:
        await manager.stop()
    return 0 if connected else 1


def _cmd_trace(args) -> int:
    from .tracing import read_trace, render_trace

    trace_dir = Path(args.trace_dir)
    if args.run_id == "last":
        candidates = sorted(trace_dir.glob("run_*.jsonl"), key=lambda p: p.stat().st_mtime)
        if not candidates:
            print(f"error: no traces under {trace_dir}", file=sys.stderr)
            return 2
        path = candidates[-1]
    else:
        path = trace_dir / f"run_{args.run_id}.jsonl"
    if not path.exists():
        print(f"error: trace not found: {path}", file=sys.stderr)
        return 2
    spans = read_trace(path)
    print(render_trace(spans))
    print(f"\n{len(spans)} spans, file: {path}")
    return 0


def _cmd_web(args) -> int:
    import uvicorn

    print(f"bb review console: http://{args.host}:{args.port}")
    print("press Ctrl+C to stop")
    uvicorn.run("bb.web.app:app", host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
