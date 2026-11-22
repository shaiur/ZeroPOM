"""Step 5a: failure capture, the UI-change switch and the healing agent.

Everything runs in mock mode and never touches the network. All outputs go to tmp_path (or to a
git-ignored .healing_* scratch folder in the project root, which a pytest subprocess needs so the
root conftest applies); the real plans/, feedback/ and reports/ are never touched.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from playwright.sync_api import expect

from demo_app.ui_changes import UI_CHANGE_ENV, UI_CHANGES
from engine import failure_capture
from engine.failure_capture import CAPTURE_ENV, MAX_ARIA_CHARS, MAX_ERROR_CHARS, trim_aria_snapshot
from engine.transpiler import transpile_file

PROJECT = Path(__file__).resolve().parent.parent
READY_SCRIPT = "document.body.dataset.ready === 'true'"
PYTEST_ARGS = ("-q", "-o", "addopts=", "--browser", "chromium", "-p", "no:cacheprovider")

FAILING_PLAN = {
    "test_id": "synthetic_failure",
    "requirement_id": "REQ-USERS-04",
    "title": "A synthetic plan whose second step fails",
    "start": "logged_in",
    "steps": [
        {"step_id": "s1", "action": "ui.expect_visible", "args": {"text": "Users", "role": "heading"}},
        {"step_id": "s2", "action": "ui.expect_visible", "args": {"text": "Nowhere to be seen " + "x" * 3000, "timeout_ms": 300}},
        {"step_id": "s3", "action": "ui.expect_visible", "args": {"text": "Products"}},
    ],
}


def run_plans(plans: list[dict], capture: Path | None, **env_overrides) -> subprocess.CompletedProcess:
    """Transpile plans into a project scratch folder and run them in a pytest subprocess."""
    scratch = Path(tempfile.mkdtemp(prefix=".healing_test_", dir=PROJECT))
    try:
        for plan in plans:
            plan_file = scratch / "plans" / f"{plan['test_id']}.json"
            plan_file.parent.mkdir(exist_ok=True)
            plan_file.write_text(json.dumps(plan), encoding="utf-8")
            transpile_file(plan_file, scratch / "tests")
        env = {name: value for name, value in os.environ.items() if name not in (CAPTURE_ENV, UI_CHANGE_ENV, "ZEROPOM_MUTANT")}
        env.update(ZEROPOM_SKIP_CACHE_BUILD="1", ZEROPOM_LLM="mock")
        if capture is not None:
            env[CAPTURE_ENV] = str(capture)
        env.update(env_overrides)
        command = [sys.executable, "-m", "pytest", str(scratch / "tests"), *PYTEST_ARGS, "--output", str(scratch / "out")]
        return subprocess.run(
            command, cwd=PROJECT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False
        )  # fmt: skip
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# --- the UI-change switch ---------------------------------------------------------------


def set_ui_change(api, name: str | None) -> None:
    response = api.post("/api/_ui_change", data={"ui_change": name})
    assert response.status == 200, response.text()


@pytest.mark.api
def test_the_ui_change_switch_sets_reads_and_refuses_unknown_names(api):
    assert api.get("/api/_ui_change").json() == {"ui_change": None}
    set_ui_change(api, "search_label_renamed")
    assert api.get("/api/_ui_change").json() == {"ui_change": "search_label_renamed"}
    response = api.post("/api/_ui_change", data={"ui_change": "no_such_change"})
    assert response.status == 400
    assert "search_label_renamed" in response.text()


@pytest.mark.api
def test_reset_clears_the_ui_change_and_it_is_separate_from_the_mutants(api):
    set_ui_change(api, "create_button_renamed")
    api.post("/api/reset")
    assert api.get("/api/_ui_change").json() == {"ui_change": None}
    assert api.get("/api/_mutation").json() == {"mutant": None}


@pytest.mark.api
def test_the_ui_change_routes_answer_404_without_the_gate(api, monkeypatch):
    monkeypatch.delenv("ZEROPOM_ALLOW_MUTATIONS")
    assert api.get("/api/_ui_change").status == 404
    assert api.post("/api/_ui_change", data={"ui_change": "search_label_renamed"}).status == 404


def test_every_ui_change_has_a_description_and_a_level():
    from demo_app.mutants import MUTANTS

    assert {"search_label_renamed", "create_button_renamed"} <= set(UI_CHANGES)
    assert not set(UI_CHANGES) & set(MUTANTS)
    for change in UI_CHANGES.values():
        assert change["description"] and change["level"] in ("plan", "macro")


def test_search_label_renamed_hits_plan_level_locators():
    """The rename must break plan steps directly (not only macros), or there is nothing to heal in JSON."""
    hits = [
        path.stem
        for path in (PROJECT / "plans").glob("*.json")
        for step in json.loads(path.read_text(encoding="utf-8"))["steps"]
        if step["args"].get("label") == "Search users"
    ]
    assert len(hits) >= 2


@pytest.mark.ui
def test_the_ui_changes_rename_the_label_and_the_button(logged_in_page, api):
    page = logged_in_page
    set_ui_change(api, "search_label_renamed")
    page.reload()
    page.wait_for_function(READY_SCRIPT)
    expect(page.get_by_label("Filter users", exact=True)).to_be_visible()
    expect(page.get_by_label("Search users", exact=True)).to_have_count(0)

    set_ui_change(api, "create_button_renamed")
    page.reload()
    page.wait_for_function(READY_SCRIPT)
    expect(page.get_by_role("button", name="Add user", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Create", exact=True)).to_have_count(0)
    expect(page.get_by_label("Search users", exact=True)).to_be_visible()  # one change per run


# --- failure capture ----------------------------------------------------------------------


@pytest.mark.slow
def test_a_failing_plan_step_leaves_a_record_with_step_phase_and_capped_fields(tmp_path):
    passing = {**FAILING_PLAN, "test_id": "synthetic_pass", "steps": FAILING_PLAN["steps"][:1]}
    run = run_plans([FAILING_PLAN, passing], tmp_path / "failures")
    assert run.returncode == 1, run.stdout[-2000:]

    assert sorted(path.name for path in (tmp_path / "failures").iterdir()) == ["synthetic_failure.json"]
    record = json.loads((tmp_path / "failures" / "synthetic_failure.json").read_text(encoding="utf-8"))
    assert record["test_id"] == "synthetic_failure"
    assert record["requirement_id"] == "REQ-USERS-04"
    assert record["source_plan"] == "plans/synthetic_failure.json"
    assert (record["step_id"], record["action"], record["phase"]) == ("s2", "ui.expect_visible", "call")
    assert record["error"].startswith("AssertionError: ui.expect_visible(text=")
    assert len(record["error"]) <= MAX_ERROR_CHARS  # the 3,000-character text made the raw message longer
    assert record["locator_args"][0].startswith("Nowhere to be seen")
    assert 0 < len(record["aria_snapshot"]) <= MAX_ARIA_CHARS
    assert 'heading "Users"' in record["aria_snapshot"]


@pytest.mark.slow
def test_a_fixture_failure_gives_a_setup_record_without_a_step(tmp_path):
    run = run_plans([FAILING_PLAN], tmp_path / "failures", **{UI_CHANGE_ENV: "no_such_change"})
    assert run.returncode == 1, run.stdout[-2000:]
    record = json.loads((tmp_path / "failures" / "synthetic_failure.json").read_text(encoding="utf-8"))
    assert (record["step_id"], record["action"], record["phase"]) == (None, None, "setup")
    assert "no_such_change" in record["error"]


@pytest.mark.slow
def test_no_record_is_written_without_the_env_variable(tmp_path):
    run = run_plans([FAILING_PLAN], None)
    assert run.returncode == 1
    assert not list(PROJECT.glob(".healing_test_*"))  # the scratch folder is gone
    assert "synthetic_failure.json" not in {path.name for path in tmp_path.rglob("*.json")}
    assert CAPTURE_ENV not in os.environ


def aria_lines(count: int) -> str:
    return "\n".join(f'- row "Person {number:04d} person{number:04d}@example.com viewer"' for number in range(count))


def test_trim_aria_keeps_a_short_snapshot_and_none_unchanged():
    assert trim_aria_snapshot(None, ["x"]) is None
    assert trim_aria_snapshot("- heading \"Users\"", []) == '- heading "Users"'


def test_trim_aria_prefers_the_region_around_the_locator_text():
    snapshot = aria_lines(3000)
    trimmed = trim_aria_snapshot(snapshot, ["Person 2500"])
    assert len(trimmed) <= MAX_ARIA_CHARS
    assert "Person 2500" in trimmed
    assert trimmed.startswith("# ... (trimmed)") and trimmed.endswith("# ... (trimmed)")


def test_trim_aria_falls_back_to_a_word_of_the_locator_then_to_the_head():
    snapshot = aria_lines(1500) + '\n- searchbox "Filter users"\n' + aria_lines(1500)
    assert 'searchbox "Filter users"' in trim_aria_snapshot(snapshot, ["Search users"])  # "users" (no "Search")
    head = trim_aria_snapshot(snapshot, ["zzz"])
    assert head.startswith('- row "Person 0000') and len(head) <= MAX_ARIA_CHARS


def test_trim_aria_caps_one_huge_line():
    trimmed = trim_aria_snapshot("- text: " + "y" * 50_000, [])
    assert len(trimmed) <= MAX_ARIA_CHARS


def test_locator_args_come_innermost_first_without_repeats():
    calls = [
        {"text": "Create", "exact": True, "page": object()},
        {"name": "Tal", "email": "t@example.com"},
        {"label": "Name", "value": "Tal", "text": "Create"},
    ]
    assert failure_capture.locator_args(calls) == ["Create", "Name"]


# =========================================================================================
# The healing agent
# =========================================================================================

import ast  # noqa: E402
import copy  # noqa: E402
import hashlib  # noqa: E402
import urllib.request  # noqa: E402

from agents import healing_agent, llm  # noqa: E402
from agents.healing_agent import compare_plans, healing_input, patch_policy, validate_patch  # noqa: E402
from demo_app.mutants import MUTANT_ENV  # noqa: E402
from engine.transpiler import transpile  # noqa: E402

SEARCH_ID = "search_users_by_name_filters_table"
DELETE_ID = "delete_user_from_table"
MACRO_ID = "form_user_stored_with_typed_values"
UI_ENV = {UI_CHANGE_ENV: "search_label_renamed", MUTANT_ENV: None}
BUG_ENV = {UI_CHANGE_ENV: None, MUTANT_ENV: "delete_user_noop"}
STRONG = {"verdict": "strong"}

CHECK_PLAN = {
    "test_id": "checks_plan",
    "requirement_id": "REQ-USERS-01",
    "title": "A plan with every kind of check",
    "start": "logged_in",
    "steps": [
        {"step_id": "s1", "action": "api.create_user", "args": {"name": "Ann", "email": "ann@example.com", "role": "viewer"}, "save_as": "user"},
        {"step_id": "s2", "action": "check.field_equals", "args": {"obj": {"var": "user"}, "field": "name", "expected": "Ann"}},
        {"step_id": "s3", "action": "check.matches", "args": {"value": "U-1", "pattern": "^U-[0-9]+$"}},
        {"step_id": "s4", "action": "check.contains", "args": {"container": "ann@example.com", "item": "@"}},
        {"step_id": "s5", "action": "check.equal", "args": {"actual": 1, "expected": 1}},
        {"step_id": "s6", "action": "ui.smart_click", "args": {"text": "Users"}},
        {"step_id": "s7", "action": "ui.expect_table_row", "args": {"row_text": "Ann", "present": False}},
        {"step_id": "s8", "action": "ui.expect_visible", "args": {"text": "Search users"}},
    ],
}


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Mock backend, no settings from the developer's .env, and a network that raises."""
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(llm, "ENV_FILE", tmp_path / "no-such.env")

    def no_network(request, timeout=None):
        raise AssertionError("tests must never touch the network")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)


def real_plan(test_id: str) -> dict:
    return json.loads((PROJECT / "plans" / f"{test_id}.json").read_text(encoding="utf-8"))


def failure_for(test_id: str, step_id="s1", action="ui.smart_fill", error=None, aria='- searchbox "Filter users"', phase="call") -> dict:
    plan = real_plan(test_id)
    return {
        "test_id": test_id, "requirement_id": plan["requirement_id"], "source_plan": f"plans/{test_id}.json",
        "step_id": step_id, "action": action, "phase": phase,
        "error": error or f"LookupError: {action}(label='Search users'): nothing visible matches label 'Search users' after 5000 ms",
        "locator_args": ["Search users"], "aria_snapshot": aria,
    }  # fmt: skip


def outputs(tmp_path: Path) -> dict:
    """tmp_path/plans, feedback and reports (only plans/ exists up front)."""
    dirs = {"plans": tmp_path / "plans", "feedback": tmp_path / "feedback" / "feedback.jsonl", "reports": tmp_path / "reports"}
    dirs["plans"].mkdir()
    return dirs


def copy_plan(dirs: dict, test_id: str) -> Path:
    path = dirs["plans"] / f"{test_id}.json"
    shutil.copyfile(PROJECT / "plans" / f"{test_id}.json", path)
    return path


def sequence(*results):
    """A passes() stand-in answering results in order (the flaky re-run first, then the healed run)."""
    answers = list(results)
    calls = []

    def passes(test_id, plan, env):
        calls.append((test_id, copy.deepcopy(plan), dict(env)))
        return answers.pop(0)

    passes.calls = calls
    return passes


def never_input(prompt=""):
    raise AssertionError(f"the human must not be asked: {prompt!r}")


def heal_one(dirs: dict, failure: dict, *, env: dict, key_scenario=None, choice=None, passes=None, verdict_of=None, input_fn=never_input, printed=None):
    test_id = failure["test_id"]
    plan_path = dirs["plans"] / f"{test_id}.json"
    plans = {test_id: json.loads(plan_path.read_text(encoding="utf-8"))}
    return healing_agent.heal_failure(
        failure, plan=plans[test_id], plan_path=plan_path, env=env, scenario=healing_agent.scenario_name(env),
        key_scenario=key_scenario or healing_agent.scenario_name(env), choice=choice, plans=plans,
        feedback_path=dirs["feedback"], reports_dir=dirs["reports"], input_fn=input_fn,
        print_fn=(printed.append if printed is not None else lambda *_: None),
        passes=passes or sequence(False, True), verdict_of=verdict_of or (lambda plan, env: STRONG),
    )  # fmt: skip


def feedback_records(dirs: dict) -> list[dict]:
    return [json.loads(line) for line in dirs["feedback"].read_text(encoding="utf-8").splitlines()]


def tree_hashes(folder: Path) -> dict:
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.rglob("*") if path.is_file()}


# --- pre-checks ----------------------------------------------------------------------------


@pytest.mark.parametrize("step_id, phase", [(None, "setup"), (None, "call"), ("s1", "teardown"), ("s1", "setup")])
def test_a_failure_outside_a_plan_step_is_not_healable_without_rerun_or_llm(step_id, phase, tmp_path, offline, monkeypatch):
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("no LLM call for an infrastructure failure"))
    passes = sequence()
    outcome = heal_one(dirs, failure_for(SEARCH_ID, step_id=step_id, phase=phase), env=UI_ENV, passes=passes)
    assert (outcome["decision"], outcome["category"]) == ("reported", "not_healable")
    assert passes.calls == []


def test_a_failure_that_passes_on_rerun_is_flaky_with_no_llm_call(tmp_path, offline, monkeypatch):
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("no LLM call for a flaky test"))
    passes = sequence(True)
    outcome = heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, passes=passes)
    assert (outcome["decision"], outcome["category"]) == ("reported", "flaky")
    assert passes.calls[0][2] == UI_ENV  # re-run under the same conditions


@pytest.mark.slow
def test_a_real_rerun_of_a_passing_test_reports_flaky(tmp_path, offline):
    dirs = outputs(tmp_path)
    copy_plan(dirs, "valid_login_shows_welcome")
    failure = failure_for("valid_login_shows_welcome", action="macro.login_via_ui", error="TimeoutError: a one-off hiccup")
    outcome = heal_one(dirs, failure, env={UI_CHANGE_ENV: None, MUTANT_ENV: None}, passes=healing_agent.plan_passes)
    assert outcome["category"] == "flaky"


# --- the bounded healing input ---------------------------------------------------------------


@pytest.mark.parametrize("test_id", sorted(path.stem for path in (PROJECT / "plans").glob("*.json")))
def test_the_healing_input_never_contains_generated_code(test_id):
    plan = real_plan(test_id)
    failure = failure_for(test_id, step_id=plan["steps"][-1]["step_id"], action=plan["steps"][-1]["action"])
    system, user = healing_input(plan, failure)
    text = system + user
    for marker in ("ui_blocks.", "api_blocks.", "check_blocks.", "macro_blocks.", "def test_", "import pytest", "@pytest", "AUTO-GENERATED"):
        assert marker not in text
    generated = [line.strip() for line in transpile(plan).splitlines() if "_blocks." in line]
    assert generated and not any(line in text for line in generated)


def test_the_healing_input_respects_every_cap_in_the_worst_case():
    long_plan = {
        "test_id": "a_very_long_plan", "requirement_id": "REQ-USERS-04", "title": "T" * 5000, "start": "logged_in",
        "steps": [{"step_id": f"s{n}", "action": "ui.expect_visible", "args": {"text": f"text {n} " + "z" * 2000}} for n in range(1, 41)],
    }  # fmt: skip
    failure = {
        "test_id": "a_very_long_plan", "requirement_id": "REQ-USERS-04", "step_id": "s20", "action": "ui.expect_visible",
        "phase": "call", "error": "E" * 50_000, "locator_args": ["text 20"],
        "aria_snapshot": "\n".join(f'- row "text {n} filler filler filler"' for n in range(20_000)),
    }  # fmt: skip
    system, user = healing_input(long_plan, failure)
    assert len(system) + len(user) <= llm.MAX_INPUT_CHARS - healing_agent.MAX_RETRY_NOTE_CHARS
    excerpt = user.split("Plan (JSON): ", 1)[1].split("\n\nFailing step", 1)[0]
    assert len(excerpt) <= healing_agent.MAX_PLAN_EXCERPT_CHARS
    assert '"s19"' in excerpt and '"s20"' in excerpt and '"s21"' in excerpt and '"s30"' not in excerpt
    assert "E" * (MAX_ERROR_CHARS + 1) not in user
    aria = user.split("ARIA snapshot of the page at the failure:\n", 1)[1]
    assert len(aria) <= MAX_ARIA_CHARS and "text 20 " in aria


def test_a_short_plan_is_shown_whole_so_every_use_of_a_renamed_text_is_visible():
    plan = real_plan("search_users_clear_restores_rows")
    _, user = healing_input(plan, failure_for("search_users_clear_restores_rows"))
    assert user.count('"label": "Search users"') == 3  # s1 and s3 in the plan, s1 again as the failing step


def test_the_llm_call_uses_purpose_healing_and_the_scenario_key(offline):
    seen = []

    def fake(system, user, *, purpose, key):
        seen.append((purpose, key, len(system) + len(user)))
        return json.dumps({"classification": "unknown", "reason": "r", "evidence": "e", "patch": None})

    answer = healing_agent.ask_healer("s", "u", "x@default", complete=fake)
    assert answer["classification"] == "unknown"
    assert seen == [("healing", "x@default", 2)]


# --- strict parsing ------------------------------------------------------------------------


def test_a_malformed_answer_gets_one_retry_with_the_parse_error_then_unknown():
    users = []

    def fake(system, user, *, purpose, key):
        users.append(user)
        return "Sure! The label changed."

    answer = healing_agent.ask_healer("s", "u", "k", complete=fake)
    assert answer["classification"] == "unknown" and answer["patch"] is None
    assert len(users) == 2 and "not valid JSON" in users[1] and users[1].startswith("u")


def test_a_retry_can_recover_and_a_json_fence_is_tolerated():
    answers = iter(['{"classification": "ui_change"}', '```json\n{"classification": "product_bug", "reason": "r", "evidence": "e", "patch": null}\n```'])
    answer = healing_agent.ask_healer("s", "u", "k", complete=lambda *a, **k: next(answers))
    assert answer["classification"] == "product_bug"


@pytest.mark.parametrize("text", [
    '[]',
    '{"classification": "ui_change", "reason": "r", "evidence": "e"}',
    '{"classification": "ui_change", "reason": "r", "evidence": "e", "patch": null, "confidence": 1}',
    '{"classification": "fixed_it", "reason": "r", "evidence": "e", "patch": null}',
    '{"classification": "ui_change", "reason": 1, "evidence": "e", "patch": null}',
    '{"classification": "ui_change", "reason": "r", "evidence": "e", "patch": {"s1": {}}}',
])  # fmt: skip
def test_parse_answer_is_strict(text):
    with pytest.raises(ValueError):
        healing_agent.parse_answer(text)


def test_a_missing_mock_answer_becomes_unknown(offline):
    answer = healing_agent.ask_healer("s", "u", "no_such_test@no_such_scenario")
    assert answer["classification"] == "unknown" and "no canned answer" in answer["reason"]


# --- patch policy: one test per rule --------------------------------------------------------


def policy(patch, plan=CHECK_PLAN) -> dict:
    return patch_policy(plan, patch)


def assert_unsafe(result: dict, words: str) -> None:
    assert not result["ok"] and result["category"] == "unsafe_patch", result
    assert any(words in problem for problem in result["problems"]), result["problems"]


def test_policy_allows_a_locator_change_in_an_action_step():
    result = policy([{"step_id": "s6", "args": {"text": "People"}}])
    assert result["ok"] and result["assertion_changes"] == []
    assert result["patched_plan"]["steps"][5]["args"] == {"text": "People"}
    assert CHECK_PLAN["steps"][5]["args"] == {"text": "Users"}  # the input plan is never modified


def test_policy_rejects_an_unknown_step_id():
    assert_unsafe(policy([{"step_id": "s99", "args": {"text": "x"}}]), "does not exist")


@pytest.mark.parametrize("change", [
    lambda steps: steps + [{"step_id": "s9", "action": "ui.expect_visible", "args": {"text": "x"}}],
    lambda steps: steps[:-1],
    lambda steps: [steps[1], steps[0], *steps[2:]],
], ids=["added", "removed", "reordered"])  # fmt: skip
def test_policy_rejects_added_removed_or_reordered_steps(change):
    patched = copy.deepcopy(CHECK_PLAN)
    patched["steps"] = change(patched["steps"])
    problems, _ = compare_plans(CHECK_PLAN, patched)
    assert any("adds, removes or reorders steps" in problem for problem in problems)


def test_policy_rejects_patch_items_that_try_to_remove_a_step():
    assert_unsafe(policy([{"step_id": "s7", "remove": True}]), "may only set step_id, action and args")


def test_policy_rejects_force_true():
    assert_unsafe(policy([{"step_id": "s6", "args": {"text": "Users", "force": True}}]), "sets force to true")


@pytest.mark.parametrize("step_id, name, value", [("s2", "expected", "Bob"), ("s3", "pattern", ".*"), ("s4", "item", ""), ("s2", "field", "id")])
def test_policy_rejects_changes_to_protected_check_fields(step_id, name, value):
    step = next(s for s in CHECK_PLAN["steps"] if s["step_id"] == step_id)
    assert_unsafe(policy([{"step_id": step_id, "args": {**step["args"], name: value}}]), f"changes {name!r}, a protected check field")


def test_policy_rejects_any_other_change_to_a_check_step():
    """check.equal(actual=<the expected value>) would be a tautology: a check step never needs healing."""
    assert_unsafe(policy([{"step_id": "s5", "args": {"actual": 2, "expected": 1}}]), "an argument of a check step")


@pytest.mark.parametrize("args", [{"row_text": "Ann", "present": True}, {"row_text": "Ann"}], ids=["flipped", "dropped"])
def test_policy_rejects_changing_present_including_by_dropping_it(args):
    assert_unsafe(policy([{"step_id": "s7", "args": args}]), "changes present of ui.expect_table_row")


@pytest.mark.parametrize("name, value", [("test_id", "other"), ("requirement_id", "REQ-X-01"), ("start", "anonymous")])
def test_policy_rejects_metadata_changes(name, value):
    assert_unsafe(policy([{"step_id": "s6", name: value}]), "changes the plan metadata")
    patched = {**copy.deepcopy(CHECK_PLAN), name: value}
    problems, _ = compare_plans(CHECK_PLAN, patched)
    assert any("changes the plan metadata" in problem for problem in problems)


def test_policy_rejects_changing_the_action_of_an_assertion_step():
    assert_unsafe(policy([{"step_id": "s8", "action": "ui.smart_click", "args": {"text": "Search users"}}]), "changes the action of an assertion step")


def test_policy_flags_a_changed_assertion_text_as_assertion_change():
    result = policy([{"step_id": "s8", "args": {"text": "Filter users"}}])
    assert result["ok"]
    assert result["assertion_changes"] == ["ASSERTION CHANGE s8 (ui.expect_visible): text 'Search users' -> 'Filter users'"]


@pytest.mark.parametrize("patch", [None, [], [{"args": {}}], ["s1"]], ids=["null", "empty", "no_step_id", "not_an_object"])
def test_policy_calls_a_missing_or_malformed_patch_invalid(patch):
    result = policy(patch)
    assert not result["ok"] and result["category"] == "invalid_patch"


def test_policy_rejects_patching_one_step_twice():
    assert_unsafe(policy([{"step_id": "s6", "args": {"text": "A"}}, {"step_id": "s6", "args": {"text": "B"}}]), "twice")


# --- validation ----------------------------------------------------------------------------------


def healed_search_plan(label="Filter users") -> dict:
    plan = real_plan(SEARCH_ID)
    plan["steps"][0]["args"]["label"] = label
    return plan


def test_validation_calls_a_schema_error_invalid_patch_before_running_anything():
    patched = healed_search_plan()
    patched["steps"][0]["args"]["lable"] = "typo"
    result = validate_patch(real_plan(SEARCH_ID), patched, env=UI_ENV, passes=lambda *a: pytest.fail("must not run"),
                            verdict_of=lambda *a: pytest.fail("must not run"))  # fmt: skip
    assert (result["ok"], result["category"]) == (False, "invalid_patch")
    assert "schema" in result["reasons"][0]


def test_validation_rejects_a_patch_whose_healed_test_still_fails():
    passes = sequence(False)
    result = validate_patch(real_plan(SEARCH_ID), healed_search_plan("Still wrong"), env=UI_ENV, passes=passes,
                            verdict_of=lambda *a: pytest.fail("must not run"))  # fmt: skip
    assert (result["ok"], result["category"]) == (False, "invalid_patch")
    assert "still fails under search_label_renamed" in result["reasons"][0]
    assert passes.calls[0][2] == UI_ENV


def test_validation_calls_a_worse_mutation_verdict_unsafe_and_measures_with_the_right_app():
    envs = []

    def verdict_of(plan, env):
        envs.append(env)
        return {"verdict": "strong"} if len(envs) == 1 else {"verdict": "weak"}

    result = validate_patch(real_plan(SEARCH_ID), healed_search_plan(), env=UI_ENV, passes=sequence(True), verdict_of=verdict_of)
    assert (result["ok"], result["category"]) == (False, "unsafe_patch")
    assert result["verdicts"] == {"original": "strong", "healed": "weak"}
    # The original is measured on the healthy app; the healed plan on the app with the UI change.
    assert envs == [{UI_CHANGE_ENV: None, MUTANT_ENV: None}, {UI_CHANGE_ENV: "search_label_renamed", MUTANT_ENV: None}]


@pytest.mark.parametrize("original, healed, ok", [
    ("strong", "strong", True), ("weak", "strong", True), ("not_measurable", "not_measurable", True),
    ("strong", "weak", False), ("weak", "not_measurable", False), ("not_measurable", "no_known_mutant_killed", False),
    ("no_known_mutant_killed", "fails_on_healthy", False),
])  # fmt: skip
def test_the_verdict_order(original, healed, ok):
    verdicts = iter([{"verdict": original}, {"verdict": healed}])
    result = validate_patch(real_plan(SEARCH_ID), healed_search_plan(), env=UI_ENV, passes=sequence(True), verdict_of=lambda *a: next(verdicts))
    assert result["ok"] is ok


# --- outcomes ------------------------------------------------------------------------------------


def test_ui_change_approved_writes_only_the_plan_file(tmp_path, offline):
    dirs = outputs(tmp_path)
    plan_path = copy_plan(dirs, SEARCH_ID)
    before = tree_hashes(tmp_path)
    printed = []
    outcome = heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, choice="approve", printed=printed)

    assert (outcome["decision"], outcome["category"]) == ("approved", "ui_change")
    after = tree_hashes(tmp_path)
    changed = sorted(name for name in after if before.get(name) != after[name])
    assert changed == ["feedback/feedback.jsonl", f"plans/{SEARCH_ID}.json"]
    assert json.loads(plan_path.read_text(encoding="utf-8")) == healed_search_plan()
    shown = "\n".join(printed)
    for part in ("--- Plan diff (JSON)", '+        "label": "Filter users",', "--- Step diff", "Classification: ui_change",
                 "Evidence: ", "--- Validation", "UI changed. Approve fix? (y/n) y (--approve)"):  # fmt: skip
        assert part in shown


def test_ui_change_rejected_writes_nothing_but_the_feedback(tmp_path, offline):
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    before = tree_hashes(dirs["plans"])
    outcome = heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, choice="reject")
    assert (outcome["decision"], outcome["category"]) == ("rejected", "ui_change")
    assert tree_hashes(dirs["plans"]) == before
    assert not dirs["reports"].exists()


@pytest.mark.parametrize("answers, decision", [(["maybe", "y"], "approved"), (["N"], "rejected"), ([EOFError], "rejected")], ids=["retry_then_y", "n", "eof"])
def test_the_interactive_prompt_asks_exactly_the_approval_question(answers, decision, tmp_path, offline):
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    prompts = []

    def input_fn(prompt):
        prompts.append(prompt)
        answer = answers.pop(0)
        if answer is EOFError:
            raise EOFError
        return answer

    outcome = heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, input_fn=input_fn)
    assert outcome["decision"] == decision
    assert set(prompts) == {"UI changed. Approve fix? (y/n) "}


def test_product_bug_never_changes_the_plan_even_when_the_llm_returns_a_patch(tmp_path, offline, monkeypatch):
    mock_dir = tmp_path / "mocks"
    (mock_dir / "healing").mkdir(parents=True)
    answer = json.loads((PROJECT / "agents" / "mock_responses" / "healing" / f"{DELETE_ID}@delete_user_noop.json").read_text(encoding="utf-8"))
    answer["patch"] = [{"step_id": "s3", "args": {"row_text": "Bob Levi"}}]
    (mock_dir / "healing" / f"{DELETE_ID}@delete_user_noop.json").write_text(json.dumps(answer), encoding="utf-8")
    monkeypatch.setattr(llm, "MOCK_DIR", mock_dir)
    dirs = outputs(tmp_path)
    copy_plan(dirs, DELETE_ID)
    before = tree_hashes(dirs["plans"])
    failure = failure_for(DELETE_ID, step_id="s3", action="ui.expect_table_row",
                          error="AssertionError: ui.expect_table_row(row_text='Bob Levi', present=False): a table row containing 'Bob Levi' is still present")  # fmt: skip

    outcome = heal_one(dirs, failure, env=BUG_ENV, passes=sequence(False))

    assert (outcome["decision"], outcome["category"], outcome["patched_plan"]) == ("reported", "product_bug", None)
    assert tree_hashes(dirs["plans"]) == before
    report = (dirs["reports"] / f"{DELETE_ID}_bug_report.md").read_text(encoding="utf-8")
    for part in ("REQ-USERS-03", "`s3`", "still present", "## Evidence", "## Reason", "still in the users table"):
        assert part in report


def test_the_sneaky_patch_is_blocked_without_a_prompt(tmp_path, offline):
    dirs = outputs(tmp_path)
    copy_plan(dirs, DELETE_ID)
    before = tree_hashes(dirs["plans"])
    failure = failure_for(DELETE_ID, step_id="s3", action="ui.expect_table_row", error="AssertionError: row still present")
    printed = []
    outcome = heal_one(dirs, failure, env=BUG_ENV, key_scenario="delete_user_noop_sneaky", passes=sequence(False),
                       verdict_of=lambda *a: pytest.fail("the policy blocks it before validation"), input_fn=never_input, printed=printed)  # fmt: skip
    assert (outcome["decision"], outcome["category"]) == ("auto_rejected", "unsafe_patch")
    assert "changes present of ui.expect_table_row (False -> True)" in outcome["problems"][0]
    assert tree_hashes(dirs["plans"]) == before
    assert "Approve fix" not in "\n".join(printed)


def test_the_sneaky_patch_is_also_caught_by_validation_if_the_policy_were_bypassed():
    """Defense in depth: the flipped check passes under the bug, but its verdict on the healthy app is worse."""
    original = real_plan(DELETE_ID)
    sneaky = copy.deepcopy(original)
    sneaky["steps"][2]["args"]["present"] = True
    verdicts = iter([{"verdict": "strong"}, {"verdict": "fails_on_healthy"}])
    result = validate_patch(original, sneaky, env=BUG_ENV, passes=sequence(True), verdict_of=lambda *a: next(verdicts))
    assert (result["ok"], result["category"]) == (False, "unsafe_patch")


def test_locator_in_macro_writes_an_engineer_task_and_no_patch(tmp_path, offline):
    dirs = outputs(tmp_path)
    copy_plan(dirs, MACRO_ID)
    error = ("LookupError: macro.create_user_via_ui(name='Tal Shapira', email='t@example.com', role='Viewer'): "
             "ui.smart_click(text='Create', exact=True): nothing visible matches button 'Create' after 5000 ms")  # fmt: skip
    failure = {**failure_for(MACRO_ID, action="macro.create_user_via_ui", error=error), "locator_args": ["Create"]}
    outcome = heal_one(dirs, failure, env={UI_CHANGE_ENV: "create_button_renamed", MUTANT_ENV: None}, passes=sequence(False))
    assert (outcome["decision"], outcome["category"], outcome["patched_plan"]) == ("reported", "locator_in_macro", None)
    task = (dirs["reports"] / f"{MACRO_ID}_engineer_task.md").read_text(encoding="utf-8")
    assert "`macro.create_user_via_ui`" in task and "ui.smart_click(text='Create', exact=True)" in task
    assert f"`{MACRO_ID}`" in task


def test_locator_in_macro_for_a_plain_step_becomes_unknown(tmp_path, offline, monkeypatch):
    monkeypatch.setattr(llm, "complete", lambda *a, **k: json.dumps(
        {"classification": "locator_in_macro", "reason": "r", "evidence": "e", "patch": None}))
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    outcome = heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, passes=sequence(False))
    assert (outcome["classification"], outcome["category"]) == ("unknown", "other")
    assert not dirs["reports"].exists()


def test_feedback_records_have_the_expected_fields_and_closed_categories(tmp_path, offline):
    from agents.review_gate import CATEGORIES, HEALING_CATEGORIES

    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    copy_plan(dirs, DELETE_ID)
    heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, choice="approve")
    heal_one(dirs, failure_for(DELETE_ID, step_id="s3", action="ui.expect_table_row"), env=BUG_ENV, passes=sequence(False))
    heal_one(dirs, failure_for(SEARCH_ID, step_id=None, phase="setup"), env=UI_ENV)
    records = feedback_records(dirs)

    assert [(r["decision"], r["category"]) for r in records] == [("approved", "ui_change"), ("reported", "product_bug"), ("reported", "not_healable")]
    assert set(HEALING_CATEGORIES) <= set(CATEGORIES)
    for record in records:
        assert record["source"] == "healing"
        assert record["category"] in HEALING_CATEGORIES
        for field in ("timestamp", "test_id", "requirement_id", "scenario", "failure", "original_plan", "patched_plan", "problems", "validation"):
            assert field in record
    assert records[0]["patched_plan"]["steps"][0]["args"]["label"] == "Filter users"
    assert records[0]["original_plan"]["steps"][0]["args"]["label"] == "Search users"
    assert records[0]["validation"]["verdicts"] == {"original": "strong", "healed": "strong"}
    assert records[1]["patched_plan"] is None


def test_healing_records_stay_out_of_the_generator_metrics():
    from agents import metrics

    records = [
        {"source": "healing", "decision": "approved", "category": "ui_change", "test_id": "t"},
        {"skill_version": 2, "decision": "approved", "category": None, "test_id": "t", "mutation": None},
    ]
    assert [version for version, _ in metrics.metrics_by_version(records)] == [2]


def test_record_healing_refuses_categories_outside_the_closed_list(tmp_path):
    with pytest.raises(ValueError):
        healing_agent.record_healing(tmp_path / "f.jsonl", test_id="t", requirement_id="R", decision="reported", category="whatever")
    with pytest.raises(ValueError):
        healing_agent.record_healing(tmp_path / "f.jsonl", test_id="t", requirement_id="R", decision="maybe", category="flaky")


# --- end to end (real subprocess runs) ---------------------------------------------------------


@pytest.mark.slow
def test_heal_end_to_end_approves_a_validated_patch_and_the_healed_plan_passes(tmp_path, offline):
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    copy_plan(dirs, "valid_login_shows_welcome")  # passes under the UI change: not a failure
    printed = []
    result = healing_agent.heal(
        plans_dir=dirs["plans"], choice="approve", feedback_path=dirs["feedback"], reports_dir=dirs["reports"],
        environ={UI_CHANGE_ENV: "search_label_renamed"}, input_fn=never_input, print_fn=printed.append,
    )  # fmt: skip
    assert result["ran"] == 2
    assert [(o["test_id"], o["decision"]) for o in result["outcomes"]] == [(SEARCH_ID, "approved")]
    healed = json.loads((dirs["plans"] / f"{SEARCH_ID}.json").read_text(encoding="utf-8"))
    assert healed == healed_search_plan()
    assert healing_agent.plan_passes(SEARCH_ID, healed, UI_ENV)
    assert "Healing summary (scenario search_label_renamed): 2 test(s) run, 1 failure(s)" in printed
    assert not list(PROJECT.glob(".healing_*"))  # scratch folders are removed


# --- static guard ----------------------------------------------------------------------------------


def test_tripwire_the_healing_agent_never_opens_generated_code():
    """Tripwire, not proof: the agent's code names no generated-code location and opens no file itself.

    It may not mention .zeropom_cache or the transpiler's CACHE_DIR / step_for_line, may not contain a
    '.py' string outside docstrings, and may not call open(); it reads only plans (JSON) via read_text.
    """
    source = (PROJECT / "agents" / "healing_agent.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }  # fmt: skip
    strings = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings]
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}

    assert not [text for text in strings if ".zeropom_cache" in text or ".py" in text]
    assert not names & {"CACHE_DIR", "step_for_line", "build_cache", "transpile_with_map"}
    assert not calls & {"open", "exec", "eval", "compile"}


def test_unknown_never_applies_a_returned_patch_and_the_summary_lists_written_files(tmp_path, offline, monkeypatch):
    monkeypatch.setattr(llm, "complete", lambda *a, **k: json.dumps(
        {"classification": "unknown", "reason": "unclear", "evidence": "", "patch": [{"step_id": "s1", "args": {"label": "X", "value": "Alice"}}]}))
    dirs = outputs(tmp_path)
    copy_plan(dirs, SEARCH_ID)
    before = tree_hashes(dirs["plans"])
    printed = []
    outcome = heal_one(dirs, failure_for(SEARCH_ID), env=UI_ENV, passes=sequence(False), printed=printed)
    assert (outcome["category"], outcome["patched_plan"], outcome["written"]) == ("other", None, None)
    assert "the patch it returned was ignored" in printed[0]
    assert tree_hashes(dirs["plans"]) == before

    lines = healing_agent.summary_lines("s", 3, [outcome, {"decision": "approved", "category": "ui_change", "written": "plans/a.json"}])
    assert lines == ["Healing summary (scenario s): 3 test(s) run, 2 failure(s)", "  other: 1", "  ui_change approved: 1",
                     "Files written:", "  plans/a.json"]  # fmt: skip


# --- regression: a reset connection in the harness's POST helper ---------------------------------


def test_post_json_retries_a_reset_connection_but_not_other_errors_and_gives_up_after_three(monkeypatch):
    """Intermittent WinError 10054 on /api/reset in the autouse fixture failed an unrelated test once per few runs."""
    import io
    import urllib.error
    import urllib.request

    import conftest

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def run(failures):
        calls = []

        def fake_urlopen(request, timeout=None):
            calls.append(request.full_url)
            if len(calls) <= len(failures):
                raise failures[len(calls) - 1]
            return Response(b'{"status": "reset"}')

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        return calls

    calls = run([ConnectionResetError(10054, "reset"), ConnectionAbortedError(10053, "aborted")])
    assert conftest.post_json("http://x/api/reset") == {"status": "reset"} and len(calls) == 3

    calls = run([ConnectionResetError(10054, "reset")] * 3)
    with pytest.raises(ConnectionResetError):
        conftest.post_json("http://x/api/reset")
    assert len(calls) == 3

    calls = run([urllib.error.URLError("refused")])
    with pytest.raises(urllib.error.URLError):
        conftest.post_json("http://x/api/reset")
    assert len(calls) == 1
