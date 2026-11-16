"""Infrastructure smoke tests: prove the mock app and root fixtures work."""

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.smoke

NEW_USER = {"name": "Temp User", "email": "temp@example.com", "role": "viewer"}


@pytest.mark.api
def test_api_fixture_health_and_create_user(api):
    health = api.get("/api/health")
    assert health.ok
    assert health.json() == {"status": "ok"}

    created = api.post("/api/users", data=NEW_USER)
    assert created.status == 201
    assert created.json()["id"].startswith("U-")


@pytest.mark.api
def test_api_rejects_unauthenticated_requests(playwright, base_url):
    anonymous = playwright.request.new_context(base_url=base_url)
    try:
        assert anonymous.get("/api/users").status == 401
    finally:
        anonymous.dispose()


@pytest.mark.api
def test_reset_restores_seed_data(api):
    user_id = api.post("/api/users", data=NEW_USER).json()["id"]
    assert api.get(f"/api/users/{user_id}").ok

    assert api.post("/api/reset").json() == {"status": "reset"}

    assert api.get(f"/api/users/{user_id}").status == 404
    names = [u["name"] for u in api.get("/api/users").json()]
    assert "Alice Cohen" in names and "Temp User" not in names


@pytest.mark.ui
def test_app_page_shows_cookie_overlay(app_page):
    expect(app_page.get_by_role("dialog", name="We use cookies")).to_be_visible()
    expect(app_page.get_by_role("button", name="Accept cookies")).to_be_visible()


@pytest.mark.ui
def test_logged_in_page_has_no_overlay_and_welcomes_admin(logged_in_page):
    expect(logged_in_page.get_by_role("button", name="Accept cookies")).to_be_hidden()
    expect(logged_in_page.get_by_text("Welcome, admin")).to_be_visible()


@pytest.mark.ui
def test_users_table_loads_asynchronously(logged_in_page):
    expect(logged_in_page.get_by_role("row").filter(has_text="Alice Cohen")).to_be_visible()


@pytest.mark.ui
def test_add_to_cart_buttons_trigger_strict_mode(app_page):
    expect(app_page.get_by_role("heading", name="Wireless Mouse")).to_be_visible()
    assert app_page.get_by_role("button", name="Add to cart").count() > 1
