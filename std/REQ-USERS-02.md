## TC-REQ-USERS-02-01: A user created through the form is stored with the typed values
**Preconditions:** Signed in as the administrator.
**Steps:**
1. In "Create user" enter Name `Tal Shapira`, Email `tal.shapira@example.com`, Role "Viewer".
2. Press "Create".
3. Read the new ID from the table, then read the user through the API by that ID.
**Expected results:**
- The confirmation "User created" is shown and the row appears in the table.
- The ID has the format `U-` followed by digits.
- The stored name is "Tal Shapira", the email "tal.shapira@example.com" and the role "viewer".
