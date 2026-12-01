from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bb import Board, Budget, CallableEngine, MCPCall, MCPToolEngine, ToolSpec
from bb.apps.codereview.artifacts import (
    ChangeSet,
    LogicFindings,
    PerfFindings,
    ReportWritten,
    ReviewReport,
    ReviewRequest,
    ScanFinding,
    ScanResult,
    ScanResults,
    SecurityFindings,
)
from bb.apps.codereview.diff import parse_unified_diff
from bb.apps.codereview.engines import SynthesisEngine
from bb.apps.codereview.report import write_report
from bb.artifacts import type_name_of
from bb.board import RunReport
from bb.engines.llm import LLMEngine
from bb.servers.review_tools.models import (
    BanditRequest,
    BanditResult,
    GitDiffRequest,
    GitDiffResult,
    RuffRequest,
    RuffResult,
)

SERVER = "review-tools"

GIT_DIFF = ToolSpec(
    name="git_diff",
    server=SERVER,
    tool="git_diff",
    input=GitDiffRequest,
    output=GitDiffResult,
    description="Return a unified diff between two git refs.",
)
RUFF_CHECK = ToolSpec(
    name="ruff_check",
    server=SERVER,
    tool="ruff_check",
    input=RuffRequest,
    output=RuffResult,
    description="Run ruff on the given paths and return structured lint findings.",
)
BANDIT_SCAN = ToolSpec(
    name="bandit_scan",
    server=SERVER,
    tool="bandit_scan",
    input=BanditRequest,
    output=BanditResult,
    description="Run bandit on the given paths and return structured security findings.",
)

SECURITY_DESCRIPTION = """You are a senior application security auditor reviewing a git diff.
Analyze ONLY the ChangeSet diff hunks. Look for: SQL/command injection, path traversal,
hardcoded secrets, unsafe deserialization, weak crypto, authentication/authorization gaps, XSS.
Report at most 6 real issues. Use a file path that appears in ChangeSet.files and a line number
inside a changed hunk (new-file side). severity=critical for directly exploitable issues,
high for likely exploitable, medium/low otherwise. rationale must explain the exploit path.
suggestion must be a concrete fix. If you find nothing real, return {"findings": []}."""

PERF_DESCRIPTION = """You are a senior performance reviewer examining a git diff.
Analyze ONLY the ChangeSet diff hunks. Look for: N+1 queries, unbounded loops or memory growth,
blocking IO in hot paths, repeated expensive work, missing indexes implied by new queries,
quadratic algorithms. Report at most 5 real issues with file/line evidence from the diff.
severity=high only for clearly production-impacting problems. If nothing is real, return {"findings": []}."""

LOGIC_DESCRIPTION = """You are a senior code reviewer examining a git diff for correctness bugs.
Analyze ONLY the ChangeSet diff hunks. Look for: off-by-one errors, inverted conditions,
negated booleans, wrong variable usage, missing error handling that changes behavior,
race conditions, broken boundary conditions, removed validation.
Report at most 5 real issues with file/line evidence. rationale must describe a concrete
input or sequence that triggers the bug. If nothing is real, return {"findings": []}."""


def _diff_args(inputs, ctx) -> GitDiffRequest:
    request = inputs[0].payload
    assert isinstance(request, ReviewRequest)
    return GitDiffRequest(repo=request.repo, base=request.base, head=request.head)


def _diff_finalize(results, inputs, ctx) -> list[ChangeSet]:
    request = inputs[0].payload
    result = results[0]
    assert isinstance(result, GitDiffResult)
    changeset = parse_unified_diff(result.patch, repo=request.repo, base=request.base, head=request.head)
    if result.error:
        changeset.error = result.error
    if result.truncated:
        changeset.truncated = True
    return [changeset]


def _scan_paths(inputs) -> list[str]:
    changeset = inputs[0].payload
    # ruff/bandit only understand Python; passing .md/.toml/.gitignore yields
    # dozens of bogus "invalid-syntax" findings on real repositories.
    paths = [
        str(Path(changeset.repo) / f.path)
        for f in changeset.files[:20]
        if f.path and Path(f.path).suffix == ".py"
    ]
    return paths


def _ruff_args(inputs, ctx) -> RuffRequest:
    return RuffRequest(paths=_scan_paths(inputs))


def _bandit_args(inputs, ctx) -> BanditRequest:
    return BanditRequest(paths=_scan_paths(inputs))


def _severity(value: str) -> str:
    lowered = (value or "").lower()
    return lowered if lowered in ("critical", "high", "medium", "low", "info") else "medium"


def _relative(path: str, repo: str) -> str:
    try:
        return Path(path).resolve().relative_to(Path(repo).resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).name


def _scan_finalize(results, inputs, ctx) -> list[ScanResults]:
    changeset = inputs[0].payload
    scans: list[ScanResult] = []
    for tool, result, default_category in (
        ("ruff", results[0], "lint"),
        ("bandit", results[1], "security"),
    ):
        assert isinstance(result, (RuffResult, BanditResult))
        findings = [
            ScanFinding(
                file=_relative(f.file, changeset.repo),
                line_start=max(1, f.line),
                line_end=max(1, f.line),
                severity=_severity(f.severity),
                category=default_category,
                title=f.code or tool,
                rationale=f.message or f"{tool} reported an issue",
                suggestion="Address the reported issue and re-run the static scan to confirm.",
                confidence=0.9,
                code=f.code,
            )
            for f in result.findings
        ]
        scans.append(ScanResult(tool=tool, installed=result.installed, error=result.error, findings=findings))
    return [ScanResults(scans=scans)]


def build_board(
    model: str | None = None,
    *,
    store: str | object = "sqlite://.bb/blackboard.db",
    mcp_config=None,
    budget: Budget | None = None,
    reports_dir: str | Path = ".bb/reports",
    allow_write_tools: bool = False,
) -> Board:
    board = Board(
        model=model,
        store=store,
        mcp_config=mcp_config,
        budget=budget
        or Budget(max_steps=80, max_tokens=400_000, max_seconds=900, max_executions_per_agent=6),
        reports_dir=reports_dir,
        allow_write_tools=allow_write_tools,
    )

    board.agent("ingest").description(
        "Fetch the git diff through the MCP review-tools server and publish a structured ChangeSet."
    ).consumes(ReviewRequest).publishes(ChangeSet).engine(
        MCPToolEngine([MCPCall(GIT_DIFF, _diff_args)], _diff_finalize)
    ).max_concurrency(1)

    board.agent("static_scan").description(
        "Run ruff and bandit through MCP and publish structured ScanResults."
    ).consumes(ChangeSet).publishes(ScanResults).engine(
        MCPToolEngine(
            [MCPCall(RUFF_CHECK, _ruff_args), MCPCall(BANDIT_SCAN, _bandit_args)],
            _scan_finalize,
        )
    ).max_concurrency(1)

    board.agent("security_auditor").description(SECURITY_DESCRIPTION).consumes(ChangeSet).publishes(
        SecurityFindings
    ).engine(LLMEngine(max_tokens=2500, context_chars=60000, thinking=False)).max_concurrency(1).max_retries(
        2
    )

    board.agent("perf_auditor").description(PERF_DESCRIPTION).consumes(ChangeSet).publishes(
        PerfFindings
    ).engine(LLMEngine(max_tokens=2500, context_chars=60000, thinking=False)).max_concurrency(1).max_retries(
        2
    )

    board.agent("logic_auditor").description(LOGIC_DESCRIPTION).consumes(ChangeSet).publishes(
        LogicFindings
    ).engine(LLMEngine(max_tokens=2500, context_chars=60000, thinking=False)).max_concurrency(1).max_retries(
        2
    )

    board.agent("synthesizer").description(
        "Deterministically merge all findings, validate file references, and decide a verdict."
    ).consumes(ChangeSet, ScanResults, SecurityFindings, PerfFindings, LogicFindings).publishes(
        ReviewReport
    ).engine(SynthesisEngine()).max_concurrency(1)

    board.agent("reporter").description("Render the final Markdown report and publish its path.").consumes(
        ReviewReport
    ).publishes(ReportWritten).engine(CallableEngine(write_report)).max_concurrency(1)

    return board


@dataclass
class ReviewOutcome:
    report: RunReport
    reviews: list[ReviewReport]
    written: list[ReportWritten]

    @property
    def review(self) -> ReviewReport | None:
        return self.reviews[-1] if self.reviews else None


async def run_review(
    repo: str,
    base: str = "HEAD~1",
    head: str = "HEAD",
    *,
    model: str | None = None,
    store: str | object = "sqlite://.bb/blackboard.db",
    mcp_config=None,
    budget: Budget | None = None,
    reports_dir: str | Path = ".bb/reports",
    timeout: float | None = None,
    allow_write_tools: bool = False,
) -> ReviewOutcome:
    resolved_repo = str(Path(repo).resolve())
    board = build_board(
        model=model,
        store=store,
        mcp_config=mcp_config,
        budget=budget,
        reports_dir=reports_dir,
        allow_write_tools=allow_write_tools,
    )
    async with board:
        run = await board.run([ReviewRequest(repo=resolved_repo, base=base, head=head)], timeout=timeout)
        reviews = [
            a.payload
            for a in await board.store.query(run_id=run.run_id, types={type_name_of(ReviewReport)}, limit=10)
        ]
        written = [
            a.payload
            for a in await board.store.query(run_id=run.run_id, types={type_name_of(ReportWritten)}, limit=10)
        ]
    return ReviewOutcome(report=run, reviews=reviews, written=written)
