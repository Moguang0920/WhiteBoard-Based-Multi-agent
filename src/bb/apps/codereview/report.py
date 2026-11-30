from __future__ import annotations

from pathlib import Path

from .artifacts import ReportWritten, ReviewReport

VERDICT_LABEL = {
    "request_changes": "REQUEST CHANGES",
    "comment": "COMMENT",
    "approve": "APPROVE",
}
SEVERITY_EMOJI = {
    "critical": "!!",
    "high": "!",
    "medium": "-",
    "low": ".",
    "info": "i",
}


def _md(text: str) -> str:
    return " ".join((text or "").split()).replace("|", "\\|")


def render_markdown(review: ReviewReport, run_id: str) -> str:
    lines: list[str] = []
    lines.append(f"# Code Review Report ({run_id})")
    lines.append("")
    lines.append(f"**Verdict: {VERDICT_LABEL.get(review.verdict, review.verdict)}**")
    lines.append("")
    lines.append(review.summary)
    lines.append("")
    stats = review.stats
    if stats:
        lines.append("## Metrics")
        lines.append("")
        lines.append("| metric | value |")
        lines.append("| --- | --- |")
        for key in (
            "files",
            "added",
            "removed",
            "raw_llm",
            "raw_static",
            "kept",
            "deduped",
            "dropped_unknown_file",
            "critical",
            "high",
            "medium",
            "low",
            "info",
            "tools_unavailable",
        ):
            if key in stats:
                lines.append(f"| {key} | {stats[key]} |")
        lines.append("")
    if not review.findings:
        lines.append("No findings.")
        lines.append("")
        return "\n".join(lines)

    lines.append("## Findings")
    lines.append("")
    for index, finding in enumerate(review.findings, start=1):
        marker = SEVERITY_EMOJI.get(finding.severity, "-")
        lines.append(
            f"### {index}. [{marker}] {_md(finding.title)} "
            f"({finding.severity}, {finding.category})"
        )
        lines.append("")
        lines.append(f"- Location: `{_md(finding.file)}:{finding.line_start}-{finding.line_end}`")
        lines.append(f"- Confidence: {finding.confidence:.2f}")
        if finding.test_gap:
            lines.append("- Test gap: yes")
        lines.append("")
        lines.append(_md(finding.rationale))
        lines.append("")
        lines.append(f"**Suggestion:** {_md(finding.suggestion)}")
        lines.append("")
    return "\n".join(lines)


def write_report(inputs, ctx) -> list[ReportWritten]:
    review = next((a.payload for a in inputs if isinstance(a.payload, ReviewReport)), None)
    if review is None:
        raise ValueError("reporter received no ReviewReport")
    reports_dir = Path(ctx.config.get("reports_dir", ".bb/reports"))
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"review_{ctx.run_id}.md"
    path.write_text(render_markdown(review, ctx.run_id), encoding="utf-8")
    return [ReportWritten(path=str(path.resolve()), verdict=review.verdict)]


__all__ = ["render_markdown", "write_report"]