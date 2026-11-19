## TC-REQ-USERS-04-01: Search by name shows only the matching user
**Preconditions:** The administrator is signed in and is on the users page. The table shows all accounts, including "Alice Cohen", "Bob Levi" and "Dana Mizrahi". The "Search users" field is empty.
**Steps:**
1. Click into the "Search users" field.
2. Type "Alice".
**Expected results:**
- Only the row for "Alice Cohen" is visible in the users table.
- The rows for "Bob Levi" and "Dana Mizrahi" are hidden.

## TC-REQ-USERS-04-02: Search by part of an email address
**Preconditions:** The administrator is signed in and is on the users page. The table shows all accounts, including "Alice Cohen", "Bob Levi" and "Dana Mizrahi". The "Search users" field is empty. Bob Levi's email address contains "bob@".
**Steps:**
1. Click into the "Search users" field.
2. Type "bob@".
**Expected results:**
- Only the row for "Bob Levi" is visible in the users table.
- The rows for "Alice Cohen" and "Dana Mizrahi" are hidden.

## TC-REQ-USERS-04-03: Search ignores upper/lower case and updates while typing
**Preconditions:** The administrator is signed in and is on the users page. The table shows all accounts, including "Alice Cohen", "Bob Levi" and "Dana Mizrahi". The "Search users" field is empty.
**Steps:**
1. Click into the "Search users" field.
2. Type "a" and observe the table without pressing any button.
3. Continue typing so the field contains "ALICE" (upper case).
**Expected results:**
- After step 2, the table has already updated to show only the rows that match "a" (name, email or role), without any additional button press.
- After step 3, only the row for "Alice Cohen" is visible, the same result as typing "Alice".
- The rows for "Bob Levi" and "Dana Mizrahi" are hidden.

## TC-REQ-USERS-04-04: Clearing the search shows all accounts again
**Preconditions:** The administrator is signed in and is on the users page. The text "Alice" has been typed into "Search users", and only the row for "Alice Cohen" is visible.
**Steps:**
1. Delete all text from the "Search users" field so it is empty.
**Expected results:**
- The "Search users" field is empty.
- The rows for "Alice Cohen", "Bob Levi" and "Dana Mizrahi" are all visible again, along with every other account.

## TC-REQ-USERS-04-05: Searching "@" after a narrow search shows all users again
**Preconditions:** The administrator is signed in and is on the users page. The "Search users" field is empty.
**Steps:**
1. Type "Alice" into "Search users".
2. Replace the text with "@".
**Expected results:**
- After step 1, only the row for "Alice Cohen" is visible; "Bob Levi" and "Dana Mizrahi" are hidden.
- After step 2, the rows for "Alice Cohen", "Bob Levi" and "Dana Mizrahi" are all visible.