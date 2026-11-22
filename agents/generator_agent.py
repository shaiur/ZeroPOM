"""Generator agent: PRD -> STD -> JSON plan candidates.

    python -m agents.generator_agent --prd prd/zeropom_demo_prd.md [--req REQ-ID ...] [--skip-mutation]
    python -m agents.generator_agent --prd ... --std-only    # write the STD files and stop, so a human can edit them
    python -m agents.generator_agent --prd ... --from-std    # plans from the (edited) STD files; they are never overwritten

After a plan is valid and staged, a temporary transpiled copy runs through the mutation check
(engine/mutation_check.py). A test that fails on the healthy app, or that kills no relevant mutant,
is auto-rejected (category fails_on_healthy); otherwise the result is saved next to the candidate as
candidates/<test_id>.mutation.json for the Review Gate preview. A test that kills no known mutant
(verdict no_known_mutant_killed) is staged like a weak one: the verdict is relative to the planted
mutants and says nothing about a risk they do not model, so a human decides.

Context budget (hard caps, enforced in code): a PRD chunk is at most MAX_REQUIREMENT_CHARS,
a generated STD at most MAX_STD_CHARS, the list of existing test ids at most MAX_EXISTING_IDS
names and MAX_EXISTING_IDS_CHARS characters, a plan sent back for a retry at most MAX_PLAN_CHARS
and its error lines at most MAX_ERROR_CHARS. llm.complete() adds the overall 16,000 character cap.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from agents import llm
from agents.review_gate import (
    CANDIDATES_DIR,
    FEEDBACK_PATH,
    PLANS_DIR,
    SKILL_PATH,
    STD_DIR,
    is_candidate_file,
    mutation_path,
    record_decision,
    reject_candidate,
    skill_version,
)
from engine import mutation_check
from engine.catalog import catalog_text
from engine.schema import plan_errors
from engine.transpiler import transpile

MAX_REQUIREMENT_CHARS = 4_000
MAX_STD_CHARS = 4_000
MAX_EXISTING_IDS = 200
MAX_EXISTING_IDS_CHARS = 2_000
MAX_PLAN_CHARS = 4_500  # compact JSON of one plan sent back to the LLM
MAX_ERROR_CHARS = 1_500
MAX_RETRIES = 2
MAX_PLANS_PER_REQUIREMENT = 8  # a runaway answer must not start dozens of retry calls
MUTATION_REJECTS = ("fails_on_healthy",)  # verdicts that auto-reject a candidate

STD_SYSTEM = """You are a QA engineer writing a Software Test Document (STD) for ONE product requirement.
Turn its acceptance criteria into concrete test cases. Output only Markdown, in this format:

## TC-<REQ-ID>-NN: <short title>
**Preconditions:** where the test starts (signed in or not) and the data it needs.
**Steps:**
1. <what the user does, using the visible names of buttons and fields>
**Expected results:**
- <what the user sees afterwards>

Rules: number the test cases 01, 02, ...; at most 4 test cases; use concrete test data;
every test case ends with a checkable expected result; do not invent features the requirement
does not mention."""

PLAN_FORMAT = """## Output format
Return ONLY a JSON array of plans (no code fences, no commentary), one plan per STD test case:
[{"test_id": "snake_case_name", "requirement_id": "<the requirement id>", "title": "...",
  "test_case_id": "<the STD test case id it implements, e.g. TC-REQ-AUTH-01-02>",
  "start": "logged_in" or "anonymous",
  "steps": [{"step_id": "s1", "action": "<catalog action>", "args": {"<argument>": <value>}, "save_as": "<optional name>"}]}]
An argument value is a string, number, boolean, null, or {"var": "<name>"} (a value saved by an earlier step).
Copy test_case_id from the STD heading ('## TC-...: title') of the test case the plan implements."""

_REQ_HEADING = re.compile(r"^### (REQ-[A-Z0-9-]+): (.+?)\s*$")
_ANY_REQ_HEADING = re.compile(r"^### REQ")
_ANY_HEADING = re.compile(r"^#{1,3} ")


# --- PRD ------------------------------------------------------------------------


def split_prd(text: str) -> list[dict]:
    """One dict per requirement: {"id", "title", "text"}, parsed from '### REQ-...: title' headings.

    A requirement's text runs to the next heading of level 1-3. Raises ValueError for a malformed
    or duplicate requirement heading, for no requirements at all, or for a chunk over the cap.
    """
    chunks: list[dict] = []
    current: list[str] | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if _ANY_REQ_HEADING.match(line):
            heading = _REQ_HEADING.match(line)
            if heading is None:
                raise ValueError(f"PRD line {number}: malformed requirement heading {line!r}; use '### REQ-<AREA>-<NN>: <title>'")
            if any(chunk["id"] == heading[1] for chunk in chunks):
                raise ValueError(f"PRD line {number}: requirement {heading[1]} appears twice")
            current = [line]
            chunks.append({"id": heading[1], "title": heading[2], "lines": current})
        elif _ANY_HEADING.match(line):
            current = None
        elif current is not None:
            current.append(line)

    if not chunks:
        raise ValueError("the PRD has no requirements; expected headings like '### REQ-AUTH-01: <title>'")
    requirements = []
    for chunk in chunks:
        body = "\n".join(chunk["lines"]).strip()
        if len(body) > MAX_REQUIREMENT_CHARS:
            raise ValueError(
                f"{chunk['id']} is {len(body)} characters; the limit is {MAX_REQUIREMENT_CHARS}. Split the requirement"
            )
        requirements.append({"id": chunk["id"], "title": chunk["title"], "text": body})
    return requirements


def read_prd(path) -> list[dict]:
    """split_prd on a PRD file."""
    return split_prd(Path(path).read_text(encoding="utf-8"))


# --- STD (LLM call 1) -----------------------------------------------------------


def _strip_fences(text: str) -> str:
    """The content of the first ``` fenced block if there is one, else the text itself."""
    fenced = re.search(r"```[A-Za-z]*[ \t]*\n(.*?)```", text, flags=re.DOTALL)
    return (fenced[1] if fenced else text).strip()


def generate_std(requirement: dict, *, std_dir=STD_DIR) -> str:
    """LLM call 1: requirement chunk -> STD Markdown, saved to <std_dir>/<REQ-ID>.md."""
    req_id = requirement["id"]
    if len(requirement["text"]) > MAX_REQUIREMENT_CHARS:
        raise ValueError(f"{req_id} is {len(requirement['text'])} characters; the limit is {MAX_REQUIREMENT_CHARS}")
    answer = llm.complete(STD_SYSTEM, requirement["text"], purpose="std", key=req_id)
    std_text = _strip_fences(answer) if "```" in answer else answer.strip()
    if len(std_text) > MAX_STD_CHARS:
        raise ValueError(f"the STD for {req_id} is {len(std_text)} characters; the limit is {MAX_STD_CHARS}")
    if not re.search(rf"^## TC-{re.escape(req_id)}-\d{{2}}: \S", std_text, flags=re.MULTILINE):
        raise ValueError(f"the STD for {req_id} has no test case heading like '## TC-{req_id}-01: <title>'")
    std_dir = Path(std_dir)
    std_dir.mkdir(parents=True, exist_ok=True)
    (std_dir / f"{req_id}.md").write_text(std_text + "\n", encoding="utf-8", newline="\n")
    return std_text


def read_std(req_id: str, *, std_dir=STD_DIR) -> str:
    """The existing (possibly human-edited) STD of a requirement; raises ValueError if missing or over the cap."""
    path = Path(std_dir) / f"{req_id}.md"
    if not path.is_file():
        raise ValueError(f"the STD for {req_id} is missing: expected {path}. Run with --std-only first")
    std_text = path.read_text(encoding="utf-8").strip()
    if len(std_text) > MAX_STD_CHARS:
        raise ValueError(
            f"the STD for {req_id} ({path}) is {len(std_text)} characters; the limit is {MAX_STD_CHARS}. "
            f"Shorten it by {len(std_text) - MAX_STD_CHARS} characters"
        )
    return std_text


# --- plans (LLM call 2) ---------------------------------------------------------


def parse_json_output(text: str):
    """Decode an LLM answer as JSON (code fences allowed); raises ValueError if it is not JSON."""
    try:
        return json.loads(_strip_fences(text))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"the LLM answer is not valid JSON ({exc.msg}, line {exc.lineno}); expected a JSON array of plans"
        ) from None


def existing_test_ids(plans_dir=PLANS_DIR, candidates_dir=CANDIDATES_DIR) -> set[str]:
    """Test ids that are taken: approved plans and staged candidates."""
    return {
        path.stem for folder in (plans_dir, candidates_dir) for path in Path(folder).glob("*.json") if is_candidate_file(path)
    }


def capped_id_list(ids) -> str:
    """The ids for the prompt: sorted, at most MAX_EXISTING_IDS names and MAX_EXISTING_IDS_CHARS characters."""
    names: list[str] = []
    size = 0
    for name in sorted(ids)[:MAX_EXISTING_IDS]:
        size += len(name) + 2
        if size > MAX_EXISTING_IDS_CHARS:
            break
        names.append(name)
    return ", ".join(names) or "(none)"


def plan_system_prompt(skill_path=SKILL_PATH) -> str:
    """Skill + action catalog + output format: the system prompt of every plan call."""
    skill = Path(skill_path).read_text(encoding="utf-8").strip()
    return f"{skill}\n\n## Action catalog\n{catalog_text()}\n\n{PLAN_FORMAT}"


def plan_user_prompt(requirement_id: str, std_text: str, taken_ids) -> str:
    return (
        f"Requirement: {requirement_id}\n\n## STD\n{std_text}\n\n"
        f"## Existing test ids (do not reuse any of them)\n{capped_id_list(taken_ids)}"
    )


def _compact(plan) -> str:
    return json.dumps(plan, ensure_ascii=False, separators=(",", ":"))


def retry_user_prompt(plan, errors: list[str]) -> str:
    """Only the failing plan and its error lines (capped)."""
    lines, size = [], 0
    for index, line in enumerate(errors):
        size += len(line) + 3
        if size > MAX_ERROR_CHARS:
            lines.append(f"... and {len(errors) - index} more problem(s)")
            break
        lines.append(line)
    listed = "\n".join(f"- {line}" for line in lines)
    return (
        "This test plan failed validation. Return the corrected plan as ONE JSON object (not an array), "
        "without code fences or commentary. Change only what the problems require.\n\n"
        f"Problems:\n{listed}\n\nPlan:\n{_compact(plan)}"
    )


def plan_problems(plan, requirement_id: str, taken_ids) -> list[str]:
    """Why a plan cannot be staged ([] if it can): schema errors, wrong requirement, id collision."""
    if not isinstance(plan, dict):
        return ["plan: must be one JSON object with test_id, requirement_id, title, start and steps"]
    problems = plan_errors(plan)
    found = plan.get("requirement_id")
    if isinstance(found, str) and found != requirement_id and not any(line.startswith("requirement_id") for line in problems):
        problems.append(f"requirement_id: {found!r} is not this requirement; use {requirement_id!r}")
    test_id = plan.get("test_id")
    if isinstance(test_id, str) and test_id in taken_ids:
        problems.append(f"test_id: {test_id!r} is already used by an existing plan or candidate; choose a different test_id")
    return problems


def _safe_key_part(plan) -> str:
    """The plan's test_id as a mock-file-safe string."""
    test_id = plan.get("test_id") if isinstance(plan, dict) else None
    return re.sub(r"[^a-z0-9_]", "_", str(test_id).lower())[:60] or "plan"


def _raise_if_mock_rerun(plan, taken_ids, plans_dir, candidates_dir) -> None:
    """In mock mode, a plan id that already exists has no canned retry: say how to re-run instead of "no canned answer"."""
    test_id = plan.get("test_id") if isinstance(plan, dict) else None
    if not isinstance(test_id, str) or test_id not in taken_ids or (llm.setting("ZEROPOM_LLM") or "mock") != "mock":
        return
    folder = plans_dir if (Path(plans_dir) / f"{test_id}.json").is_file() else candidates_dir
    raise ValueError(
        f"plan id `{test_id}` already exists in `{folder}`. In mock mode there is no canned retry for it, so re-run "
        "into scratch folders: --plans <tmp> --candidates <tmp> --std-dir <tmp> --feedback <tmp>/feedback.jsonl"
    )


def _settle_plan(
    plan, requirement_id, system, taken_ids, retries_used: list[int], version_tag: str = "", attempt_errors: list | None = None
):
    """Retry a plan until it can be staged. Returns (plan, errors); errors == [] means it can.

    attempt_errors: if given, the error lines of every attempt that failed are appended to it, in order.
    """
    history = [] if attempt_errors is None else attempt_errors
    key_part = _safe_key_part(plan)  # the first attempt's id names every retry, so mock files stay predictable
    errors = plan_problems(plan, requirement_id, taken_ids)
    if errors:
        history.append(list(errors))
    attempt = 0
    while errors and attempt < MAX_RETRIES:
        if len(_compact(plan)) > MAX_PLAN_CHARS:
            return plan, [*errors, f"plan: is larger than {MAX_PLAN_CHARS} characters; write smaller test cases"]
        attempt += 1
        retries_used[0] += 1
        answer = llm.complete(
            system, retry_user_prompt(plan, errors), purpose="plan",
            key=f"{requirement_id}#{key_part}#retry{attempt}{version_tag}",
        )  # fmt: skip
        try:
            fixed = parse_json_output(answer)
        except ValueError as exc:
            errors = [*errors, f"retry {attempt}: {exc}"]  # the plan is unchanged, so its problems still stand
            history.append(list(errors))
            continue
        if isinstance(fixed, list) and len(fixed) == 1:
            fixed = fixed[0]
        plan, errors = fixed, plan_problems(fixed, requirement_id, taken_ids)
        if errors:
            history.append(list(errors))
    return plan, errors


# --- mutation check of a staged candidate -----------------------------------------


def check_candidate(plan: dict) -> dict:
    """Run the mutation check on a temporary transpiled copy of a valid plan."""
    with tempfile.TemporaryDirectory() as folder:
        test_file = Path(folder) / f"test_{plan['test_id']}.py"
        test_file.write_bytes(transpile(plan).encode("utf-8"))
        return mutation_check.run_mutation_check(test_file, plan["requirement_id"])


def _mutation_note(result: dict) -> str:
    return "the test fails on the healthy app"  # the only verdict that auto-rejects (MUTATION_REJECTS)


def _generate_plans(
    requirement_id, std_text, *, plans_dir, candidates_dir, feedback_path, skill_path, skip_mutation=False
) -> dict:
    """The work of generate_plans, with counts: {"staged": [...], "rejected": [...], "retries": n, "mutation": [...]}.

    "mutation" lists (test_id, verdict or "error: ...") for every staged plan that was checked.
    """
    system = plan_system_prompt(skill_path)
    version_tag = f"@v{skill_version(skill_path)}"  # mock answers can differ per skill version
    answer = llm.complete(
        system,
        plan_user_prompt(requirement_id, std_text, existing_test_ids(plans_dir, candidates_dir)),
        purpose="plan",
        key=f"{requirement_id}{version_tag}",
    )
    plans = parse_json_output(answer)
    if isinstance(plans, dict):
        plans = [plans]
    if not isinstance(plans, list):
        raise ValueError("the LLM answer must be a JSON array of plans")
    if len(plans) > MAX_PLANS_PER_REQUIREMENT:
        raise ValueError(f"the LLM returned {len(plans)} plans for {requirement_id}; the limit is {MAX_PLANS_PER_REQUIREMENT}")

    result = {"staged": [], "rejected": [], "retries": 0, "mutation": []}
    retries_used = [0]
    for first_attempt in plans:
        taken = existing_test_ids(plans_dir, candidates_dir)  # includes plans staged a moment ago
        attempt_errors: list[list[str]] = []
        try:
            plan, errors = _settle_plan(first_attempt, requirement_id, system, taken, retries_used, version_tag, attempt_errors)
        except FileNotFoundError:
            _raise_if_mock_rerun(first_attempt, taken, plans_dir, candidates_dir)
            raise
        if errors:
            shown = plan if len(_compact(plan)) <= MAX_PLAN_CHARS else {"truncated_json": _compact(plan)[:MAX_PLAN_CHARS]}
            test_id = plan.get("test_id") if isinstance(plan, dict) else None
            test_id = str(test_id) if test_id else "unknown"
            record_decision(
                test_id=test_id,
                requirement_id=requirement_id,
                decision="auto_rejected",
                category="invalid_plan",
                note=f"still invalid after {MAX_RETRIES} retries",
                generated_plan=shown,
                errors=errors,
                attempt_errors=attempt_errors,
                feedback_path=feedback_path,
                skill_path=skill_path,
            )
            result["rejected"].append({"test_id": test_id, "errors": errors})
            continue
        candidates = Path(candidates_dir)
        candidates.mkdir(parents=True, exist_ok=True)
        candidate = candidates / f"{plan['test_id']}.json"
        candidate.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        if skip_mutation:
            result["staged"].append(plan)
            continue
        try:
            checked = check_candidate(plan)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            # The check itself broke (not the plan): keep the candidate, unchecked, for the reviewer.
            result["mutation"].append((plan["test_id"], f"error: {str(exc).splitlines()[0]}"))
            result["staged"].append(plan)
            continue
        result["mutation"].append((plan["test_id"], checked["verdict"]))
        if checked["verdict"] in MUTATION_REJECTS:
            reject_candidate(candidate)
            record_decision(
                test_id=plan["test_id"],
                requirement_id=requirement_id,
                decision="auto_rejected",
                category=checked["verdict"],
                note=_mutation_note(checked),
                generated_plan=plan,
                mutation=checked,
                feedback_path=feedback_path,
                skill_path=skill_path,
            )
            result["rejected"].append({"test_id": plan["test_id"], "errors": [_mutation_note(checked)]})
            continue
        mutation_path(candidate).write_text(json.dumps(checked, indent=2) + "\n", encoding="utf-8", newline="\n")
        result["staged"].append(plan)
    result["retries"] = retries_used[0]
    return result


def generate_plans(
    requirement_id: str,
    std_text: str,
    *,
    plans_dir=PLANS_DIR,
    candidates_dir=CANDIDATES_DIR,
    feedback_path=FEEDBACK_PATH,
    skill_path=SKILL_PATH,
    skip_mutation: bool = False,
) -> list[dict]:
    """LLM call 2: STD -> validated plans, staged in <candidates_dir>/<test_id>.json; returns them.

    A plan that is invalid, or whose test_id is taken, is sent back to the LLM at most MAX_RETRIES
    times. A plan that is still wrong is not staged: it is logged as an auto_rejected feedback record.
    A valid plan then runs through the mutation check unless skip_mutation is set.
    """
    outcome = _generate_plans(
        requirement_id, std_text,
        plans_dir=plans_dir, candidates_dir=candidates_dir, feedback_path=feedback_path, skill_path=skill_path,
        skip_mutation=skip_mutation,
    )  # fmt: skip
    return outcome["staged"]


# --- CLI ------------------------------------------------------------------------


def run(
    prd_path,
    req_ids=None,
    *,
    std_dir=STD_DIR,
    plans_dir=PLANS_DIR,
    candidates_dir=CANDIDATES_DIR,
    feedback_path=FEEDBACK_PATH,
    skill_path=SKILL_PATH,
    skip_mutation: bool = False,
    std_only: bool = False,
    from_std: bool = False,
    report=print,
) -> dict:
    """PRD -> STD files + staged candidates for every (or the chosen) requirement; returns the counts.

    std_only: write the STD files and stop. from_std: read the existing STD files instead of generating them.
    """
    if std_only and from_std:
        raise ValueError("std_only and from_std cannot be combined")
    requirements = read_prd(prd_path)
    if req_ids:
        known = {r["id"] for r in requirements}
        unknown = [r for r in req_ids if r not in known]
        if unknown:
            raise ValueError(f"unknown requirement(s) {', '.join(unknown)}; the PRD has: {', '.join(sorted(known))}")
        requirements = [r for r in requirements if r["id"] in req_ids]

    summary = {"requirements": 0, "std_written": 0, "staged": 0, "auto_rejected": 0, "retries": 0, "failed": 0}
    for requirement in requirements:
        req_id = requirement["id"]
        summary["requirements"] += 1
        try:
            if from_std:
                std_text = read_std(req_id, std_dir=std_dir)
            else:
                std_text = generate_std(requirement, std_dir=std_dir)
                summary["std_written"] += 1
                if std_only:
                    report(f"STD written  {Path(std_dir) / (req_id + '.md')}")
                    continue
            outcome = _generate_plans(
                req_id, std_text,
                plans_dir=plans_dir, candidates_dir=candidates_dir, feedback_path=feedback_path, skill_path=skill_path,
                skip_mutation=skip_mutation,
            )  # fmt: skip
        except (ValueError, OSError, RuntimeError) as exc:
            summary["failed"] += 1
            report(f"FAILED  {req_id}: {exc}")
            continue
        summary["staged"] += len(outcome["staged"])
        summary["auto_rejected"] += len(outcome["rejected"])
        summary["retries"] += outcome["retries"]
        report(
            f"{req_id:<13} staged {len(outcome['staged'])}  auto-rejected {len(outcome['rejected'])}  "
            f"retries {outcome['retries']}"
        )
        for test_id, verdict in outcome["mutation"]:
            report(f"  mutation check  {test_id}: {verdict}")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.generator_agent", description=__doc__.splitlines()[0])
    parser.add_argument("--prd", required=True, help="the product requirements document (Markdown)")
    parser.add_argument("--req", action="append", metavar="REQ-ID", help="only this requirement (repeatable)")
    parser.add_argument("--std-dir", default=str(STD_DIR), help="where STD files go (default: %(default)s)")
    parser.add_argument("--candidates", default=str(CANDIDATES_DIR), help="staging folder (default: %(default)s)")
    parser.add_argument("--plans", default=str(PLANS_DIR), help="approved plans, to avoid id collisions (default: %(default)s)")
    parser.add_argument("--feedback", default=str(FEEDBACK_PATH), help="feedback file (default: %(default)s)")
    parser.add_argument("--skill", default=str(SKILL_PATH), help="the generator skill (default: %(default)s)")
    parser.add_argument("--skip-mutation", action="store_true", help="stage valid plans without the mutation check")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--std-only", action="store_true", help="write the STD files and stop (edit them, then use --from-std)")
    mode.add_argument("--from-std", action="store_true", help="skip STD generation: make plans from the existing (edited) STD files")
    options = parser.parse_args(argv)
    llm.announce_backend()

    try:
        summary = run(
            options.prd, options.req,
            std_dir=options.std_dir, plans_dir=options.plans,
            candidates_dir=options.candidates, feedback_path=options.feedback,
            skill_path=options.skill, skip_mutation=options.skip_mutation,
            std_only=options.std_only, from_std=options.from_std,
        )  # fmt: skip
    except (ValueError, OSError) as exc:
        print(f"ERROR {exc}")
        return 2
    print()
    if options.std_only:
        print(f"STD files written:      {summary['std_written']}")
        if summary["failed"]:
            print(f"Failed requirements:    {summary['failed']}")
            return 1
        print("Edit the STD, then run with --from-std")
        return 0
    print(f"Requirements processed: {summary['requirements']}")
    print(f"STD files written:      {summary['std_written']}")
    print(f"Candidates staged:      {summary['staged']}")
    print(f"Auto-rejected:          {summary['auto_rejected']}  (retries used: {summary['retries']})")
    if summary["failed"]:
        print(f"Failed requirements:    {summary['failed']}")
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
