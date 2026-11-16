## TC-REQ-USERS-01-01: An API-created editor appears in the table with its ID and role
**Preconditions:** Signed in as the administrator.
**Steps:**
1. Through the API, create the user "Yael Barak" (yael.barak@example.com, role editor) and note the returned ID.
2. Open the page.
**Expected results:**
- A row for "Yael Barak" is in the users table.
- The ID column of that row equals the ID the API returned.
- The Role column of that row shows "editor".
