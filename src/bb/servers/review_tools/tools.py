from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .models import BanditResult, FileSlice, GitDiffResult, RuffResult, ToolFinding

mcp = FastMCP("review-tools")

MAX_SLICE_LINES = 400
MAX_SLICE_CHARS = 64_000


def _run(cmd: list[str], *, timeout: float = 60.0, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            env=env,
            # Never let a child inherit the MCP stdio pipe: tools like git can
            # block waiting on stdin and deadlock the JSON-RPC transport.
            stdin=subprocess.DEVNULL,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return -1, "", f"{cmd[0]} is not installed"
    except subprocess.TimeoutExpired:
        return -2, "", f"{cmd[0]} timed out after {timeout}s"


@mcp.tool()
def git_diff(repo: str, base: str = "HEAD~1", head: str = "HEAD", max_chars: int = 60000) -> dict:
    """Return a unified diff between two git refs plus the changed file list."""
    repo_path = Path(repo)
    if not repo_path.exists():
        return GitDiffResult(patch="", files=[], error=f"repo not found: {repo}").model_dump()
    git_env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PAGER": "cat",
        "PAGER": "cat",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    # An empty head means "working tree", i.e. review uncommitted changes.
    diff_cmd = ["git", "--no-pager", "-C", str(repo_path), "diff", "--no-color", "--find-renames", base]
    if head:
        diff_cmd.append(head)
    code, out, err = _run(diff_cmd, timeout=30, env=git_env)
    if code != 0:
        return GitDiffResult(patch="", files=[], error=(err or out).strip()[:500]).model_dump()
    truncated = len(out) > max_chars
    patch = out[:max_chars]
    name_cmd = ["git", "--no-pager", "-C", str(repo_path), "diff", "--name-only", base]
    if head:
        name_cmd.append(head)
    code2, out2, _ = _run(name_cmd, timeout=30, env=git_env)
    files = [line.strip() for line in out2.splitlines() if line.strip()] if code2 == 0 else []
    return GitDiffResult(patch=patch, files=files, truncated=truncated).model_dump()


@mcp.tool()
def ruff_check(paths: list[str]) -> dict:
    """Run ruff (if installed) and return structured lint findings."""
    ruff = shutil.which("ruff")
    if not ruff:
        return RuffResult(
            installed=False, error="ruff is not installed in the MCP server environment"
        ).model_dump()
    existing = [p for p in paths if Path(p).exists()]
    if not existing:
        return RuffResult(installed=True, findings=[]).model_dump()
    code, out, err = _run([ruff, "check", "--no-cache", "--quiet", "--output-format", "json", *existing])
    if code not in (0, 1):
        return RuffResult(installed=True, error=(err or out).strip()[:500]).model_dump()
    try:
        items = json.loads(out or "[]")
    except json.JSONDecodeError:
        return RuffResult(installed=True, error="ruff returned non-JSON output").model_dump()
    findings = []
    for item in items:
        location = item.get("location") or {}
        finding_code = str(item.get("code") or "")
        severity = "high" if finding_code.startswith(("E9", "F6", "F8")) else "medium"
        findings.append(
            ToolFinding(
                file=str(item.get("filename") or ""),
                line=int(location.get("row") or 1),
                severity=severity,
                code=finding_code,
                message=str(item.get("message") or ""),
                category="lint",
            )
        )
    return RuffResult(installed=True, findings=findings[:200]).model_dump()


@mcp.tool()
def bandit_scan(paths: list[str]) -> dict:
    """Run bandit (if installed) and return structured security findings."""
    bandit = shutil.which("bandit")
    if not bandit:
        return BanditResult(
            installed=False, error="bandit is not installed in the MCP server environment"
        ).model_dump()
    existing = [p for p in paths if Path(p).exists()]
    if not existing:
        return BanditResult(installed=True, findings=[]).model_dump()
    # B101 (assert_used) is noise for test suites and buries real findings.
    code, out, err = _run([bandit, "-q", "-f", "json", "-s", "B101", *existing], timeout=90)
    if code not in (0, 1):
        return BanditResult(installed=True, error=(err or out).strip()[:500]).model_dump()
    try:
        payload = json.loads(out or "{}")
    except json.JSONDecodeError:
        return BanditResult(installed=True, error="bandit returned non-JSON output").model_dump()
    findings = []
    for item in payload.get("results", []):
        severity = str(item.get("issue_severity") or "medium").lower()
        findings.append(
            ToolFinding(
                file=str(item.get("filename") or ""),
                line=int(item.get("line_number") or 1),
                severity=severity if severity in ("critical", "high", "medium", "low", "info") else "medium",
                code=str(item.get("test_id") or ""),
                message=str(item.get("issue_text") or ""),
                category="security",
            )
        )
    return BanditResult(installed=True, findings=findings[:200]).model_dump()


@mcp.tool()
def read_file_slice(path: str, start_line: int = 1, end_line: int = 120) -> dict:
    """Read a bounded slice of a file (max 400 lines / 64 KB)."""
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        return FileSlice(path=path, content="", start_line=start_line, end_line=end_line).model_dump() | {
            "error": f"file not found: {path}"
        }
    try:
        text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return FileSlice(path=path, content="", start_line=start_line, end_line=end_line).model_dump() | {
            "error": str(exc)
        }
    lines = text.splitlines()
    total = len(lines)
    start = max(1, start_line)
    end = min(max(start, end_line), start + MAX_SLICE_LINES - 1, total)
    content = "\n".join(lines[start - 1 : end])
    truncated = False
    if len(content) > MAX_SLICE_CHARS:
        content = content[:MAX_SLICE_CHARS]
        truncated = True
    return FileSlice(
        path=path,
        content=content,
        start_line=start,
        end_line=end,
        total_lines=total,
        truncated=truncated,
    ).model_dump()
