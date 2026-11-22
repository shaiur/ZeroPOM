"""Learning metrics: one row per generator skill version, computed from the feedback log.

    python -m agents.metrics [--feedback feedback/feedback.jsonl] [--out reports/metrics.md]

Pure functions over the append-only log; only the last MAX_VERSIONS skill versions are shown.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from agents.llm import setting
from agents.review_gate import FEEDBACK_PATH, ROOT, normalize_record

OUT_PATH = ROOT / "reports" / "metrics.md"
MAX_VERSIONS = 5
HUMAN_DECISIONS = ("approved", "edited", "rejected")
MOCK_NOTE = (
    "Round 2 uses scripted mock answers. It demonstrates the mechanism, not real learning. "
    "Real improvement requires real-LLM mode."
)


def load_records(path=FEEDBACK_PATH) -> list[dict]:
    path = Path(path)
    if not path.is_file():
        return []
    return [normalize_record(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]  # old logs: empty_test


def _version_key(version):
    """Numbers in numeric order, anything else after them."""
    return (0, version, "") if isinstance(version, int) else (1, 0, str(version))


def edited_steps(diff: dict | None) -> int:
    """How many steps a reviewer added, removed or changed."""
    if not diff:
        return 0
    return len(diff.get("added", [])) + len(diff.get("removed", [])) + len(diff.get("changed", []))


def version_metrics(records: list[dict]) -> dict:
    """The metrics of one skill version's records."""
    human = [r for r in records if r.get("decision") in HUMAN_DECISIONS]
    approved = [r for r in human if r["decision"] == "approved"]
    edits = [r for r in human if r["decision"] == "edited"]
    rates = [
        r["mutation"]["kill_rate"]
        for r in records
        if isinstance(r.get("mutation"), dict) and r["mutation"].get("kill_rate") is not None
    ]
    return {
        "reviewed": len(human),
        "first_pass_rate": len(approved) / len(human) if human else None,
        "avg_edited_steps": sum(edited_steps(r.get("diff")) for r in edits) / len(edits) if edits else None,
        "rejections": dict(Counter(r.get("category") for r in human if r["decision"] == "rejected")),
        "auto_rejections": dict(Counter(r.get("category") for r in records if r.get("decision") == "auto_rejected")),
        "avg_kill_rate": sum(rates) / len(rates) if rates else None,
        "mutation_checked": len(rates),
    }


def metrics_by_version(records: list[dict], max_versions: int = MAX_VERSIONS) -> list[tuple]:
    """[(version, metrics), ...] for the last `max_versions` skill versions, oldest first.

    Healing records ("source": "healing") are not about the generator skill and are left out.
    """
    records = [r for r in records if r.get("source") != "healing"]
    versions = sorted({r.get("skill_version") for r in records}, key=_version_key)[-max_versions:]
    return [(version, version_metrics([r for r in records if r.get("skill_version") == version])) for version in versions]


def _percent(value) -> str:
    return "-" if value is None else f"{value:.0%}"


def _categories(counts: dict) -> str:
    return ", ".join(f"{name} {count}" for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))) or "-"


def render_metrics(rows: list[tuple], *, source: str, note: str | None = None) -> str:
    lines = ["# Learning metrics", ""]
    if note:
        lines += [f"> {note}", ""]
    lines += [
        f"Source: `{source}` (one row per skill version, last {MAX_VERSIONS} versions).",
        "",
        "- *Reviewed*: candidates a human decided (approved, edited or rejected).",
        "- *First-pass approval*: approved without edits / human decisions.",
        "- *Avg edited steps*: steps added, removed or changed per edit.",
        "- *Avg kill rate*: mean mutation kill rate over the candidates that had a measurable check.",
        "",
        "| Skill | Reviewed | First-pass approval | Avg edited steps | Rejections | Auto-rejections | Avg kill rate |",
        "|---|---|---|---|---|---|---|",
    ]
    for version, m in rows:
        steps = "-" if m["avg_edited_steps"] is None else f"{m['avg_edited_steps']:.1f}"
        kill = "-" if m["avg_kill_rate"] is None else f"{m['avg_kill_rate']:.0%} (n={m['mutation_checked']})"
        lines.append(
            f"| v{version} | {m['reviewed']} | {_percent(m['first_pass_rate'])} | {steps} | "
            f"{_categories(m['rejections'])} | {_categories(m['auto_rejections'])} | {kill} |"
        )
    if not rows:
        lines.append("| - | 0 | - | - | - | - | - |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.metrics", description=__doc__.splitlines()[0])
    parser.add_argument("--feedback", default=str(FEEDBACK_PATH), help="feedback log (default: %(default)s)")
    parser.add_argument("--out", default=str(OUT_PATH), help="Markdown file to write (default: %(default)s)")
    options = parser.parse_args(argv)

    rows = metrics_by_version(load_records(options.feedback))
    mock_mode = (setting("ZEROPOM_LLM") or "mock") == "mock"
    feedback = Path(options.feedback)
    try:
        source = feedback.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        source = feedback.as_posix()
    out = Path(options.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(render_metrics(rows, source=source, note=MOCK_NOTE if mock_mode else None).encode("utf-8"))
    for version, m in rows:
        print(f"v{version}: reviewed {m['reviewed']}, first-pass approval {_percent(m['first_pass_rate'])}")
    print(f"Wrote {out.as_posix()}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
