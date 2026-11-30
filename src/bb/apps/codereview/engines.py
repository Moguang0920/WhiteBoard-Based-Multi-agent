from __future__ import annotations

from .artifacts import (
    SEVERITY_ORDER,
    ChangeSet,
    Finding,
    LogicFindings,
    PerfFindings,
    ReviewReport,
    ScanResults,
    SecurityFindings,
    to_report_finding,
)

CATEGORY_ORDER = {"security": 0, "performance": 1, "logic": 2, "lint": 3, "other": 4}


class SynthesisEngine:
    """Deterministic merge of LLM + static-tool findings into one report."""

    async def evaluate(self, *, agent, ctx, inputs) -> list[ReviewReport]:
        changeset: ChangeSet | None = None
        scans: list = []
        security: list = []
        performance: list = []
        logic: list = []

        for artifact in inputs:
            payload = artifact.payload
            if isinstance(payload, ChangeSet):
                changeset = payload
            elif isinstance(payload, ScanResults):
                scans.extend(payload.scans)
            elif isinstance(payload, SecurityFindings):
                security.extend(payload.findings)
            elif isinstance(payload, PerfFindings):
                performance.extend(payload.findings)
            elif isinstance(payload, LogicFindings):
                logic.extend(payload.findings)

        repo_files = {f.path for f in changeset.files} if changeset else set()
        merged: dict[tuple[str, int, str], Finding] = {}
        dropped_unknown_file = 0

        def add(finding: Finding, category: str) -> None:
            nonlocal dropped_unknown_file
            if changeset is not None and finding.file not in repo_files:
                dropped_unknown_file += 1
                return
            base = to_report_finding(finding, category)
            key = (base.file, base.line_start, category)
            existing = merged.get(key)
            if existing is None:
                merged[key] = base
            else:
                better_sev = SEVERITY_ORDER[base.severity] < SEVERITY_ORDER[existing.severity]
                same_sev = SEVERITY_ORDER[base.severity] == SEVERITY_ORDER[existing.severity]
                if better_sev or (same_sev and base.confidence > existing.confidence):
                    merged[key] = base

        for finding in security:
            add(finding, "security")
        for finding in performance:
            add(finding, "performance")
        for finding in logic:
            add(finding, "logic")

        static_count = 0
        tools_unavailable = 0
        for scan in scans:
            if not scan.installed:
                tools_unavailable += 1
            for finding in scan.findings:
                static_count += 1
                category = "security" if scan.tool == "bandit" else "lint"
                add(
                    Finding(
                        file=finding.file,
                        line_start=finding.line_start,
                        line_end=finding.line_end,
                        severity=finding.severity,
                        title=finding.code or scan.tool,
                        rationale=finding.rationale,
                        suggestion=finding.suggestion,
                        confidence=finding.confidence,
                    ),
                    category,
                )

        findings = sorted(
            merged.values(),
            key=lambda f: (
                SEVERITY_ORDER[f.severity],
                CATEGORY_ORDER.get(f.category, 9),
                f.file,
                f.line_start,
            ),
        )[:40]

        severity_counts = {sev: 0 for sev in SEVERITY_ORDER}
        category_counts: dict[str, int] = {}
        for finding in findings:
            severity_counts[finding.severity] += 1
            category_counts[finding.category] = category_counts.get(finding.category, 0) + 1

        raw_llm = len(security) + len(performance) + len(logic)
        stats = {
            "files": len(repo_files),
            "added": changeset.total_added if changeset else 0,
            "removed": changeset.total_removed if changeset else 0,
            "raw_llm": raw_llm,
            "raw_static": static_count,
            "kept": len(findings),
            "deduped": raw_llm + static_count - len(findings) - dropped_unknown_file,
            "dropped_unknown_file": dropped_unknown_file,
            "tools_unavailable": tools_unavailable,
            **severity_counts,
            **{f"cat_{k}": v for k, v in category_counts.items()},
        }

        if changeset is None:
            summary = "没有收到 ChangeSet，无法生成审查结论。"
            verdict = "comment"
        elif changeset.error:
            summary = f"获取 diff 失败：{changeset.error}"
            verdict = "comment"
        elif not changeset.files:
            summary = "本次 diff 没有可审查的文件改动。"
            verdict = "approve"
        else:
            summary = (
                f"共审查 {len(changeset.files)} 个文件（+{changeset.total_added}/-{changeset.total_removed}），"
                f"收集到 LLM 发现 {raw_llm} 条、静态工具发现 {static_count} 条，"
                f"经文件校验与去重后保留 {len(findings)} 条："
                f"critical {severity_counts['critical']}、high {severity_counts['high']}、"
                f"medium {severity_counts['medium']}、low {severity_counts['low']}。"
            )
            if tools_unavailable:
                summary += f" 有 {tools_unavailable} 个静态工具在当前环境不可用。"
            if dropped_unknown_file:
                summary += f" 另有 {dropped_unknown_file} 条发现因引用了 diff 之外的文件被丢弃。"
            if severity_counts["critical"] or severity_counts["high"]:
                verdict = "request_changes"
            elif any(severity_counts[sev] for sev in ("medium", "low", "info")):
                verdict = "comment"
            else:
                verdict = "approve"
            if changeset.truncated:
                summary += " 注意：diff 较大，已截断，结论仅覆盖截断范围内的改动。"

        return [
            ReviewReport(
                summary=summary,
                verdict=verdict,
                findings=findings,
                stats={k: int(v) for k, v in stats.items()},
            )
        ]