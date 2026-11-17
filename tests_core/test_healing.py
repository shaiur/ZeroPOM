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
