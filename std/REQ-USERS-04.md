## TC-REQ-USERS-04-01: Searching by name hides the other users
**Preconditions:** Signed in as the administrator; the table lists all three users.
**Steps:**
1. Type `Alice` into "Search users".
**Expected results:**
- The row of "Alice Cohen" is displayed.
- The rows of "Bob Levi" and "Dana Mizrahi" are not displayed.

## TC-REQ-USERS-04-02: Searching by part of an email address
**Preconditions:** Signed in as the administrator; the table lists all three users.
**Steps:**
1. Type `bob@` into "Search users".
**Expected results:**
- The row of "Bob Levi" is displayed.
- The row of "Alice Cohen" is not displayed.

## TC-REQ-USERS-04-03: Clearing the search shows all users again
**Preconditions:** Signed in as the administrator.
**Steps:**
1. Type `Bob` into "Search users".
2. Clear the field.
**Expected results:**
- While searching, "Alice Cohen" is not displayed.
- After clearing, the rows of "Alice Cohen" and "Dana Mizrahi" are displayed again.
