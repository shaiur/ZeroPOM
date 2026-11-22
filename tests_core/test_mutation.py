"""Mutants in the demo app and the mutation check engine.

The mutation switch is test-only: the root conftest allows it (ZEROPOM_ALLOW_MUTATIONS=1)
before the app is imported. File outputs of the engine go to tmp_path.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

from blocks import ui_blocks
from demo_app.mutants import ALLOW_ENV, MAX_MUTANTS, MUTANTS
from engine.transpiler import transpile_file

PROJECT = Path(__file__).resolve().parent.parent
READY_SCRIPT = "document.body.dataset.ready === 'true'"


def transpiled_plan(tmp_path: Path, test_id: str) -> Path:
    """The test file of a real plan, transpiled into tmp_path (generated tests are build output, not files in git)."""
    return transpile_file(PROJECT / "plans" / f"{test_id}.json", tmp_path)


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


def test_every_mutant_names_the_requirements_it_breaks_and_has_a_sentence_description():
    prd = (PROJECT / "prd" / "zeropom_demo_prd.md").read_text(encoding="utf-8")
    assert len(MUTANTS) == 9 <= MAX_MUTANTS
    for name, mutant in MUTANTS.items():
        assert mutant["requirements"], name
        for requirement_id in mutant["requirements"]:
            assert f"### {requirement_id}:" in prd, (name, requirement_id)
        assert mutant["description"][0].islower() and not mutant["description"].endswith(".")


def test_the_mutants_are_tagged_with_the_requirements_they_really_break():
    tagged = {name: mutant["requirements"] for name, mutant in MUTANTS.items()}
    assert tagged == {
        "create_user_noop": ["REQ-USERS-01", "REQ-USERS-02"],
        "delete_user_noop": ["REQ-USERS-03"],
        "search_ignored": ["REQ-USERS-04"],
        "search_special_chars_break": ["REQ-USERS-04"],
        "cart_add_ignored": ["REQ-CART-01"],
        "cart_total_wrong": ["REQ-CART-01", "REQ-CART-02"],  # an emptied cart must total 0 (CART-02, criterion 2)
        "cart_clear_ignored": ["REQ-CART-02"],
        "auth_error_hidden": ["REQ-AUTH-02"],
        "login_ignored": ["REQ-AUTH-01"],
    }  # fmt: skip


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


@pytest.mark.api
def test_cart_clear_ignored_answers_200_but_the_cart_keeps_its_items(api):
    api.post("/api/cart", data={"product_id": "P-1", "quantity": 2})
    set_mutant(api, "cart_clear_ignored")
    response = api.delete("/api/cart")
    assert response.status == 200
    assert response.json()["items"][0]["quantity"] == 2  # the answer itself already shows the leftover
    assert api.get("/api/cart").json()["items"][0]["product_id"] == "P-1"
    set_mutant(api, None)
    assert api.delete("/api/cart").json() == {"items": [], "total": 0}  # healthy: emptied


@pytest.mark.ui
def test_login_ignored_accepts_a_valid_login_but_signs_nobody_in(app_page, api):
    set_mutant(api, "login_ignored")
    reload_app(app_page)
    ui_blocks.smart_fill(app_page, "Username", "admin")
    ui_blocks.smart_fill(app_page, "Password", "admin123")
    with app_page.expect_response(lambda response: response.url.endswith("/api/login")) as login:
        ui_blocks.smart_click(app_page, "Log in", exact=True)
    assert login.value.status == 200  # the credentials were fine
    assert app_page.evaluate("localStorage.getItem('zeropom_token')") is None
    assert not app_page.get_by_text("Welcome, admin").is_visible()
    assert app_page.get_by_role("button", name="Log in", exact=True).is_visible()


@pytest.mark.ui
def test_the_cart_badge_says_loading_until_the_cart_has_arrived(logged_in_page, api):
    api.post("/api/cart", data={"product_id": "P-1", "quantity": 1})
    held = []
    logged_in_page.route("**/api/cart", lambda route: held.append(route))  # hold the cart answer back
    logged_in_page.reload()
    badge = logged_in_page.locator("#cart-badge")

    expect(badge).to_have_text("Cart (…)")
    assert badge.get_attribute("aria-busy") == "true"
    assert not logged_in_page.get_by_text("Cart (0)").is_visible()  # no count before the cart is known

    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        logged_in_page.wait_for_timeout(50)
    held[0].continue_()
    expect(badge).to_have_text("Cart (1)")
    assert badge.get_attribute("aria-busy") is None


@pytest.mark.ui
def test_a_visitor_sees_an_empty_cart_at_once_and_a_login_shows_loading_first(app_page):
    badge = app_page.locator("#cart-badge")
    expect(badge).to_have_text("Cart (0)")  # nothing to wait for without a token
    held = []
    app_page.route("**/api/cart", lambda route: held.append(route))
    ui_blocks.smart_fill(app_page, "Username", "admin")
    ui_blocks.smart_fill(app_page, "Password", "admin123")
    ui_blocks.smart_click(app_page, "Log in", exact=True)
    expect(badge).to_have_text("Cart (…)")
    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        app_page.wait_for_timeout(50)
    held[0].continue_()
    expect(badge).to_have_text("Cart (0)")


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


def write_test(tmp_path: Path, test_id: str, requirement_id: str, steps: list[dict], start: str = "logged_in") -> Path:
    """Write a plan into tmp_path and transpile it there; return the test file."""
    plan = {"test_id": test_id, "requirement_id": requirement_id, "title": test_id.replace("_", " "), "start": start}
    plan["steps"] = [{"step_id": f"s{number}", **step} for number, step in enumerate(steps, start=1)]
    plan_path = tmp_path / "plans" / f"{test_id}.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    return transpile_file(plan_path, tmp_path / "tests")


def test_relevant_mutants_match_the_requirement_list_not_the_area():
    assert relevant_mutants("REQ-USERS-01") == ["create_user_noop"]
    assert relevant_mutants("REQ-USERS-02") == ["create_user_noop"]
    assert relevant_mutants("REQ-USERS-03") == ["delete_user_noop"]
    assert relevant_mutants("REQ-USERS-04") == ["search_ignored", "search_special_chars_break"]
    assert relevant_mutants("REQ-CART-01") == ["cart_add_ignored", "cart_total_wrong"]
    assert relevant_mutants("REQ-CART-02") == ["cart_total_wrong", "cart_clear_ignored"]
    assert relevant_mutants("REQ-AUTH-01") == ["login_ignored"]
    assert relevant_mutants("REQ-AUTH-02") == ["auth_error_hidden"]
    assert relevant_mutants("REQ-NAV-01") == []  # no mutant breaks it: not measurable
    assert relevant_mutants("REQ-USERS-05") == [] and relevant_mutants("REQ-USERS") == []
    assert relevant_mutants("not a requirement") == []


def test_survivor_warnings_use_the_mutant_descriptions():
    assert mutation_check.survivor_warnings(["delete_user_noop"]) == [
        "Survived delete_user_noop: this test would still pass if deleting a user did nothing."
    ]


@pytest.mark.slow
def test_a_strong_existing_test_kills_every_relevant_mutant(tmp_path):
    result = run_mutation_check(transpiled_plan(tmp_path, "login_wrong_password_shows_error"), "REQ-AUTH-02")

    assert result["verdict"] == "strong"
    assert result["healthy_passed"] is True
    assert (result["relevant"], result["killed"], result["survived"]) == (["auth_error_hidden"], ["auth_error_hidden"], [])
    assert result["kill_rate"] == 1.0
    assert result["warnings"] == [] and result["failure_excerpt"] is None


@pytest.mark.slow
def test_a_delete_checked_only_by_its_toast_kills_no_known_mutant(tmp_path, monkeypatch):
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

    assert result["verdict"] == "no_known_mutant_killed"  # the toast is shown whether or not the row is deleted
    assert (result["relevant"], result["killed"], result["survived"]) == (["delete_user_noop"], [], ["delete_user_noop"])
    assert result["kill_rate"] == 0.0
    assert "Survived delete_user_noop: this test would still pass if deleting a user did nothing." in result["warnings"]
    assert "Survived delete_user_noop" in mutation_check.format_result(result)
    assert scratch_dirs and not any(Path(folder).exists() for folder in scratch_dirs)  # scratch removed
    assert Path(scratch_dirs[0]).parent == PROJECT  # inside the project, so the root conftest applies


@pytest.mark.slow
def test_a_test_that_kills_one_of_two_mutants_is_weak(tmp_path):
    test_file = write_test(tmp_path, "badge_only", "REQ-CART-01", [
        {"action": "macro.add_product_to_cart", "args": {"product_name": "Wireless Mouse"}},
        {"action": "ui.expect_visible", "args": {"text": "Cart (1)"}},
    ])  # fmt: skip

    result = run_mutation_check(test_file, "REQ-CART-01")

    assert result["verdict"] == "weak"
    assert (result["killed"], result["survived"]) == (["cart_add_ignored"], ["cart_total_wrong"])  # the total is never read
    assert result["kill_rate"] == 0.5


@pytest.mark.slow
def test_a_plan_with_only_a_non_relevant_assertion_kills_no_known_mutant(tmp_path):
    test_file = write_test(tmp_path, "greeting_only", "REQ-CART-01", [
        {"action": "ui.open_page", "args": {"path": "/"}},
        {"action": "ui.expect_visible", "args": {"text": "Welcome, admin"}},
    ])  # fmt: skip

    result = run_mutation_check(test_file, "REQ-CART-01")

    assert result["verdict"] == "no_known_mutant_killed"
    assert result["killed"] == [] and result["survived"] == ["cart_add_ignored", "cart_total_wrong"]
    assert result["kill_rate"] == 0.0


@pytest.mark.slow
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


@pytest.mark.slow
def test_a_requirement_without_mutants_is_not_measurable(tmp_path):
    result = run_mutation_check(transpiled_plan(tmp_path, "account_menu_profile"), "REQ-NAV-01")

    assert result["verdict"] == "not_measurable"
    assert result["healthy_passed"] is True
    assert (result["relevant"], result["kill_rate"]) == ([], None)


def test_bad_inputs_are_refused_before_running(tmp_path):
    with pytest.raises(FileNotFoundError):
        run_mutation_check(tmp_path / "test_missing.py", "REQ-USERS-01")
    existing = transpiled_plan(tmp_path, "account_menu_profile")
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
    cart = ["cart_add_ignored", "cart_total_wrong"]
    rows = [
        ("cart_ok", fake_result("REQ-CART-01", cart, ["cart_add_ignored"], "weak")),
        ("login_ok", fake_result("REQ-AUTH-02", ["auth_error_hidden"], ["auth_error_hidden"], "strong")),
        ("menu", fake_result("REQ-NAV-01", [], [], "not_measurable")),
    ]
    text = render_report(rows)

    assert "**Overall kill rate: 2/3 (67%)** over 2 measurable tests." in text
    assert "| cart_ok | REQ-CART-01 | weak | 1/2 | cart_total_wrong |" in text
    assert "| login_ok | REQ-AUTH-02 | strong | 1/1 | - |" in text
    assert "| menu | REQ-NAV-01 | not_measurable | - | - |" in text
    assert "- `cart_ok`: Survived cart_total_wrong: this test would still pass if the cart total was off by 1.00." in text
    assert "| login_ignored | REQ-AUTH-01 | a valid login did not sign the user in |" in text
    assert "| cart_total_wrong | REQ-CART-01, REQ-CART-02 | the cart total was off by 1.00 |" in text
    assert render_report(rows) == text  # deterministic


@pytest.mark.slow
def test_the_cli_writes_the_report_for_chosen_tests(tmp_path, capsys):
    report = tmp_path / "mutation_report.md"
    exit_code = mutation_check.main(["--only", "account_menu_profile", "--report", str(report)])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "account_menu_profile" in out and "Total time:" in out
    assert "| account_menu_profile | REQ-NAV-01 | not_measurable | - | - |" in report.read_text(encoding="utf-8")
    assert mutation_check.main(["--only", "no_such_test", "--report", str(report)]) == 2


# --- mutation in the generator and the review gate --------------------------------------

import urllib.request  # noqa: E402

from agents import generator_agent, llm, review_gate  # noqa: E402

SKILL_PATH = PROJECT / "skills" / "generator_skill.md"


@pytest.fixture
def offline_llm(monkeypatch, tmp_path):
    """Mock LLM backend, no settings from the developer's .env, and no network."""
    monkeypatch.setenv("ZEROPOM_LLM", "mock")
    monkeypatch.setattr(llm, "ENV_FILE", tmp_path / "no-such.env")

    def no_network(request, timeout=None):
        raise AssertionError("tests must never touch the network")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)


def v1_skill(tmp_path: Path) -> Path:
    """A copy of the skill with the version-1 header, so the v1 mock answers are used."""
    lines = SKILL_PATH.read_text(encoding="utf-8").splitlines()
    path = tmp_path / "skill_v1.md"
    path.write_text("\n".join(["skill_version: 1", *lines[1:]]) + "\n", encoding="utf-8")
    return path


def gen_dirs(tmp_path: Path) -> dict:
    return {
        "plans_dir": tmp_path / "plans",
        "candidates_dir": tmp_path / "candidates",
        "feedback_path": tmp_path / "feedback" / "feedback.jsonl",
        "skill_path": v1_skill(tmp_path),
    }


def feedback(dirs: dict) -> list[dict]:
    path = dirs["feedback_path"]
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def std(req_id: str) -> str:
    return (PROJECT / "agents" / "mock_responses" / "std" / f"{req_id}.md").read_text(encoding="utf-8")


def answer_with(monkeypatch, tmp_path: Path, req_id: str, plans: list[dict]) -> None:
    mock_dir = tmp_path / "mocks"
    (mock_dir / "plan").mkdir(parents=True, exist_ok=True)
    (mock_dir / "plan" / f"{req_id}.json").write_text(json.dumps(plans), encoding="utf-8")
    monkeypatch.setattr(llm, "MOCK_DIR", mock_dir)


def stub_check(monkeypatch, result: dict | Exception) -> list[str]:
    """Replace the real mutation check; returns the list of checked test files."""
    checked = []

    def fake(test_file, requirement_id, *, mutants=None, workers=None):
        checked.append(Path(test_file).name)
        if isinstance(result, Exception):
            raise result
        return {**result, "test_file": Path(test_file).name, "requirement_id": requirement_id}

    monkeypatch.setattr(mutation_check, "run_mutation_check", fake)
    return checked


# A canned result for the stubbed check (it does not come from the registry): the tests below are about
# what the generator and the review gate do with a weak result.
WEAK_DELETE = {
    **fake_result("REQ-USERS-03", ["create_user_noop", "delete_user_noop", "search_ignored"], ["create_user_noop"], "weak"),
    "failure_excerpt": None, "duration_s": 1.0,
}  # fmt: skip


@pytest.mark.slow
def test_the_generator_stages_the_toast_only_delete_for_the_human_instead_of_rejecting_it(tmp_path, offline_llm):
    dirs = gen_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-USERS-03", std("REQ-USERS-03"), **dirs)

    # The v1 answer only checks the toast: no USERS mutant is noticed. That is relative to the planted
    # mutants, so a human decides; only fails_on_healthy is rejected automatically.
    assert [plan["test_id"] for plan in staged] == ["delete_user_confirmation"]
    candidate = dirs["candidates_dir"] / "delete_user_confirmation.json"
    assert review_gate.list_candidates(dirs["candidates_dir"]) == [candidate]
    assert not (dirs["candidates_dir"] / "rejected").exists()
    assert feedback(dirs) == []  # no auto_rejected record
    saved = review_gate.load_mutation(candidate)
    assert saved["verdict"] == "no_known_mutant_killed"
    assert saved["survived"] == ["delete_user_noop"]
    text = review_gate.preview(candidate, std_dir=PROJECT / "std")
    assert "WARNING: this test kills none of the known mutants for REQ-USERS-03." in text


@pytest.mark.slow
def test_the_generator_auto_rejects_a_plan_that_fails_on_the_healthy_app(tmp_path, offline_llm, monkeypatch):
    plan = {
        "test_id": "cart_shows_five", "requirement_id": "REQ-CART-01", "title": "Wrong badge",
        "steps": [{"step_id": "s1", "action": "ui.expect_visible", "args": {"text": "Cart (5)", "timeout_ms": 300}}],
    }  # fmt: skip
    answer_with(monkeypatch, tmp_path, "REQ-CART-01", [plan])
    dirs = gen_dirs(tmp_path)

    assert generator_agent.generate_plans("REQ-CART-01", std("REQ-CART-01"), **dirs) == []

    (record,) = feedback(dirs)
    assert (record["decision"], record["category"]) == ("auto_rejected", "fails_on_healthy")
    assert record["mutation"]["healthy_passed"] is False
    assert "Cart (5)" in record["mutation"]["failure_excerpt"]
    assert "fails on the healthy app" in record["note"]


def test_a_weak_candidate_is_kept_with_its_result_and_the_preview_warns(tmp_path, offline_llm, monkeypatch):
    checked = stub_check(monkeypatch, WEAK_DELETE)
    dirs = gen_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-USERS-03", std("REQ-USERS-03"), **dirs)

    assert [plan["test_id"] for plan in staged] == ["delete_user_confirmation"]
    assert checked == ["test_delete_user_confirmation.py"]
    candidate = dirs["candidates_dir"] / "delete_user_confirmation.json"
    saved = json.loads((dirs["candidates_dir"] / "delete_user_confirmation.mutation.json").read_text(encoding="utf-8"))
    assert saved["verdict"] == "weak"
    assert review_gate.list_candidates(dirs["candidates_dir"]) == [candidate]  # the result is not a candidate
    assert "delete_user_confirmation.mutation" not in generator_agent.existing_test_ids(**{
        k: dirs[k] for k in ("plans_dir", "candidates_dir")
    })  # fmt: skip

    text = review_gate.preview(candidate, std_dir=PROJECT / "std")
    assert "Mutation check: weak (killed 1/3)" in text
    assert "Survived delete_user_noop: this test would still pass if deleting a user did nothing." in text
    assert text.index("Generated test") < text.index("Mutation check")


def test_the_feedback_record_carries_the_mutation_result_and_the_result_file_is_cleaned_up(tmp_path, offline_llm, monkeypatch):
    stub_check(monkeypatch, WEAK_DELETE)
    dirs = gen_dirs(tmp_path)
    generator_agent.generate_plans("REQ-USERS-03", std("REQ-USERS-03"), **dirs)
    candidate = dirs["candidates_dir"] / "delete_user_confirmation.json"
    gate = {"plans_dir": tmp_path / "plans", "feedback_path": dirs["feedback_path"],
            "skill_path": dirs["skill_path"]}  # fmt: skip

    record = review_gate.decide(candidate, "approved", **gate)

    assert record["mutation"]["verdict"] == "weak"
    assert feedback(dirs)[-1]["mutation"]["survived"] == ["delete_user_noop", "search_ignored"]
    assert not review_gate.mutation_path(candidate).exists()


def test_a_rejected_candidate_takes_its_result_along(tmp_path, offline_llm, monkeypatch):
    stub_check(monkeypatch, WEAK_DELETE)
    dirs = gen_dirs(tmp_path)
    generator_agent.generate_plans("REQ-USERS-03", std("REQ-USERS-03"), **dirs)
    candidate = dirs["candidates_dir"] / "delete_user_confirmation.json"

    review_gate.decide(candidate, "rejected", category="missing_assertion", feedback_path=dirs["feedback_path"],
                       skill_path=dirs["skill_path"])  # fmt: skip

    assert (dirs["candidates_dir"] / "rejected" / "delete_user_confirmation.mutation.json").is_file()
    assert list(dirs["candidates_dir"].glob("*.json")) == []


def test_skip_mutation_stages_without_a_check(tmp_path, offline_llm, monkeypatch):
    checked = stub_check(monkeypatch, WEAK_DELETE)
    dirs = gen_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-USERS-03", std("REQ-USERS-03"), skip_mutation=True, **dirs)

    assert len(staged) == 1 and checked == []
    candidate = dirs["candidates_dir"] / "delete_user_confirmation.json"
    assert not review_gate.mutation_path(candidate).exists()
    assert "Mutation check: skipped" in review_gate.preview(candidate, std_dir=PROJECT / "std")
    record = review_gate.decide(candidate, "rejected", category="missing_assertion", feedback_path=dirs["feedback_path"],
                                skill_path=dirs["skill_path"])  # fmt: skip
    assert record["mutation"] is None


def test_the_cli_has_a_skip_mutation_flag(tmp_path, offline_llm, monkeypatch, capsys):
    checked = stub_check(monkeypatch, WEAK_DELETE)
    args = ["--prd", str(PROJECT / "prd" / "zeropom_demo_prd.md"), "--req", "REQ-USERS-03",
            "--std-dir", str(tmp_path / "std"), "--candidates", str(tmp_path / "c"), "--plans", str(tmp_path / "p"),
            "--feedback", str(tmp_path / "f.jsonl"), "--skill", str(v1_skill(tmp_path))]  # fmt: skip

    assert generator_agent.main([*args, "--skip-mutation"]) == 0
    assert checked == []
    assert generator_agent.main([*args, "--candidates", str(tmp_path / "c2")]) == 0
    assert checked == ["test_delete_user_confirmation.py"]
    assert "mutation check  delete_user_confirmation: weak" in capsys.readouterr().out


def test_a_broken_check_keeps_the_candidate_unchecked(tmp_path, offline_llm, monkeypatch):
    stub_check(monkeypatch, RuntimeError("pytest could not run the test (healthy app, exit code 4)"))
    dirs = gen_dirs(tmp_path)

    report = []
    summary = generator_agent.run(PROJECT / "prd" / "zeropom_demo_prd.md", ["REQ-USERS-03"], std_dir=tmp_path / "std",
                                  report=report.append, **dirs)  # fmt: skip

    assert summary["staged"] == 1 and summary["failed"] == 0
    assert any("error: pytest could not run the test" in line for line in report)
    assert feedback(dirs) == []


# --- REQ-AUTH-01 is measurable now (login_ignored) ----------------------------------------


@pytest.mark.slow
@pytest.mark.parametrize("test_id", ["valid_login_shows_welcome", "login_through_cookie_overlay"])
def test_the_auth_01_tests_no_longer_kill_no_known_mutant(tmp_path, test_id):
    result = run_mutation_check(transpiled_plan(tmp_path, test_id), "REQ-AUTH-01")

    assert result["relevant"] == ["login_ignored"]
    assert result["verdict"] == "strong", result["warnings"]  # before: no_known_mutant_killed against auth_error_hidden
    assert result["killed"] == ["login_ignored"] and result["kill_rate"] == 1.0


@pytest.mark.slow
def test_a_correct_auth_01_candidate_is_not_auto_rejected(tmp_path, offline_llm):
    dirs = gen_dirs(tmp_path)

    staged = generator_agent.generate_plans("REQ-AUTH-01", std("REQ-AUTH-01"), **dirs)

    assert [plan["test_id"] for plan in staged] == ["valid_login_shows_welcome"]
    assert feedback(dirs) == []  # no auto_rejected record
    assert not (dirs["candidates_dir"] / "rejected").exists()  # nothing was moved aside
    for plan in staged:
        saved = json.loads((dirs["candidates_dir"] / f"{plan['test_id']}.mutation.json").read_text(encoding="utf-8"))
        assert (saved["verdict"], saved["killed"]) == ("strong", ["login_ignored"])


# --- search_special_chars_break (REQ-USERS-04) ---------------------------------------------


@pytest.mark.ui
@pytest.mark.parametrize("term, rows", [("@", 0), ("a.b", 0), ("bob-", 0), ("Alice", 1), ("alice", 1), ("", 3)])
def test_search_special_chars_break_shows_no_rows_for_a_term_with_a_special_character(logged_in_page, api, term, rows):
    set_mutant(api, "search_special_chars_break")
    reload_app(logged_in_page)
    ui_blocks.expect_table_row(logged_in_page, "Bob Levi")
    ui_blocks.smart_fill(logged_in_page, "Search users", term)
    logged_in_page.wait_for_timeout(200)  # let the input handler run; the table never reloads on typing
    assert logged_in_page.locator("#users-body tr").count() == rows


@pytest.mark.ui
def test_healthy_search_shows_all_three_rows_for_an_at_sign(logged_in_page):
    ui_blocks.smart_fill(logged_in_page, "Search users", "@")  # every email contains "@"
    for name in ("Alice Cohen", "Bob Levi", "Dana Mizrahi"):
        ui_blocks.expect_table_row(logged_in_page, name)


AT_SIGN_SHOWS_EVERYONE = [
    {"action": "ui.smart_fill", "args": {"label": "Search users", "value": "@"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Alice Cohen"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Bob Levi"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Dana Mizrahi"}},
]
NARROW_THEN_AT_SIGN = [
    {"action": "ui.smart_fill", "args": {"label": "Search users", "value": "Alice"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Alice Cohen"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Bob Levi", "present": False}},
    {"action": "ui.smart_fill", "args": {"label": "Search users", "value": "@"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Alice Cohen"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Bob Levi"}},
    {"action": "ui.expect_table_row", "args": {"row_text": "Dana Mizrahi"}},
]


@pytest.mark.slow
def test_typing_an_at_sign_kills_only_search_special_chars_break_so_the_test_is_weak(tmp_path):
    test_file = write_test(tmp_path, "at_sign_shows_everyone", "REQ-USERS-04", AT_SIGN_SHOWS_EVERYONE)

    result = run_mutation_check(test_file, "REQ-USERS-04")

    assert result["healthy_passed"] is True
    assert result["relevant"] == ["search_ignored", "search_special_chars_break"]
    assert (result["killed"], result["survived"]) == (["search_special_chars_break"], ["search_ignored"])
    assert result["verdict"] == "weak" and result["kill_rate"] == 0.5  # "all users visible" is also what an ignored filter shows


@pytest.mark.slow
def test_narrowing_first_and_then_typing_an_at_sign_kills_both_search_mutants(tmp_path):
    test_file = write_test(tmp_path, "narrow_then_at_sign", "REQ-USERS-04", NARROW_THEN_AT_SIGN)

    result = run_mutation_check(test_file, "REQ-USERS-04")

    assert result["healthy_passed"] is True
    assert sorted(result["killed"]) == ["search_ignored", "search_special_chars_break"] and result["survived"] == []
    assert result["verdict"] == "strong"


@pytest.mark.slow
@pytest.mark.parametrize("test_id, verdict", [
    ("search_users_by_email_fragment", "strong"),  # "bob@" has a special character
    ("search_users_by_name_filters_table", "weak"),  # only plain words: the new mutant survives
    ("search_users_clear_restores_rows", "weak"),
])  # fmt: skip
def test_the_existing_search_plans_still_pass_on_the_healthy_app(tmp_path, test_id, verdict):
    result = run_mutation_check(transpiled_plan(tmp_path, test_id), "REQ-USERS-04")

    assert result["healthy_passed"] is True
    assert "search_ignored" in result["killed"]
    assert result["verdict"] == verdict, result["warnings"]


# --- every pytest subprocess gets its own basetemp ---------------------------------------------


def _record_commands(module, monkeypatch) -> list[list[str]]:
    """Replace subprocess.run in a module by a recorder that answers "all passed"."""
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return commands


def _basetemp(command: list[str]) -> str:
    return command[command.index("--basetemp") + 1]


def test_parallel_mutation_runs_never_share_a_basetemp(tmp_path, monkeypatch):
    commands = _record_commands(mutation_check, monkeypatch)
    for mutant in (None, "search_ignored", "search_special_chars_break"):
        mutation_check._run_pytest(tmp_path / "test_x.py", mutant, tmp_path)

    basetemps = [_basetemp(command) for command in commands]
    assert len(set(basetemps)) == 3  # one per run: pytest empties its basetemp at start-up
    assert all(Path(path).parent == tmp_path for path in basetemps)  # inside the run's scratch folder, removed with it


def test_the_healing_agents_pytest_run_has_its_own_basetemp_too(monkeypatch):
    from agents import healing_agent

    commands = _record_commands(healing_agent, monkeypatch)
    plan = json.loads((PROJECT / "plans" / "account_menu_profile.json").read_text(encoding="utf-8"))
    healing_agent.run_plans({plan["test_id"]: plan}, env={}, capture=False)

    (command,) = commands
    assert Path(_basetemp(command)).name == "tmp" and Path(_basetemp(command)).parent.name.startswith(healing_agent.SCRATCH_PREFIX)


def test_pytest_ini_uses_a_project_local_basetemp_that_git_ignores():
    ini = (PROJECT / "pytest.ini").read_text(encoding="utf-8")
    assert "--basetemp=.pytest_tmp" in ini
    assert ".pytest_tmp/" in (PROJECT / ".gitignore").read_text(encoding="utf-8").splitlines()
