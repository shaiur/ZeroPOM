## TC-REQ-AUTH-01-01: Valid credentials sign the visitor in
**Preconditions:** Not signed in; the cookie notice is still displayed.
**Steps:**
1. Enter `admin` in "Username" and `admin123` in "Password".
2. Press "Log in".
**Expected results:**
- The greeting "Welcome, admin" is shown.
- The cookie notice "We use cookies" is gone.
- The users table lists "Alice Cohen".
- The "Log in" button is no longer displayed.
