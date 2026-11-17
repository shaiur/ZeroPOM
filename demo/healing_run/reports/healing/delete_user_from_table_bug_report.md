# Bug report: Deleting a user from the table removes the row and confirms with a toast

Filed by the healing agent (classification `product_bug`). The test is right and the app is wrong,
so no patch was applied and the plan is unchanged.

- **Requirement:** REQ-USERS-03 (Deleting an account removes it)
- **Test:** `delete_user_from_table` (plans/delete_user_from_table.json)
- **Scenario:** delete_user_noop
- **Failing step:** `s3` `{"step_id": "s3", "action": "ui.expect_table_row", "args": {"row_text": "Bob Levi", "present": false}}`

## Error

```text
AssertionError: ui.expect_table_row(row_text='Bob Levi', present=False): a table row containing 'Bob Levi' is still present after 5000 ms
```

## Evidence

> error: a table row containing 'Bob Levi' is still present after 5000 ms; ARIA snapshot still lists row "Bob Levi"

## Reason

The delete action reported success (the "User deleted" toast appeared) but the row for Bob Levi is still in the users table. The UI is unchanged; the app does not delete the user, which breaks REQ-USERS-03.
