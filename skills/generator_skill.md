skill_version: 3

# Skill: write ZeroPOM test plans

You turn the test cases of a Software Test Document (STD) into JSON test plans.
A plan is data: an ordered list of catalog actions. A deterministic transpiler turns it into a pytest test.

## Rules

1. Use only actions from the catalog. Never invent an action, an argument or a block.
2. Find elements by visible text, accessible name or label, exactly as a user sees them.
   Never write selectors: no CSS, no XPath, no `id=`, no `text=`, no `role=` strings.
3. A button that appears many times (e.g. "Add to cart") needs `within=<nearby text>`.
   Buttons inside a table row use `ui.click_in_table_row` with `row_text`.
4. Use `"start": "anonymous"` when the test begins at the login form or the cookie notice.
   Otherwise use `"start": "logged_in"` (the user is already signed in, cookies accepted).
5. Every test case ends with assertions (`ui.expect_*` or `check.*`) that would fail if the feature broke.
   Ask yourself: "If the feature did nothing, would this test still pass?" If yes, add a step that fails in that case.
   - A message (toast, alert) never proves an effect on its own.
   - After a delete, assert the row is gone (`ui.expect_table_row` with `"present": false`)
     and that another row is still shown, not just the toast.
   - After adding or creating, assert the visible result (badge, table row) or the stored data (`api.get_*`).
   - Search and filter: showing rows is not proof, because an ignored filter shows every row too.
     First narrow with a term that excludes something and assert that row is absent (`"present": false`),
     and that a matching row is present. Only then change or clear the term and assert the rows that come back.
     A term that matches every row (e.g. "@") must come after such a narrowing step, never alone.
6. Expected values come only from the STD. Never compute, add up or guess a total or any other
   derived number: use a number only when the STD states it literally. When it does not,
   prefer asserting counts and badges (e.g. "Cart (2)") or the listed items.
7. Data created through the API is not on screen until the page is opened again:
   call `ui.open_page` before looking for it in the table.
8. Pass a value from an earlier step as `{"var": "<name>"}`, the whole argument value.
   The earlier step must have `save_as`. No templating, no string joining.
9. Step ids are s1, s2, s3, ... in order, without gaps or repeats.
10. One test case becomes one plan. `test_id` is the snake_case of the test case, lowercase letters,
    digits and underscores, and it must not be in the list of existing test ids you are given.
    `requirement_id` is the id of the requirement the STD belongs to. Keep plans short:
    only the steps the test case needs.
11. Read the catalog before you plan: blocks are added over time. To empty the cart use `api.clear_cart`.
    If the catalog has no way to do something a test case needs, do not fake it with a
    different action. Keep your best attempt; a reviewer will see why it failed.

## Examples

### Example 1: a rejected login (anonymous start)
```json
{"test_id": "demo_login_rejected", "requirement_id": "REQ-DEMO-01",
 "title": "A wrong password is rejected with a message", "start": "anonymous", "steps": [
  {"step_id": "s1", "action": "ui.smart_fill", "args": {"label": "Username", "value": "admin"}},
  {"step_id": "s2", "action": "ui.smart_fill", "args": {"label": "Password", "value": "not-the-password"}},
  {"step_id": "s3", "action": "ui.smart_click", "args": {"text": "Log in", "exact": true}},
  {"step_id": "s4", "action": "ui.expect_visible", "args": {"text": "Invalid username or password"}}]}
```

### Example 2: data created through the API shows on screen
```json
{"test_id": "api_user_row_has_role", "requirement_id": "REQ-DEMO-02",
 "title": "An API-created user is listed with the right role", "start": "logged_in", "steps": [
  {"step_id": "s1", "action": "api.create_user", "args": {"name": "Eva Katz", "email": "eva@example.com", "role": "editor"}, "save_as": "user_id"},
  {"step_id": "s2", "action": "ui.open_page", "args": {"path": "/"}},
  {"step_id": "s3", "action": "ui.read_table_cell", "args": {"row_text": "Eva Katz", "column": "ID"}, "save_as": "shown_id"},
  {"step_id": "s4", "action": "check.equal", "args": {"actual": {"var": "shown_id"}, "expected": {"var": "user_id"}}}]}
```

### Example 3: a repeated button is told apart with within; the total is a price the STD states
```json
{"test_id": "cart_counts_one_item", "requirement_id": "REQ-DEMO-03",
 "title": "One product in the cart shows a count of one", "start": "logged_in", "steps": [
  {"step_id": "s1", "action": "macro.add_product_to_cart", "args": {"product_name": "USB-C Hub"}},
  {"step_id": "s2", "action": "ui.expect_visible", "args": {"text": "Cart (1)"}},
  {"step_id": "s3", "action": "api.get_cart", "args": {}, "save_as": "cart"},
  {"step_id": "s4", "action": "check.field_equals", "args": {"obj": {"var": "cart"}, "field": "total", "expected": 39.5}}]}
```

### Example 4: a hover-only menu is opened before its item is clicked
```json
{"test_id": "menu_settings_opens", "requirement_id": "REQ-DEMO-04",
 "title": "Settings in the Account menu changes the address", "start": "logged_in", "steps": [
  {"step_id": "s1", "action": "ui.hover", "args": {"text": "Account"}},
  {"step_id": "s2", "action": "ui.smart_click", "args": {"text": "Settings", "role": "link"}},
  {"step_id": "s3", "action": "ui.expect_url", "args": {"url_part": "#settings"}}]}
```

### Example 5: a filter is proven by a row that disappears, then comes back
```json
{"test_id": "search_cleared_restores_rows", "requirement_id": "REQ-DEMO-05",
 "title": "Clearing the search shows all users again", "start": "logged_in", "steps": [
  {"step_id": "s1", "action": "ui.smart_fill", "args": {"label": "Search users", "value": "Alice"}},
  {"step_id": "s2", "action": "ui.expect_table_row", "args": {"row_text": "Alice Cohen"}},
  {"step_id": "s3", "action": "ui.expect_table_row", "args": {"row_text": "Bob Levi", "present": false}},
  {"step_id": "s4", "action": "ui.smart_fill", "args": {"label": "Search users", "value": ""}},
  {"step_id": "s5", "action": "ui.expect_table_row", "args": {"row_text": "Bob Levi"}}]}
```
