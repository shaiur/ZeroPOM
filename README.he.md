[English](README.md) | **עברית**

<div dir="rtl">

# ZeroPOM: אוטומציית בדיקות AI-native

</div>

<p align="center">
  <img src="docs/architecture_he.png" width="640" alt="ארכיטקטורת ZeroPOM: הזרימה המלאה">
</p>

<div dir="rtl">

<sub>הדיאגרמה בגרסה האנגלית: [docs/architecture_en.png](docs/architecture_en.png)</sub>

## 1. ZeroPOM: מה זה

ZeroPOM הוא framework לאוטומציית בדיקות שבנוי סביב AI. ה-AI **לא כותב קוד בדיקה**: הוא כותב **תוכניות בדיקה (plans) כ-JSON**. סכמת Pydantic אוכפת את מבנה התוכנית, ה-Transpiler דטרמיניסטי ממיר כל תוכנית לטסט pytest + Playwright שטוח, ובני אדם מאשרים כל דבר שחשוב: כל תוכנית חדשה, כל עדכון של ה-skill וכל תיקון של טסט שנכשל.

התוצאה: ה-AI מציע, הקוד אוכף, והאדם מחליט.

> **POC: נבנה כדי להוכיח ארכיטקטורה, לא כמוצר production.**
> האפליקציה הנבדקת (`demo_app/`) היא חנות דמו קטנה שנבנתה במיוחד כדי להכיל מלכודות אוטומציה אמיתיות.

## 2. הבעיה שהפרויקט פותר

Page Object Model (POM) נבנה כדי לעזור לבני אדם לתחזק קוד בדיקות. כשה-AI הוא זה שכותב ומתחזק את הבדיקות, אותם עקרונות הופכים לחיסרון:

- **ניפוח הקשר (context bloat):** כדי לכתוב טסט בודד ה-AI צריך לקרוא שכבות של Page Objects ומחלקות בסיס. ה-context גדל, התשובות מתדלדלות, והעלות עולה.
- **רדיוס פגיעה (blast radius):** שינוי ב-Page Object משותף נוגע בעשרות טסטים. תיקון שגוי של AI שובר הרבה בדיקות בבת אחת, ולא רואים את זה בתוך ה-diff.
- **קוד חופשי שאי אפשר לבדוק מכנית:** קוד Python שנכתב על ידי AI יכול לעשות כל דבר: להוסיף `sleep`, לעקוף בדיקה או לגשת ל-selector שביר. אי אפשר להוכיח באופן אוטומטי שהוא "בטוח".
- **טסטים שעוברים בלי לבדוק כלום (false positives שקטים):** טסט שלוחץ על "Delete" ובודק רק שהופיעה הודעה "נמחק" עובר גם כשהמחיקה לא קרתה בפועל. AI מייצר כאלה בקלות, ואף אחד לא שם לב.

## 3. העקרונות

- **טסטים שטוחים (WET) במקום POM:** כל טסט הוא רצף שטוח של קריאות ל-blocks. כפילות זולה; הקשרים נסתרים יקרים.
- **אילוצים בקוד, לא הוראות ב-prompt:** מה שאסור, נחסם ב-Pydantic, ב-guard של ה-Transpiler ובמדיניות ה-patch, ולא מבקשים יפה מה-AI.
- **תוכנית ה-JSON היא מקור האמת היחיד:** קבצי ה-`.py` שנוצרים הם bytecode זמני ב-`.zeropom_cache/`, לא נכנסים ל-git, ואף סוכן לא קורא או עורך אותם.
- **תקציב הקשר מוגבל לכל קלט ל-LLM:** חיתוך קשיח בקוד לכל חלק בקלט, ותקרה כוללת של 16,000 תווים (`MAX_INPUT_CHARS` ב-`agents/llm.py`).
- **AI מציע, הקוד אוכף, אדם מחליט:** שום תוכנית ושום תיקון לא נכנסים ל-`plans/` בלי אישור אנושי.

## 4. איך זה עובד: הזרימה

המסע של דרישה אחת, ומה מממש כל שלב:

1. **PRD:** `prd/zeropom_demo_prd.md`. ה-generator קורא דרישה אחת בכל פעם (עד 4,000 תווים). קוד: `agents/generator_agent.py`.
2. **STD (מסמך בדיקות):** ה-LLM כותב לכל דרישה מקרי בדיקה ב-`std/REQ-*.md`. קוד: `agents/generator_agent.py`.
3. **תוכנית JSON:** לכל מקרה בדיקה ה-LLM כותב plan, עם `skills/generator_skill.md` וקטלוג הפעולות כהקשר. קוד: `agents/generator_agent.py`, `engine/catalog.py`.
4. **סכמה (+ retry):** `engine/schema.py` בודק את התוכנית. שגיאות מנוסחות כהוראות תיקון והן חוזרות ל-LLM, עד 2 ניסיונות חוזרים. אחרי זה התוכנית נדחית אוטומטית (`auto_rejected`).
5. **Mutation Check:** תוכנית תקינה עוברת ל-`engine/mutation_check.py`: האם הטסט נכשל כשהפיצ'ר שבור בכוונה? טסט שנכשל על האפליקציה התקינה נדחה אוטומטית (`fails_on_healthy`). טסט שלא תופס אף mutant מוכר (`no_known_mutant_killed`) **לא** נדחה: הוא מועבר לאדם עם אזהרה.
6. **Review Gate:** אדם מאשר, עורך או דוחה (עם סיבה). קוד: `agents/review_gate.py`. כל החלטה נכתבת ל-`feedback/feedback.jsonl`.
7. **`plans/`:** רק תוכניות שאושרו. זה מקור האמת, וזה מה שנכנס ל-git.
8. **ה-cache נבנה בתחילת pytest:** ה-hook `pytest_sessionstart` ב-`conftest.py` מפעיל את `engine/transpiler.py`, שמנקה ובונה מחדש את `.zeropom_cache/` מכל קובצי `plans/`. תוכנית פגומה עוצרת את כל הסשן.
9. **ה-blocks רצים מול האפליקציה:** כל טסט מזמין fixtures מ-`conftest.py` וקורא לפונקציות ב-`blocks/` (`ui_blocks`, `api_blocks`, `check_blocks`, `macro_blocks`). האפליקציה (`demo_app/server.py`) עולה אוטומטית בתוך הסשן.
10. **Allure:** `blocks/telemetry.py` עוטף כל block ב-step של Allure עם הארגומנטים (סיסמאות ו-tokens מוסתרים). התוצאות נכתבות ל-`allure-results/`.
11. **כשל, ואז ריפוי מבוקר:** `engine/failure_capture.py` שומר רשומת כשל מובנית, ו-`agents/healing_agent.py` מסווג, מציע patch ל-JSON, בודק אותו ומבקש `y/n` מאדם.

מחוץ לזרימה הישירה, **לולאת הלמידה:** רשומות ה-feedback נאספות, `agents/reflection_agent.py` מציע גרסה חדשה של ה-skill, אדם מאשר diff, ו-`agents/metrics.py` מודד את השיפור.

**זרימה בשלושה שלבים (סקירה אנושית של ה-STD לפני התוכניות):**

1. `--std-only`: ה-LLM כותב את ה-STD ועוצר.
2. עורכים ידנית את `std/REQ-*.md` (עד 4,000 תווים).
3. `--from-std`: התוכניות נוצרות מה-STD שנערך, והקובץ שלכם לא נדרס.

</div>

```
python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <scratch>\std --std-only
# עריכת <scratch>\std\REQ-USERS-04.md
python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <scratch>\std --candidates <scratch>\candidates --plans <scratch>\plans --feedback <scratch>\feedback.jsonl --from-std
```

<div dir="rtl">

## 5. מבנה הפרויקט

</div>

```text
ZeroPOM/
├── README.md
├── requirements.txt
├── pytest.ini
├── conftest.py
├── .env                       [git-ignored]
├── prd/                       zeropom_demo_prd.md
├── std/                       REQ-*.md
├── plans/                     <test_id>.json
├── skills/                    generator_skill.md, history/
├── feedback/                  feedback.jsonl
├── engine/
│   ├── catalog.py
│   ├── schema.py
│   ├── transpiler.py
│   ├── mutation_check.py
│   └── failure_capture.py
├── agents/
│   ├── llm.py
│   ├── generator_agent.py
│   ├── review_gate.py
│   ├── reflection_agent.py
│   ├── metrics.py
│   ├── healing_agent.py
│   └── mock_responses/
├── blocks/
│   ├── ui_blocks.py
│   ├── api_blocks.py
│   ├── check_blocks.py
│   ├── macro_blocks.py
│   └── telemetry.py
├── demo_app/
│   ├── server.py
│   ├── mutants.py
│   ├── ui_changes.py
│   └── static/app.html
├── demo/
│   ├── run_round2.py
│   ├── run_healing_demo.py
│   ├── review_decisions_v1.json, review_decisions_v2.json
│   ├── round2/
│   ├── healing_run/
│   └── _runs/                 [default demo output, git-ignored]
├── tests_core/                test_*.py
├── reports/                   catalog_gaps.md, healing_demo.md, metrics.md, mutation_report.md
├── docs/                      architecture_he.png, architecture_en.png
│
├── .zeropom_cache/            [generated, git-ignored]
├── candidates/                [generated, git-ignored]
├── allure-results/            [generated, git-ignored]
├── test-results/              [generated, git-ignored]
├── .mutation_*/               [scratch, git-ignored, removed after each run]
├── .healing_*/                [scratch, git-ignored, removed after each run]
└── .venv/                     [git-ignored]
```

<div dir="rtl">

| פריט | תפקיד |
|---|---|
| `conftest.py` | ה-fixtures היחידים של הפרויקט (שרת, דפדפן, מצב אפליקציה, `api`), בניית ה-cache בתחילת סשן, ולכידת כשלים |
| `pytest.ini` | markers (`slow`, `generated`, ...), ו-`addopts`: Chromium, צילומי מסך וטרייסים בכשל, Allure, ו-`--basetemp=.pytest_tmp` (תיקיית temp בתוך הפרויקט) |
| `prd/` | מסמך הדרישות של חנות הדמו (9 דרישות) |
| `std/` | מסמכי הבדיקות (STD) שה-generator כתב, קובץ לכל דרישה |
| `plans/` | **מקור האמת:** 17 תוכניות JSON מאושרות |
| `skills/` | ה-skill הנוכחי של ה-generator (v2) וארכיון הגרסאות הקודמות |
| `feedback/feedback.jsonl` | יומן החלטות append-only: מקור הנתונים ללמידה ולמדדים |
| `engine/catalog.py` | קטלוג הפעולות, נבנה אוטומטית מהחתימות של ה-blocks |
| `engine/schema.py` | סכמת Pydantic: מה מותר בתוכנית |
| `engine/transpiler.py` | ממיר JSON לטסט pytest שטוח, כולל guard וקובץ source map |
| `engine/mutation_check.py` | בודק אם טסט באמת מזהה באגים מכוונים |
| `engine/failure_capture.py` | רשומת כשל מובנית לכל טסט שנכשל (קלט ל-healing) |
| `agents/llm.py` | שער ה-LLM היחיד: backend של `mock` או `openrouter`, ותקציב הקשר |
| `agents/generator_agent.py` | PRD ← STD ← תוכניות JSON (מועמדים) |
| `agents/review_gate.py` | אישור, עריכה או דחייה אנושית ותיעוד ה-feedback |
| `agents/reflection_agent.py` | מציע גרסה חדשה ל-skill, ומפיק דוח פערי קטלוג |
| `agents/metrics.py` | מדדי למידה לכל גרסת skill |
| `agents/healing_agent.py` | ריפוי מבוקר של טסטים שנכשלו |
| `agents/mock_responses/` | תשובות LLM מתוסרטות למצב `mock` |
| `blocks/` | פונקציות חכמות: 26 פעולות ב-4 namespaces |
| `demo_app/` | חנות הדמו (FastAPI + דף יחיד), 9 באגים מכוונים (`mutants.py`) ושינוי UI מכוון (`ui_changes.py`) |
| `demo/` | שני דמואים מתוסרטים והפלט שלהם (`round2/`, `healing_run/`) |
| `tests_core/` | בדיקות היחידה והאינטגרציה של ה-framework עצמו |
| `reports/` | דוחות שנוצרו: mutation, פערי קטלוג, מדדים, ריפוי |
| `docs/` | תמונות הארכיטקטורה |
| `.zeropom_cache/` | **נוצר:** הטסטים שנבנו מ-`plans/`, נבנה מחדש בכל סשן |
| `candidates/` | **נוצר:** תוכניות שממתינות לאישור, ו-`rejected/` |
| `allure-results/`, `test-results/` | **נוצר:** פלט Allure, וצילומי מסך וטרייסים של טסטים שנכשלו (`test-results/` מופיע אחרי הרצה כזו) |
| `.mutation_*/`, `.healing_*/`, `.pytest_tmp/` | **נוצר:** תיקיות scratch זמניות. הראשונות נמחקות בסוף כל הרצה; `.pytest_tmp/` היא ה-basetemp של pytest (ב-`.gitignore`) |

## 6. התקנה והרצה מהירה (Windows)

נבדק על Windows 11, Python 3.14.2 (PowerShell). לא נבדק על מערכות אחרות.

</div>

יצירה והפעלה של venv:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

התקנת התלויות:

```powershell
pip install -r requirements.txt
```

התקנת דפדפן Chromium עבור Playwright:

```powershell
python -m playwright install chromium
```

הרצה מהירה:

```powershell
python -m pytest -m "not slow"
```

הרצה מלאה:

```powershell
python -m pytest
```

<div dir="rtl">

| הרצה | תוצאה צפויה | זמן |
|---|---|---|
| מהירה (`-m "not slow"`) | `469 passed, 17 deselected` | כ-51 שניות |
| מלאה | `486 passed` | כ-3 דקות ו-12 שניות (192.5 שניות) |

הנתונים נמדדו ב-**2026-11-17** על המחשב של המחבר. הזמנים תלויים בחומרה.

- בסך הכול 17 מהטסטים הם טסטים שנוצרו מ-`plans/` (אחד לכל תוכנית), והשאר הם בדיקות של ה-framework ב-`tests_core/`. ההרצה המהירה מדלגת על 17 טסטים שמסומנים `slow`: אלה שמפעילים הרבה תהליכי דפדפן (בעיקר ה-mutation check האמיתי).
- ה-hook בתחילת הסשן בונה מחדש את `.zeropom_cache/` מ-`plans/` בכל הרצה.
- התוצאות נכתבות ל-`allure-results/`. הצגת דוח Allure דורשת את ה-Allure CLI, שאינו חלק מ-`requirements.txt` ולא הותקן או נבדק בסביבה הזו.
- אם הפקודות של הסוכנים נכשלות עם `ModuleNotFoundError` (למשל `No module named 'allure'`), ה-venv לא מופעל בטרמינל הזה.

## 7. מושגי מפתח

### Plan JSON

תוכנית היא נתונים, לא קוד. זו תוכנית אמיתית מ-`plans/api_user_visible_in_table.json`:

</div>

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

<div dir="rtl">

- **`step_id`:** מזהה הצעד (`s1`, `s2`, ...). הוא הקשר בין הכשל, ה-diff וה-source map.
- **`action`:** שם פעולה מהקטלוג בלבד, בצורה `namespace.function`. שם שלא בקטלוג נדחה, עם הצעה ("did you mean ...").
- **`args`:** הארגומנטים של ה-block. ערכים פשוטים בלבד (מחרוזת, מספר, בוליאני, `null`), ובלי selectors (CSS, XPath וכו'): מאתרים אלמנטים לפי טקסט נראה, label ושם נגיש.
- **`save_as`:** שומר את הערך שהצעד החזיר במשתנה. מותר רק בפעולה שמחזירה ערך (בקטלוג מסומנת `-> value`).
- **`{"var": "..."}`:** הפניה למשתנה שנשמר בצעד **מוקדם יותר**. חייב להיות הערך השלם של הארגומנט, בלי templating וחיבור מחרוזות.
- **`start`:** מאיפה הטסט מתחיל. `logged_in` (ברירת מחדל): המשתמש כבר מחובר והעוגיות אושרו. `anonymous`: דף התחברות עם באנר העוגיות.

עוד כללים שהסכמה אוכפת: בתוכנית חייב להיות לפחות assertion אחד (`ui.expect_*` או `check.*`), ועד 40 צעדים.

### קטלוג ו-blocks

ה-blocks מחולקים ל-4 namespaces, **26 פעולות** בסך הכול (נכון ל-2026-11-17):

| Namespace | פעולות | תפקיד |
|---|---|---|
| `ui` | 12 | פעולות דפדפן אטומיות ו-assertions (`smart_click`, `smart_fill`, `expect_visible`, ...) |
| `api` | 7 | קריאות API (`create_user`, `get_cart`, `clear_cart`, ...) |
| `check` | 4 | השוואות (`equal`, `contains`, `matches`, `field_equals`) |
| `macro` | 3 | תהליכים עסקיים שבנויים מ-blocks אטומיים (`login_via_ui`, ...). שכבה אחת בלבד: macro לא קורא ל-macro אחר |

הדפסת הקטלוג (זה גם הטקסט ש-ה-LLM מקבל):

</div>

```powershell
python -c "from engine.catalog import catalog_text; print(catalog_text())"
```

<div dir="rtl">

**"Smart block"** פירושו block שמטפל בעצמו במלכודות הנפוצות, כך שה-AI לא צריך לדעת עליהן:

- **Overlays:** `ui.smart_click` מזהה כשכיסוי (כמו באנר עוגיות) חוסם את הלחיצה, מחפש בתוכו כפתור סגירה מוכר (`Accept`, `OK`, `Close`, ...) ולוחץ עליו, ואז מנסה שוב פעם אחת.
- **Strict mode:** כשיותר מאלמנט אחד תואם, ה-block נכשל עם הודעה שמסבירה מה לעשות ("pass `within=<text next to the one you want>`") במקום ללחוץ על הראשון. ככה לא לוחצים בטעות על "Add to cart" של מוצר אחר.
- **טבלאות אסינכרוניות:** `ui.expect_table_row` עם `present: false` דורש שבאותו snapshot יוצג גם **שורת נתונים אחרת**. טבלה ריקה שעדיין נטענת לא נחשבת כ"השורה נעלמה".

### Transpiler, cache ו-source map

ה-Transpiler דטרמיניסטי: אותה תוכנית תמיד מניבה בדיוק אותו קוד (בלי AI, בלי זמנים, בלי רנדומליות). ערכי המשתמש נכנסים לקוד רק דרך `repr()`, וה-guard (בדיקת AST) דוחה כל פלט שאינו קריאות ל-blocks. זה הקובץ שנוצר מהתוכנית שלמעלה (`.zeropom_cache/test_api_user_visible_in_table.py`):

</div>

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

<div dir="rtl">

- **ה-session hook:** `pytest_sessionstart` ב-`conftest.py` מנקה את `.zeropom_cache/` ובונה אותו מחדש מ-`plans/`. תוכנית פסולה עוצרת את הסשן עם שגיאה שמציינת את שם הקובץ ואת השורות הבעייתיות: אף תוכנית לא מדולגת בשקט.
- **ה-`.map.json`:** ליד כל טסט נוצר `test_<id>.map.json` שממפה מספר שורה בקובץ שנוצר ל-`step_id` ול-action. כך מזהים באיזה צעד נכשל טסט בלי לקרוא את קובץ ה-`.py` כטקסט:

</div>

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

<div dir="rtl">

(הקובץ האמיתי מכיל את כל ארבעת הצעדים. כאן קוצר לצורך הקריאות.)

### Mutation Check

השאלה: האם הטסט היה מזהה אם הפיצ'ר ששייך לדרישה שלו היה שבור? הטסט רץ פעם אחת על האפליקציה התקינה, ופעם אחת לכל **mutant רלוונטי**: באג מכוון ב-`demo_app/mutants.py` שמופיע בו מזהה הדרישה של הטסט (למשל `delete_user_noop` למחיקת משתמש). יש 9 mutants, וכל אחד מהם מוגדר לדרישות שהוא באמת שובר: לרוב **1 ל-2 mutants לדרישה**, ול-`REQ-NAV-01` אין אף אחד.

Mutant **נהרג** כשהטסט נכשל מולו, ו**שורד** כשהטסט עדיין עובר.

| Verdict | משמעות | מה קורה |
|---|---|---|
| `strong` | כל ה-mutants הרלוונטיים נהרגו | תקין |
| `weak` | חלקם שרדו | מועבר לבדיקה אנושית עם אזהרה |
| `no_known_mutant_killed` | אף mutant מוכר לא נהרג | **מועבר לבדיקה אנושית** עם אזהרה בולטת (ראו למטה) |
| `fails_on_healthy` | נכשל גם על האפליקציה התקינה | נדחה אוטומטית |
| `not_measurable` | אין mutant לדרישה הזו | לא נחשב בשיעור ההריגה |

**`no_known_mutant_killed` אינו "טסט חסר ערך".** ה-verdict יחסי ל-mutants שנטענו, ולא הוכחה שהטסט מיותר: הוא יכול לשמור על סיכון שאף mutant לא מדמה. דוגמה אמיתית: מקרה STD "חיפוש `@` מציג את כל המשתמשים" שומר על סיכון של חיפוש שנשבר בתווים מיוחדים, אבל ה-mutant היחיד ל-`REQ-USERS-04` היה אז `search_ignored` (החיפוש לא מסנן), ו"כל המשתמשים מוצגים" הוא גם מה שפילטר שהתעלמו ממנו מציג. לכן ה-generator מכניס טסט כזה ל-`candidates/` יחד עם תוצאת הבדיקה (כמו `weak`), ורק `fails_on_healthy` נדחה אוטומטית. ב-Review Gate ה-preview פותח באזהרה:

```text
WARNING: this test kills none of the known mutants for REQ-USERS-04. Approve only if it guards a different risk; say which in the note.
```

אישור (או עריכה) של תוכנית כזו **מחייב הערה** שאומרת איזה סיכון אחר היא שומרת עליו (ללא הערה: מבקשים שוב, ובמצב `--decisions` ההחלטה נכשלת), ורשומת ה-feedback שומרת את ה-verdict. רשומות ישנות שכתובות בהן `empty_test` נקראות כ-`no_known_mutant_killed` בעת הטעינה; היומן עצמו (append-only) לא נכתב מחדש. ה-preview מציג רק את מקרה ה-STD של התוכנית (לפי `test_case_id`), ואת כל ה-STD של הדרישה כשאין `test_case_id` או שהוא לא נמצא.

ה-mutant `search_special_chars_break` (`REQ-USERS-04`) נוסף בדיוק בשביל המקרה הזה: חיפוש עם תו שאינו אות או ספרה (`@`, `.`, `-`) מציג **אפס שורות**, כאילו הפילטר קרס. טסט שמקליד רק `@` וצופה בשלוש השורות הורג אותו אבל לא את `search_ignored` (`weak`, 1 מתוך 2); טסט שמצמצם קודם (`Alice`) ורק אחר כך מקליד `@` הורג את שניהם (`strong`).

על כל mutant ששרד מודפסת **אזהרת ניצול**, בנוסח: `Survived cart_total_wrong: this test would still pass if the cart total was off by 1.00.` האזהרות הן ממצאים על חבילת הבדיקות שלנו, ומדווחות ב-`reports/mutation_report.md`, לא מוסתרות.

הריצה על כל 17 התוכניות (נמדד ב-2026-11-22, אחרי הוספת `search_special_chars_break`): **16 מתוך 18 הריגות (89%)**, 12 טסטים `strong`, 2 `weak` ו-3 `not_measurable`, כ-170 שניות. שני ה-`weak` הם תוכניות החיפוש `search_users_by_name_filters_table` ו-`search_users_clear_restores_rows`: הן מקלידות רק מילים רגילות, ולכן `search_special_chars_break` שורד אצלן. (לפני ה-mutant החדש: 15 מתוך 15, כולן `strong`.) התוצאה זהה לדוח המצורף ב-[`reports/mutation_report.md`](reports/mutation_report.md). על משמעות המספר ראו את סעיף 12.

### Human Feedback Loop

המטרה: שה-generator יטעה פחות ככל שהאנשים מתקנים אותו, בלי לאמן מודל.

- **רשומות feedback:** כל החלטה בבדיקה אנושית, כל דחייה אוטומטית וכל טיפול ב-healing הופכים לשורה ב-`feedback/feedback.jsonl` (append-only). בכל שורה: התוכנית שנוצרה, התוכנית שאושרה (אם נערכה), diff, קטגוריה מרשימה סגורה (`wrong_block`, `missing_assertion`, `wrong_locator`, ...), הערה, גרסת ה-skill ותוצאת ה-mutation check.
- **Reflection agent:** `agents/reflection_agent.py` קורא את הרשומות של גרסת ה-skill הנוכחית, בונה מהן סיכום מוגבל (עד 6,000 תווים), וה-LLM מציע את הגרסה הבאה של ה-skill. הצעה שחורגת מהתקרות (150 שורות, 8,000 תווים, 5 דוגמאות) מקבלת retry אחד, ואז נעצרת. אדם רואה diff ומאשר (`y/n`); רק אז הגרסה הישנה עוברת ל-`skills/history/` והחדשה נכתבת.
- **פערי קטלוג (catalog gaps) לעומת עדכוני skill:** כשה-AI ניסה פעולה שלא קיימת (למשל `macro.clear_cart`), זו לא בעיה של ה-skill אלא **משימת הנדסה**: חסר block. פערים כאלה מזוהים בלי LLM, נכתבים ל-`reports/catalog_gaps.md`, ולא נשלחים לעדכון ה-skill. הדוח הנוכחי: פער אחד (`clear_cart`), נסגר על ידי `api.clear_cart`.
- **גרסאות skill:** `skills/generator_skill.md` הוא הנוכחי (`skill_version: 2`), והקודמים ב-`skills/history/`. כל רשומת feedback שומרת באיזו גרסה נוצרה.
- **מדדים:** `agents/metrics.py` מחשב לכל גרסה את מספר התוכניות שנבדקו, אחוז האישור בלי עריכה (first-pass approval), מספר צעדים שנערכו, דחיות ושיעור ההריגה. הפלט ב-`reports/metrics.md`.
- **נתוני העדפה:** כשתוכנית נערכת, הרשומה שומרת גם את `generated_plan` וגם את `approved_plan`. זהו זוג העדפה (preference pair) שאפשר בעתיד להשתמש בו ל-RLHF או DPO. בפרויקט עצמו אין אימון מודל.

### Controlled Self-Healing

כשטסט מ-`plans/` נכשל, `agents/healing_agent.py` מנסה לתקן **רק את התוכנית (JSON)**, בשרשרת של בדיקות, ובסוף האדם מחליט.

1. **לכידת כשל:** כשמוגדר `ZEROPOM_CAPTURE_FAILURES=<dir>`, `conftest.py` שומר רשומה מובנית לכל כשל: הצעד (`step_id` דרך ה-`.map.json`), ה-action, השגיאה, ה-locators שהיו בשימוש, ו-ARIA snapshot של הדף (בגודל מוגבל).
2. **Pre-checks, בלי LLM:** כשל מחוץ לצעד של תוכנית (setup, fixture, teardown) מסווג `not_healable`. טסט שעובר כשמריצים אותו שוב סווג `flaky`. בשני המקרים אין patch.
3. **סיווג:** ה-LLM מסווג ל-`ui_change` (ה-UI השתנה והטסט מיושן), `product_bug` (האפליקציה שבורה והטסט צודק), `locator_in_macro` (ה-locator המיושן נמצא בתוך macro), או `unknown`. רק ל-`ui_change` מותר patch.
4. **מדיניות ה-patch (קוד טהור, רצה לפני שמריצים משהו).** ה-patch **לעולם לא** יכול: להוסיף, להסיר או לסדר מחדש צעדים; לשנות metadata של התוכנית (`test_id`, `requirement_id`, `start`, ...); לשנות כל צעד `check.*`; להפוך את `present` ב-`ui.expect_table_row`; להחליף action של assertion; להגדיר `force: true`. שינוי בארגומנט של `ui.expect_*` מותר, אך מסומן ב-`ASSERTION CHANGE`. מה שנפסל נרשם כ-`unsafe_patch` (דחייה אוטומטית, בלי שאלה לאדם).
5. **Validation לפני ה-`y/n`:** הסכמה תקינה, ה-guard עובר, **הטסט המתוקן עובר** בתנאים שבהם נכשל, וגם ה-mutation verdict שלו **לא גרוע** מזה של התוכנית המקורית על האפליקציה התקינה. ככה לא מקבלים patch שפשוט "מרגיע" את הטסט.
6. **אישור אנושי:** האדם רואה את ה-diff, את השינויים ב-assertions ואת תוצאות הבדיקות, וענה `UI changed. Approve fix? (y/n)`. אישור כותב **רק** את `plans/<test_id>.json`.
7. **דוחות ומשימות:** `product_bug` מייצר דוח באג (`<test_id>_bug_report.md`) בלי שינוי בתוכנית, ו-`locator_in_macro` מייצר משימה למהנדס (`<test_id>_engineer_task.md`): תיקון אחד ב-macro מרפא את כל הטסטים שמשתמשים בו. דוגמה: [`demo/healing_run/reports/healing/delete_user_confirmation_bug_report.md`](demo/healing_run/reports/healing/delete_user_confirmation_bug_report.md).

כל טיפול נרשם גם ל-feedback (עם `"source": "healing"`).

## איך הקטלוג גדל

**היום.** 26 פעולות, והקטלוג המלא נכנס בתקציב ההקשר של ה-prompt. בדיקה אוכפת שיהיו **פחות מ-50 פעולות** ו-**לכל היותר 4,000 תווים**.

**מסלול ההרחבה המתוכנן: Catalog Slicing (tool retrieval).** *לא ממומש*, כי עוד אין בו צורך (YAGNI). הרעיון:

- ה-Generator מקבל רק **פרוסה רלוונטית** של הקטלוג: קודם לפי תחום הדרישה / תגיות namespace, ואחר כך לפי דמיון בין טקסט הדרישה לתיאורי ה-blocks (top-k), ובנוסף **ליבה קבועה**: `ui.open_page`, `ui.smart_click`, `ui.smart_fill`, `ui.expect_visible` ו-`check.*`.
- הסכמה ממשיכה לאמת מול **הרישום המלא**, לא מול הפרוסה.
- תקרת 4,000 התווים חלה על **הפרוסה**.
- "unknown action" גורם ל-retry אחד עם פרוסה רחבה יותר.
- דוחות פערי קטלוג מבחינים בין "חסר בקטלוג" לבין "לא היה בפרוסה".
- **הטריגר למימוש:** כשל בבדיקת תקציב הקטלוג.

**חלופה שנשקלה ונדחתה: Enum DSL** (`action` × `target` × `condition`, עם ניתוב ב-`getattr`). הסיבות:

- הקטלוג כבר חסום.
- צירופים תקפים דלילים, ולכן ההזיה רק עוברת משמות לצירופים.
- Enums לא מבטאים blocks עם פרמטרים (שורות טבלה, API, macros, `field_equals`).
- הניתוב כבר חיפוש במילון ב-O(1).
- `getattr` על מחרוזת שנבנתה ב-AI הוא סיכון אבטחה.

## 8. הפקודות

כל הפקודות מתחילות ב-`python -m`, כשה-venv מופעל. בכל הפקודות של הסוכנים מוגדר `ZEROPOM_LLM=mock` (ב-`.env` זו ברירת המחדל). כל סוכן מדפיס בהתחלה את שורת ה-backend, ל-stdout.

| פקודה | מה היא עושה | מתי להשתמש |
|---|---|---|
| `python -m engine.transpiler --check` | בודק שכל התוכניות ב-`plans/` תקינות, מתורגמות ועוברות את ה-guard, בלי לכתוב כלום. מסתיים בשורה `All plans valid: 17 plan(s)` | אחרי עריכת תוכנית ידנית, ובכל CI |
| `python -m engine.transpiler` | בונה מחדש את `.zeropom_cache/` (בלי להריץ טסטים) | כדי לראות את הקוד שנוצר מבלי להריץ pytest |
| `python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --candidates <dir>\candidates --plans <dir>\plans --feedback <dir>\feedback.jsonl` | PRD ← STD ← תוכניות מועמדות, עם mutation check. הדגלים `--std-dir`, `--candidates`, `--plans`, `--feedback` מפנים לתיקיות scratch כדי לא לגעת בתיקיות האמיתיות. `--skip-mutation` מדלג על ה-mutation check | יצירת תוכניות חדשות לדרישה. **במצב mock תמיד עם תיקיות scratch** |
| `python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --std-only` | כותב רק את קובצי ה-STD (`<std-dir>\REQ-*.md`) ועוצר: בלי plans, מועמדים, mutation check או feedback. מדפיס רמז לשלב הבא | כשרוצים לסקור ולערוך את ה-STD לפני יצירת התוכניות. **לא ניתן לשלב עם `--from-std`** |
| `python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <dir>\std --candidates <dir>\candidates --plans <dir>\plans --feedback <dir>\feedback.jsonl --from-std` | מדלג על יצירת ה-STD וקורא את הקובץ הקיים (אחרי עריכה אנושית), ומייצר ממנו תוכניות בזרימה הרגילה. קובץ חסר, או קובץ מעל 4,000 תווים, נכשלים עם הודעה ברורה. הקובץ לא נדרס לעולם | אחרי `--std-only` ועריכת ה-STD |
| `python -m agents.review_gate` | סקירה אינטראקטיבית של המועמדים: `[a]pprove / [e]dit / [r]eject / [s]kip / [q]uit` | אחרי שה-generator הכין מועמדים |
| `python -m agents.review_gate --decisions demo\review_decisions_v1.json` | מיישם קובץ החלטות (רשימת `{test_id, decision, category, note}`) בלי לשאול | דמואים ובדיקות. **לא אינטראקטיבי** |
| `python -m agents.reflection_agent --reject` | מציג את ה-diff בין ה-skill הנוכחי להצעה, ולא כותב כלום. `--approve` מיישם, וללא דגל נשאל `y/n`. תמיד כותב את `catalog_gaps.md` ל-`--reports` | כשיש מספיק feedback ורוצים לראות מה ה-skill הבא יכול להיות |
| `python -m agents.metrics` | מחשב מדדי למידה לכל גרסת skill וכותב ל-`reports/metrics.md` (`--out` לשינוי היעד) | אחרי סבב review |
| `python -m engine.mutation_check --only delete_user_from_table --report <path>` | mutation check לטסטים שנבחרו (בלי `--only`: לכולם), ודוח Markdown ב-`--report`. ברירת מחדל: `reports/mutation_report.md` | לבדוק עוצמה של טסטים קיימים |
| `python -m agents.healing_agent --only <test_id> --plans <dir> --feedback <file> --reports <dir>` | מריץ טסטים, מזהה כשלים, מציע ומאמת patch, ושואל `y/n`. `--approve` או `--reject` מדלגים על השאלה | כשטסט נכשל אחרי שינוי באפליקציה |
| `python -m demo.run_round2` | דמו מתוסרט של סבב למידה שני: reflection, יצירה, review ומדדים (כ-34 שניות) | להציג את הלולאה. כותב ל-`demo/_runs/round2/` (מחוץ ל-git). `--update-committed` מרענן את `demo/round2/` ו-`reports/metrics.md` |
| `python -m demo.run_healing_demo` | דמו מתוסרט של 3 תרחישי ריפוי (כ-4 דקות) | להציג את הריפוי המבוקר. כותב ל-`demo/_runs/healing/` (מחוץ ל-git). `--update-committed` מרענן את `demo/healing_run/` ואת `reports/healing_demo.md` |

הערות:

- כל פקודה בטבלה הורצה בפועל ב-2026-11-17 וגם נבדק ה-`--help` שלה. הנתיבים **האינטראקטיביים** (השאלות `[a]pprove/...` ו-`y/n` בלי `--decisions`, `--approve` או `--reject`) נבדקים ב-unit tests עם קלט מדומה; לא הרצתי אותם ידנית בטרמינל.
- הדמואים מכריחים `mock` בעצמם, גם אם `.env` אומר אחרת, ומתחילים מעותק נקי של הפלט שלהם. כברירת מחדל הם כותבים רק ל-`demo/_runs/<דמו>/` (מתעלמים ממנו ב-git) ומדפיסים איפה הפלט והדוח, כך ש-`git status` נשאר נקי. `--update-committed` מרענן במכוון את העותקים שב-git (`demo/round2/`, `demo/healing_run/`, `reports/metrics.md`, `reports/healing_demo.md`). בהרצה חוזרת של ה-generator ב-mock על תיקיות שכבר מכילות את אותו מזהה תוכנית תתקבל הודעה עם הפתרון: להריץ לתיקיות זמניות עם `--plans <tmp> --candidates <tmp>`.
- דגלי הסביבה של הדמו: `ZEROPOM_UI_CHANGE` (שינוי UI מכוון, למשל `search_label_renamed`) ו-`ZEROPOM_MUTANT` (באג מכוון, למשל `delete_user_noop`) מופעלים לפני `python -m pytest` או `agents.healing_agent`, למשל:

</div>

```powershell
$env:ZEROPOM_UI_CHANGE = "search_label_renamed"
python -m agents.healing_agent --only search_users_by_email_fragment --plans <scratch>\plans --feedback <scratch>\fb.jsonl --reports <scratch>\reports --approve
Remove-Item Env:ZEROPOM_UI_CHANGE
```

<div dir="rtl">

## 9. הדמו המומלץ

מסלול של כ-10 דקות בפרויקט. הפקודות הארוכות ביותר (שלבים 6 ו-7) אפשר לדלג עליהן ולפתוח רק את הדוחות המצורפים.

**1. המלכודות.** שש מלכודות מוטמעות בדף הדמו, והן מסומנות בהערות:

</div>

```powershell
Select-String -Path demo_app\static\app.html -Pattern "Trap"
```

<div dir="rtl">

באנר עוגיות שחוסם לחיצות (1), כפתורי "Add to cart" זהים (2), טבלה אסינכרונית עם שורות לא מסודרות וכפתורי אייקון (3), תפריט שנפתח רק ב-hover (4), כפתור "Create" שמושבת עד שממלאים שדות (5), והודעת toast חולפת (6). המשך ב-`prd/zeropom_demo_prd.md`.

**2. הקטלוג.** מה ה-AI רשאי לעשות:

</div>

```powershell
python -c "from engine.catalog import catalog_text; print(catalog_text())"
```

<div dir="rtl">

**3. הסכמה דוחה תוכנית פסולה.** תוכנית עם action שלא קיים ועם CSS selector:

</div>

```powershell
python -c "from engine.schema import plan_errors; print(*plan_errors({'test_id': 'bad', 'requirement_id': 'REQ-X-01', 'title': 't', 'steps': [{'step_id': 's1', 'action': 'ui.click_button', 'args': {'text': 'Log in'}}, {'step_id': 's2', 'action': 'ui.smart_click', 'args': {'text': '#login-btn'}}]}), sep=chr(10))"
```

<div dir="rtl">

הפלט שנמדד:

</div>

```text
steps[s1].action: unknown action 'ui.click_button'; did you mean ui.click_in_table_row or ui.smart_click or ui.expect_toast? Use only actions from the catalog
steps[s2].args.text: looks like a CSS selector; use the visible text or accessible name of the element
```

<div dir="rtl">

הודעות כאלה הן מה שחוזר ל-LLM ב-retry.

**4. תוכנית JSON מול הטסט שנוצר.** בנו את ה-cache ופתחו את שני הקבצים זה לצד זה:

</div>

```powershell
python -m engine.transpiler
Get-Content plans\api_user_visible_in_table.json
Get-Content .zeropom_cache\test_api_user_visible_in_table.py
```

<div dir="rtl">

**5. דוח ה-mutation.** פתחו את [`reports/mutation_report.md`](reports/mutation_report.md). להרצה חיה על שני טסטים (כ-24 שניות), עם דוח לקובץ זמני ולא לדוח המצורף:

</div>

```powershell
python -m engine.mutation_check --only delete_user_from_table cart_totals_ui_and_api --report $env:TEMP\mutation_report.md
```

<div dir="rtl">

**6. לולאת הלמידה.** ה-diff בין skill v1 ל-v2, ואז הסבב השני (כ-34 שניות):

</div>

```powershell
git diff --no-index skills\history\generator_skill_v1.md skills\generator_skill.md
python -m demo.run_round2
```

<div dir="rtl">

פתחו אחר כך את `demo\_runs\round2\reports\catalog_gaps.md` ואת `demo\_runs\round2\reports\metrics.md` (הדמו מדפיס את הנתיבים). הם מחוץ ל-git, ולכן `git status` נשאר נקי. העותקים שב-git: [`reports/catalog_gaps.md`](reports/catalog_gaps.md) ו-[`reports/metrics.md`](reports/metrics.md), ומתרעננים עם `python -m demo.run_round2 --update-committed`. `git diff` מחזיר קוד יציאה 1 כשיש הבדלים, וזה תקין.

**7. דמו הריפוי** (3 תרחישים, כ-4 דקות):

</div>

```powershell
python -m demo.run_healing_demo
```

<div dir="rtl">

פתחו את `demo\_runs\healing\healing_demo.md` (הדמו מדפיס את הנתיב; העותק שב-git הוא [`reports/healing_demo.md`](reports/healing_demo.md), ומתרענן עם `--update-committed`). שלושת התרחישים: (1) שינוי UI לגיטימי (תווית השדה השתנתה): 3 patches אושרו והריצה חוזרת ירוקה; (2) באג בפרודקט: 2 דוחות באג, והתוכניות לא השתנו (אותו hash); (3) patch "ערמומי" שהופך `present: false` ל-`true`: נחסם על ידי מדיניות ה-patch לפני שנשאל אדם. `git status` נשאר נקי אחרי הדמו.

## 10. מצב AI אמיתי (OpenRouter)

**איך מגדירים.** הקובץ `.env` (לא נכנס ל-git) מכיל:

</div>

```text
ZEROPOM_LLM=mock
ZEROPOM_LLM_MODEL=<שם המודל ב-OpenRouter, למשל anthropic/claude-sonnet-5.5>
OPENROUTER_API_KEY=<המפתח שלך>
```

<div dir="rtl">

ברירת המחדל נשארת `mock`, כך שהרצה לא מכוונת לעולם לא פונה לשירות חיצוני. מעבר ל-backend האמיתי **בטרמינל הנוכחי בלבד**:

</div>

```powershell
$env:ZEROPOM_LLM = "openrouter"
```

<div dir="rtl">

והרצה **רק לתיקיות scratch** (`--std-dir`, `--candidates`, `--plans`, `--feedback`), כדי לא לערבב תוצאות אמיתיות ב-`std/`, ב-`plans/` וב-`feedback/` שבפרויקט:

</div>

```powershell
python -m agents.generator_agent --prd prd\zeropom_demo_prd.md --req REQ-USERS-04 --std-dir <scratch>\std --candidates <scratch>\candidates --plans <scratch>\plans --feedback <scratch>\feedback.jsonl
```

<div dir="rtl">

כשסיימתם, חזרה ל-`mock`: סגירת הטרמינל, או `Remove-Item Env:ZEROPOM_LLM`.

**שורת ה-backend.** כל סוכן מדפיס אותה ל-stdout בהתחלה, ולכן אי אפשר שהרצה תסתיר באיזה LLM היא משתמשת:

</div>

```text
LLM backend: mock
LLM backend: openrouter (model anthropic/claude-sonnet-5.5)
```

<div dir="rtl">

(הדוגמה השנייה היא הפלט שנמדד עם `ZEROPOM_LLM=openrouter` והמודל מה-`.env` של המחבר: הנקודה היא שמוצג שם המודל בלבד.)

**אבטחה:**

- המפתח **לא מודפס ולא נרשם בשום מקום**: הוא משמש רק בכותרת `Authorization`. גם בהודעות שגיאה הוא מוסתר (נבדק בבדיקות עם מפתח מזויף).
- `.env` ב-`.gitignore`.
- אל תדביקו מפתחות בצ'אט, ב-issues או ב-commits.
- קלט ל-LLM מוגבל ל-16,000 תווים, והבדיקה רצה לפני כל קריאה לרשת.

**אומת מול שירות אמיתי.** ב-2026-11-18 המשתמש הריץ את ה-Generator מול OpenRouter עם המודל `anthropic/claude-sonnet-5.5` על `REQ-USERS-04`, לתיקיות scratch. זה הפלט:

</div>

```text
LLM backend: openrouter (model anthropic/claude-sonnet-5.5)
REQ-USERS-04  staged 4  auto-rejected 0  retries 0
  mutation check  users_search_by_name_shows_only_match: strong
  mutation check  users_search_by_email_part_shows_only_match: strong
  mutation check  users_search_clear_shows_all_accounts: strong
  mutation check  users_search_case_insensitive_live_update: strong
```

<div dir="rtl">

המודל האמיתי הוסיף מקרה בדיקה רביעי (חיפוש live ללא תלות באותיות גדולות/קטנות) מעבר ל-3 המקרים של ה-mock.

**שורה כנה:** זו **הרצה אחת על דרישה אחת**. היא מוכיחה שהצנרת עובדת מקצה לקצה עם LLM אמיתי; היא **לא** מודדת איכות ממוצעת. שיעור האישור הכללי של תוכניות שמודל אמיתי מפיק עדיין לא נמדד.

מעבר לכך, מצב OpenRouter נבדק גם ב-unit tests עם HTTP מדומה (`tests_core/test_agents.py`: מבנה הבקשה, שגיאות 401/402/429/5xx, כשל רשת, תשובה פגומה, והסתרת המפתח).

## 11. החלטות ופשרות

| החלטה | למה | מה ויתרנו עליו |
|---|---|---|
| **JSON במקום קוד** | JSON עם סכמה ניתן לבדיקה מכנית: אפשר להוכיח ש-plan לא מכיל selector, `sleep` או קוד שרירותי. קוד חופשי אי אפשר | גמישות: מה שאין בקטלוג אי אפשר לבטא, וצריך להוסיף block |
| **יצירת קוד, לא פירוש ה-JSON בזמן ריצה** | טסט pytest רגיל מקבל בחינם את הכלים של pytest ו-Playwright: דיבוג, traces, Allure, ו-stack trace שמצביע על שורה ממשית | שכבת תרגום נוספת שצריך לתחזק (ה-Transpiler וה-source map) |
| **cache זמני במקום טסטים ב-git** | מקור אמת יחיד: JSON. אין קוד שנערך ביד, ואין סטייה בין התוכנית לקוד. ה"golden test" ב-`tests_core/test_transpiler.py` שומר שהפלט הדטרמיניסטי לא משתנה בלי כוונה | אי אפשר לקרוא או להשוות את קוד הטסט ב-diff של PR. רואים רק את ה-JSON. צריך להריץ את ה-Transpiler כדי לראות קוד |
| **לולאת feedback במקום RL** | RL על טסטים מועד ל-reward hacking: הסוכן ילמד לייצר טסטים שעוברים, לא טסטים שבודקים. ב-feedback אדם הוא האות היחיד. נשמרים זוגות העדפה (`generated_plan` מול `approved_plan`) ל-RLHF או DPO עתידי | למידה איטית ותלויה בזמן של בני אדם. אין אופטימיזציה אוטומטית |
| **רלוונטיות mutants לפי דרישה** | כל טסט נבדק רק מול באגים ששוברים את הדרישה שלו, כך ששרידה היא ממצא אמיתי ולא רעש. וגם חוסך זמן: mutant לכל טסט עולה הרצת pytest | כיסוי צר: ~1 mutant לדרישה, ודרישה בלי mutant לא ניתנת למדידה |
| **אישור אנושי בכל מקום** | תוכנית חדשה, עדכון skill, וכל תיקון: מי שמשפיע על מה שנחשב "ירוק" לא יכול להיות ה-AI | מהירות ו-scale: ה-workflow תלוי בזמן של אדם |
| **תקציב הקשר מוגבל** | כל חלק בקלט ל-LLM חתוך בקוד (דרישה 4,000, STD 4,000, skill 8,000, סיכום reflection 6,000, ו-16,000 לכל הקלט). עלות ונפח צפויים, וב-context קטן המודל מדויק יותר | לפעמים מידע נחתך. דרישה ארוכה מאוד דורשת פיצול |
| **טסטים שטוחים (WET) במקום POM** | מקטין blast radius ו-context. לטסט כל מה שהוא צריך | כפילות: אותה סדרת צעדים חוזרת בכמה תוכניות |
| **Macros ברמה אחת בלבד** | מונע שרשראות קריאות מורכבות שמחזירות את בעיית ה-POM. נאכף בבדיקה | פחות שימוש חוזר |
| **Mock כברירת מחדל** | הכול רץ offline, דטרמיניסטי וללא עלות. אין קריאה מקרית לשירות חיצוני | הדמואים מוכיחים מנגנון, לא איכות של מודל |
| **מדיניות patch בקוד, ואימות לפני ה-`y/n`** | התיקון לא יכול להחליש את הטסט, גם אם ה-LLM "משוכנע" שכך נכון | ריפוי מוגבל: רק שינוי ארגומנטים בצעדים קיימים. לא מוסיפים או מוחקים צעדים |
| **Catalog Slicing מתוכנן, לא Enum DSL** | הקטלוג חסום ובתקציב (26 פעולות), ו-slicing יגדל איתו בלי לשנות את הסכמה. Enum DSL (`action` × `target` × `condition`) נדחה: צירופים תקפים דלילים (ההזיה עוברת משמות לצירופים), Enums לא מבטאים blocks עם פרמטרים, הניתוב כבר חיפוש במילון ב-O(1), ו-`getattr` על מחרוזת שנבנתה ב-AI הוא סיכון אבטחה (ראו "איך הקטלוג גדל") | slicing עדיין לא ממומש (YAGNI): כשהקטלוג יחרוג מהתקציב יהיה צריך לבנות אותו |
| **ללא תלות ב-selectors** | איתור לפי טקסט נראה ושם נגיש: טסטים ישרדו שינוי DOM, ובודקים את מה שהמשתמש רואה | אפליקציה שלא נגישה (בלי label או שם נגיש) לא תהיה ניתנת לבדיקה בגישה הזו |

## 12. מגבלות ויושר מקצועי

- **למידה:** "הלמידה" בסבב השני היא **מתוסרטת במצב mock**: תשובות ה-LLM הן קבצים קבועים ב-`agents/mock_responses/`. היא מוכיחה שהמנגנון עובד מקצה לקצה (reflection, diff, גרסה חדשה, יצירה, review, מדדים), **לא שהמערכת לומדת**. במדדים שבסבב הזה אחוז האישור בלי עריכה ירד מ-83% (v1) ל-67% (v2). אין בזה מסקנה, כי v2 נמדד על 3 תוכניות.
- **שיעור הריגה (kill rate):** נשען על **1 עד 2 mutants לדרישה** (בהרצה מלאה שנמדדה ב-2026-11-22: 16 הריגות מתוך 18 ב-14 טסטים מדידים). 100% פירושו "תפס את הבאג היחיד ששאלנו עליו", לא "מכסה כל באג". שלושה טסטים (`REQ-NAV-01`) לא ניתנים למדידה כי אין להם mutant.
- **מדדים:** גדלי המדגם **זעירים**. ב-`reports/metrics.md`: v1 מבוסס על 12 תוכניות שנסקרו, ו-v2 על 3. אי אפשר להסיק מהם מגמה.
- **שגיאה לא מוסברת:** במהלך Step 5a הופיעה שגיאת setup לסירוגין בטסט לא קשור (איפוס האפליקציה). הסיבה הקרובה: חיבור חדש ל-uvicorn שרץ בתהליך נחתך על ידי המערכת ב-Windows (`WinError 10054/10053`), כ-1 מ-2,500 בקשות (נמדד ב-5,000 קריאות רצופות). **סטטוס: מטופל בעקיפה, לא בשורש.** `post_json` ב-`conftest.py` מנסה שוב עד 3 פעמים רק על ניתוק כזה, ושגיאות אחרות נכשלות מיד. למה ההתנתקות קורית בכלל לא נחקר עד הסוף.
- **מצב אמיתי:** מצב OpenRouter אומת בהרצה **אחת** מול השירות האמיתי (2026-11-18, `anthropic/claude-sonnet-5.5`, דרישה `REQ-USERS-04`: 4 טסטים, כולם `strong`). זה מוכיח שהצנרת עובדת מקצה לקצה, **לא** איכות ממוצעת: איכות התוכניות ושיעור האישור על פני דרישות רבות לא נמדדו (ראו סעיף 10).
- **היקף:** כל הבדיקות והמדידות בוצעו על **Windows 11 בלבד** (Python 3.14.2, Playwright 1.65.2, Chromium). לא נבדק על Linux ו-macOS, לא ב-CI, ולא בדפדפנים אחרים.
- **אפליקציה:** האפליקציה הנבדקת היא חנות דמו קטנה שנבנתה לפרויקט, עם מלכודות מוכרות מראש. אין כאן ראיה לגבי מערכות אמיתיות.
- **דוח Allure:** ה-Allure CLI לא הותקן בסביבה הזו, ולכן הצגת הדוח לא נבדקה (רק כתיבת `allure-results/`).

## 13. פתרון תקלות

| תקלה | פתרון |
|---|---|
| `pytest.exe` חסום (Application Control) | הריצו תמיד `python -m pytest` (ואת כל שאר הכלים דרך `python -m ...`) |
| `ModuleNotFoundError: No module named 'allure'` (או `pydantic`, `fastapi`) | ה-venv לא מופעל בטרמינל הזה: `.\.venv\Scripts\Activate.ps1`, ואז `pip install -r requirements.txt` |
| סוכן פונה לפתע ל-OpenRouter | בדקו את שורת ה-backend בראש הפלט (`LLM backend: ...`) ואת `ZEROPOM_LLM` ב-`.env` (צריך להיות `mock`). משתנה סביבה בטרמינל גובר על `.env`: `Remove-Item Env:ZEROPOM_LLM` |
| הרצה מלאה איטית (כ-3 דקות) | `python -m pytest -m "not slow"` (כ-51 שניות). הטסטים ה-`slow` מפעילים הרבה תהליכי דפדפן |
| ה-generator ב-mock מתנגש בהרצה שנייה (`FAILED REQ-...: plan id ... already exists in ...`) | ה-id של התוכנית כבר קיים ב-`--plans` או ב-`--candidates`, וה-mock לא מכיל תשובת retry לכך. הריצו עם תיקיות scratch חדשות (`--std-dir`, `--candidates`, `--plans`, `--feedback`) |
| `playwright install` לא הורד, או דפדפן חסר | `python -m playwright install chromium` |
| `PermissionError: [WinError 5] Access is denied: '...\pytest-of-<user>\pytest-current'` בסוף ריצה שכל הטסטים בה עברו (קוד יציאה שאינו 0) | ניקוי התיקיות הממוספרות של pytest ב-temp של Windows נכשל במחיקת הקישור `pytest-current`. ב-`pytest.ini` מוגדר `--basetemp=.pytest_tmp` (ו-`.pytest_tmp/` ב-`.gitignore`), ואז pytest לא יוצר תיקיות ממוספרות או את הקישור. תהליכי pytest המשניים של בדיקת ה-mutants ושל ה-healing מקבלים כל אחד basetemp משלו בתוך תיקיית ה-scratch שלהם, כדי שלא ימחקו זה לזה קבצים |
| תוכנית פגומה: `no test is run until they are fixed` | ה-hook של pytest מדפיס את שם הקובץ והשורות הבעייתיות. תקנו את ה-JSON, ובדקו עם `python -m engine.transpiler --check` |

</div>
