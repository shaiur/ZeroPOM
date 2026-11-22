"""Mutant registry: deliberate bugs the demo app can switch on, to measure test strength.

Each mutant lists the requirements it breaks ("requirements": ["REQ-..."]); the mutation check
runs a test only against the mutants of the test's own requirement. A requirement no mutant breaks
cannot be measured. A mutant is listed under a requirement only if that requirement's acceptance
criteria (prd/zeropom_demo_prd.md) really fail while the bug is on.
A description completes the sentence "this test would still pass if <description>".

The switch exists only when env ZEROPOM_ALLOW_MUTATIONS=1 (see demo_app/server.py).
"""

ALLOW_ENV = "ZEROPOM_ALLOW_MUTATIONS"  # "1" turns the /api/_mutation routes on
MUTANT_ENV = "ZEROPOM_MUTANT"  # the test harness activates this mutant for every test of a run
MAX_MUTANTS = 10  # every mutant costs one pytest run per test; keep the registry small

MUTANTS = {
    "create_user_noop": {
        "requirements": ["REQ-USERS-01", "REQ-USERS-02"],
        "description": "creating a user returned an id but stored nothing",
    },
    "delete_user_noop": {
        "requirements": ["REQ-USERS-03"],
        "description": "deleting a user did nothing",
    },
    "search_ignored": {
        "requirements": ["REQ-USERS-04"],
        "description": "the user search had no effect and every row stayed visible",
    },
    "search_special_chars_break": {
        # REQ-USERS-04 criterion: a search term never breaks the table. Only terms with a character
        # other than a letter or digit (e.g. "@", ".", "-") are affected; plain words still filter.
        "requirements": ["REQ-USERS-04"],
        "description": "searching for a term with a special character such as @ showed no rows at all",
    },
    "cart_add_ignored": {
        "requirements": ["REQ-CART-01"],
        "description": "adding a product reported success but left the cart unchanged",
    },
    "cart_total_wrong": {
        # CART-02 criterion 2 expects the total of an emptied cart to be 0; the mutant makes it 1.00.
        "requirements": ["REQ-CART-01", "REQ-CART-02"],
        "description": "the cart total was off by 1.00",
    },
    "cart_clear_ignored": {
        "requirements": ["REQ-CART-02"],
        "description": "clearing the cart reported success but the cart kept its items",
    },
    "auth_error_hidden": {
        "requirements": ["REQ-AUTH-02"],
        "description": "a wrong password showed no error message",
    },
    "login_ignored": {
        "requirements": ["REQ-AUTH-01"],
        "description": "a valid login did not sign the user in",
    },
}
