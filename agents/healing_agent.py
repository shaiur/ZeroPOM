"""Healing agent: controlled self-healing of failing plan-based tests, with a human in the loop.

    python -m agents.healing_agent [--only <test_id> ...] [--plans plans] [--approve|--reject]
                                   [--feedback feedback/feedback.jsonl] [--reports reports/healing]

1. Run the plan-based tests in a pytest subprocess with ZEROPOM_CAPTURE_FAILURES set; the root
   conftest writes one failure record per failing test (engine/failure_capture.py). Any
   ZEROPOM_UI_CHANGE / ZEROPOM_MUTANT of the environment is passed through.
2. Pre-checks, no LLM: a failure outside a plan step (setup, fixture, teardown) is not_healable;
   a test that passes when re-run once is flaky.
3. The LLM (purpose "healing") classifies the failure and may propose a JSON patch, from a bounded
   input: plan metadata and steps (capped), the failure record, the action catalog.
4. The patch policy (patch_policy, pure) rejects every patch that could weaken the test.
5. Validation: schema, guard, the healed test passes under the same conditions, and its mutation
   verdict is not worse than the original plan's on the healthy app.
6. Only then a human sees the diff and answers "UI changed. Approve fix? (y/n)". Approval writes
   plans/<test_id>.json and nothing else. product_bug -> a bug report, locator_in_macro -> an
   engineer task, never a patch.
Every handled failure appends one record ("source": "healing") to the feedback log.

THE core rule: the JSON plans are the only source of truth. This agent never opens or edits a
generated test module; it works on plans and failure records only. Generated tests are built into
a git-ignored .healing_* scratch folder and handed to pytest, never read back.
"""

import argparse
import copy
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from agents import llm
from agents.review_gate import CATEGORIES, FEEDBACK_PATH, format_diff, step_diff
from demo_app.mutants import MUTANT_ENV
from demo_app.ui_changes import UI_CHANGE_ENV
from engine import mutation_check
from engine.catalog import ACTIONS, catalog_text
from engine.failure_capture import CAPTURE_ENV, MAX_ARIA_CHARS, MAX_ERROR_CHARS, cut, trim_aria_snapshot
from engine.schema import plan_errors
from engine.transpiler import transpile, transpile_file

ROOT = Path(__file__).resolve().parent.parent
PLANS_DIR = ROOT / "plans"
REPORTS_DIR = ROOT / "reports" / "healing"
PRD_PATH = ROOT / "prd" / "zeropom_demo_prd.md"

SCRATCH_PREFIX = ".healing_"  # git-ignored scratch folders in the project root (the root conftest must apply)
SKIP_BUILD_ENV = "ZEROPOM_SKIP_CACHE_BUILD"
RUN_TIMEOUT_S = 900
PYTEST_ARGS = ("-q", "-o", "addopts=", "--browser", "chromium", "-p", "no:cacheprovider")
MAX_OUTPUT_CHARS = 1_500

CLASSIFICATIONS = ("ui_change", "product_bug", "locator_in_macro", "unknown")
DECISIONS = ("approved", "rejected", "auto_rejected", "reported")
VERDICT_ORDER = ("fails_on_healthy", "no_known_mutant_killed", "not_measurable", "weak", "strong")  # worst -> best
APPROVAL_PROMPT = "UI changed. Approve fix? (y/n) "

# Context budget: the whole LLM input stays within llm.MAX_INPUT_CHARS, with room for one retry note.
MAX_PLAN_EXCERPT_CHARS = 3_000
MAX_VALUE_CHARS = 300  # string values in a long plan's excerpt are shortened to this
MAX_TITLE_CHARS = 200
MAX_RETRY_NOTE_CHARS = 600
MAX_ANSWER_TEXT_CHARS = 1_000  # reason / evidence kept from an answer

PATCH_KEYS = ("step_id", "action", "args")
PROTECTED_CHECK_ARGS = ("expected", "pattern", "item", "field")
PLAN_META = ("test_id", "requirement_id", "title", "test_case_id", "start")

SYSTEM_PROMPT = """You are the healing agent of ZeroPOM, a test automation framework whose tests are JSON plans:
lists of catalog actions with user-facing arguments (visible text, labels, accessible names; never selectors).
A plan-based test failed. Classify the failure and, only for a legitimate UI change, propose a JSON patch.

Classifications:
- ui_change: the product changed on purpose (a renamed label, button or text) and the test still uses the old
  text in a plan step. Evidence: the ARIA snapshot shows the new name where the old one was.
- product_bug: the app misbehaves (an action has no effect, wrong data, missing result). The test is right.
  Never patch a product bug: patch must be null.
- locator_in_macro: the outdated locator lives inside a macro.* block, not in the plan. patch must be null;
  an engineer fixes the macro once for every test that uses it.
- unknown: none of the above is clearly supported by the evidence. patch must be null.

Patch rules (enforced in code; a patch that breaks one is discarded):
- A list of {"step_id": "<existing step>", "action": "<optional new action>", "args": {<the step's complete new args>}}.
- Change only what the UI change requires. Never add, remove or reorder steps; never change test_id,
  requirement_id, title or start; never set force to true; never change a check.* step; never change
  present of ui.expect_table_row; never change the action of an assertion step (ui.expect_*, check.*).

Answer with exactly one JSON object and nothing else:
{"classification": "ui_change" | "product_bug" | "locator_in_macro" | "unknown",
 "reason": "<one or two sentences>", "evidence": "<a short quote from the ARIA snapshot or the error>",
 "patch": [...] | null}"""


# --- scenario and environment ------------------------------------------------------------


def scenario_env(environ=None) -> dict:
    """The conditions of a run: {ZEROPOM_UI_CHANGE: name|None, ZEROPOM_MUTANT: name|None}."""
    environ = os.environ if environ is None else environ
    return {name: (environ.get(name) or None) for name in (UI_CHANGE_ENV, MUTANT_ENV)}


def scenario_name(env: dict) -> str:
    """The active UI change or mutant name ('<change>.<mutant>' when both are on), or 'default'."""
    active = [env.get(UI_CHANGE_ENV), env.get(MUTANT_ENV)]
    return ".".join(name for name in active if name) or "default"


# --- running plan-based tests --------------------------------------------------------------


def run_plans(plans: dict, *, env: dict, capture: bool = True) -> dict:
    """Transpile plans ({test_id: plan}) into a scratch folder and run them in one pytest subprocess.

    env: the scenario ({ZEROPOM_UI_CHANGE, ZEROPOM_MUTANT}, None = off). Returns {"returncode",
    "failures": {test_id: failure record}, "output": tail of the pytest output}. Raises RuntimeError
    when pytest itself could not run (anything but "all passed" / "some failed").
    """
    scratch = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=ROOT))
    try:
        for test_id, plan in plans.items():
            plan_file = scratch / "plans" / f"{test_id}.json"
            plan_file.parent.mkdir(exist_ok=True)
            plan_file.write_bytes(json.dumps(plan, indent=2, ensure_ascii=False).encode("utf-8"))
            transpile_file(plan_file, scratch / "tests")
        failures_dir = scratch / "failures"
        run_env = {name: value for name, value in os.environ.items() if name not in (CAPTURE_ENV, UI_CHANGE_ENV, MUTANT_ENV)}
        run_env.update({name: value for name, value in env.items() if value})
        run_env[SKIP_BUILD_ENV] = "1"  # never rebuild .zeropom_cache/ under a parallel session
        if capture:
            run_env[CAPTURE_ENV] = str(failures_dir)
        command = [  # its own basetemp, like the mutation check's runs (addopts= drops the project's --basetemp)
            sys.executable, "-m", "pytest", str(scratch / "tests"), *PYTEST_ARGS,
            "--output", str(scratch / "output"), "--basetemp", str(scratch / "tmp"),
        ]  # fmt: skip
        run = subprocess.run(
            command, cwd=ROOT, env=run_env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=RUN_TIMEOUT_S, check=False,
        )  # fmt: skip
        output = (run.stdout + run.stderr)[-MAX_OUTPUT_CHARS:]
        if run.returncode not in (0, 1):
            raise RuntimeError(f"pytest could not run the tests (exit code {run.returncode}):\n{output}")
        failures = {
            path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(failures_dir.glob("*.json"))
        } if capture and failures_dir.is_dir() else {}  # fmt: skip
        return {"returncode": run.returncode, "failures": failures, "output": output}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def plan_passes(test_id: str, plan: dict, env: dict) -> bool:
    """True when this one plan-based test passes under the scenario env."""
    return run_plans({test_id: plan}, env=env, capture=False)["returncode"] == 0


def mutation_verdict(plan: dict, env: dict) -> dict:
    """The mutation check of a plan, with the env's UI change (or none); the check sets the mutants itself."""
    return mutation_check.check_plan(plan, env={UI_CHANGE_ENV: env.get(UI_CHANGE_ENV)})


# --- pre-checks (deterministic) ------------------------------------------------------------


def precheck(failure: dict) -> str | None:
    """'not_healable' for a failure outside a plan step (no step_id, or not in the call phase), else None."""
    if failure.get("step_id") is None or failure.get("phase") != "call":
        return "not_healable"
    return None


# --- the bounded LLM input ------------------------------------------------------------------


def _shorten_values(value, limit: int):
    """A copy of a JSON value with every string longer than limit shortened."""
    if isinstance(value, str):
        return cut(value, limit)
    if isinstance(value, list):
        return [_shorten_values(item, limit) for item in value]
    if isinstance(value, dict):
        return {key: _shorten_values(item, limit) for key, item in value.items()}
    return value


def plan_excerpt(plan: dict, step_id: str, limit: int = MAX_PLAN_EXCERPT_CHARS) -> str:
    """The plan as the LLM sees it, at most `limit` characters.

    A short plan is shown whole (a renamed text may appear in more than one step). A long one is cut
    down to its metadata plus the failing step and its previous and next steps, long strings shortened.
    """
    whole = json.dumps(plan, ensure_ascii=False)
    if len(whole) <= limit:
        return whole
    steps = plan.get("steps", [])
    index = next((number for number, step in enumerate(steps) if step.get("step_id") == step_id), 0)
    window = steps[max(0, index - 1) : index + 2]
    excerpt = {name: plan.get(name) for name in PLAN_META if name in plan}
    excerpt["steps"] = window
    excerpt["note"] = f"excerpt: {len(window)} of {len(steps)} steps (the failing step and its neighbours)"
    return cut(json.dumps(_shorten_values(excerpt, MAX_VALUE_CHARS), ensure_ascii=False), limit)


def healing_input(plan: dict, failure: dict) -> tuple[str, str]:
    """(system, user) for the LLM. Never contains generated code; total size within the budget.

    The user message holds the plan metadata, the plan excerpt, the failing step, the failure's error
    and ARIA snapshot (both re-capped here), and the action catalog. The ARIA snapshot gets whatever
    room is left (at most MAX_ARIA_CHARS). Raises ValueError if the input would still not fit.
    """
    step_id = failure.get("step_id")
    step = next((s for s in plan.get("steps", []) if s.get("step_id") == step_id), None)
    meta = {name: cut(str(plan.get(name)), MAX_TITLE_CHARS) for name in PLAN_META if name in plan}
    failing_step = cut(json.dumps(_shorten_values(step, MAX_VALUE_CHARS), ensure_ascii=False), MAX_PLAN_EXCERPT_CHARS // 3)
    head = "\n".join([
        f"Plan metadata: {json.dumps(meta, ensure_ascii=False)}",
        "",
        f"Plan (JSON): {plan_excerpt(plan, step_id)}",
        "",
        f"Failing step ({failure.get('phase')} phase): {failing_step}",
        "",
        "Error:",
        cut(str(failure.get("error") or ""), MAX_ERROR_CHARS),
        "",
        "Action catalog:",
        catalog_text(),
        "",
        "ARIA snapshot of the page at the failure:",
    ])  # fmt: skip
    budget = llm.MAX_INPUT_CHARS - MAX_RETRY_NOTE_CHARS - len(SYSTEM_PROMPT) - len(head) - 1
    aria = failure.get("aria_snapshot")
    room = min(MAX_ARIA_CHARS, budget)
    aria_text = "(no page)" if aria is None else trim_aria_snapshot(str(aria), list(failure.get("locator_args") or []), max(room, 0))
    user = f"{head}\n{aria_text}"
    size = len(SYSTEM_PROMPT) + len(user)
    if size > llm.MAX_INPUT_CHARS - MAX_RETRY_NOTE_CHARS:
        raise ValueError(f"healing input is {size} characters; the budget is {llm.MAX_INPUT_CHARS - MAX_RETRY_NOTE_CHARS}")
    return SYSTEM_PROMPT, user


# --- the LLM answer -----------------------------------------------------------------------


def parse_answer(text: str) -> dict:
    """Strictly parse the LLM answer; raises ValueError naming the problem.

    One JSON object with exactly classification, reason, evidence and patch (a ```json fence around it
    is tolerated). The patch's content is judged later by patch_policy, not here.
    """
    stripped = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", stripped, re.DOTALL)
    if fenced:
        stripped = fenced[1]
    try:
        answer = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError(f"not valid JSON: {exc}") from None
    if not isinstance(answer, dict):
        raise ValueError("the answer must be one JSON object")
    expected = {"classification", "reason", "evidence", "patch"}
    if set(answer) != expected:
        missing, extra = sorted(expected - set(answer)), sorted(set(answer) - expected)
        raise ValueError(f"the object must have exactly {', '.join(sorted(expected))} (missing {missing}, unexpected {extra})")
    if answer["classification"] not in CLASSIFICATIONS:
        raise ValueError(f"classification must be one of {', '.join(CLASSIFICATIONS)}, not {answer['classification']!r}")
    for name in ("reason", "evidence"):
        if not isinstance(answer[name], str):
            raise ValueError(f"{name} must be a string")
        answer[name] = cut(answer[name], MAX_ANSWER_TEXT_CHARS)
    if answer["patch"] is not None and not isinstance(answer["patch"], list):
        raise ValueError("patch must be a list of step patches or null")
    return answer


def unknown_answer(reason: str) -> dict:
    return {"classification": "unknown", "reason": cut(reason, MAX_ANSWER_TEXT_CHARS), "evidence": "", "patch": None}


def ask_healer(system: str, user: str, key: str, *, complete=None) -> dict:
    """Ask the LLM; a malformed answer gets one retry with the parse error, then becomes 'unknown'.

    A backend error (no canned mock answer, network, budget) also becomes 'unknown', without a retry.
    complete: the LLM function (default llm.complete, looked up at call time).
    """
    complete = complete or llm.complete
    note = ""
    for attempt in (1, 2):
        try:
            text = complete(system, user + note, purpose="healing", key=key)
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            return unknown_answer(f"the LLM gave no answer: {exc}")
        try:
            return parse_answer(text)
        except ValueError as exc:
            if attempt == 2:
                return unknown_answer(f"the LLM answer was malformed twice: {exc}")
            note = cut(
                f"\n\nYour previous answer was rejected: {exc}. Answer again with exactly one JSON object.",
                MAX_RETRY_NOTE_CHARS,
            )
    raise AssertionError("unreachable")


# --- patch policy (pure, deterministic) -----------------------------------------------------


def _effective_args(step: dict) -> dict:
    """The step's args with the catalog defaults of its action filled in."""
    action = ACTIONS.get(step.get("action"), {"optional": {}})
    args = step.get("args") if isinstance(step.get("args"), dict) else {}
    return {**action["optional"], **args}


def _is_assertion(action) -> bool:
    return isinstance(action, str) and (action.startswith("ui.expect_") or action.startswith("check."))


def apply_patch(plan: dict, patch: list) -> dict:
    """A patched copy of the plan: each item sets its step's action and/or replaces its args.

    Raises ValueError for a malformed item or an unknown step_id; the plan itself is never modified.
    """
    patched = copy.deepcopy(plan)
    steps = {step.get("step_id"): step for step in patched.get("steps", [])}
    for number, item in enumerate(patch, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("step_id"), str):
            raise ValueError(f"patch item {number} must be an object with a step_id")
        if item["step_id"] not in steps:
            raise ValueError(f"patch item {number}: step {item['step_id']!r} does not exist")
        step = steps[item["step_id"]]
        if "action" in item:
            step["action"] = item["action"]
        if "args" in item:
            if not isinstance(item["args"], dict):
                raise ValueError(f"patch item {number}: args must be an object")
            step["args"] = copy.deepcopy(item["args"])
    return patched


def compare_plans(original: dict, patched: dict) -> tuple[list[str], list[str]]:
    """(policy violations, ASSERTION CHANGE flags) between a plan and its patched version. Pure.

    A violation is anything that could weaken the test: other steps or another order, other metadata,
    force set to true, any change to a check.* step, a changed `present` of ui.expect_table_row, or a
    changed action of an assertion step. A changed argument of a ui.expect_* step is allowed but flagged.
    """
    problems, flags = [], []
    old_ids = [step.get("step_id") for step in original.get("steps", [])]
    new_ids = [step.get("step_id") for step in patched.get("steps", [])]
    if old_ids != new_ids:
        problems.append(f"adds, removes or reorders steps ({', '.join(map(str, old_ids))} -> {', '.join(map(str, new_ids))})")
    for name in sorted((set(original) | set(patched)) - {"steps"}):
        if original.get(name) != patched.get(name):
            problems.append(f"changes the plan metadata: {name} {original.get(name)!r} -> {patched.get(name)!r}")

    new_steps = {step.get("step_id"): step for step in patched.get("steps", [])}
    for old in original.get("steps", []):
        new = new_steps.get(old.get("step_id"))
        if new is None or new == old:
            continue
        step_id, old_action, new_action = old.get("step_id"), old.get("action"), new.get("action")
        old_args, new_args = _effective_args(old), _effective_args(new)
        if new_args.get("force") is True and old_args.get("force") is not True:
            problems.append(f"{step_id}: sets force to true (a forced click skips the checks a user would hit)")
        if _is_assertion(old_action) and new_action != old_action:
            problems.append(f"{step_id}: changes the action of an assertion step ({old_action} -> {new_action})")
        if isinstance(old_action, str) and old_action.startswith("check."):
            changed = sorted(name for name in set(old_args) | set(new_args) if old_args.get(name) != new_args.get(name))
            for name in changed:
                kind = "a protected check field" if name in PROTECTED_CHECK_ARGS else "an argument of a check step"
                problems.append(f"{step_id}: changes {name!r}, {kind} ({old_args.get(name)!r} -> {new_args.get(name)!r})")
            continue
        if old_action == "ui.expect_table_row" and old_args.get("present") != new_args.get("present"):
            problems.append(f"{step_id}: changes present of ui.expect_table_row ({old_args.get('present')!r} -> {new_args.get('present')!r})")
        if isinstance(old_action, str) and old_action.startswith("ui.expect_") and old_args != new_args:
            what = ", ".join(
                f"{name} {old_args.get(name)!r} -> {new_args.get(name)!r}"
                for name in sorted(set(old_args) | set(new_args))
                if old_args.get(name) != new_args.get(name)
            )
            flags.append(f"ASSERTION CHANGE {step_id} ({old_action}): {what}")
    return problems, flags


def patch_policy(plan: dict, patch) -> dict:
    """Judge a proposed patch before anything runs. Pure: no files, no subprocesses.

    Returns {"ok", "category" (None | "invalid_patch" | "unsafe_patch"), "problems": [...],
    "assertion_changes": [...], "patched_plan" (None unless the patch could be applied)}.
    A malformed patch is invalid_patch; a patch that could weaken the test is unsafe_patch.
    """
    result = {"ok": False, "category": "invalid_patch", "problems": [], "assertion_changes": [], "patched_plan": None}
    if not isinstance(patch, list) or not patch:
        result["problems"] = ["no patch was proposed (an empty or missing patch heals nothing)"]
        return result
    unsafe = []
    seen = set()
    for number, item in enumerate(patch, start=1):
        if not isinstance(item, dict):
            result["problems"] = [f"patch item {number} is not an object"]
            return result
        meta_keys = sorted(set(item) & set(PLAN_META))
        if meta_keys:
            unsafe.append(f"patch item {number}: changes the plan metadata ({', '.join(meta_keys)})")
        other_keys = sorted(set(item) - set(PATCH_KEYS) - set(PLAN_META))
        if other_keys:
            unsafe.append(
                f"patch item {number}: may only set step_id, action and args, not {', '.join(other_keys)} "
                "(steps cannot be added, removed or reordered)"
            )
        step_id = item.get("step_id")
        if step_id in seen:
            unsafe.append(f"patch item {number}: patches step {step_id!r} twice")
        seen.add(step_id)
        if isinstance(step_id, str) and step_id not in {step.get("step_id") for step in plan.get("steps", [])}:
            unsafe.append(f"patch item {number}: step {step_id!r} does not exist (a patch may not add steps)")
    if unsafe:
        return {**result, "category": "unsafe_patch", "problems": unsafe}
    try:
        patched = apply_patch(plan, patch)
    except ValueError as exc:
        result["problems"] = [str(exc)]
        return result
    problems, flags = compare_plans(plan, patched)
    if problems:
        return {**result, "category": "unsafe_patch", "problems": problems, "assertion_changes": flags, "patched_plan": patched}
    if patched == plan:
        result["problems"] = ["the patch changes nothing"]
        return result
    return {"ok": True, "category": None, "problems": [], "assertion_changes": flags, "patched_plan": patched}


# --- validation (runs the healed test) --------------------------------------------------------


def verdict_rank(verdict: str) -> int:
    """Position in VERDICT_ORDER (higher is better); an unknown verdict ranks below every known one."""
    return VERDICT_ORDER.index(verdict) if verdict in VERDICT_ORDER else -1


def validate_patch(original: dict, patched: dict, *, env: dict, passes=plan_passes, verdict_of=mutation_verdict, baseline=None) -> dict:
    """Every check a healed plan must pass before a human sees it, stopping at the first failure.

    1. plan_errors is empty  2. it transpiles and passes the guard  3. the healed test passes under the
    same scenario  4. its mutation verdict (with the scenario's UI change, if any) is not worse than the
    original plan's verdict on the healthy app (no UI change, no mutant).
    baseline: the original plan's mutation result, if already measured. Returns {"ok", "category",
    "checks": [(ok, text), ...], "reasons": [...], "verdicts": {"original", "healed"}, "baseline"}.
    """
    checks = []

    def fail(category: str, text: str, **extra) -> dict:
        checks.append((False, text))
        return {"ok": False, "category": category, "checks": checks, "reasons": [text], "verdicts": extra.get("verdicts"), "baseline": baseline}

    errors = plan_errors(patched)
    if errors:
        return fail("invalid_patch", "schema: " + "; ".join(errors))
    checks.append((True, "schema: plan_errors is empty"))
    try:
        transpile(patched)
    except (RuntimeError, ValueError) as exc:
        return fail("invalid_patch", f"guard: the healed plan does not transpile: {exc}")
    checks.append((True, "guard: transpiles and passes the guard"))
    scenario = scenario_name(env)
    if not passes(patched["test_id"], patched, env):
        return fail("invalid_patch", f"run: the healed test still fails under {scenario}")
    checks.append((True, f"run: the healed test passes under {scenario}"))
    if baseline is None:
        baseline = verdict_of(original, {UI_CHANGE_ENV: None, MUTANT_ENV: None})
    healed = verdict_of(patched, {UI_CHANGE_ENV: env.get(UI_CHANGE_ENV), MUTANT_ENV: None})
    verdicts = {"original": baseline["verdict"], "healed": healed["verdict"]}
    app = f"with {env[UI_CHANGE_ENV]}" if env.get(UI_CHANGE_ENV) else "healthy"
    text = f"mutation verdict: {verdicts['healed']} ({app} app) vs {verdicts['original']} for the original plan (healthy app)"
    if verdict_rank(verdicts["healed"]) < verdict_rank(verdicts["original"]):
        return fail("unsafe_patch", text + ": worse", verdicts=verdicts)
    checks.append((True, text + ": not worse"))
    return {"ok": True, "category": None, "checks": checks, "reasons": [], "verdicts": verdicts, "baseline": baseline}


def format_checks(checks: list) -> str:
    return "\n".join(f"  {'OK  ' if ok else 'FAIL'} {text}" for ok, text in checks)


# --- presentation and outputs ---------------------------------------------------------------


def plan_text(plan: dict) -> str:
    """A plan as it is stored in plans/ (the review gate's format)."""
    return json.dumps(plan, indent=2, ensure_ascii=False) + "\n"


def unified_plan_diff(original_text: str, patched: dict, test_id: str) -> str:
    lines = difflib.unified_diff(
        original_text.splitlines(), plan_text(patched).splitlines(),
        fromfile=f"plans/{test_id}.json", tofile=f"plans/{test_id}.json (healed)", lineterm="",
    )  # fmt: skip
    return "\n".join(lines)


def proposal_text(*, failure: dict, answer: dict, scenario: str, original_text: str, patched: dict, policy: dict, validation: dict) -> str:
    """Everything a human needs to approve or reject a healing patch."""
    test_id = failure["test_id"]
    flags = policy["assertion_changes"]
    return "\n".join([
        f"=== Healing proposal: {test_id} [{failure.get('requirement_id')}] (scenario {scenario})",
        f"Failing step: {failure.get('step_id')} {failure.get('action')} (phase {failure.get('phase')})",
        f"Error: {cut(str(failure.get('error')), 300)}",
        f"Classification: {answer['classification']}",
        f"Reason: {answer['reason']}",
        f"Evidence: {answer['evidence']}",
        "--- Plan diff (JSON)",
        unified_plan_diff(original_text, patched, test_id),
        "--- Step diff",
        format_diff(step_diff(json.loads(original_text), patched)),
        "--- Assertion changes",
        "\n".join(f"  {flag}" for flag in flags) if flags else "  none",
        "--- Validation",
        format_checks(validation["checks"]),
    ])  # fmt: skip


def _requirement_title(requirement_id: str) -> str:
    """The requirement's title from the PRD heading '### <id>: <title>', or '' if not found."""
    if not PRD_PATH.is_file():
        return ""
    found = re.search(rf"^###\s+{re.escape(str(requirement_id))}:\s*(.+)$", PRD_PATH.read_text(encoding="utf-8"), re.MULTILINE)
    return found[1].strip() if found else ""


def _failing_step(plan: dict, step_id) -> dict | None:
    return next((step for step in plan.get("steps", []) if step.get("step_id") == step_id), None)


def bug_report(*, failure: dict, plan: dict, answer: dict, scenario: str) -> str:
    """Markdown bug report for a product_bug: the test is right, the app is wrong. Deterministic."""
    requirement = failure.get("requirement_id")
    title = _requirement_title(requirement)
    step = _failing_step(plan, failure.get("step_id"))
    return "\n".join([
        f"# Bug report: {plan.get('title') or failure['test_id']}",
        "",
        "Filed by the healing agent (classification `product_bug`). The test is right and the app is wrong,",
        "so no patch was applied and the plan is unchanged.",
        "",
        f"- **Requirement:** {requirement}" + (f" ({title})" if title else ""),
        f"- **Test:** `{failure['test_id']}` (plans/{failure['test_id']}.json)",
        f"- **Scenario:** {scenario}",
        f"- **Failing step:** `{failure.get('step_id')}` `{json.dumps(step, ensure_ascii=False)}`",
        "",
        "## Error",
        "",
        "```text",
        str(failure.get("error")),
        "```",
        "",
        "## Evidence",
        "",
        f"> {answer['evidence']}",
        "",
        "## Reason",
        "",
        answer["reason"],
        "",
    ])  # fmt: skip


def _inner_block_call(error: str) -> str | None:
    """The innermost block call named in a step error ('macro.x(...): ui.smart_click(text=...): msg')."""
    calls = re.findall(r"((?:ui|api|check)\.\w+\(.*?\)): ", str(error))
    return calls[-1] if calls else None


def engineer_task(*, failure: dict, answer: dict, scenario: str, plans: dict) -> str:
    """Markdown task for locator_in_macro: one fix in the macro heals every test that uses it."""
    macro = failure.get("action")
    users = sorted(test_id for test_id, plan in plans.items() if any(step.get("action") == macro for step in plan.get("steps", [])))
    module = ACTIONS.get(macro, {}).get("module", "?")
    locator = _inner_block_call(failure.get("error"))
    texts = ", ".join(repr(text) for text in failure.get("locator_args") or []) or "unknown"
    return "\n".join([
        f"# Engineer task: update a locator in `{macro}`",
        "",
        "Filed by the healing agent (classification `locator_in_macro`). The outdated locator lives inside a",
        "macro block, so no JSON plan can fix it and no patch was applied. One fix in the macro heals every",
        "test that uses it.",
        "",
        f"- **Macro:** `{macro}` (module `blocks.{module}`)",
        f"- **Locator to update:** `{locator or 'see the error'}` (locator text {texts})",
        f"- **Failing test:** `{failure['test_id']}` step `{failure.get('step_id')}` ({failure.get('requirement_id')})",
        f"- **Scenario:** {scenario}",
        f"- **Plans that use this macro:** {', '.join(f'`{name}`' for name in users) or 'none found'}",
        "",
        "## Error",
        "",
        "```text",
        str(failure.get("error")),
        "```",
        "",
        "## Evidence",
        "",
        f"> {answer['evidence']}",
        "",
        "## Reason",
        "",
        answer["reason"],
        "",
    ])  # fmt: skip


def write_report(folder, name: str, text: str) -> Path:
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def shown_path(path) -> str:
    """A path relative to the project when it lives there, else as given (forward slashes)."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


def record_healing(feedback_path, **fields) -> dict:
    """Append one healing record ("source": "healing") to the feedback log and return it.

    Required: test_id, requirement_id, decision (DECISIONS), category (the closed review_gate.CATEGORIES).
    """
    if fields.get("decision") not in DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(DECISIONS)}, not {fields.get('decision')!r}")
    if fields.get("category") not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}, not {fields.get('category')!r}")
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source": "healing",
        "test_id": fields.pop("test_id"),
        "requirement_id": fields.pop("requirement_id"),
        "decision": fields.pop("decision"),
        "category": fields.pop("category"),
        "scenario": None, "classification": None, "reason": "", "evidence": "", "failure": None,
        "original_plan": None, "patched_plan": None, "diff": None, "assertion_changes": [],
        "problems": [], "validation": None, "written": None,
    }  # fmt: skip
    unknown = set(fields) - set(record)
    if unknown:
        raise ValueError(f"unknown healing record field(s): {', '.join(sorted(unknown))}")
    record.update(fields)
    feedback_path = Path(feedback_path)
    feedback_path.parent.mkdir(parents=True, exist_ok=True)
    with feedback_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


# --- one failure, end to end ------------------------------------------------------------------


def _ask_approval(input_fn, print_fn) -> bool:
    """y -> True, n (or end of input) -> False; anything else asks again."""
    while True:
        try:
            answer = input_fn(APPROVAL_PROMPT).strip().lower()
        except EOFError:
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print_fn("Please type y or n.")


def heal_failure(failure: dict, *, plan: dict, plan_path: Path, env: dict, scenario: str, key_scenario: str, choice, plans: dict,
                 feedback_path, reports_dir, input_fn=input, print_fn=print, passes=plan_passes,
                 verdict_of=mutation_verdict, baselines=None) -> dict:  # fmt: skip
    """Handle one failure record; returns {"test_id", "category", "decision", ...} (also the feedback record).

    choice: "approve", "reject" or None (ask the human). plans: every plan ({test_id: plan}), to name the
    other users of a macro in an engineer task.
    """
    baselines = {} if baselines is None else baselines
    test_id = failure["test_id"]
    base = {
        "test_id": test_id, "requirement_id": failure.get("requirement_id") or plan.get("requirement_id"),
        "scenario": scenario, "failure": {name: failure.get(name) for name in ("step_id", "action", "phase", "error", "locator_args")},
        "original_plan": plan,
    }  # fmt: skip

    def finish(decision: str, category: str, message: str, **fields) -> dict:
        print_fn(f"{test_id}: {message}")
        return record_healing(feedback_path, **base, decision=decision, category=category, **fields)

    if precheck(failure):
        return finish("reported", "not_healable", f"NOT HEALABLE: failure outside a plan step (phase {failure.get('phase')}): {cut(str(failure.get('error')), 200)}")
    if passes(test_id, plan, env):
        return finish("reported", "flaky", "FLAKY: failed once, passed when re-run; no patch")

    system, user = healing_input(plan, failure)
    answer = ask_healer(system, user, f"{test_id}@{key_scenario}")
    classification = answer["classification"]
    if classification == "locator_in_macro" and not str(failure.get("action", "")).startswith("macro."):
        answer = {**answer, "classification": "unknown", "reason": f"locator_in_macro, but the failing step is not a macro: {answer['reason']}"}
        classification = "unknown"
    said = {"classification": classification, "reason": answer["reason"], "evidence": answer["evidence"]}

    if classification == "product_bug":
        ignored = " (the patch it returned was ignored)" if answer["patch"] else ""
        path = write_report(reports_dir, f"{test_id}_bug_report.md", bug_report(failure=failure, plan=plan, answer=answer, scenario=scenario))
        return finish("reported", "product_bug", f"PRODUCT BUG{ignored}; no patch, plan unchanged -> {shown_path(path)}", **said, written=shown_path(path))
    if classification == "locator_in_macro":
        text = engineer_task(failure=failure, answer=answer, scenario=scenario, plans=plans)
        path = write_report(reports_dir, f"{test_id}_engineer_task.md", text)
        return finish("reported", "locator_in_macro", f"LOCATOR IN MACRO {failure.get('action')}; engineer task -> {shown_path(path)}", **said, written=shown_path(path))
    if classification == "unknown":
        ignored = " (the patch it returned was ignored)" if answer["patch"] else ""
        return finish("reported", "other", f"UNKNOWN{ignored}: {answer['reason']}", **said)

    # ui_change: policy, then validation, then the human.
    original_text = plan_path.read_text(encoding="utf-8")
    policy = patch_policy(plan, answer["patch"])
    patched = policy["patched_plan"]
    shared = {**said, "patched_plan": patched, "assertion_changes": policy["assertion_changes"]}
    if not policy["ok"]:
        lines = "\n".join(f"    - {problem}" for problem in policy["problems"])
        return finish("auto_rejected", policy["category"], f"AUTO-REJECTED ({policy['category']}) by the patch policy; no prompt:\n{lines}",
                      **shared, problems=policy["problems"])  # fmt: skip
    validation = validate_patch(plan, patched, env=env, passes=passes, verdict_of=verdict_of, baseline=baselines.get(test_id))
    if validation["baseline"] is not None:
        baselines[test_id] = validation["baseline"]
    summary = {"checks": [list(check) for check in validation["checks"]], "verdicts": validation["verdicts"]}
    shared.update(diff=step_diff(plan, patched), validation=summary)
    if not validation["ok"]:
        return finish("auto_rejected", validation["category"],
                      f"AUTO-REJECTED ({validation['category']}) by validation; no prompt:\n{format_checks(validation['checks'])}",
                      **shared, problems=validation["reasons"])  # fmt: skip

    print_fn(proposal_text(failure=failure, answer=answer, scenario=scenario, original_text=original_text, patched=patched,
                           policy=policy, validation=validation))  # fmt: skip
    if choice == "approve":
        print_fn(APPROVAL_PROMPT + "y (--approve)")
        approved = True
    elif choice == "reject":
        print_fn(APPROVAL_PROMPT + "n (--reject)")
        approved = False
    else:
        approved = _ask_approval(input_fn, print_fn)
    if not approved:
        return finish("rejected", "ui_change", "REJECTED by the human; nothing written", **shared)
    if plan_path.read_text(encoding="utf-8") != original_text:
        return finish("auto_rejected", "invalid_patch", f"NOT WRITTEN: {shown_path(plan_path)} changed while healing",
                      **shared, problems=["the plan file changed while healing"])  # fmt: skip
    plan_path.write_bytes(plan_text(patched).encode("utf-8"))
    return finish("approved", "ui_change", f"APPROVED -> {shown_path(plan_path)} (the only file written)", **shared, written=shown_path(plan_path))


# --- the whole run ------------------------------------------------------------------------------


def load_plans(plans_dir, only=None) -> dict:
    """{test_id: plan} for the plans of plans_dir (only these test ids, if given). Raises ValueError."""
    files = {path.stem: path for path in sorted(Path(plans_dir).glob("*.json"))}
    if only:
        missing = sorted(set(only) - set(files))
        if missing:
            raise ValueError(f"no plan for {', '.join(missing)} in {Path(plans_dir).as_posix()}/")
        files = {test_id: path for test_id, path in files.items() if test_id in only}
    if not files:
        raise ValueError(f"no plans found in {Path(plans_dir).as_posix()}/")
    return {test_id: json.loads(path.read_text(encoding="utf-8")) for test_id, path in files.items()}


def summary_lines(scenario: str, ran: int, outcomes: list[dict]) -> list[str]:
    lines = [f"Healing summary (scenario {scenario}): {ran} test(s) run, {len(outcomes)} failure(s)"]
    counts = {}
    for outcome in outcomes:
        label = outcome["category"] if outcome["decision"] == "reported" else f"{outcome['category']} {outcome['decision']}"
        counts[label] = counts.get(label, 0) + 1
    lines += [f"  {label}: {count}" for label, count in sorted(counts.items())] or ["  nothing to heal"]
    written = [outcome["written"] for outcome in outcomes if outcome.get("written")]
    if written:
        lines.append("Files written:")
        lines += [f"  {path}" for path in written]
    return lines


def heal(*, plans_dir=PLANS_DIR, only=None, choice=None, feedback_path=FEEDBACK_PATH, reports_dir=REPORTS_DIR,
         key_scenario=None, environ=None, input_fn=input, print_fn=print, passes=plan_passes,
         verdict_of=mutation_verdict) -> dict:  # fmt: skip
    """Run the tests, heal each failure, print a summary. Returns {"scenario", "ran", "outcomes"}.

    key_scenario: the scenario part of the mock LLM key, instead of the active one (scripted demos).
    """
    env = scenario_env(environ)
    scenario = scenario_name(env)
    plans = load_plans(plans_dir, only)
    every_plan = load_plans(plans_dir)  # for "plans that use this macro" in an engineer task
    print_fn(f"Running {len(plans)} plan-based test(s) (scenario {scenario}) ...")
    run = run_plans(plans, env=env)
    print_fn(f"{len(run['failures'])} failure record(s)")
    outcomes, baselines = [], {}
    for test_id, failure in run["failures"].items():
        plan_path = Path(plans_dir) / f"{test_id}.json"
        outcomes.append(heal_failure(
            failure, plan=plans[test_id], plan_path=plan_path, env=env, scenario=scenario,
            key_scenario=key_scenario or scenario, choice=choice, plans=every_plan, feedback_path=feedback_path,
            reports_dir=reports_dir, input_fn=input_fn, print_fn=print_fn, passes=passes, verdict_of=verdict_of,
            baselines=baselines,
        ))  # fmt: skip
    print_fn("")
    for line in summary_lines(scenario, len(plans), outcomes):
        print_fn(line)
    return {"scenario": scenario, "ran": len(plans), "outcomes": outcomes}


def main(argv: list[str] | None = None, *, input_fn=input, print_fn=print) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.healing_agent", description=__doc__.splitlines()[0])
    parser.add_argument("--only", nargs="+", metavar="TEST_ID", help="run and heal only these tests")
    parser.add_argument("--plans", default=str(PLANS_DIR), help="folder with <test_id>.json plans (default: %(default)s)")
    decision = parser.add_mutually_exclusive_group()
    decision.add_argument("--approve", action="store_true", help="approve every validated patch without asking")
    decision.add_argument("--reject", action="store_true", help="show every validated patch, write nothing")
    parser.add_argument("--feedback", default=str(FEEDBACK_PATH), help="feedback file (default: %(default)s)")
    parser.add_argument("--reports", default=str(REPORTS_DIR), help="bug reports and engineer tasks (default: %(default)s)")
    parser.add_argument("--scenario", help="scenario part of the mock LLM key instead of the active one (scripted demos)")
    options = parser.parse_args(argv)
    llm.announce_backend()
    choice = "approve" if options.approve else "reject" if options.reject else None
    try:
        heal(
            plans_dir=options.plans, only=options.only, choice=choice, feedback_path=options.feedback,
            reports_dir=options.reports, key_scenario=options.scenario, input_fn=input_fn, print_fn=print_fn,
        )  # fmt: skip
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print_fn(f"ERROR {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
