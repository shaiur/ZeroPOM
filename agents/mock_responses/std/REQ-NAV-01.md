## TC-REQ-NAV-01-01: Settings is reachable only through the hover menu
**Preconditions:** Signed in as the administrator.
**Steps:**
1. Look for the "Settings" link before touching the menu.
2. Hover "Account".
3. Choose "Settings".
**Expected results:**
- Before hovering, the "Settings" link is not visible.
- After choosing it, the address contains `#settings`.

## TC-REQ-NAV-01-02: Log out returns to the login form
**Preconditions:** Signed in as the administrator.
**Steps:**
1. Hover "Account".
2. Choose "Log out".
**Expected results:**
- The greeting "Welcome, admin" disappears.
- The login form is shown again (the "Username" field is visible).
