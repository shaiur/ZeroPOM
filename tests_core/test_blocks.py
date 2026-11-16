"""Integration tests: the blocks beat each trap of the real demo app.

One test per trap, plus API -> UI state passing. No sleeps: blocks wait on their own.
"""

import pytest
from playwright.sync_api import expect

from blocks import api_blocks, check_blocks, macro_blocks, ui_blocks
from demo_app.server import VALID_PASSWORD, VALID_USERNAME

NEW_USER = {"name": "Noa Peretz", "email": "noa@example.com"}


@pytest.mark.ui
def test_trap1_overlay_is_dismissed_before_clicking(app_page):
    expect(app_page.get_by_role("dialog", name="We use cookies")).to_be_visible()

    ui_blocks.smart_fill(app_page, "Username", VALID_USERNAME)
    ui_blocks.smart_fill(app_page, "Password", VALID_PASSWORD)
    ui_blocks.smart_click(app_page, "Log in")

    ui_blocks.expect_visible(app_page, "Welcome, admin")
    ui_blocks.expect_not_visible(app_page, "We use cookies")


@pytest.mark.ui
def test_trap2_identical_buttons_need_within(logged_in_page, api):
    with pytest.raises(LookupError, match="within") as error:
        ui_blocks.smart_click(logged_in_page, "Add to cart")
    assert "4 elements match" in str(error.value)
    ui_blocks.expect_visible(logged_in_page, "Cart (0)")

    macro_blocks.add_product_to_cart(logged_in_page, "Wireless Mouse")

    ui_blocks.expect_visible(logged_in_page, "Cart (1)")
    items = api_blocks.get_cart(api)["items"]
    check_blocks.equal([item["name"] for item in items], ["Wireless Mouse"])


@pytest.mark.ui
def test_trap3_async_table_row_action(logged_in_page):
    # The table is still loading here (500-1000 ms); the block has to wait for the row itself.
    ui_blocks.click_in_table_row(logged_in_page, "Bob Levi", "Delete")

    ui_blocks.expect_table_row(logged_in_page, "Bob Levi", present=False)
    ui_blocks.expect_table_row(logged_in_page, "Alice Cohen")


@pytest.mark.ui
def test_trap4_hover_menu(logged_in_page, monkeypatch):
    # Before hovering, the menu item cannot be clicked (short timeout: we expect the failure).
    with monkeypatch.context() as patch:
        patch.setattr(ui_blocks, "DEFAULT_TIMEOUT_MS", 500)
        with pytest.raises(LookupError, match="hover"):
            ui_blocks.smart_click(logged_in_page, "Profile", role="link")
    assert "#profile" not in logged_in_page.url

    ui_blocks.hover(logged_in_page, "Account")
    ui_blocks.smart_click(logged_in_page, "Profile", role="link")

    ui_blocks.expect_url(logged_in_page, "#profile")
    assert logged_in_page.url.endswith("#profile")
    with pytest.raises(AssertionError, match="it does not contain '#settings'"):
        ui_blocks.expect_url(logged_in_page, "#settings", timeout_ms=300)


@pytest.mark.ui
def test_trap5_disabled_button_and_toast(logged_in_page, monkeypatch):
    expect(logged_in_page.get_by_role("button", name="Create")).to_be_disabled()
    toasts = []
    real_expect_toast = ui_blocks.expect_toast

    def recording_expect_toast(page, text):
        real_expect_toast(page, text)  # raises unless the toast really showed up
        toasts.append(text)

    monkeypatch.setattr(ui_blocks, "expect_toast", recording_expect_toast)

    user_id = macro_blocks.create_user_via_ui(logged_in_page, NEW_USER["name"], NEW_USER["email"], "editor")

    check_blocks.matches(user_id, r"^U-\d+$")
    check_blocks.equal(toasts, ["User created"])
    ui_blocks.expect_table_row(logged_in_page, NEW_USER["name"])
    check_blocks.equal(ui_blocks.read_table_cell(logged_in_page, NEW_USER["name"], "Role"), "editor")


@pytest.mark.ui
def test_trap5_button_that_stays_disabled_is_reported(logged_in_page, monkeypatch):
    monkeypatch.setattr(ui_blocks, "DEFAULT_TIMEOUT_MS", 500)
    with pytest.raises(TimeoutError, match="stayed disabled"):
        ui_blocks.smart_click(logged_in_page, "Create")


@pytest.mark.ui
def test_trap6_exact_label_match(app_page):
    # The trap: a substring label match finds both "Name" and "Username".
    assert app_page.get_by_label("Name").count() == 2
    with pytest.raises(LookupError, match="2 elements match"):
        ui_blocks.smart_fill(app_page, "Name", "Dana", exact=False)

    ui_blocks.smart_fill(app_page, "Name", "Dana")

    expect(app_page.get_by_label("Name", exact=True)).to_have_value("Dana")
    expect(app_page.get_by_label("Username")).to_have_value("")


@pytest.mark.ui
def test_api_to_ui_state_passing(logged_in_page, api):
    user_id = api_blocks.create_user(api, NEW_USER["name"], NEW_USER["email"])

    ui_blocks.open_page(logged_in_page, "/")
    shown_id = ui_blocks.read_table_cell(logged_in_page, row_text=NEW_USER["name"], column="ID")

    check_blocks.equal(shown_id, user_id)


@pytest.mark.api
def test_api_cart_resolves_product_by_name(api):
    api_blocks.add_to_cart(api, "Wireless Mouse", 2)

    items = api_blocks.get_cart(api)["items"]
    check_blocks.equal(len(items), 1)
    check_blocks.equal(items[0]["name"], "Wireless Mouse")
    check_blocks.equal(items[0]["quantity"], 2)


@pytest.mark.api
def test_api_failure_names_method_path_status_and_body(api):
    with pytest.raises(AssertionError) as error:
        api_blocks.get_user(api, "U-9999")

    assert str(error.value) == (
        "api.get_user(user_id='U-9999'): GET /api/users/U-9999 returned 404: " '{"detail":"User not found"}'
    )


@pytest.mark.ui
def test_smart_click_falls_back_to_visible_text_for_the_default_role(logged_in_page):
    ui_blocks.hover(logged_in_page, "Account")
    ui_blocks.smart_click(logged_in_page, "Settings")  # a link, not a button

    assert logged_in_page.url.endswith("#settings")


def test_check_field_equals_reads_dict_fields():
    user = {"id": "U-1001", "name": "Alice Cohen", "role": "admin"}

    check_blocks.field_equals(user, "role", "admin")

    with pytest.raises(AssertionError) as wrong_value:
        check_blocks.field_equals(user, "role", "viewer")
    assert str(wrong_value.value).endswith("field 'role': expected 'viewer' but got 'admin'")
    with pytest.raises(LookupError) as missing_key:
        check_blocks.field_equals(user, "email", "alice@example.com")
    assert str(missing_key.value).endswith("no field 'email'; available fields: id, name, role")
    with pytest.raises(ValueError, match="cannot read field 'role' from a str"):
        check_blocks.field_equals("U-1001", "role", "admin")


# --- Block paths the demo app cannot reach: small synthetic pages ------------------

# A Save button that reports through a status element, under a full-page overlay.
COVERED_PAGE = """
<button type="button" onclick="document.querySelector('output').textContent = 'Saved'">Save</button>
<output></output>
<div %s style="position: fixed; inset: 0; background: rgba(0, 0, 0, 0.3)">
  <button type="button" style="position: absolute; bottom: 0; right: 0"
          onclick="this.parentElement.remove()">%s</button>
</div>
"""

FORM_PAGE = """
<form onsubmit="event.preventDefault(); document.querySelector('output').textContent = 'Searched: ' + this.q.value">
  <label>Search <input name="q" value="wire"></label>
</form>
<output></output>
"""

# The overlay only appears once the mouse starts moving, i.e. during the first click attempt.
SHOW_OVERLAY_ON_FIRST_MOUSE_MOVE = """
<script>
  document.addEventListener("mousemove", () => { document.querySelector("div").hidden = false; }, { once: true });
</script>
"""


@pytest.mark.ui
def test_overlay_without_a_known_dismiss_button_is_reported(page, monkeypatch):
    monkeypatch.setattr(ui_blocks, "DEFAULT_TIMEOUT_MS", 800)
    page.set_content(COVERED_PAGE % ("", "Continue"))

    with pytest.raises(TimeoutError, match="another element covers it and offers no dismiss button"):
        ui_blocks.smart_click(page, "Save")

    expect(page.get_by_role("status")).to_have_text("")
    expect(page.get_by_role("button", name="Continue")).to_be_visible()


@pytest.mark.ui
def test_force_click_reaches_a_target_under_an_overlay(page):
    page.set_content(COVERED_PAGE % ("", "Continue"))

    ui_blocks.smart_click(page, "Save", force=True)

    ui_blocks.expect_toast(page, "Saved")
    expect(page.get_by_role("button", name="Continue")).to_be_visible()  # overlay untouched


@pytest.mark.ui
def test_overlay_that_appears_during_the_click_is_dismissed_on_retry(page, monkeypatch):
    monkeypatch.setattr(ui_blocks, "DEFAULT_TIMEOUT_MS", 1500)
    page.set_content(COVERED_PAGE % ("hidden", "Close") + SHOW_OVERLAY_ON_FIRST_MOUSE_MOVE)
    dismissals = []
    real_dismiss_cover = ui_blocks._dismiss_cover

    def recording_dismiss_cover(page, target):
        dismissals.append(real_dismiss_cover(page, target))
        return dismissals[-1]

    monkeypatch.setattr(ui_blocks, "_dismiss_cover", recording_dismiss_cover)

    ui_blocks.smart_click(page, "Save")

    ui_blocks.expect_toast(page, "Saved")
    # Nothing to dismiss before the first attempt; dismissed only after that attempt failed.
    assert dismissals == [False, True]


@pytest.mark.ui
def test_smart_fill_press_enter_submits_the_form(page):
    page.set_content(FORM_PAGE)

    ui_blocks.smart_fill(page, "Search", "mouse", press_enter=True)

    ui_blocks.expect_toast(page, "Searched: mouse")


@pytest.mark.ui
def test_smart_fill_without_clear_first_appends(page):
    page.set_content(FORM_PAGE)

    ui_blocks.smart_fill(page, "Search", "less", clear_first=False)

    expect(page.get_by_label("Search")).to_have_value("wireless")
    expect(page.get_by_role("status")).to_have_text("")  # no Enter, so nothing was submitted


@pytest.mark.api
def test_api_clear_cart_empties_the_cart(api):
    api_blocks.add_to_cart(api, "Wireless Mouse", 2)
    api_blocks.add_to_cart(api, "USB-C Hub")

    cleared = api_blocks.clear_cart(api)

    check_blocks.equal(cleared, {"items": [], "total": 0})
    check_blocks.equal(api_blocks.get_cart(api)["items"], [])
