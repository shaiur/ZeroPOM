"""Mutant registry: deliberate bugs the demo app can switch on, to measure test strength.

Each mutant belongs to an area that matches the <AREA> of requirement ids 'REQ-<AREA>-NN'.
A description completes the sentence "this test would still pass if <description>".

The switch exists only when env ZEROPOM_ALLOW_MUTATIONS=1 (see demo_app/server.py).
"""

ALLOW_ENV = "ZEROPOM_ALLOW_MUTATIONS"  # "1" turns the /api/_mutation routes on
MUTANT_ENV = "ZEROPOM_MUTANT"  # the test harness activates this mutant for every test of a run

MUTANTS = {
    "create_user_noop": {
        "area": "USERS",
        "description": "creating a user returned an id but stored nothing",
    },
    "delete_user_noop": {
        "area": "USERS",
        "description": "deleting a user did nothing",
    },
    "search_ignored": {
        "area": "USERS",
        "description": "the user search had no effect and every row stayed visible",
    },
    "cart_add_ignored": {
        "area": "CART",
        "description": "adding a product reported success but left the cart unchanged",
    },
    "cart_total_wrong": {
        "area": "CART",
        "description": "the cart total was off by 1.00",
    },
    "auth_error_hidden": {
        "area": "AUTH",
        "description": "a wrong password showed no error message",
    },
}
