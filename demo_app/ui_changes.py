"""UI-change registry: intentional, legitimate UI changes the demo app can switch on.

A UI change is not a bug (that is what demo_app/mutants.py is for): the product changed on purpose,
and the tests that still look for the old text must be healed (agents/healing_agent.py).
Kept separate from the mutants so the mutation check never mistakes one for the other.

Gated by the same env ZEROPOM_ALLOW_MUTATIONS=1 as the mutants. One change is active per run via
env ZEROPOM_UI_CHANGE=<name> (the test harness switches it on after every reset); /api/reset clears it.
The frontend (static/app.html) applies the active change when the page loads.
"""

UI_CHANGE_ENV = "ZEROPOM_UI_CHANGE"

UI_CHANGES = {
    "search_label_renamed": {
        # Used directly in plan steps: ui.smart_fill(label="Search users") in the three REQ-USERS-04 plans.
        "description": 'the "Search users" label above the users table reads "Filter users"',
        "level": "plan",
    },
    "create_button_renamed": {
        # Used only inside macro.create_user_via_ui (ui.smart_click(text="Create")): a macro-level locator.
        "description": 'the "Create" button of the create-user form reads "Add user"',
        "level": "macro",
    },
}
