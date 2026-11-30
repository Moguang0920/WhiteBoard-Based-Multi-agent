from __future__ import annotations

import re

from .artifacts import ChangeSet, FileDiff, Hunk

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

MAX_FILES = 30
MAX_HUNKS_PER_FILE = 20
MAX_LINES_PER_HUNK = 250

LANG_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".sql": "sql",
    ".sh": "shell",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".json": "json",
    ".md": "markdown",
}

SKIP_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".svg",
    ".webp",
    ".woff",
    ".woff2",
    ".ttf",
    ".pdf",
    ".zip",
    ".lock",
    ".min.js",
    ".map",
)
SKIP_NAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "Pipfile.lock",
    "uv.lock",
    "Cargo.lock",
    "composer.lock",
}


def language_for(path: str) -> str:
    lowered = path.lower()
    for suffix, language in LANG_BY_SUFFIX.items():
        if lowered.endswith(suffix):
            return language
    return "text"


def _skip(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if name in SKIP_NAMES:
        return True
    return path.lower().endswith(SKIP_SUFFIXES)


def parse_unified_diff(patch: str, *, repo: str, base: str, head: str) -> ChangeSet:
    files: list[FileDiff] = []
    ignored = 0
    current: FileDiff | None = None
    hunk: Hunk | None = None
    hunk_lines = 0
    skipped = False

    def flush() -> None:
        nonlocal current
        if current is not None and current.path and current.hunks:
            files.append(current)
        current = None

    for raw in patch.splitlines():
        if raw.startswith("diff --git "):
            flush()
            current = FileDiff(path="")
            hunk = None
            skipped = False
            continue
        if current is None:
            continue
        if raw.startswith("+++ "):
            path = raw[4:].strip()
            if path == "/dev/null":
                skipped = True
                current = None
                hunk = None
                continue
            if path.startswith("b/"):
                path = path[2:]
            if _skip(path) or len(files) >= MAX_FILES:
                ignored += 1
                skipped = True
                current = None
                hunk = None
                continue
            current.path = path
            current.language = language_for(path)
            continue
        if skipped:
            continue
        if raw.startswith("--- ") or raw.startswith("index "):
            continue
        if raw.startswith("@@"):
            match = HUNK_RE.match(raw)
            if match and current is not None:
                if len(current.hunks) >= MAX_HUNKS_PER_FILE:
                    current.truncated = True
                    hunk = None
                    continue
                hunk = Hunk(
                    old_start=int(match.group(1) or 0),
                    old_lines=int(match.group(2) or 1),
                    new_start=int(match.group(3) or 0),
                    new_lines=int(match.group(4) or 1),
                )
                current.hunks.append(hunk)
                hunk_lines = 0
            continue
        if hunk is None:
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            current.added += 1
            if hunk_lines < MAX_LINES_PER_HUNK:
                hunk.lines.append(raw)
                hunk_lines += 1
            else:
                current.truncated = True
        elif raw.startswith("-") and not raw.startswith("---"):
            current.removed += 1
            if hunk_lines < MAX_LINES_PER_HUNK:
                hunk.lines.append(raw)
                hunk_lines += 1
            else:
                current.truncated = True
        elif raw.startswith(" "):
            if hunk_lines < MAX_LINES_PER_HUNK:
                hunk.lines.append(raw)
                hunk_lines += 1
            else:
                current.truncated = True
        elif raw.startswith("\\"):
            continue

    flush()
    return ChangeSet(
        repo=repo,
        base=base,
        head=head,
        files=files,
        total_added=sum(f.added for f in files),
        total_removed=sum(f.removed for f in files),
        truncated=len(files) >= MAX_FILES or any(f.truncated for f in files),
        ignored_files=ignored,
        diff_bytes=len(patch.encode("utf-8")),
    )