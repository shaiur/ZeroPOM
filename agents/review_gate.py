"""Review gate: a human approves, edits or rejects each staged plan candidate.

    python -m agents.review_gate                          # interactive
    python -m agents.review_gate --decisions file.json    # non-interactive (demos, tests)

Every decision becomes one line in feedback/feedback.jsonl: the raw material for learning
which mistakes the generator makes.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLANS_DIR = ROOT / "plans"
TESTS_DIR = ROOT / "generated_tests"
STD_DIR = ROOT / "std"
CANDIDATES_DIR = ROOT / "candidates"
FEEDBACK_PATH = ROOT / "feedback" / "feedback.jsonl"
SKILL_PATH = ROOT / "skills" / "generator_skill.md"

DECISIONS = ("approved", "edited", "rejected", "auto_rejected")
CATEGORIES = (
    "wrong_block",
    "missing_assertion",
    "wrong_locator",
    "redundant_step",
    "wrong_data",
    "missed_requirement",
    "empty_test",
    "invalid_plan",
    "other",
)


def skill_version(skill_path=SKILL_PATH):
    """The version from the skill file's 'skill_version: <n>' header line (an int when numeric)."""
    first_line = Path(skill_path).read_text(encoding="utf-8").splitlines()[0]
    found = re.fullmatch(r"skill_version:\s*(\S+)", first_line.strip())
    if found is None:
        raise ValueError(f"{Path(skill_path).name}: the first line must be 'skill_version: <number>'")
    return int(found[1]) if found[1].isdigit() else found[1]


def record_decision(
    *,
    test_id: str,
    requirement_id: str,
    decision: str,
    generated_plan,
    category: str | None = None,
    note: str = "",
    approved_plan: dict | None = None,
    diff: dict | None = None,
    errors: list[str] | None = None,
    feedback_path=FEEDBACK_PATH,
    skill_path=SKILL_PATH,
) -> dict:
    """Append one decision to the feedback file and return the record.

    A clean approval has category None; edited, rejected and auto_rejected need a category.
    """
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(DECISIONS)}, not {decision!r}")
    if category is not None and category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)} (or None), not {category!r}")
    if decision == "approved" and category is not None:
        raise ValueError("a clean approval has no category; use decision 'edited' if the plan was changed")
    if decision != "approved" and category is None:
        raise ValueError(f"decision {decision!r} needs a category: {', '.join(CATEGORIES)}")

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "test_id": test_id,
        "requirement_id": requirement_id,
        "skill_version": skill_version(skill_path),
        "decision": decision,
        "category": category,
        "note": note,
        "generated_plan": generated_plan,
        "approved_plan": approved_plan,
        "diff": diff,
        "errors": errors,
    }
    feedback_path = Path(feedback_path)
    feedback_path.parent.mkdir(parents=True, exist_ok=True)
    with feedback_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record
