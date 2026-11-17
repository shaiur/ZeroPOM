# Bug report: Deleting a user shows a confirmation and removes the row

Filed by the healing agent (classification `product_bug`). The test is right and the app is wrong,
so no patch was applied and the plan is unchanged.

- **Requirement:** REQ-USERS-03 (Deleting an account removes it)
- **Test:** `delete_user_confirmation` (plans/delete_user_confirmation.json)
- **Scenario:** delete_user_noop
- **Failing step:** `s3` `{"step_id": "s3", "action": "ui.expect_table_row", "args": {"row_text": "Dana Mizrahi", "present": false}}`

## Error

```text
AssertionError: ui.expect_table_row(row_text='Dana Mizrahi', present=False): a table row containing 'Dana Mizrahi' is still present after 5000 ms
```

## Evidence

> error: a table row containing 'Dana Mizrahi' is still present after 5000 ms; ARIA snapshot still lists row "Dana Mizrahi"

## Reason

The delete action reported success (the "User deleted" toast appeared) but the row for Dana Mizrahi is still in the users table. The UI is unchanged; the app does not delete the user, which breaks REQ-USERS-03.
