from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from bb.artifacts import artifact

Severity = Literal["critical", "high", "medium", "low", "info"]
Verdict = Literal["request_changes", "comment", "approve"]
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


@artifact(name="code.ReviewRequest")
class ReviewRequest(BaseModel):
    repo: str
    base: str = "HEAD~1"
    head: str = "HEAD"


class Hunk(BaseModel):
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    lines: list[str] = Field(default_factory=list)


class FileDiff(BaseModel):
    path: str
    language: str = "text"
    hunks: list[Hunk] = Field(default_factory=list)
    added: int = 0
    removed: int = 0
    truncated: bool = False


@artifact(name="code.ChangeSet")
class ChangeSet(BaseModel):
    repo: str
    base: str
    head: str
    files: list[FileDiff] = Field(default_factory=list)
    total_added: int = 0
    total_removed: int = 0
    truncated: bool = False
    ignored_files: int = 0
    diff_bytes: int = 0
    error: str | None = None

    @property
    def paths(self) -> list[str]:
        return [f.path for f in self.files]


class Finding(BaseModel):
    file: str = Field(description="Repo-relative path; must be a file present in the ChangeSet")
    line_start: int = Field(ge=1, description="Line in the NEW version of the file")
    line_end: int = Field(default=0, ge=0, description="0 when the finding is a single line")
    severity: Severity = "medium"
    category: str = "other"
    title: str = Field(description="Short issue title")
    rationale: str = Field(description="Why this is a problem, at least one sentence")
    suggestion: str = Field(description="Concrete fix")
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    test_gap: bool = False


class SecurityFinding(Finding):
    cwe: str = ""


class PerfFinding(Finding):
    hot_path: str = ""


class LogicFinding(Finding):
    trigger_condition: str = ""


class ScanFinding(BaseModel):
    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(default=0, ge=0)
    severity: Severity = "medium"
    category: str = "lint"
    title: str = ""
    rationale: str = ""
    suggestion: str = ""
    confidence: float = 0.9
    code: str = ""


class ScanResult(BaseModel):
    tool: str
    installed: bool = True
    error: str | None = None
    findings: list[ScanFinding] = Field(default_factory=list)


@artifact(name="code.ScanResults")
class ScanResults(BaseModel):
    scans: list[ScanResult] = Field(default_factory=list)


@artifact(name="code.SecurityFindings")
class SecurityFindings(BaseModel):
    findings: list[SecurityFinding] = Field(default_factory=list)


@artifact(name="code.PerfFindings")
class PerfFindings(BaseModel):
    findings: list[PerfFinding] = Field(default_factory=list)


@artifact(name="code.LogicFindings")
class LogicFindings(BaseModel):
    findings: list[LogicFinding] = Field(default_factory=list)


@artifact(name="code.ReviewReport")
class ReviewReport(BaseModel):
    summary: str
    verdict: Verdict = "comment"
    findings: list[Finding] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)


@artifact(name="code.ReportWritten")
class ReportWritten(BaseModel):
    path: str
    verdict: str


def to_report_finding(finding: Finding, category: str) -> Finding:
    return Finding(
        file=finding.file,
        line_start=finding.line_start,
        line_end=max(finding.line_start, finding.line_end or 0),
        severity=finding.severity,
        category=category,
        title=finding.title,
        rationale=finding.rationale,
        suggestion=finding.suggestion,
        confidence=finding.confidence,
        test_gap=finding.test_gap,
    )