from __future__ import annotations

from pydantic import BaseModel, Field


class GitDiffRequest(BaseModel):
    repo: str
    base: str = "HEAD~1"
    head: str = "HEAD"
    max_chars: int = 60000


class GitDiffResult(BaseModel):
    patch: str
    files: list[str] = Field(default_factory=list)
    truncated: bool = False
    error: str | None = None


class ToolFinding(BaseModel):
    file: str
    line: int = 1
    severity: str = "medium"
    code: str = ""
    message: str = ""
    category: str = ""


class RuffRequest(BaseModel):
    paths: list[str]


class RuffResult(BaseModel):
    installed: bool = True
    findings: list[ToolFinding] = Field(default_factory=list)
    error: str | None = None


class BanditRequest(BaseModel):
    paths: list[str]


class BanditResult(BaseModel):
    installed: bool = True
    findings: list[ToolFinding] = Field(default_factory=list)
    error: str | None = None


class FileSliceRequest(BaseModel):
    path: str
    start_line: int = Field(ge=1, default=1)
    end_line: int = Field(ge=1, default=120)


class FileSlice(BaseModel):
    path: str
    content: str
    start_line: int
    end_line: int
    total_lines: int = 0
    truncated: bool = False