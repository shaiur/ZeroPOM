"""Review gate: a human approves, edits or rejects each staged plan candidate.

    python -m agents.review_gate                          # interactive
    python -m agents.review_gate --decisions file.json    # non-interactive (demos, tests)

Every decision becomes one line in feedback/feedback.jsonl: the raw material for learning
which mistakes the generator makes. Approved and edited plans are written to plans/ and nowhere
else: the JSON plan is the only source of truth, the test code is rebuilt from it in .zeropom_cache/
at every pytest session. The preview shows that code, transpiled in memory.

The preview shows the generator's mutation check (candidates/<test_id>.mutation.json) before the
reviewer decides; the feedback record keeps it in its "mutation" field (null if it was skipped).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from agents import llm
from engine.mutation_check import format_result, normalize_verdict
from engine.schema import plan_errors
from engine.transpiler import transpile

ROOT = Path(__file__).resolve().parent.parent
PLANS_DIR = ROOT / "plans"
STD_DIR = ROOT / "std"
CANDIDATES_DIR = ROOT / "candidates"
FEEDBACK_PATH = ROOT / "feedback" / "feedback.jsonl"
SKILL_PATH = ROOT / "skills" / "generator_skill.md"
MUTATION_SUFFIX = ".mutation.json"  # candidates/<test_id>.mutation.json: the candidate's mutation check

DECISIONS = ("approved", "edited", "rejected", "auto_rejected")
REVIEW_CATEGORIES = (  # what a reviewer picks from in the review gate
    "wrong_block",
    "missing_assertion",
    "wrong_locator",
    "redundant_step",
    "wrong_data",
    "missed_requirement",
    "no_known_mutant_killed",
    "fails_on_healthy",
    "invalid_plan",
    "other",
)
# Written by the healing agent (agents/healing_agent.py, records with "source": "healing").
HEALING_CATEGORIES = (
    "ui_change",
    "product_bug",
    "locator_in_macro",
    "flaky",
    "not_healable",
    "unsafe_patch",
    "invalid_patch",
)
CATEGORIES = REVIEW_CATEGORIES + HEALING_CATEGORIES  # the closed list of every feedback category
# Words accepted in a decisions file (and what they record).
_DECISION_WORDS = {
    "approve": "approved", "approved": "approved",
    "edit": "edited", "edited": "edited",
    "reject": "rejected", "rejected": "rejected",
}  # fmt: skip
_TEST_ID = re.compile(r"^[a-z0-9_]+$")
_STEP_FIELDS = ("action", "args", "save_as")
_PLAN_FIELDS = {"test_id": None, "requirement_id": None, "title": None, "test_case_id": None, "start": "logged_in"}  # field -> default


# --- feedback -------------------------------------------------------------------


def skill_version(skill_path=SKILL_PATH):
    """The version from the skill file's 'skill_version: <n>' header line (an int when numeric)."""
    first_line = Path(skill_path).read_text(encoding="utf-8").splitlines()[0]
    found = re.fullmatch(r"skill_version:\s*(\S+)", first_line.strip())
    if found is None:
        raise ValueError(f"{Path(skill_path).name}: the first line must be 'skill_version: <number>'")
    return int(found[1]) if found[1].isdigit() else found[1]


def normalize_record(record: dict) -> dict:
    """A copy of a feedback record with the current verdict names (old logs say "empty_test").

    The log itself is append-only and never rewritten; readers call this when they load it.
    """
    record = dict(record)
    if record.get("category") is not None:
        record["category"] = normalize_verdict(record["category"])
    if isinstance(record.get("mutation"), dict) and "verdict" in record["mutation"]:
        record["mutation"] = {**record["mutation"], "verdict": normalize_verdict(record["mutation"]["verdict"])}
    return record


def _check_category(decision: str, category: str | None) -> None:
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(DECISIONS)}, not {decision!r}")
    if category is not None and category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)} (or None), not {category!r}")
    if decision == "approved" and category is not None:
        raise ValueError("a clean approval has no category; use decision 'edited' if the plan was changed")
    if decision != "approved" and category is None:
        raise ValueError(f"decision {decision!r} needs a category: {', '.join(CATEGORIES)}")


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
    attempt_errors: list[list[str]] | None = None,
    mutation: dict | None = None,
    feedback_path=FEEDBACK_PATH,
    skill_path=SKILL_PATH,
) -> dict:
    """Append one decision to the feedback file and return the record.

    A clean approval has category None; edited, rejected and auto_rejected need a category.
    errors: the error lines of the plan's last attempt. attempt_errors: the error lines of every attempt,
    first to last (auto-rejected invalid plans only; records written before this field existed lack it).
    mutation: the generator's mutation check result for the candidate (None if it was skipped).
    """
    _check_category(decision, category)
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
        "attempt_errors": attempt_errors,
        "mutation": mutation,
    }
    feedback_path = Path(feedback_path)
    feedback_path.parent.mkdir(parents=True, exist_ok=True)
    with feedback_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


# --- candidates: list, preview, diff --------------------------------------------


def is_candidate_file(path) -> bool:
    """A staged plan, not a .mutation.json result next to it."""
    return Path(path).suffix == ".json" and not Path(path).name.endswith(MUTATION_SUFFIX)


def list_candidates(candidates_dir=CANDIDATES_DIR) -> list[Path]:
    """Staged candidate files, sorted by name (candidates/rejected/ and mutation results are not included)."""
    return sorted(path for path in Path(candidates_dir).glob("*.json") if is_candidate_file(path))


def mutation_path(candidate) -> Path:
    candidate = Path(candidate)
    return candidate.with_name(candidate.stem + MUTATION_SUFFIX)


def load_mutation(candidate) -> dict | None:
    """The mutation check result saved next to a candidate, or None if it was skipped."""
    path = mutation_path(candidate)
    if not path.is_file():
        return None
    result = json.loads(path.read_text(encoding="utf-8"))
    return {**result, "verdict": normalize_verdict(result["verdict"])}  # a result staged before the rename


def load_plan_file(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def std_case(std_text: str, test_case_id) -> str:
    """The "## TC-..." section of an STD that belongs to test_case_id; the whole STD if there is none to find."""
    if not test_case_id:
        return std_text
    sections = re.split(r"(?m)^(?=## )", std_text)
    for section in sections:
        header = section.splitlines()[0] if section.strip() else ""
        if re.match(rf"##\s+{re.escape(str(test_case_id))}(?![\w-])", header):
            return section.strip()
    return std_text


def no_mutant_killed_warning(mutation: dict | None, req_id: str) -> str:
    """The prominent preview warning for a test that kills none of the known mutants ("" for any other result)."""
    if not mutation or mutation.get("verdict") != "no_known_mutant_killed":
        return ""
    return (
        f"WARNING: this test kills none of the known mutants for {req_id}. "
        "Approve only if it guards a different risk; say which in the note.\n\n"
    )


def preview(candidate, *, std_dir=STD_DIR) -> str:
    """What a reviewer needs to judge a candidate: its own STD case, then the Python it would become.

    The plan's test_case_id picks one "## TC-..." section; without it (or when it is not in the STD)
    the whole STD of the requirement is shown.
    """
    candidate = Path(candidate)
    plan = load_plan_file(candidate)
    req_id = plan.get("requirement_id", "?")
    std_path = Path(std_dir) / f"{req_id}.md"
    std_text = std_path.read_text(encoding="utf-8").strip() if std_path.is_file() else f"(no STD file at {std_path.as_posix()})"
    std_text = std_case(std_text, plan.get("test_case_id"))
    errors = plan_errors(plan)
    code = "\n".join(f"INVALID: {line}" for line in errors) if errors else transpile(plan).rstrip()
    mutation = load_mutation(candidate)
    checked = format_result(mutation) if mutation else "Mutation check: skipped (generated with --skip-mutation)"
    return (
        f"=== {candidate.stem}  [{req_id}]  {plan.get('title', '')}\n\n"
        f"{no_mutant_killed_warning(mutation, req_id)}"
        f"--- STD for {req_id}\n{std_text}\n\n"
        f"--- Generated test (transpiled)\n{code}\n\n"
        f"--- {checked}\n"
    )


def step_diff(generated: dict, approved: dict) -> dict:
    """What a reviewer changed, by step_id.

    {"added": [step, ...], "removed": [step, ...],
     "changed": [{"step_id", "changes": {"action"|"args"|"save_as": {"from", "to"}}}],
     "meta": {"title"|"start"|...: {"from", "to"}}, "order_changed": bool}
    """
    old = {step["step_id"]: step for step in generated.get("steps", [])}
    new = {step["step_id"]: step for step in approved.get("steps", [])}
    changed = []
    for step_id in old.keys() & new.keys():
        fields = {
            name: {"from": old[step_id].get(name), "to": new[step_id].get(name)}
            for name in _STEP_FIELDS
            if old[step_id].get(name) != new[step_id].get(name)
        }
        if fields:
            changed.append({"step_id": step_id, "changes": fields})
    meta = {
        name: {"from": generated.get(name, default), "to": approved.get(name, default)}
        for name, default in _PLAN_FIELDS.items()
        if generated.get(name, default) != approved.get(name, default)
    }
    shared_before = [step_id for step_id in old if step_id in new]
    shared_after = [step_id for step_id in new if step_id in old]
    return {
        "added": [new[step_id] for step_id in new if step_id not in old],
        "removed": [old[step_id] for step_id in old if step_id not in new],
        "changed": sorted(changed, key=lambda item: list(new).index(item["step_id"])),
        "meta": meta,
        "order_changed": shared_before != shared_after,
    }


def format_diff(diff: dict) -> str:
    """One short line per difference, for the console."""
    lines = [f"  + {step['step_id']}: {step['action']} {json.dumps(step['args'], ensure_ascii=False)}" for step in diff["added"]]
    lines += [f"  - {step['step_id']}: {step['action']}" for step in diff["removed"]]
    for item in diff["changed"]:
        what = ", ".join(f"{name}: {change['from']!r} -> {change['to']!r}" for name, change in item["changes"].items())
        lines.append(f"  ~ {item['step_id']}: {what}")
    lines += [f"  ~ {name}: {change['from']!r} -> {change['to']!r}" for name, change in diff["meta"].items()]
    if diff["order_changed"]:
        lines.append("  ~ the order of the steps changed")
    return "\n".join(lines) or "  (no differences)"


# --- decisions ------------------------------------------------------------------


def approve(candidate, plan: dict, *, plans_dir=PLANS_DIR) -> Path:
    """Validate, write plans/<test_id>.json and remove the candidate. Returns the plan path.

    Only the plan is written; the test code is build output (see engine/transpiler.py). The plan must
    transpile and pass the guard first, so nothing is written if it would not become a valid test.
    """
    candidate = Path(candidate)
    errors = plan_errors(plan)
    if errors:
        raise ValueError("the plan is invalid:\n" + "\n".join(f"  {line}" for line in errors))
    test_id = plan["test_id"]
    if test_id != candidate.stem:
        raise ValueError(f"test_id {test_id!r} must stay {candidate.stem!r}; it names the candidate file")
    plan_path = Path(plans_dir) / f"{test_id}.json"
    if plan_path.exists():
        raise ValueError(f"a plan named {test_id} already exists in {Path(plans_dir).as_posix()}/; it was not overwritten")
    try:
        transpile(plan)
    except RuntimeError as exc:  # the transpiler's own guard rejected its output
        raise ValueError(f"the plan does not become a valid test: {exc}") from exc

    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    candidate.unlink(missing_ok=True)
    mutation_path(candidate).unlink(missing_ok=True)  # its result lives on in the feedback record
    return plan_path


def note_is_required(mutation: dict | None, decision: str) -> bool:
    """An approval (clean or edited) of a test that kills no known mutant must say what risk it guards."""
    return decision in ("approved", "edited") and bool(mutation) and mutation.get("verdict") == "no_known_mutant_killed"


def reject_candidate(candidate) -> Path:
    """Move a candidate (and its mutation result, if any) to candidates/rejected/; return its new path."""
    candidate = Path(candidate)
    target = candidate.parent / "rejected" / candidate.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if mutation_path(candidate).is_file():
        mutation_path(candidate).replace(mutation_path(target))
    return candidate.replace(target)


def decide(
    candidate,
    decision: str,
    *,
    category: str | None = None,
    note: str = "",
    edited_plan: dict | None = None,
    plans_dir=PLANS_DIR,
    feedback_path=FEEDBACK_PATH,
    skill_path=SKILL_PATH,
) -> dict:
    """Apply one human decision to a candidate (approved | edited | rejected) and record it."""
    if decision not in ("approved", "edited", "rejected"):
        raise ValueError(f"a reviewer decides approved, edited or rejected, not {decision!r}")
    _check_category(decision, category)  # before touching any file
    candidate = Path(candidate)
    generated = load_plan_file(candidate)
    if note_is_required(load_mutation(candidate), decision) and not note.strip():
        raise ValueError("this test kills none of the known mutants; the note must say which other risk it guards")
    record = {
        "test_id": candidate.stem,
        "requirement_id": generated.get("requirement_id", "?"),
        "decision": decision,
        "category": category,
        "note": note,
        "generated_plan": generated,
        "mutation": load_mutation(candidate),
        "feedback_path": feedback_path,
        "skill_path": skill_path,
    }
    paths = ()
    if decision == "approved":
        paths = (approve(candidate, generated, plans_dir=plans_dir),)
        record["approved_plan"] = generated
    elif decision == "edited":
        if edited_plan is None:
            raise ValueError("decision 'edited' needs the edited plan")
        diff = step_diff(generated, edited_plan)
        if edited_plan == generated:
            raise ValueError("the edited plan is identical to the generated one; approve it instead")
        paths = (approve(candidate, edited_plan, plans_dir=plans_dir),)
        record.update(approved_plan=edited_plan, diff=diff)
    else:
        reject_candidate(candidate)
    result = record_decision(**record)
    result["paths"] = [path.as_posix() for path in paths]
    return result


def _show(path: str) -> str:
    """A path relative to the project when it lives there."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


def apply_decisions(decisions_path, *, candidates_dir=CANDIDATES_DIR, report=print, **dirs) -> dict:
    """Apply a decisions file ([{test_id, decision, category, note, edited_plan?}, ...]) in order.

    A decision that cannot be applied is reported and skipped; the others still run.
    Returns the counts per outcome plus "failed".
    """
    entries = json.loads(Path(decisions_path).read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("a decisions file must contain a JSON list of decisions")
    counts = {"approved": 0, "edited": 0, "rejected": 0, "failed": 0}
    for number, entry in enumerate(entries, start=1):
        test_id = entry.get("test_id") if isinstance(entry, dict) else None
        try:
            if not isinstance(test_id, str) or not _TEST_ID.match(test_id):
                raise ValueError(f"decision {number}: test_id must be lowercase letters, digits and underscores")
            decision = _DECISION_WORDS.get(str(entry.get("decision")).lower())
            if decision is None:
                raise ValueError(f"decision {number}: decision must be one of {', '.join(sorted(_DECISION_WORDS))}")
            candidate = Path(candidates_dir) / f"{test_id}.json"
            if not candidate.is_file():
                raise ValueError(f"no candidate {test_id} in {Path(candidates_dir).as_posix()}/ (already decided?)")
            result = decide(
                candidate, decision,
                category=entry.get("category"), note=entry.get("note", ""), edited_plan=entry.get("edited_plan"), **dirs,
            )  # fmt: skip
        except (ValueError, OSError, KeyError) as exc:
            counts["failed"] += 1
            report(f"FAILED   {test_id or f'#{number}'}: {exc}")
            continue
        counts[decision] += 1
        written = ", ".join(_show(path) for path in result["paths"])
        if decision == "approved":
            detail = f"-> {written}"
        elif decision == "edited":
            detail = f"category={result['category']}\n{format_diff(result['diff'])}\n  -> {written}"
        else:
            detail = f"category={result['category']}  note={result['note']!r}"
        report(f"{decision.upper():<8} {test_id}  {detail}")
    return counts


# --- interactive ----------------------------------------------------------------


def edit_in_editor(text: str, test_id: str) -> str:
    """Let the human edit text in $EDITOR (notepad on Windows, vi elsewhere) and return the result."""
    editor = os.environ.get("EDITOR") or ("notepad" if os.name == "nt" else "vi")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"{test_id}.json"
        path.write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(f'{editor} "{path}"', shell=True, check=False)  # the editor is the user's own choice
        input("Save the file, close the editor, then press Enter to continue... ")
        return path.read_text(encoding="utf-8")


def _ask_category(input_fn, print_fn) -> str:
    for number, name in enumerate(REVIEW_CATEGORIES, start=1):
        print_fn(f"  {number}. {name}")
    while True:
        answer = input_fn(f"Category (1-{len(REVIEW_CATEGORIES)}): ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(REVIEW_CATEGORIES):
            return REVIEW_CATEGORIES[int(answer) - 1]
        print_fn("  Please type one of the numbers above.")


def _ask_note(candidate: Path, decision: str, input_fn, print_fn) -> str:
    """The reviewer's note; optional, except for a test that kills no known mutant (asked again until given)."""
    if not note_is_required(load_mutation(candidate), decision):
        return input_fn("Note (optional): ").strip()
    return _required_note(candidate, decision, input_fn, print_fn)


def _required_note(candidate: Path, decision: str, input_fn, print_fn) -> str:
    """Ask for a note only when one is required (see note_is_required); "" otherwise."""
    if not note_is_required(load_mutation(candidate), decision):
        return ""
    while True:
        note = input_fn("Note (required: which other risk does this test guard?): ").strip()
        if note:
            return note
        print_fn("  The note cannot be empty for this test.")


def _edit_until_valid(candidate: Path, input_fn, print_fn, edit_fn) -> dict | None:
    """Open the candidate in the editor until the plan is valid. None if the reviewer cancels."""
    text = candidate.read_text(encoding="utf-8")
    while True:
        text = edit_fn(text, candidate.stem)
        try:
            plan = json.loads(text)
            errors = plan_errors(plan)
        except json.JSONDecodeError as exc:
            errors = [f"not valid JSON: {exc}"]
        if not errors:
            return plan
        print_fn("The edited plan is not valid:")
        for line in errors:
            print_fn(f"  {line}")
        if input_fn("[e]dit again / [c]ancel: ").strip().lower() != "e":
            return None


def review_interactive(
    *, candidates_dir=CANDIDATES_DIR, std_dir=STD_DIR, input_fn=input, print_fn=print, edit_fn=edit_in_editor, **dirs
) -> dict:
    """Walk through the candidates one by one. Returns the counts per outcome."""
    counts = {"approved": 0, "edited": 0, "rejected": 0, "skipped": 0, "failed": 0}
    candidates = list_candidates(candidates_dir)
    if not candidates:
        print_fn(f"No candidates in {Path(candidates_dir).as_posix()}/")
        return counts
    for position, candidate in enumerate(candidates, start=1):
        print_fn(f"\n[{position}/{len(candidates)}]")
        print_fn(preview(candidate, std_dir=std_dir))
        try:
            outcome = _review_one(candidate, input_fn, print_fn, edit_fn, dirs)
        except (ValueError, OSError) as exc:
            print_fn(f"FAILED: {exc}")
            counts["failed"] += 1
            continue
        if outcome == "quit":
            break
        counts[outcome] += 1
    return counts


def _review_one(candidate: Path, input_fn, print_fn, edit_fn, dirs: dict) -> str:
    """Ask about one candidate; returns approved | edited | rejected | skipped | quit."""
    while True:
        try:
            choice = input_fn("[a]pprove / [e]dit / [r]eject / [s]kip / [q]uit: ").strip().lower()
        except EOFError:
            return "quit"
        if choice in ("s", "skip"):
            return "skipped"
        if choice in ("q", "quit"):
            return "quit"
        if choice in ("a", "approve"):
            note = _ask_note(candidate, "approved", input_fn, print_fn)
            result = decide(candidate, "approved", note=note, **dirs)
            print_fn("Approved -> " + ", ".join(_show(path) for path in result["paths"]))
            return "approved"
        if choice in ("r", "reject"):
            category = _ask_category(input_fn, print_fn)
            decide(candidate, "rejected", category=category, note=input_fn("Reason: ").strip(), **dirs)
            print_fn(f"Rejected ({category}) -> {candidate.parent.as_posix()}/rejected/")
            return "rejected"
        if choice in ("e", "edit"):
            generated = load_plan_file(candidate)
            plan = _edit_until_valid(candidate, input_fn, print_fn, edit_fn)
            if plan is None:
                print_fn("Edit cancelled; the candidate is unchanged.")
                continue
            if plan == generated:
                print_fn("No changes were made.")
                if input_fn("Approve it unchanged? [y/n]: ").strip().lower() == "y":
                    decide(candidate, "approved", note=_required_note(candidate, "approved", input_fn, print_fn), **dirs)
                    return "approved"
                continue
            print_fn("Your changes:\n" + format_diff(step_diff(generated, plan)))
            category = _ask_category(input_fn, print_fn)
            note = _ask_note(candidate, "edited", input_fn, print_fn)
            result = decide(candidate, "edited", category=category, note=note, edited_plan=plan, **dirs)
            print_fn("Approved (edited) -> " + ", ".join(_show(path) for path in result["paths"]))
            return "edited"
        print_fn("Please type a, e, r, s or q.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.review_gate", description=__doc__.splitlines()[0])
    parser.add_argument("--decisions", help="apply this JSON list of decisions instead of asking")
    parser.add_argument("--candidates", default=str(CANDIDATES_DIR), help="staging folder (default: %(default)s)")
    parser.add_argument("--plans", default=str(PLANS_DIR), help="approved plans (default: %(default)s)")
    parser.add_argument("--std-dir", default=str(STD_DIR), help="STD files shown in the preview (default: %(default)s)")
    parser.add_argument("--feedback", default=str(FEEDBACK_PATH), help="feedback file (default: %(default)s)")
    parser.add_argument("--skill", default=str(SKILL_PATH), help="skill whose version is recorded (default: %(default)s)")
    options = parser.parse_args(argv)
    llm.announce_backend()
    dirs = {
        "plans_dir": options.plans,
        "feedback_path": options.feedback, "skill_path": options.skill,
    }  # fmt: skip

    try:
        if options.decisions:
            counts = apply_decisions(options.decisions, candidates_dir=options.candidates, **dirs)
        else:
            counts = review_interactive(candidates_dir=options.candidates, std_dir=options.std_dir, **dirs)
    except (ValueError, OSError) as exc:
        print(f"ERROR {exc}")
        return 2
    summary = ", ".join(f"{number} {name}" for name, number in counts.items())
    print(f"\nDone: {summary}")
    if options.decisions and counts["failed"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
