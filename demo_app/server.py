"""ZeroPOM demo app: a FastAPI mock with an in-memory store.

Serves a single HTML page (static/app.html) and the JSON API that page calls.
Run manually with: python -m demo_app.server  (http://127.0.0.1:8000)
"""

import copy
import os
import secrets
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from demo_app.mutants import ALLOW_ENV, MUTANTS
from demo_app.ui_changes import UI_CHANGES

STATIC_DIR = Path(__file__).parent / "static"

VALID_USERNAME = "admin"
VALID_PASSWORD = "admin123"

SEED_USERS = [
    {"id": "U-1001", "name": "Alice Cohen", "email": "alice@example.com", "role": "admin"},
    {"id": "U-1002", "name": "Bob Levi", "email": "bob@example.com", "role": "editor"},
    {"id": "U-1003", "name": "Dana Mizrahi", "email": "dana@example.com", "role": "viewer"},
]

SEED_PRODUCTS = [
    {"id": "P-1", "name": "Wireless Mouse", "price": 24.99},
    {"id": "P-2", "name": "Mechanical Keyboard", "price": 89.0},
    {"id": "P-3", "name": "USB-C Hub", "price": 39.5},
    {"id": "P-4", "name": "Laptop Stand", "price": 45.0},
]

# In-memory state. reset_state() restores it to the seed data.
users: dict[str, dict] = {}
products: dict[str, dict] = {}
cart: dict[str, int] = {}  # product_id -> quantity
next_user_number = 0
active_mutant: str | None = None  # a deliberate bug for mutation testing; see demo_app/mutants.py
active_ui_change: str | None = None  # an intentional UI change for healing demos; see demo_app/ui_changes.py

# Issued tokens survive /api/reset on purpose, so a test can reset mid-test
# without losing its authenticated session.
tokens: set[str] = set()


def reset_state() -> None:
    global next_user_number, active_mutant, active_ui_change
    users.clear()
    users.update({u["id"]: copy.deepcopy(u) for u in SEED_USERS})
    products.clear()
    products.update({p["id"]: copy.deepcopy(p) for p in SEED_PRODUCTS})
    cart.clear()
    next_user_number = 1001 + len(SEED_USERS)
    active_mutant = None
    active_ui_change = None


reset_state()


class LoginRequest(BaseModel):
    username: str
    password: str


class UserCreate(BaseModel):
    name: str
    email: str
    role: str


class CartAdd(BaseModel):
    product_id: str
    quantity: int = Field(default=1, ge=1)


class MutationSwitch(BaseModel):
    mutant: str | None


class UiChangeSwitch(BaseModel):
    ui_change: str | None


def mutations_allowed() -> bool:
    return os.environ.get(ALLOW_ENV) == "1"


def mutant_is(name: str) -> bool:
    return active_mutant == name


def require_auth(authorization: str | None = Header(default=None)) -> None:
    """Reject requests without a valid 'Authorization: Bearer <token>' header."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme != "Bearer" or token not in tokens:
        raise HTTPException(status_code=401, detail="Not authenticated")


def cart_view() -> dict:
    items = [
        {
            "product_id": pid,
            "name": products[pid]["name"],
            "price": products[pid]["price"],
            "quantity": qty,
        }
        for pid, qty in cart.items()
    ]
    total = round(sum(i["price"] * i["quantity"] for i in items), 2)
    if mutant_is("cart_total_wrong"):
        total = round(total + 1.00, 2)
    return {"items": items, "total": total}


app = FastAPI(title="ZeroPOM Demo App")
auth = [Depends(require_auth)]


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "app.html")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/api/reset")
def reset() -> dict:
    reset_state()
    return {"status": "reset"}


@app.post("/api/login")
def login(body: LoginRequest) -> dict:
    if body.username != VALID_USERNAME or body.password != VALID_PASSWORD:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = secrets.token_hex(16)
    tokens.add(token)
    return {"token": token}


@app.get("/api/users", dependencies=auth)
def list_users() -> list[dict]:
    return list(users.values())


@app.post("/api/users", status_code=201, dependencies=auth)
def create_user(body: UserCreate) -> dict:
    global next_user_number
    user = {"id": f"U-{next_user_number}", **body.model_dump()}
    next_user_number += 1
    if not mutant_is("create_user_noop"):
        users[user["id"]] = user
    return user


@app.get("/api/users/{user_id}", dependencies=auth)
def get_user(user_id: str) -> dict:
    if user_id not in users:
        raise HTTPException(status_code=404, detail="User not found")
    return users[user_id]


@app.delete("/api/users/{user_id}", status_code=204, dependencies=auth)
def delete_user(user_id: str) -> Response:
    if user_id not in users:
        raise HTTPException(status_code=404, detail="User not found")
    if not mutant_is("delete_user_noop"):
        del users[user_id]
    return Response(status_code=204)


@app.get("/api/products")
def list_products() -> list[dict]:
    return list(products.values())


@app.get("/api/cart", dependencies=auth)
def get_cart() -> dict:
    return cart_view()


@app.post("/api/cart", dependencies=auth)
def add_to_cart(body: CartAdd) -> dict:
    if body.product_id not in products:
        raise HTTPException(status_code=404, detail="Product not found")
    if not mutant_is("cart_add_ignored"):
        cart[body.product_id] = cart.get(body.product_id, 0) + body.quantity
    return cart_view()


@app.delete("/api/cart", dependencies=auth)
def clear_cart() -> dict:
    if not mutant_is("cart_clear_ignored"):
        cart.clear()
    return cart_view()


# --- Mutation and UI-change switches (test-only) --------------------------------------
# The routes are registered only when ZEROPOM_ALLOW_MUTATIONS=1 at import time, and each
# request checks the variable again, so turning it off later also answers 404.


def _require_mutations_allowed() -> None:
    if not mutations_allowed():
        raise HTTPException(status_code=404, detail="Not Found")


def get_mutation() -> dict:
    _require_mutations_allowed()
    return {"mutant": active_mutant}


def set_mutation(body: MutationSwitch) -> dict:
    global active_mutant
    _require_mutations_allowed()
    if body.mutant is not None and body.mutant not in MUTANTS:
        raise HTTPException(status_code=400, detail=f"unknown mutant; known: {', '.join(MUTANTS)}")
    active_mutant = body.mutant
    return {"mutant": active_mutant}


def get_ui_change() -> dict:
    _require_mutations_allowed()
    return {"ui_change": active_ui_change}


def set_ui_change(body: UiChangeSwitch) -> dict:
    global active_ui_change
    _require_mutations_allowed()
    if body.ui_change is not None and body.ui_change not in UI_CHANGES:
        raise HTTPException(status_code=400, detail=f"unknown UI change; known: {', '.join(UI_CHANGES)}")
    active_ui_change = body.ui_change
    return {"ui_change": active_ui_change}


if mutations_allowed():
    app.add_api_route("/api/_mutation", get_mutation, methods=["GET"], include_in_schema=False)
    app.add_api_route("/api/_mutation", set_mutation, methods=["POST"], include_in_schema=False)
    app.add_api_route("/api/_ui_change", get_ui_change, methods=["GET"], include_in_schema=False)
    app.add_api_route("/api/_ui_change", set_ui_change, methods=["POST"], include_in_schema=False)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
