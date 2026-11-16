## TC-REQ-AUTH-02-01: A wrong password is rejected
**Preconditions:** Not signed in.
**Steps:**
1. Enter `admin` in "Username" and `wrong-password` in "Password".
2. Press "Log in".
**Expected results:**
- The message "Invalid username or password" is shown.
- The greeting "Welcome, admin" is not displayed.

## TC-REQ-AUTH-02-02: An unknown username is rejected with the same message
**Preconditions:** Not signed in.
**Steps:**
1. Enter `nobody` in "Username" and `admin123` in "Password".
2. Press "Log in".
**Expected results:**
- The message "Invalid username or password" is shown.
