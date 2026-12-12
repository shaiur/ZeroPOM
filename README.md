**English** | [עברית](README.he.md)

# ZeroPOM: AI-native test automation

<p align="center">
  <img src="docs/architecture_en.png" width="640" alt="ZeroPOM architecture: the complete flow">
</p>

ZeroPOM is a test-automation framework built around an AI that **never writes test code**. It writes **test plans as JSON**. A Pydantic schema enforces the shape of every plan, a deterministic transpiler turns each plan into a flat pytest + Playwright test, and a human approves everything that matters: every new plan, every skill update, every fix to a failing test.

**The AI proposes, the code enforces, a human decides.**

> **POC: built to prove an architecture, not to be a production product.**
> The system under test (`demo_app/`) is a small demo store, built on purpose to contain real automation traps. Section 11 lists what this does and does not prove.

## Contents

1. [Why](#1-why)
2. [How it works](#2-how-it-works)
3. [Quick start (Windows)](#3-quick-start-windows)
4. [Key concepts](#4-key-concepts)
5. [Commands](#5-commands)
6. [A 10-minute demo path](#6-a-10-minute-demo-path)
7. [Real AI mode (OpenRouter)](#7-real-ai-mode-openrouter)
8. [Design decisions and trade-offs](#8-design-decisions-and-trade-offs)
9. [Scaling the catalog](#9-scaling-the-catalog)
10. [Project layout](#10-project-layout)
11. [Limitations and honesty](#11-limitations-and-honesty)
12. [Troubleshooting](#12-troubleshooting)

## 1. Why

The Page Object Model (POM) exists to help humans maintain test code. When an AI writes and maintains the tests, the same design turns into a liability:

- **Context bloat.** To write one test, the AI has to read layers of page objects and base classes. The context grows, answers get worse, cost goes up.
- **Blast radius.** A change to a shared page object touches dozens of tests. A wrong AI fix breaks many tests at once, and the diff doesn't show it.
- **Free-form code can't be verified mechanically.** AI-written Python can do anything: add a `sleep`, bypass a check, use a brittle selector. You can't prove automatically that it is "safe".
- **Silent false positives.** A test that clicks "Delete" and only checks that a "Deleted" toast appeared passes even when nothing was deleted. An AI produces these easily, and nobody notices.

The design principles that follow:

- **Flat, WET tests instead of a POM.** Every test is a flat sequence of block calls. Duplication is cheap; hidden context is expensive.
- **Constraints in code, not in prompts.** What is forbidden is blocked by the Pydantic schema, the transpiler's guard and the patch policy. Nobody asks the AI nicely.
- **JSON is the single source of truth.** The generated `.py` files are throw-away build output in `.zeropom_cache/`. They are not in git, and no agent reads or edits them.
- **A bounded context budget.** Every part of every LLM input is cut to a hard limit in code, with an overall cap of 16,000 characters (`MAX_INPUT_CHARS` in `agents/llm.py`).
- **AI proposes, code enforces, a human decides.** Nothing enters `plans/` without human approval.

## 2. How it works

The journey of one requirement, and the module behind each stage:

1. **PRD** → `prd/zeropom_demo_prd.md`. The generator reads one requirement at a time (up to 4,000 characters). Module: `agents/generator_agent.py`.
2. **STD** (test design document) → the LLM writes test cases per requirement into `std/REQ-*.md`. Module: `agents/generator_agent.py`.
3. **Optional human edit of the STD.** `--std-only` stops after the STD; you edit it; `--from-std` generates plans from your edited file and never overwrites it.
4. **JSON plan** → for each test case the LLM writes a plan, guided by `skills/generator_skill.md` and the action catalog (`engine/catalog.py`).
5. **Schema, with retry** → `engine/schema.py` validates the plan. Errors are phrased as fix instructions and sent back to the LLM, up to 2 retries; after that the plan is auto-rejected (`auto_rejected`).
6. **Mutation Check** → `engine/mutation_check.py` runs the plan's test against the healthy app and against deliberately broken versions of it (see [Mutation Check](#mutation-check)). A test that fails on the healthy app is auto-rejected (`fails_on_healthy`). A test that kills no known mutant (`no_known_mutant_killed`) is **not** rejected: it goes to a human with a warning.
7. **Review Gate** → `agents/review_gate.py`. A human approves, edits or rejects (with a reason). Every decision is appended to `feedback/feedback.jsonl`. The preview shows only the STD case the plan was written for.
8. **`plans/`** → only approved plans. This is the source of truth, and what goes into git.
9. **Cache built at pytest start** → the `pytest_sessionstart` hook in `conftest.py` calls `engine/transpiler.py`, which wipes and rebuilds `.zeropom_cache/` from `plans/`, with a source map next to each test. One invalid plan stops the whole session.
10. **Smart blocks** → each test requests fixtures from `conftest.py` and calls functions in `blocks/` (`ui_blocks`, `api_blocks`, `check_blocks`, `macro_blocks`). The demo app (`demo_app/server.py`) starts automatically inside the session.
11. **Allure** → `blocks/telemetry.py` wraps every block in an Allure step with its arguments (passwords and tokens are masked). Results go to `allure-results/`.
12. **Controlled self-healing** → on failure, `engine/failure_capture.py` stores a structured failure record, and `agents/healing_agent.py` classifies it, proposes a patch to the JSON, validates it, and asks a human `y/n`.

Outside the direct flow sits the **learning loop**: feedback records are collected, `agents/reflection_agent.py` proposes a new skill version, a human approves the diff, and `agents/metrics.py` measures the change.

## 3. Quick start (Windows)

Verified on Windows 11, Python 3.14.2, PowerShell. Not verified on other systems.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
```

Quick run (skips the tests marked `slow`):

```powershell
python -m pytest -m "not slow"
```

Full run:

```powershell
python -m pytest
```

| Run | Expected result | Time |
|---|---|---|
| Quick (`-m "not slow"`) | `494 passed, 24 deselected` | 105 s and 157 s in two runs |
| Full | `518 passed` | about 610 s (10 min 10 s) |

Measured on **2026-12-12** on the author's machine, which was slower than during earlier measurements; times depend on hardware and load. The Hebrew README's older numbers (469 passed in 51 s, 486 passed in 192 s) predate the extra `slow` tests.

Notes:

- 17 of the tests are generated from `plans/` (one per plan). The rest are tests of the framework itself in `tests_core/`. The 24 `slow` tests are the ones that start many browser processes (mostly the real mutation check).
- `--basetemp=.pytest_tmp` is set in `pytest.ini`, so pytest's temp folder lives inside the project (see [Troubleshooting](#12-troubleshooting)).
- Results are written to `allure-results/`. Viewing an Allure report needs the Allure CLI, which is not in `requirements.txt` and which I did not install or test.
- Always run tools as `python -m ...`. `pytest.exe` is blocked on the author's machine.

## 4. Key concepts

### JSON plans

A plan is data, not code. This is a real plan, `plans/api_user_visible_in_table.json`:

```json
{
  "test_id": "api_user_visible_in_table",
  "requirement_id": "REQ-USERS-01",
  "title": "A user created via the API appears in the users table",
  "start": "logged_in",
  "steps": [
    {
      "step_id": "s1",
      "action": "api.create_user",
      "args": { "name": "Dana Levi", "email": "dana.levi@example.com" },
      "save_as": "user_id"
    },
    {
      "step_id": "s2",
      "action": "ui.open_page",
      "args": { "path": "/" }
    },
    {
      "step_id": "s3",
      "action": "ui.read_table_cell",
      "args": { "row_text": "Dana Levi", "column": "ID" },
      "save_as": "shown_id"
    },
    {
      "step_id": "s4",
      "action": "check.equal",
      "args": { "actual": { "var": "shown_id" }, "expected": { "var": "user_id" } }
    }
  ]
}
```

- **`step_id`** (`s1`, `s2`, ...) ties a failure, a diff and the source map together.
- **`action`** is a name from the catalog, as `namespace.function`. An unknown name is rejected with a suggestion ("did you mean ...").
- **`args`** are the block's arguments: plain values only (string, number, boolean, `null`), and **no selectors** (CSS, XPath, ...). Elements are located by visible text, label and accessible name.
- **`save_as`** stores the step's return value in a variable. Allowed only on actions that return a value (marked `-> value` in the catalog).
- **`{"var": "..."}`** refers to a variable saved by an **earlier** step. It must be the whole argument value: no templating, no string concatenation.
- **`start`** is where the test begins. `logged_in` (default): the user is already logged in and cookies are accepted. `anonymous`: the login page with the cookie banner.

The schema also requires at least one assertion (`ui.expect_*` or `check.*`) and allows at most 40 steps.

### The catalog and smart blocks

The blocks are split into 4 namespaces, **26 actions** in total (as of 2026-12-12):

| Namespace | Actions | Role |
|---|---|---|
| `ui` | 12 | Atomic browser actions and assertions (`smart_click`, `smart_fill`, `expect_visible`, ...) |
| `api` | 7 | API calls (`create_user`, `get_cart`, `clear_cart`, ...) |
| `check` | 4 | Comparisons (`equal`, `contains`, `matches`, `field_equals`) |
| `macro` | 3 | Business flows built from atomic blocks (`login_via_ui`, ...). One level only: a macro never calls another macro |

The catalog is built automatically from the blocks' signatures, and it is exactly the text the LLM receives:

```powershell
python -c "from engine.catalog import catalog_text; print(catalog_text())"
```

A **smart block** handles the common UI traps itself, so the AI doesn't need to know about them. The demo app contains six such traps, each marked with a comment in `demo_app/static/app.html`:

1. **A cookie banner that blocks clicks.** `ui.smart_click` detects that an overlay intercepts the click, finds a known close button inside it (`Accept`, `OK`, `Close`, ...), clicks it, and retries once.
2. **Identical "Add to cart" buttons (strict mode).** When more than one element matches, the block fails with an actionable message (`pass within=<text next to the one you want>`) instead of clicking the first one.
3. **An asynchronous table with unordered rows and icon buttons.** `ui.click_in_table_row` and `ui.read_table_cell` work by row text. `ui.expect_table_row` with `present: false` additionally requires **another data row** in the same snapshot: an empty table that is still loading does not count as "the row disappeared".
4. **A hover-only menu.** `ui.hover`, then `ui.smart_click` on the menu item.
5. **A "Create" button disabled until fields are filled.** `ui.smart_fill` fills by label, so the button state follows naturally.
6. **A transient toast.** `ui.expect_toast` waits for a status message containing the text.

### Transpiler, cache and source map

The transpiler is deterministic: the same plan always yields exactly the same code (no AI, no timestamps, no randomness). User values enter the code only through `repr()`, and an AST guard rejects any output that is not a call to a block. This is what the plan above becomes (`.zeropom_cache/test_api_user_visible_in_table.py`):

```python
# AUTO-GENERATED BY ZEROPOM. DO NOT EDIT THIS FILE. CHANGES WILL BE OVERWRITTEN.
# Source plan: plans/api_user_visible_in_table.json
import allure
import pytest

from blocks import api_blocks, check_blocks, ui_blocks


@pytest.mark.generated
@pytest.mark.requirement('REQ-USERS-01')
@allure.title('A user created via the API appears in the users table')
def test_api_user_visible_in_table(logged_in_page, api):
    # s1: api.create_user
    user_id = api_blocks.create_user(api, name='Dana Levi', email='dana.levi@example.com')
    # s2: ui.open_page
    ui_blocks.open_page(logged_in_page, path='/')
    # s3: ui.read_table_cell
    shown_id = ui_blocks.read_table_cell(logged_in_page, row_text='Dana Levi', column='ID')
    # s4: check.equal
    check_blocks.equal(actual=shown_id, expected=user_id)
```

- **The cache is ephemeral.** `.zeropom_cache/` is git-ignored and rebuilt from `plans/` at the start of every pytest session. An invalid plan stops the session with an error naming the file and the offending lines; no plan is silently skipped.
- **The source map.** Next to each test, the transpiler writes `test_<id>.map.json`, mapping a line in the generated file to a `step_id` and action. That is how a failure is traced to a plan step without anyone reading the `.py`:

```json
{
  "test_id": "api_user_visible_in_table",
  "source_plan": "plans/api_user_visible_in_table.json",
  "lines": {
    "14": { "step_id": "s1", "action": "api.create_user" },
    "16": { "step_id": "s2", "action": "ui.open_page" }
  }
}
```

(The real file has all four steps; this is shortened.)

### Mutation Check

The question: *would this test notice if the feature behind its requirement were broken?* The test runs once against the healthy app and once per **relevant mutant**: a deliberate bug in `demo_app/mutants.py` that lists the test's requirement ID (for example `delete_user_noop` for deleting a user). There are 9 mutants, and each is declared only for requirements it really breaks: usually **1 or 2 mutants per requirement**, and `REQ-NAV-01` has none.

A mutant is **killed** when the test fails against it, and **survives** when the test still passes.

| Verdict | Meaning | What happens |
|---|---|---|
| `strong` | All relevant mutants were killed | Fine |
| `weak` | Some survived | Goes to human review with a warning |
| `no_known_mutant_killed` | No known mutant was killed | **Goes to human review** with a prominent warning (below) |
| `fails_on_healthy` | Fails on the healthy app too | Auto-rejected |
| `not_measurable` | No mutant exists for this requirement | Excluded from the kill rate |

**`no_known_mutant_killed` does not mean "worthless test".** The verdict is relative to the mutants we planted; the test may guard a risk none of them simulates. A real example: the STD case "searching `@` shows all users" guards against a search that breaks on special characters, but back then the only mutant for `REQ-USERS-04` was `search_ignored` (the filter does nothing), and "all users are shown" is also what an ignored filter shows. So the generator stages such a test in `candidates/` together with its verdict, and only `fails_on_healthy` is auto-rejected. In the Review Gate the preview opens with:

```text
WARNING: this test kills none of the known mutants for REQ-USERS-04. Approve only if it guards a different risk; say which in the note.
```

Approving or editing such a plan **requires a note** saying which other risk it guards (no note: the gate asks again; with `--decisions` the decision fails). The feedback record stores the verdict. Old records that say `empty_test` are read as `no_known_mutant_killed` on load; the append-only log is never rewritten.

The `search_special_chars_break` mutant (`REQ-USERS-04`) was added for exactly this case: a search term containing a character that is not a letter or digit (`@`, `.`, `-`) shows **zero rows**, as if the filter crashed. A test that types only `@` and expects three rows kills it, but not `search_ignored` (`weak`, 1 of 2). A test that first narrows to `Alice` and then types `@` kills both (`strong`).

For every survivor, a **survivor warning** is printed, for example: `Survived cart_total_wrong: this test would still pass if the cart total was off by 1.00.` These are findings about our own suite and are reported in `reports/mutation_report.md`, not hidden.

Result of the full run over all 17 plans (measured 2026-12-12, about 190 s): **16 of 18 mutants killed (89%)**, with 12 tests `strong`, 2 `weak` and 3 `not_measurable`. The two `weak` tests are `search_users_by_name_filters_table` and `search_users_clear_restores_rows`: they type only ordinary words, so `search_special_chars_break` survives them. See [`reports/mutation_report.md`](reports/mutation_report.md), and [Limitations](#11-limitations-and-honesty) for what the number means.

### The human feedback loop

The goal: the generator makes fewer mistakes as people correct it, without training a model.

- **Feedback records.** Every human review decision, every auto-rejection and every healing outcome becomes one line in `feedback/feedback.jsonl` (append-only): the generated plan, the approved plan (if edited), a diff, a category from a closed list (`wrong_block`, `missing_assertion`, `wrong_locator`, ...), a note, the skill version, and the mutation verdict.
- **Reflection.** `agents/reflection_agent.py` reads the records of the current skill version, builds a bounded summary (up to 6,000 characters), and the LLM proposes the next version of the skill. A proposal that exceeds the caps (150 lines, 8,000 characters, 5 examples) gets one retry, then stops. A human sees a diff and approves (`y/n`); only then is the old version moved to `skills/history/` and the new one written.
- **Skill versions.** `skills/generator_skill.md` is current (`skill_version: 2`); earlier versions are in `skills/history/`. Every feedback record stores the version that produced the plan.
- **Catalog gaps.** When the AI tried an action that doesn't exist (say `macro.clear_cart`), that is not a skill problem but an **engineering task**: a block is missing. Such gaps are found without an LLM, written to `reports/catalog_gaps.md`, and not sent to the skill update. The current report has one gap (`clear_cart`), closed by `api.clear_cart`.
- **Metrics.** `agents/metrics.py` computes per skill version: plans reviewed, first-pass approval (approved without edits), edited steps, rejections and kill rate. Output: `reports/metrics.md`.
- **Preference data.** When a plan is edited, the record keeps both `generated_plan` and `approved_plan`: a preference pair that could feed RLHF or DPO later. The project itself trains nothing.

### Controlled self-healing

When a test from `plans/` fails, `agents/healing_agent.py` tries to fix **only the plan (JSON)**, through a chain of checks, and a human decides at the end.

1. **Failure capture.** With `ZEROPOM_CAPTURE_FAILURES=<dir>` set, `conftest.py` stores a structured record per failure: the step (`step_id`, via the `.map.json`), its action, the error, the locators in use, and a size-bounded ARIA snapshot of the page.
2. **Pre-checks, no LLM.** A failure outside a plan step (setup, fixture, teardown) is `not_healable`. A test that passes when re-run is `flaky`. Neither gets a patch.
3. **Classification.** The LLM classifies the failure as `ui_change` (the UI changed, the test is stale), `product_bug` (the app is broken and the test is right), `locator_in_macro` (the stale locator lives inside a macro), or `unknown`. Only `ui_change` may be patched.
4. **Patch policy (pure code, runs before anything is executed).** A patch can **never**: add, remove or reorder steps; change plan metadata (`test_id`, `requirement_id`, `start`, ...); change any `check.*` step; flip `present` in `ui.expect_table_row`; swap an assertion's action; set `force: true`. Changing an argument of a `ui.expect_*` step is allowed but flagged `ASSERTION CHANGE`. A rejected patch is recorded as `unsafe_patch` (auto-rejected, no human asked).
5. **Validation before the `y/n`.** The schema passes, the guard passes, **the patched test passes** under the conditions where it failed, and its mutation verdict is **no worse** than the original's on the healthy app. A patch that merely calms the test down is caught here.
6. **Human approval.** The human sees the diff, any assertion changes and the validation results, and answers `UI changed. Approve fix? (y/n)`. Approval writes **only** `plans/<test_id>.json`.
7. **Reports and tasks.** A `product_bug` produces a bug report (`<test_id>_bug_report.md`) and leaves the plan untouched. A `locator_in_macro` produces an engineer task (`<test_id>_engineer_task.md`): one fix in the macro heals every test that uses it. Example: [`demo/healing_run/reports/healing/delete_user_confirmation_bug_report.md`](demo/healing_run/reports/healing/delete_user_confirmation_bug_report.md).

Every healing outcome is also logged to the feedback file (`"source": "healing"`).

## 5. Commands

All commands start with `python -m`, with the venv active. Every agent command below runs with `ZEROPOM_LLM=mock` (the default in `.env`). Every agent prints the backend line first, to stdout.

`<dir>` stands for a scratch folder. Always point the generator at scratch folders in mock mode, so you don't mix demo output into the real `std/`, `plans/` and `feedback/`.

| Command | What it does | When to use it |
|---|---|---|
| `python -m engine.transpiler --check` | Verifies every plan in `plans/` validates, transpiles and passes the guard, writing nothing. Ends with `All plans valid: 17 plan(s)` | After editing a plan by hand, and in any CI |
| `python -m engine.transpiler` | Rebuilds `.zeropom_cache/` without running tests | To look at the generated code without running pytest |
| `python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --candidates <dir>\candidates --plans <dir>\plans --feedback <dir>\feedback.jsonl` | PRD → STD → candidate plans, with a mutation check. `--skip-mutation` skips the check | Generating plans for a requirement |
| `... agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --std-only` | Writes only the STD files and stops: no plans, candidates, mutation check or feedback. Prints a hint for the next step. Cannot be combined with `--from-std` | When you want to review and edit the STD before plans are generated |
| `... agents.generator_agent ... --std-dir <dir>\std --candidates <dir>\candidates --plans <dir>\plans --feedback <dir>\feedback.jsonl --from-std` | Skips STD generation, reads the existing (human-edited) STD, and generates plans through the normal flow. A missing file, or one over 4,000 characters, fails with a clear message. The file is never overwritten | After `--std-only` and your edit |
| `python -m agents.review_gate` | Interactive review of the candidates: `[a]pprove / [e]dit / [r]eject / [s]kip / [q]uit` | After the generator staged candidates |
| `python -m agents.review_gate --decisions demo\review_decisions_v1.json` | Applies a decisions file (a list of `{test_id, decision, category, note}`) without asking | Demos and tests. **Non-interactive** |
| `python -m agents.reflection_agent --reject` | Shows the diff between the current skill and the proposal, writes nothing. `--approve` applies it; with neither flag it asks `y/n`. Always writes `catalog_gaps.md` to `--reports` | When there is enough feedback and you want to see what the next skill could be |
| `python -m agents.metrics` | Computes learning metrics per skill version and writes `reports/metrics.md` (`--out` changes the target) | After a review round |
| `python -m engine.mutation_check --only delete_user_from_table --report <path>` | Mutation check for the chosen tests (no `--only`: all of them), with a Markdown report at `--report` (default `reports/mutation_report.md`) | To check the strength of existing tests |
| `python -m agents.healing_agent --only <test_id> --plans <dir> --feedback <file> --reports <dir>` | Runs tests, finds failures, proposes and validates a patch, asks `y/n`. `--approve` or `--reject` skip the question | When a test fails after a change in the app |
| `python -m demo.run_round2` | Scripted demo of a second learning round: reflection, generation, review, metrics (about 40 s) | To show the learning loop. Writes to `demo/_runs/round2/` (git-ignored). `--update-committed` refreshes `demo/round2/` and `reports/metrics.md` |
| `python -m demo.run_healing_demo` | Scripted demo of 3 healing scenarios (about 4.5 minutes) | To show controlled healing. Writes to `demo/_runs/healing/` (git-ignored). `--update-committed` refreshes `demo/healing_run/` and `reports/healing_demo.md` |

The three-step flow, with human review of the STD before plans exist:

```powershell
python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --std-only
# edit <dir>\std\REQ-USERS-04.md (up to 4,000 characters)
python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --candidates <dir>\candidates --plans <dir>\plans --feedback <dir>\feedback.jsonl --from-std
```

Notes:

- The demos force `mock` themselves, even if `.env` says otherwise, and start from a clean copy of their output. By default they write only to `demo/_runs/<demo>/` (git-ignored) and print where the output and report are, so `git status` stays clean. `--update-committed` deliberately refreshes the copies tracked in git.
- Running the mock generator again on folders that already contain the same plan id fails with a message pointing to the fix: use fresh scratch folders (`--plans <tmp> --candidates <tmp>`).
- The demo app has two switches, set before `python -m pytest` or `agents.healing_agent`: `ZEROPOM_UI_CHANGE` (a deliberate UI change, e.g. `search_label_renamed`) and `ZEROPOM_MUTANT` (a deliberate bug, e.g. `delete_user_noop`). Example:

```powershell
$env:ZEROPOM_UI_CHANGE = "search_label_renamed"
python -m agents.healing_agent --only search_users_by_email_fragment --plans <dir>\plans --feedback <dir>\fb.jsonl --reports <dir>\reports --approve
Remove-Item Env:ZEROPOM_UI_CHANGE
```

## 6. A 10-minute demo path

The two longest commands (steps 6 and 7) can be skipped by opening the committed reports instead.

**1. The traps.** Embedded in the demo page and marked by comments:

```powershell
Select-String -Path demo_app\static\app.html -Pattern "trap"
```

**2. The catalog.** What the AI is allowed to do:

```powershell
python -c "from engine.catalog import catalog_text; print(catalog_text())"
```

**3. The schema rejects an invalid plan.** A plan with an unknown action and a CSS selector:

```powershell
python -c "from engine.schema import plan_errors; print(*plan_errors({'test_id': 'bad', 'requirement_id': 'REQ-X-01', 'title': 't', 'steps': [{'step_id': 's1', 'action': 'ui.click_button', 'args': {'text': 'Log in'}}, {'step_id': 's2', 'action': 'ui.smart_click', 'args': {'text': '#login-btn'}}]}), sep=chr(10))"
```

Output:

```text
steps[s1].action: unknown action 'ui.click_button'; did you mean ui.click_in_table_row or ui.smart_click or ui.expect_toast? Use only actions from the catalog
steps[s2].args.text: looks like a CSS selector; use the visible text or accessible name of the element
```

These messages are exactly what goes back to the LLM on a retry.

**4. A JSON plan next to the generated test.**

```powershell
python -m engine.transpiler
Get-Content plans\api_user_visible_in_table.json
Get-Content .zeropom_cache\test_api_user_visible_in_table.py
```

**5. The mutation report.** Open [`reports/mutation_report.md`](reports/mutation_report.md). For a live run on two tests (about 30 s), writing the report to a temp file rather than the committed one:

```powershell
python -m engine.mutation_check --only delete_user_from_table cart_totals_ui_and_api --report $env:TEMP\mutation_report.md
```

**6. The learning loop.** The diff between skill v1 and v2, then the second round (about 40 s):

```powershell
git diff --no-index skills\history\generator_skill_v1.md skills\generator_skill.md
python -m demo.run_round2
```

Then open `demo\_runs\round2\reports\catalog_gaps.md` and `demo\_runs\round2\reports\metrics.md` (the demo prints the paths). They are outside git, so `git status` stays clean. The committed copies are [`reports/catalog_gaps.md`](reports/catalog_gaps.md) and [`reports/metrics.md`](reports/metrics.md). `git diff` exits with 1 when there are differences; that is normal.

**7. The healing demo** (3 scenarios, about 4.5 minutes):

```powershell
python -m demo.run_healing_demo
```

Open `demo\_runs\healing\healing_demo.md` (the demo prints the path; the committed copy is [`reports/healing_demo.md`](reports/healing_demo.md)). The three scenarios: (1) a legitimate UI change (a field label changed): 3 patches approved and the re-run is green; (2) a product bug: 2 bug reports, and the plans are unchanged (same hash); (3) a "sneaky" patch that flips `present: false` to `true`: blocked by the patch policy before a human is even asked.

## 7. Real AI mode (OpenRouter)

**Configuration.** The `.env` file (git-ignored) holds:

```text
ZEROPOM_LLM=mock
ZEROPOM_LLM_MODEL=<an OpenRouter model name, e.g. anthropic/claude-sonnet-5.5>
OPENROUTER_API_KEY=<your key>
```

`.env` stays on `mock`, so an accidental run never reaches an external service. Switch to the real backend **in the current terminal only**:

```powershell
$env:ZEROPOM_LLM = "openrouter"
```

and run **only into scratch folders**, so real output doesn't mix into the project's `std/`, `plans/` and `feedback/`:

```powershell
python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --candidates <dir>\candidates --plans <dir>\plans --feedback <dir>\feedback.jsonl
```

When done, return to `mock`: close the terminal, or `Remove-Item Env:ZEROPOM_LLM`. (A terminal environment variable overrides `.env`.)

**The backend banner.** Every agent prints it to stdout first, so a run can't hide which LLM it used:

```text
LLM backend: mock
LLM backend: openrouter (model anthropic/claude-sonnet-5.5)
```

(The second line is output measured with `ZEROPOM_LLM=openrouter` and the model from the author's `.env`. Only the model name is shown.)

**Key safety.**

- The key is **never printed or logged**: it is used only in the `Authorization` header, and it is masked in error messages (tested with a fake key).
- `.env` is in `.gitignore`.
- Don't paste keys into chats, issues or commits.
- LLM input is capped at 16,000 characters, and the check runs before any network call.

**A verified real run.** On 2026-11-18 the author ran the generator against OpenRouter with `anthropic/claude-sonnet-5.5` on `REQ-USERS-04`, into scratch folders. Output:

```text
LLM backend: openrouter (model anthropic/claude-sonnet-5.5)
REQ-USERS-04  staged 4  auto-rejected 0  retries 0
  mutation check  users_search_by_name_shows_only_match: strong
  mutation check  users_search_by_email_part_shows_only_match: strong
  mutation check  users_search_clear_shows_all_accounts: strong
  mutation check  users_search_case_insensitive_live_update: strong
```

The real model added a fourth test case (live, case-insensitive search) beyond the mock's three.

**The honest line:** this is **one run on one requirement**. It shows the pipeline works end to end with a real LLM; it does **not** measure average quality. The overall approval rate for plans from a real model has not been measured. (The run predates the `search_special_chars_break` mutant; it was not repeated.) OpenRouter mode is also covered by unit tests with mocked HTTP (`tests_core/test_agents.py`: request shape, 401/402/429/5xx errors, network failure, malformed response, key masking).

## 8. Design decisions and trade-offs

| Decision | Why | What we gave up |
|---|---|---|
| **JSON, not code** | A schema-validated JSON can be checked mechanically: you can prove a plan contains no selector, `sleep` or arbitrary code. Free-form code can't be | Flexibility: what is not in the catalog can't be expressed; you add a block |
| **Generated code, not interpreting JSON at run time** | A normal pytest test gets pytest and Playwright tooling for free: debugging, traces, Allure, and a stack trace pointing at a real line | An extra translation layer to maintain (the transpiler and source map) |
| **The generated code is ephemeral bytecode, not tests in git** | One source of truth: the JSON. No hand-edited code, no drift between plan and code. The golden test in `tests_core/test_transpiler.py` guards that the deterministic output doesn't change unintentionally | You can't read or diff test code in a PR, only the JSON. You have to run the transpiler to see code |
| **A feedback loop, not RL** | RL on tests invites reward hacking: the agent learns to produce passing tests, not testing tests. With feedback, a human is the only signal. Preference pairs (`generated_plan` vs `approved_plan`) are kept for future RLHF or DPO | Slow learning, bounded by human time. No automatic optimization |
| **Per-requirement Mutation Check** | A test is checked only against bugs that break its own requirement, so a survivor is a real finding, not noise. It also saves time: every mutant costs a pytest run | Narrow coverage: about 1 to 2 mutants per requirement, and a requirement with no mutant can't be measured |
| **A human approves everything** | New plan, skill update, every fix: whoever influences what counts as "green" can't be the AI | Speed and scale: the workflow depends on human time |
| **A bounded context budget** | Every part of an LLM input is cut in code (requirement 4,000, STD 4,000, skill 8,000, reflection summary 6,000, 16,000 for the whole input). Cost and size are predictable, and a small context keeps the model sharper | Information is sometimes cut. A very long requirement has to be split |
| **Flat WET tests, not POM** | Smaller blast radius and context. A test has everything it needs | Duplication: the same sequence of steps repeats across plans |
| **Macros are one level deep** | Prevents deep call chains that bring back the POM problem. Enforced by a test | Less reuse |
| **Mock by default** | Everything runs offline, deterministically and for free. No accidental calls to an external service | The demos prove a mechanism, not a model's quality |
| **Patch policy in code, validation before the `y/n`** | A fix can't weaken the test, even if the LLM is "convinced" it should | Limited healing: only argument changes in existing steps. No adding or deleting steps |
| **No selectors** | Locating by visible text and accessible name: tests survive DOM changes and check what the user sees | An inaccessible app (no labels or accessible names) can't be tested this way |
| **Catalog Slicing planned; Enum DSL with `getattr` routing rejected** | The catalog is capped and within budget (26 actions); slicing would scale it without changing the schema. The Enum DSL (`action` × `target` × `condition`) was rejected: valid combinations are sparse (hallucination just moves from names to combinations), enums can't express blocks with parameters (table rows, API, macros, `field_equals`), routing is already an O(1) dict lookup, and `getattr` on an AI-built string is a security risk | Slicing is not built yet (YAGNI): it will have to be when the catalog exceeds its budget |

## 9. Scaling the catalog

**Today.** 26 actions, and the whole catalog fits the prompt budget. A test enforces **fewer than 50 actions** and **at most 4,000 characters**.

**Planned: Catalog Slicing (tool retrieval).** *Not built*, because it isn't needed yet (YAGNI). The idea:

- The generator receives only a **relevant slice** of the catalog: first by the requirement's domain / namespace tags, then by similarity between the requirement text and the block descriptions (top-k), plus a **fixed core**: `ui.open_page`, `ui.smart_click`, `ui.smart_fill`, `ui.expect_visible` and `check.*`.
- The schema keeps validating against the **full registry**, not the slice.
- The 4,000-character cap applies to the **slice**.
- An "unknown action" triggers one retry with a wider slice.
- Catalog-gap reports distinguish "missing from the catalog" from "was not in the slice".
- **The trigger to build it:** the catalog budget test failing.

**Considered and rejected: an Enum DSL** (`action` × `target` × `condition`, routed with `getattr`). The reasons are in the table above.

## 10. Project layout

```text
ZeroPOM/
├── README.md, README.he.md
├── requirements.txt, pytest.ini, conftest.py
├── .env                       [git-ignored]
├── prd/                       zeropom_demo_prd.md
├── std/                       REQ-*.md
├── plans/                     <test_id>.json  (the source of truth)
├── skills/                    generator_skill.md, history/
├── feedback/                  feedback.jsonl
├── engine/                    catalog, schema, transpiler, mutation_check, failure_capture
├── agents/                    llm, generator_agent, review_gate, reflection_agent, metrics,
│                              healing_agent, mock_responses/
├── blocks/                    ui_blocks, api_blocks, check_blocks, macro_blocks, telemetry
├── demo_app/                  server.py, mutants.py, ui_changes.py, static/app.html
├── demo/                      run_round2.py, run_healing_demo.py, committed demo output
├── tests_core/                tests of the framework itself
├── reports/                   catalog_gaps.md, healing_demo.md, metrics.md, mutation_report.md
├── docs/                      architecture_en.png, architecture_he.png
│
├── .zeropom_cache/            [generated, git-ignored] tests + source maps, rebuilt every session
├── candidates/                [generated, git-ignored] plans awaiting review
├── allure-results/, test-results/   [generated, git-ignored]
├── .pytest_tmp/               [generated, git-ignored] pytest basetemp
├── .mutation_*/, .healing_*/  [scratch, git-ignored, removed after each run]
└── .venv/                     [git-ignored]
```

`conftest.py` holds the project's only fixtures (server, browser, app state, `api`), builds the cache at session start, and captures failures. `pytest.ini` defines the markers (`slow`, `generated`, ...) and `addopts`: Chromium, screenshots and traces on failure, Allure, and `--basetemp=.pytest_tmp`.

## 11. Limitations and honesty

- **Learning is scripted in mock mode.** The "learning" in the second round replays fixed files in `agents/mock_responses/`. It proves the mechanism works end to end (reflection, diff, new version, generation, review, metrics), **not** that the system learns. In that round, first-pass approval went from 83% (v1) to 67% (v2); that is not a conclusion, because v2 was measured on 3 plans.
- **The kill rate is relative to the planted mutants.** It rests on **1 or 2 mutants per requirement**. 100% would mean "caught the one bug we asked about", not "covers every bug". The current figure is 16 of 18 (89%), over 14 measurable tests; three tests (`REQ-NAV-01`) are not measurable because they have no mutant.
- **Small samples.** In `reports/metrics.md`, v1 is based on 12 reviewed plans and v2 on 3. No trend can be drawn.
- **Mutants live in the app's code.** That's fine for a demo, but it means the app ships with its own bugs behind a switch (`ZEROPOM_ALLOW_MUTATIONS=1`). For a real product, use fault injection at the network layer (Playwright's `page.route`) instead, leaving the application code untouched.
- **One open flaky test.** During development, an intermittent setup error appeared in an unrelated test (the app reset). The proximate cause: a new connection to the in-process uvicorn was cut by Windows (`WinError 10054/10053`), about 1 in 2,500 requests (measured over 5,000 consecutive calls). **Status: worked around, not root-caused.** `post_json` in `conftest.py` retries up to 3 times, only on such a disconnect; other errors fail immediately. Why the disconnect happens at all was not fully investigated.
- **Real mode.** OpenRouter mode was verified in **one** run against the real service (2026-11-18, `anthropic/claude-sonnet-5.5`, `REQ-USERS-04`: 4 tests, all `strong`). This shows the pipeline works, **not** average quality (see section 7).
- **Windows-only verification.** Everything was tested and measured on **Windows 11 only** (Python 3.14.2, Playwright 1.65.2, Chromium). Not tested on Linux or macOS, not in CI, not in other browsers.
- **The app under test** is a small demo store built for this project, with known traps. It is no evidence about real systems.
- **Allure.** The Allure CLI was not installed here, so rendering a report was not tested (only writing `allure-results/`).

## 12. Troubleshooting

| Problem | Fix |
|---|---|
| `pytest.exe` is blocked (Application Control) | Always run `python -m pytest` (and every other tool as `python -m ...`) |
| `ModuleNotFoundError: No module named 'allure'` (or `pydantic`, `fastapi`) | The venv isn't active in this terminal: `.\.venv\Scripts\Activate.ps1`, then `pip install -r requirements.txt` |
| An agent suddenly calls OpenRouter | Check the backend line at the top of the output (`LLM backend: ...`) and `ZEROPOM_LLM` in `.env` (should be `mock`). A terminal environment variable overrides `.env`: `Remove-Item Env:ZEROPOM_LLM` |
| The full run is slow | `python -m pytest -m "not slow"`. The `slow` tests start many browser processes |
| The mock generator collides on a second run (`FAILED REQ-...: plan id ... already exists in ...`) | The plan id already exists in `--plans` or `--candidates`, and the mock has no retry answer for that. Use fresh scratch folders (`--std-dir`, `--candidates`, `--plans`, `--feedback`) |
| Chromium is missing | `python -m playwright install chromium` |
| `PermissionError: [WinError 5] Access is denied: '...\pytest-of-<user>\pytest-current'` at the end of an otherwise green run (non-zero exit code) | pytest's cleanup of numbered folders in the Windows temp directory failed to delete the `pytest-current` link. `pytest.ini` sets `--basetemp=.pytest_tmp` (git-ignored), so pytest creates no numbered folders and no link. The sub-pytest processes of the mutation check and healing each get their own basetemp inside their scratch folder so they don't delete each other's files |
| An invalid plan: `no test is run until they are fixed` | The pytest hook prints the file and the offending lines. Fix the JSON, then check with `python -m engine.transpiler --check` |
