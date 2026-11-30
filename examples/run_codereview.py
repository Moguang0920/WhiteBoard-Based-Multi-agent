"""Run the code review pipeline on the bundled demo repository.

Requires a local Ollama with the model used by BB (default ollama/gemma4:12b):
    ollama serve
    ollama pull gemma4:12b   # or pass --model / BB_MODEL

Run with:
    uv run python examples/run_codereview.py
"""

import asyncio
from pathlib import Path

from bb.apps.codereview import run_review

DEMO_REPO = Path(__file__).resolve().parents[1] / "demo" / "repo"


async def main() -> None:
    outcome = await run_review(str(DEMO_REPO), "demo-base", "demo-head")
    review = outcome.review
    print(f"run: {outcome.report.status}, steps={outcome.report.steps}, tokens={outcome.report.tokens['total']}")
    if review is None:
        print("no report; failures:", [f.message for f in outcome.report.failures])
        return
    print("verdict:", review.verdict)
    print(review.summary)
    for finding in review.findings:
        print(f"- [{finding.severity}] {finding.category} {finding.file}:{finding.line_start} {finding.title}")
    if outcome.written:
        print("report:", outcome.written[-1].path)


if __name__ == "__main__":
    asyncio.run(main())