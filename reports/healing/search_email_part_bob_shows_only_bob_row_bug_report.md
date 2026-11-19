# Bug report: Search by part of an email address shows only the matching user

Filed by the healing agent (classification `product_bug`). The test is right and the app is wrong,
so no patch was applied and the plan is unchanged.

- **Requirement:** REQ-USERS-04 (Searching filters the users table)
- **Test:** `search_email_part_bob_shows_only_bob_row` (plans/search_email_part_bob_shows_only_bob_row.json)
- **Scenario:** search_label_renamed.search_ignored
- **Failing step:** `s3` `{"step_id": "s3", "action": "ui.expect_table_row", "args": {"row_text": "Alice Cohen", "present": false}}`

## Error

```text
AssertionError: ui.expect_table_row(row_text='Alice Cohen', present=False): a table row containing 'Alice Cohen' is still present after 5000 ms
```

## Evidence

> searchbox "Filter users": bob@ ... row "U-1001 Alice Cohen alice@example.com admin Edit Delete" still present

## Reason

The filter 'bob@' was typed correctly into the 'Filter users' searchbox, but the table still lists Alice Cohen and Dana Mizrahi, so the search filter has no effect. The labels in the plan still match the UI, so the test is right and the app misbehaves.
