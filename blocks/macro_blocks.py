"""Macro blocks (namespace "macro"): business flows built from atomic blocks.

One layer only: a macro calls ui/api/check blocks, never another macro
(enforced by tests_core/test_schema.py).
"""

from playwright.sync_api import Page

from blocks import ui_blocks
from blocks.telemetry import step_logger


@step_logger
def add_product_to_cart(page: Page, product_name: str) -> None:
    """Click "Add to cart" on the product's card and confirm the toast"""
    ui_blocks.smart_click(page, "Add to cart", exact=True, within=product_name)
    ui_blocks.expect_toast(page, f"{product_name} added to cart")


@step_logger
def create_user_via_ui(page: Page, name: str, email: str, role: str) -> str:
    """Create a user through the form (role: viewer, editor or admin) and return the new ID"""
    ui_blocks.smart_fill(page, "Name", name)
    ui_blocks.smart_fill(page, "Email", email)
    ui_blocks.smart_select(page, "Role", role)
    ui_blocks.smart_click(page, "Create", exact=True)
    ui_blocks.expect_toast(page, "User created")
    return ui_blocks.read_table_cell(page, name, "ID")


@step_logger
def login_via_ui(page: Page, username: str, password: str) -> None:
    """Log in through the login form and confirm the welcome message"""
    ui_blocks.smart_fill(page, "Username", username)
    ui_blocks.smart_fill(page, "Password", password)
    ui_blocks.smart_click(page, "Log in", exact=True)
    ui_blocks.expect_visible(page, f"Welcome, {username}")
