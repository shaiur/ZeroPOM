"""Mutants in the demo app and the mutation check engine.

The mutation switch is test-only: the root conftest allows it (ZEROPOM_ALLOW_MUTATIONS=1)
before the app is imported. File outputs of the engine go to tmp_path.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from blocks import ui_blocks
from demo_app.mutants import ALLOW_ENV, MUTANTS

PROJECT = Path(__file__).resolve().parent.parent
READY_SCRIPT = "document.body.dataset.ready === 'true'"


def set_mutant(api, name: str | None) -> None:
    response = api.post("/api/_mutation", data={"mutant": name})
    assert response.status == 200, response.text()


def reload_app(page) -> None:
    """Reload so the page reads the mutant again on start-up."""
    page.reload()
    page.wait_for_function(READY_SCRIPT)


# --- the switch -------------------------------------------------------------------


@pytest.mark.api
def test_the_switch_sets_reads_and_clears_the_mutant(api):
    assert api.get("/api/_mutation").json() == {"mutant": None}
    set_mutant(api, "cart_total_wrong")
    assert api.get("/api/_mutation").json() == {"mutant": "cart_total_wrong"}
    set_mutant(api, None)
    assert api.get("/api/_mutation").json() == {"mutant": None}


@pytest.mark.api
def test_an_unknown_mutant_is_refused(api):
    response = api.post("/api/_mutation", data={"mutant": "no_such_bug"})
    assert response.status == 400
    assert "create_user_noop" in response.text()


@pytest.mark.api
def test_reset_clears_the_mutant(api):
    set_mutant(api, "delete_user_noop")
    api.post("/api/reset")
    assert api.get("/api/_mutation").json() == {"mutant": None}


@pytest.mark.api
def test_the_routes_answer_404_without_the_gate(api, monkeypatch):
    monkeypatch.delenv(ALLOW_ENV)
    assert api.get("/api/_mutation").status == 404
    assert api.post("/api/_mutation", data={"mutant": "delete_user_noop"}).status == 404
    monkeypatch.setenv(ALLOW_ENV, "1")
    assert api.get("/api/_mutation").json() == {"mutant": None}  # the 404 did not switch anything on


def test_the_routes_are_not_even_registered_without_the_gate():
    env = {name: value for name, value in os.environ.items() if name != ALLOW_ENV}
    code = "from demo_app.server import app; print(sorted({r.path for r in app.routes}))"
    out = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=env, capture_output=True, text=True, check=True).stdout
    assert "/api/users" in out
    assert "/api/_mutation" not in out


def test_every_mutant_has_a_known_area_and_a_sentence_description():
    prd = (PROJECT / "prd" / "zeropom_demo_prd.md").read_text(encoding="utf-8")
    assert len(MUTANTS) == 6
    for name, mutant in MUTANTS.items():
        assert f"### REQ-{mutant['area']}-" in prd, name
        assert mutant["description"][0].islower() and not mutant["description"].endswith(".")


# --- each mutant's effect ------------------------------------------------------------


@pytest.mark.api
def test_create_user_noop_returns_an_id_but_stores_nothing(api):
    set_mutant(api, "create_user_noop")
    response = api.post("/api/users", data={"name": "Ghost", "email": "ghost@example.com", "role": "viewer"})
    assert response.status == 201
    user_id = response.json()["id"]
    assert user_id.startswith("U-")
    assert api.get(f"/api/users/{user_id}").status == 404
    assert "Ghost" not in [user["name"] for user in api.get("/api/users").json()]


@pytest.mark.api
def test_delete_user_noop_answers_204_but_the_user_stays(api):
    set_mutant(api, "delete_user_noop")
    assert api.delete("/api/users/U-1002").status == 204
    assert api.get("/api/users/U-1002").json()["name"] == "Bob Levi"
    assert api.delete("/api/users/U-9999").status == 404  # unknown ids still fail


@pytest.mark.api
def test_cart_add_ignored_reports_success_but_the_cart_stays_empty(api):
    set_mutant(api, "cart_add_ignored")
    response = api.post("/api/cart", data={"product_id": "P-1", "quantity": 1})
    assert response.status == 200
    assert api.get("/api/cart").json() == {"items": [], "total": 0}


@pytest.mark.api
def test_cart_total_wrong_adds_one(api):
    set_mutant(api, "cart_total_wrong")
    api.post("/api/cart", data={"product_id": "P-1", "quantity": 1})
    assert api.get("/api/cart").json()["total"] == 25.99  # 24.99 + 1.00


@pytest.mark.ui
def test_search_ignored_keeps_every_row(logged_in_page, api):
    set_mutant(api, "search_ignored")
    reload_app(logged_in_page)
    ui_blocks.expect_table_row(logged_in_page, "Bob Levi")
    ui_blocks.smart_fill(logged_in_page, "Search users", "Alice")
    ui_blocks.expect_table_row(logged_in_page, "Alice Cohen")
    ui_blocks.expect_table_row(logged_in_page, "Bob Levi")  # healthy: filtered away


@pytest.mark.ui
def test_auth_error_hidden_shows_no_message_for_a_wrong_password(app_page, api):
    set_mutant(api, "auth_error_hidden")
    reload_app(app_page)
    ui_blocks.smart_fill(app_page, "Username", "admin")
    ui_blocks.smart_fill(app_page, "Password", "wrong-password")
    with app_page.expect_response(lambda response: response.url.endswith("/api/login")) as login:
        ui_blocks.smart_click(app_page, "Log in", exact=True)
    assert login.value.status == 401
    assert app_page.get_by_role("alert").filter(visible=True).count() == 0
    assert not app_page.get_by_text("Invalid username or password").is_visible()


@pytest.mark.ui
def test_the_healthy_app_ignores_a_missing_switch(app_page, monkeypatch):
    monkeypatch.delenv(ALLOW_ENV)
    reload_app(app_page)  # GET /api/_mutation answers 404; the page must still start
    ui_blocks.smart_fill(app_page, "Username", "admin")
    ui_blocks.smart_fill(app_page, "Password", "wrong-password")
    ui_blocks.smart_click(app_page, "Log in", exact=True)
    ui_blocks.expect_visible(app_page, "Invalid username or password")


# --- the mutation check engine ---------------------------------------------------------

from engine import mutation_check  # noqa: E402
from engine.mutation_check import relevant_mutants, render_report, run_mutation_check  # noqa: E402
from engine.transpiler import transpile_file  # noqa: E402


def write_test(tmp_path: Path, test_id: str, requirement_id: str, steps: list[dict], start: str = "logged_in") -> Path:
    """Write a plan into tmp_path and transpile it there; return the test file."""
    plan = {"test_id": test_id, "requirement_id": requirement_id, "title": test_id.replace("_", " "), "start": start}
    plan["steps"] = [{"step_id": f"s{number}", **step} for number, step in enumerate(steps, start=1)]
    plan_path = tmp_path / "plans" / f"{test_id}.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    return transpile_file(plan_path, tmp_path / "tests")


def test_relevant_mutants_match_the_requirement_area():
    assert relevant_mutants("REQ-USERS-03") == ["create_user_noop", "delete_user_noop", "search_ignored"]
    assert relevant_mutants("REQ-CART-01") == ["cart_add_ignored", "cart_total_wrong"]
    assert relevant_mutants("REQ-AUTH-02") == ["auth_error_hidden"]
    assert relevant_mutants("REQ-NAV-01") == []
    assert relevant_mutants("REQ-USERSX-01") == []  # whole-area match, not a prefix
    assert relevant_mutants("not a requirement") == []
    assert mutation_check.requirement_area("REQ-MULTI-PART-07") == "MULTI-PART"


def test_survivor_warnings_use_the_mutant_descriptions():
    assert mutation_check.survivor_warnings(["delete_user_noop"]) == [
        "Survived delete_user_noop: this test would still pass if deleting a user did nothing."
    ]


def test_a_strong_existing_test_kills_every_relevant_mutant():
    result = run_mutation_check(PROJECT / "generated_tests" / "test_login_wrong_password_shows_error.py", "REQ-AUTH-02")

    assert result["verdict"] == "strong"
    assert result["healthy_passed"] is True
    assert (result["relevant"], result["killed"], result["survived"]) == (["auth_error_hidden"], ["auth_error_hidden"], [])
    assert result["kill_rate"] == 1.0
    assert result["warnings"] == [] and result["failure_excerpt"] is None


def test_a_delete_checked_only_by_its_toast_is_weak(tmp_path, monkeypatch):
    scratch_dirs = []
    real_mkdtemp = mutation_check.tempfile.mkdtemp

    def recording_mkdtemp(**kwargs):
        scratch_dirs.append(real_mkdtemp(**kwargs))
        return scratch_dirs[-1]

    monkeypatch.setattr(mutation_check.tempfile, "mkdtemp", recording_mkdtemp)
    test_file = write_test(tmp_path, "weak_delete", "REQ-USERS-03", [
        {"action": "api.create_user", "args": {"name": "Rina Gold", "email": "rina@example.com"}},
        {"action": "ui.open_page", "args": {"path": "/"}},
        {"action": "ui.expect_table_row", "args": {"row_text": "Rina Gold"}},
        {"action": "ui.click_in_table_row", "args": {"row_text": "Rina Gold", "button_text": "Delete"}},
        {"action": "ui.expect_toast", "args": {"text": "User deleted"}},
    ])  # fmt: skip

    result = run_mutation_check(test_file, "REQ-USERS-03")

    assert result["verdict"] == "weak"
    assert result["killed"] == ["create_user_noop"]  # the row check notices a user that was never stored
    assert result["survived"] == ["delete_user_noop", "search_ignored"]
    assert result["kill_rate"] == round(1 / 3, 3)
    assert "Survived delete_user_noop: this test would still pass if deleting a user did nothing." in result["warnings"]
    assert "Survived delete_user_noop" in mutation_check.format_result(result)
    assert scratch_dirs and not any(Path(folder).exists() for folder in scratch_dirs)  # scratch removed
    assert Path(scratch_dirs[0]).parent == PROJECT  # inside the project, so the root conftest applies


def test_a_plan_with_only_a_non_relevant_assertion_is_an_empty_test(tmp_path):
    test_file = write_test(tmp_path, "greeting_only", "REQ-USERS-99", [
        {"action": "ui.open_page", "args": {"path": "/"}},
        {"action": "ui.expect_visible", "args": {"text": "Welcome, admin"}},
    ])  # fmt: skip

    result = run_mutation_check(test_file, "REQ-USERS-99")

    assert result["verdict"] == "empty_test"
    assert result["killed"] == [] and len(result["survived"]) == 3
    assert result["kill_rate"] == 0.0


def test_a_plan_that_fails_on_the_healthy_app_runs_no_mutant(tmp_path, monkeypatch):
    runs = []
    real_run = mutation_check._run_pytest

    def recording_run(test_file, mutant, scratch):
        runs.append(mutant)
        return real_run(test_file, mutant, scratch)

    monkeypatch.setattr(mutation_check, "_run_pytest", recording_run)
    test_file = write_test(tmp_path, "wrong_badge", "REQ-CART-01", [
        {"action": "ui.expect_visible", "args": {"text": "Cart (5)", "timeout_ms": 300}},
    ])  # fmt: skip

    result = run_mutation_check(test_file, "REQ-CART-01")

    assert result["verdict"] == "fails_on_healthy"
    assert result["healthy_passed"] is False
    assert (result["killed"], result["survived"], result["kill_rate"]) == ([], [], None)
    assert "Cart (5)" in result["failure_excerpt"]
    assert runs == [None]  # only the healthy run


def test_a_requirement_without_mutants_is_not_measurable():
    result = run_mutation_check(PROJECT / "generated_tests" / "test_account_menu_profile.py", "REQ-NAV-01")

    assert result["verdict"] == "not_measurable"
    assert result["healthy_passed"] is True
    assert (result["relevant"], result["kill_rate"]) == ([], None)


def test_bad_inputs_are_refused_before_running(tmp_path):
    with pytest.raises(FileNotFoundError):
        run_mutation_check(tmp_path / "test_missing.py", "REQ-USERS-01")
    existing = PROJECT / "generated_tests" / "test_account_menu_profile.py"
    with pytest.raises(ValueError, match="unknown mutant"):
        run_mutation_check(existing, "REQ-NAV-01", mutants=["no_such_bug"])


def fake_result(requirement_id, relevant, killed, verdict, healthy=True) -> dict:
    survived = [name for name in relevant if name not in killed]
    measured = healthy and bool(relevant)
    return {
        "requirement_id": requirement_id, "healthy_passed": healthy, "relevant": relevant, "killed": killed,
        "survived": survived, "kill_rate": round(len(killed) / len(relevant), 3) if measured else None,
        "verdict": verdict, "warnings": mutation_check.survivor_warnings(survived),
    }  # fmt: skip


def test_the_report_lists_each_test_and_the_overall_kill_rate():
    users = ["create_user_noop", "delete_user_noop", "search_ignored"]
    rows = [
        ("delete_ok", fake_result("REQ-USERS-03", users, ["delete_user_noop"], "weak")),
        ("login_ok", fake_result("REQ-AUTH-02", ["auth_error_hidden"], ["auth_error_hidden"], "strong")),
        ("menu", fake_result("REQ-NAV-01", [], [], "not_measurable")),
    ]
    text = render_report(rows)

    assert "**Overall kill rate: 2/4 (50%)** over 2 measurable tests." in text
    assert "| delete_ok | REQ-USERS-03 | weak | 1/3 | create_user_noop, search_ignored |" in text
    assert "| login_ok | REQ-AUTH-02 | strong | 1/1 | - |" in text
    assert "| menu | REQ-NAV-01 | not_measurable | - | - |" in text
    assert "- `delete_ok`: Survived search_ignored: this test would still pass if the user search had no effect" in text
    assert render_report(rows) == text  # deterministic


def test_the_cli_writes_the_report_for_chosen_tests(tmp_path, capsys):
    report = tmp_path / "mutation_report.md"
    exit_code = mutation_check.main(["--only", "account_menu_profile", "--report", str(report)])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "account_menu_profile" in out and "Total time:" in out
    assert "| account_menu_profile | REQ-NAV-01 | not_measurable | - | - |" in report.read_text(encoding="utf-8")
    assert mutation_check.main(["--only", "no_such_test", "--report", str(report)]) == 2
