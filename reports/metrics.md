# Learning metrics

Source: `feedback/feedback.jsonl` (one row per skill version, last 5 versions).

- *Reviewed*: candidates a human decided (approved, edited or rejected).
- *First-pass approval*: approved without edits / human decisions.
- *Avg edited steps*: steps added, removed or changed per edit.
- *Avg kill rate*: mean mutation kill rate over the candidates that had a measurable check.

| Skill | Reviewed | First-pass approval | Avg edited steps | Rejections | Auto-rejections | Avg kill rate |
|---|---|---|---|---|---|---|
| v1 | 12 | 83% | 2.0 | wrong_data 1 | invalid_plan 1 | - |
| v2 | 5 | 80% | - | other 1 | empty_test 1 | 83% (n=6) |
