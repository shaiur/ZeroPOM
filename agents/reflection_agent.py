"""Reflection agent: proposes the next generator skill version from the reviewers' feedback.

    python -m agents.reflection_agent [--approve | --reject]

1. The batch is every feedback record written under the current skill version
   (feedback/feedback.jsonl is append-only and is never rewritten).
2. Catalog gaps are found without an LLM: unknown action names in the stored errors of
   auto-rejected invalid plans. They go to reports/catalog_gaps.md, because a missing block is an
   engineering task, not a skill problem.
3. The rest of the batch becomes a bounded summary (at most MAX_SUMMARY_CHARS): counts, mutation
   verdicts and at most MAX_REPRESENTATIVE compact records.
4. One LLM call (purpose "reflection", key "skill_v<n>") returns the full proposed skill v<n+1>.
   It is validated against the skill caps; one retry with the violations, then abort.
5. A unified diff is shown and a human approves (archive v<n> to skills/history/, write v<n+1>)
   or rejects (nothing is written).
"""

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from agents import llm
from agents.review_gate import FEEDBACK_PATH, ROOT, SKILL_PATH, format_diff, normalize_record, skill_version
from engine.catalog import ACTIONS

HISTORY_DIR = ROOT / "skills" / "history"
REPORTS_DIR = ROOT / "reports"

MAX_SUMMARY_CHARS = 6_000
MAX_REPRESENTATIVE = 10
MAX_NOTE_CHARS = 300
MAX_DIFF_LINES = 5
MAX_LINE_CHARS = 160
MAX_PROPOSAL_ECHO_CHARS = 8_000  # how much of an invalid proposal is sent back for the retry

# Skill caps (the same ones tests_core/test_agents.py checks for the committed skill).
MAX_SKILL_LINES = 150
MAX_SKILL_CHARS = 8_000
MAX_EXAMPLES = 5

REFLECTION_SYSTEM = """You maintain the skill: the instructions an AI follows when it turns a Software Test Document
into JSON test plans built from a fixed action catalog. You get the current skill and a summary of
how human reviewers judged the plans written with it (approvals, edits with the changed steps,
rejections with reasons, and mutation-check results: deliberate bugs a test failed to notice).

Write the next version of the skill. Rules:
- Output ONLY the full skill text: no commentary, no code fence around the whole answer.
- The first line is exactly: skill_version: {version}
- Learn only what the feedback shows. Turn each repeated or costly mistake into a short, concrete rule.
- Merge or replace existing rules instead of appending; remove rules that no longer help.
- Keep everything that still works (format rules, catalog-only actions, locator rules).
- Missing catalog blocks are not skill problems: never tell the model to fake an action.
- At most {max_lines} lines, {max_chars} characters and {max_examples} examples ('### Example' headings).
- Every example must be a valid plan that uses only catalog actions."""


# --- feedback --------------------------------------------------------------------


def read_feedback(path=FEEDBACK_PATH) -> list[dict]:
    """All records of the append-only feedback log, in file order ([] if there is none)."""
    path = Path(path)
    if not path.is_file():
        return []
    return [normalize_record(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]  # old logs: empty_test


def current_batch(records: list[dict], version) -> list[dict]:
    """The records written under one skill version."""
    return [record for record in records if record.get("skill_version") == version]


# --- catalog gaps (deterministic) -----------------------------------------------------

_UNKNOWN_ACTION = re.compile(r"unknown action '([^']+)'")
# Verbs that ask for the same block. A gap is keyed by its verb-normalised function name, so
# api.empty_cart, api.clear_cart and macro.clear_cart are one gap: "clear_cart".
_VERB_SYNONYMS = {"empty": "clear", "wipe": "clear", "reset": "clear", "remove": "delete", "erase": "delete"}


def gap_actions(record: dict) -> list[str]:
    """Unknown action names of an auto-rejected invalid plan, from every attempt ([] for any other record).

    Uses "attempt_errors" (the error lines of all attempts, first to last). Records written before that
    field existed only have "errors", the last attempt's lines, so the names tried earlier are lost.
    """
    if record.get("decision") != "auto_rejected" or record.get("category") != "invalid_plan":
        return []
    attempts = record.get("attempt_errors")
    lines = [line for attempt in attempts for line in attempt] if attempts else record.get("errors") or []
    found = [_UNKNOWN_ACTION.search(line) for line in lines]
    return list(dict.fromkeys(match[1] for match in found if match))


def is_gap_record(record: dict) -> bool:
    return bool(gap_actions(record))


def gap_key(action: str) -> str:
    """'api.empty_cart' -> 'clear_cart': the function name with its verb normalised."""
    verb, _, rest = action.rsplit(".", 1)[-1].partition("_")
    return f"{_VERB_SYNONYMS.get(verb, verb)}_{rest}" if rest else _VERB_SYNONYMS.get(verb, verb)


def catalog_gaps(records: list[dict], actions=ACTIONS) -> list[dict]:
    """Gaps from the whole log (a gap outlives the skill version that hit it), most frequent first.

    Resolved heuristic: a gap is resolved when some catalog action has the same gap_key, i.e. the
    same function name in any namespace after verb normalisation (macro.clear_cart and
    api.empty_cart are both resolved by api.clear_cart). Simple name matching, no semantics.
    """
    providers = {}
    for name in actions:
        providers.setdefault(gap_key(name), name)
    gaps: dict[str, dict] = {}
    for record in records:
        for action in gap_actions(record):
            gap = gaps.setdefault(gap_key(action), {"key": gap_key(action), "tried": Counter(), "requirements": []})
            gap["tried"][action] += 1
            if record.get("requirement_id") not in gap["requirements"]:
                gap["requirements"].append(record.get("requirement_id"))
    result = []
    for gap in gaps.values():
        result.append({
            "key": gap["key"],
            "tried": dict(gap["tried"]),
            "count": sum(gap["tried"].values()),
            "requirements": gap["requirements"],
            "resolved_by": providers.get(gap["key"]),
        })  # fmt: skip
    return sorted(result, key=lambda gap: (-gap["count"], gap["key"]))


def render_catalog_gaps(gaps: list[dict]) -> str:
    lines = [
        "# Catalog gaps",
        "",
        "Generated by `python -m agents.reflection_agent` from the unknown actions in the stored errors of",
        "auto-rejected invalid plans (whole feedback log), from every attempt of a plan. A gap is an",
        "engineering task: add a block. It is never sent to the skill reflection. Records written before",
        "the attempt_errors field existed stored only the last attempt, so earlier names are missing there.",
        "",
        "Resolved heuristic: a gap is resolved when a catalog action has the same function name in any",
        "namespace, after normalising the verb (empty/wipe/reset -> clear, remove/erase -> delete).",
        "",
    ]
    if not gaps:
        return "\n".join([*lines, "No catalog gaps found."]) + "\n"
    open_gaps = [gap for gap in gaps if not gap["resolved_by"]]
    lines.append(f"{len(gaps)} gap(s), {len(open_gaps)} open.")
    lines += ["", "| Gap | Tried as (count) | Requirements | Status |", "|---|---|---|---|"]
    for gap in gaps:
        tried = ", ".join(f"`{name}` ({count})" for name, count in gap["tried"].items())
        status = f"resolved: `{gap['resolved_by']}` exists" if gap["resolved_by"] else "open"
        lines.append(f"| {gap['key']} | {tried} | {', '.join(gap['requirements'])} | {status} |")
    lines.append("")
    for gap in gaps:
        verdict = f"(resolved by `{gap['resolved_by']}`)" if gap["resolved_by"] else "(open)"
        lines.append(f"- suggested: add a block for {gap['key']} {verdict}")
    return "\n".join(lines) + "\n"


# --- bounded summary for the LLM -----------------------------------------------------


def _cut(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _label(record: dict) -> str:
    if record.get("decision") == "approved":
        return f"approved, mutation {(record.get('mutation') or {}).get('verdict')}"
    return f"{record.get('decision')}/{record.get('category')}"


def _is_lesson(record: dict) -> bool:
    """A record worth showing: any non-approval, or an approval whose test let mutants survive (weak, or no known mutant killed)."""
    if record.get("decision") != "approved":
        return True
    return (record.get("mutation") or {}).get("verdict") in ("weak", "no_known_mutant_killed")


def representative_records(records: list[dict], limit: int = MAX_REPRESENTATIVE) -> list[dict]:
    """At most `limit` lesson records, most recent first, one per category before any repeats."""
    newest_first = list(reversed([r for r in records if _is_lesson(r) and not is_gap_record(r)]))
    picked, seen = [], set()
    for record in newest_first:
        if _label(record) not in seen and len(picked) < limit:
            seen.add(_label(record))
            picked.append(record)
    for record in newest_first:
        if len(picked) >= limit:
            break
        if not any(record is chosen for chosen in picked):
            picked.append(record)
    order = {id(record): position for position, record in enumerate(newest_first)}
    return sorted(picked, key=lambda record: order[id(record)])


def render_record(record: dict) -> str:
    """One compact record: requirement, label, note, step diff (or survivors)."""
    lines = [f"- {record.get('requirement_id')} {record.get('test_id')} | {_label(record)}"]
    if record.get("note"):
        lines.append(f"  note: {_cut(record['note'], MAX_NOTE_CHARS)}")
    if record.get("diff"):
        diff_lines = [line.strip() for line in format_diff(record["diff"]).splitlines()]
        shown = diff_lines[:MAX_DIFF_LINES]
        lines += [f"  {_cut(line, MAX_LINE_CHARS)}" for line in shown]
        if len(diff_lines) > len(shown):
            lines.append(f"  (+{len(diff_lines) - len(shown)} more changes)")
    elif record.get("decision") in ("rejected", "auto_rejected") and isinstance(record.get("generated_plan"), dict):
        steps = record["generated_plan"].get("steps") or []
        compact = "; ".join(
            f"{step.get('step_id')} {step.get('action')} {json.dumps(step.get('args'), ensure_ascii=False)}"
            for step in steps if isinstance(step, dict)
        )  # fmt: skip
        lines.append(f"  plan: {_cut(compact, MAX_LINE_CHARS * 2)}")
    mutation = record.get("mutation") or {}
    for name in mutation.get("survived") or []:
        lines.append(f"  survived mutant: {name}")
    return "\n".join(lines)


def _counts(values) -> str:
    counter = Counter(value for value in values if value)
    return ", ".join(f"{name} {count}" for name, count in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))) or "none"


def summarize(batch: list[dict], *, version, gaps: list[dict] | None = None, limit: int = MAX_SUMMARY_CHARS) -> str:
    """The feedback summary for the reflection prompt; never longer than `limit` characters."""
    gap_records = [record for record in batch if is_gap_record(record)]
    lessons = [record for record in batch if not is_gap_record(record)]
    head = [
        f"## Feedback summary for skill v{version}",
        f"Records: {len(lessons)} ({len(gap_records)} catalog-gap record(s) left out: missing blocks are engineering work).",
        f"Decisions: {_counts(record.get('decision') for record in lessons)}",
        f"Categories: {_counts(record.get('category') for record in lessons)}",
        f"Mutation verdicts: {_counts((record.get('mutation') or {}).get('verdict') for record in lessons)}",
    ]
    resolved = [gap for gap in gaps or [] if gap["resolved_by"]]
    if resolved:
        head.append(
            "New catalog blocks that close earlier gaps: "
            + ", ".join(f"{gap['resolved_by']} (needed by {', '.join(gap['requirements'])})" for gap in resolved)
        )
    head += ["", "## Representative records (most recent first)"]
    text = "\n".join(head)
    picked = representative_records(lessons)
    for position, record in enumerate(picked):
        block = "\n" + render_record(record)
        rest = f"\n(+{len(picked) - position} more records not shown)"
        if len(text) + len(block) + len(rest) > limit:
            text += rest if len(text) + len(rest) <= limit else ""
            break
        text += block
    if not picked:
        text += "\n(none: every record in the batch is a clean approval)"
    return text[:limit]


# --- proposal ------------------------------------------------------------------------


def _strip_outer_fence(text: str) -> str:
    """The text inside one code fence wrapping the whole answer; otherwise the text itself."""
    stripped = text.strip()
    whole = re.fullmatch(r"```[A-Za-z]*[ \t]*\n(.*?)\n?```", stripped, flags=re.DOTALL)
    return whole[1].strip() if whole else stripped


def skill_violations(text: str, version) -> list[str]:
    """Why a proposed skill breaks the caps ([] if it does not)."""
    problems = []
    lines = text.splitlines()
    if not lines or lines[0].strip() != f"skill_version: {version}":
        problems.append(f"the first line must be exactly 'skill_version: {version}'")
    if len(lines) > MAX_SKILL_LINES:
        problems.append(f"the skill has {len(lines)} lines; the limit is {MAX_SKILL_LINES}")
    if len(text) > MAX_SKILL_CHARS:
        problems.append(f"the skill has {len(text)} characters; the limit is {MAX_SKILL_CHARS}")
    examples = len(re.findall(r"^### Example", text, flags=re.MULTILINE))
    if examples > MAX_EXAMPLES:
        problems.append(f"the skill has {examples} examples; the limit is {MAX_EXAMPLES}")
    return problems


def reflection_prompts(skill_text: str, summary: str, next_version) -> tuple[str, str]:
    system = REFLECTION_SYSTEM.format(
        version=next_version, max_lines=MAX_SKILL_LINES, max_chars=MAX_SKILL_CHARS, max_examples=MAX_EXAMPLES
    )
    return system, f"## Current skill\n{skill_text.strip()}\n\n{summary}"


def retry_prompt(proposal: str, problems: list[str]) -> str:
    listed = "\n".join(f"- {problem}" for problem in problems)
    return (
        f"Your proposed skill broke these rules:\n{listed}\n\n"
        "Return the corrected full skill text. Fix only the listed problems.\n\n"
        f"## Your proposal (first {MAX_PROPOSAL_ECHO_CHARS} characters)\n{proposal[:MAX_PROPOSAL_ECHO_CHARS]}"
    )


def propose_skill(skill_text: str, summary: str, version) -> tuple[str | None, list[str]]:
    """Ask the LLM for skill v<version+1>: (text, []) when valid, else (None, the violations)."""
    next_version = version + 1
    system, user = reflection_prompts(skill_text, summary, next_version)
    proposal = _strip_outer_fence(llm.complete(system, user, purpose="reflection", key=f"skill_v{version}"))
    problems = skill_violations(proposal, next_version)
    if problems:
        retried = llm.complete(system, retry_prompt(proposal, problems), purpose="reflection", key=f"skill_v{version}#retry1")
        proposal = _strip_outer_fence(retried)
        problems = skill_violations(proposal, next_version)
    return (None, problems) if problems else (proposal + "\n", [])


def unified_diff(old: str, new: str, version) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=f"generator_skill v{version}", tofile=f"generator_skill v{version + 1}",
        )
    )  # fmt: skip


def apply_skill(new_text: str, *, skill_path=SKILL_PATH, history_dir=HISTORY_DIR) -> Path:
    """Archive the current skill as history/generator_skill_v<n>.md, then write the new one. Returns the archive."""
    skill_path, history_dir = Path(skill_path), Path(history_dir)
    current = skill_path.read_text(encoding="utf-8")
    archive = history_dir / f"generator_skill_v{skill_version(skill_path)}.md"
    if archive.exists() and archive.read_text(encoding="utf-8") != current:
        raise ValueError(f"{archive.as_posix()} already exists with different content; it was not overwritten")
    history_dir.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(current.encode("utf-8"))
    skill_path.write_bytes(new_text.encode("utf-8"))
    return archive


# --- CLI -----------------------------------------------------------------------------


def reflect(
    *,
    choice: str | None = None,
    feedback_path=FEEDBACK_PATH,
    skill_path=SKILL_PATH,
    history_dir=HISTORY_DIR,
    reports_dir=REPORTS_DIR,
    input_fn=input,
    print_fn=print,
) -> int:
    """The whole reflection round; choice is "approve", "reject" or None (ask). Returns an exit code."""
    records = [record for record in read_feedback(feedback_path) if record.get("source") != "healing"]  # generator feedback only
    gaps = catalog_gaps(records)
    reports_dir = Path(reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "catalog_gaps.md").write_bytes(render_catalog_gaps(gaps).encode("utf-8"))
    print_fn(f"Catalog gaps: {len(gaps)} ({sum(not gap['resolved_by'] for gap in gaps)} open) -> {(reports_dir / 'catalog_gaps.md').as_posix()}")

    version = skill_version(skill_path)
    if not isinstance(version, int):
        print_fn(f"ERROR the skill version {version!r} is not a number; cannot propose the next one")
        return 2
    batch = current_batch(records, version)
    if not [record for record in batch if not is_gap_record(record)]:
        print_fn(f"No feedback for skill v{version} yet (catalog gaps aside); nothing to learn from.")
        return 0

    skill_text = Path(skill_path).read_text(encoding="utf-8")
    summary = summarize(batch, version=version, gaps=gaps)
    print_fn(f"Skill v{version}: {len(batch)} feedback record(s); summary {len(summary)} characters")
    proposal, problems = propose_skill(skill_text, summary, version)
    if proposal is None:
        print_fn(f"ABORTED the proposed skill v{version + 1} is still invalid after one retry:")
        for problem in problems:
            print_fn(f"  {problem}")
        return 1

    print_fn(unified_diff(skill_text, proposal, version) or "(the proposal is identical to the current skill)")
    if choice is None:
        try:
            choice = "approve" if input_fn(f"Apply skill v{version + 1}? (y/n) ").strip().lower() in ("y", "yes") else "reject"
        except EOFError:
            choice = "reject"
    if choice != "approve":
        print_fn(f"Rejected: skill v{version} stays; nothing was written.")
        return 0
    archive = apply_skill(proposal, skill_path=skill_path, history_dir=history_dir)
    print_fn(f"Applied skill v{version + 1} -> {Path(skill_path).as_posix()} (v{version} archived to {archive.as_posix()})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.reflection_agent", description=__doc__.splitlines()[0])
    decision = parser.add_mutually_exclusive_group()
    decision.add_argument("--approve", action="store_true", help="apply the proposal without asking")
    decision.add_argument("--reject", action="store_true", help="show the proposal, write nothing")
    parser.add_argument("--feedback", default=str(FEEDBACK_PATH), help="feedback log (default: %(default)s)")
    parser.add_argument("--skill", default=str(SKILL_PATH), help="the generator skill (default: %(default)s)")
    parser.add_argument("--history", default=str(HISTORY_DIR), help="archive of old skills (default: %(default)s)")
    parser.add_argument("--reports", default=str(REPORTS_DIR), help="where catalog_gaps.md goes (default: %(default)s)")
    options = parser.parse_args(argv)
    llm.announce_backend()
    choice = "approve" if options.approve else "reject" if options.reject else None
    try:
        return reflect(
            choice=choice, feedback_path=options.feedback, skill_path=options.skill,
            history_dir=options.history, reports_dir=options.reports,
        )  # fmt: skip
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"ERROR {exc}")
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
