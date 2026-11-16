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
