# Learning metrics

> Round 2 uses scripted mock answers. It demonstrates the mechanism, not real learning. Real improvement requires real-LLM mode.

Source: `demo/round2/feedback/feedback.jsonl` (one row per skill version, last 5 versions).

- *Reviewed*: candidates a human decided (approved, edited or rejected).
- *First-pass approval*: approved without edits / human decisions.
- *Avg edited steps*: steps added, removed or changed per edit.
- *Avg kill rate*: mean mutation kill rate over the candidates that had a measurable check.

| Skill | Reviewed | First-pass approval | Avg edited steps | Rejections | Auto-rejections | Avg kill rate |
|---|---|---|---|---|---|---|
| v1 | 12 | 83% | 2.0 | wrong_data 1 | invalid_plan 1 | - |
| v2 | 3 | 67% | 2.0 | - | - | 67% (n=3) |
