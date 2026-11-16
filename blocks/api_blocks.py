"""API blocks (namespace "api"): fast setup, teardown and state checks over HTTP.

Every block takes the authenticated `api` fixture (a Playwright APIRequestContext).
"""

from urllib.parse import quote

from playwright.sync_api import APIRequestContext, APIResponse

from blocks.telemetry import step_logger

DEFAULT_ROLE = "viewer"
BODY_EXCERPT_LENGTH = 200


def _call(api: APIRequestContext, method: str, path: str, data: dict | None = None) -> APIResponse:
    """Send a request; any non-2xx response is a failure that names the call."""
    response = api.fetch(path, method=method, data=data)
    if not response.ok:
        excerpt = response.text()[:BODY_EXCERPT_LENGTH]
        raise AssertionError(f"{method} {path} returned {response.status}: {excerpt}")
    return response


@step_logger
def create_user(api: APIRequestContext, name: str, email: str, role: str = DEFAULT_ROLE) -> str:
    """Create a user (role: viewer, editor or admin) and return its id"""
    return _call(api, "POST", "/api/users", {"name": name, "email": email, "role": role}).json()["id"]


@step_logger
def get_user(api: APIRequestContext, user_id: str) -> dict:
    """Return one user as a dict: id, name, email, role"""
    return _call(api, "GET", f"/api/users/{quote(str(user_id), safe='')}").json()


@step_logger
def delete_user(api: APIRequestContext, user_id: str) -> None:
    """Delete a user by id"""
    _call(api, "DELETE", f"/api/users/{quote(str(user_id), safe='')}")


@step_logger
def list_users(api: APIRequestContext) -> list:
    """Return all users as a list of dicts"""
    return _call(api, "GET", "/api/users").json()


@step_logger
def add_to_cart(api: APIRequestContext, product_name: str, quantity: int = 1) -> dict:
    """Add a product (by its name) to the cart and return the cart"""
    products = _call(api, "GET", "/api/products").json()
    product_ids = {product["name"]: product["id"] for product in products}
    if product_name not in product_ids:
        raise LookupError(f"no product named {product_name!r}; available products: {', '.join(product_ids)}")
    return _call(api, "POST", "/api/cart", {"product_id": product_ids[product_name], "quantity": quantity}).json()


@step_logger
def get_cart(api: APIRequestContext) -> dict:
    """Return the cart as a dict: items (name, price, quantity) and total"""
    return _call(api, "GET", "/api/cart").json()


@step_logger
def clear_cart(api: APIRequestContext) -> dict:
    """Empty the cart and return it (no items, total 0)"""
    return _call(api, "DELETE", "/api/cart").json()
