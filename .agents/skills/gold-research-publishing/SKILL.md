---
name: gold-research-publishing
description: "Gold daily and master web reports. Use for dual-track authorization, input receipts, audit ledgers, scorecards, visual checks and handoff to equities."
---

# Gold Research Publishing (`gold-research-publishing`)

Pure-web pipeline (`<REPO_ROOT>/gold`; DOCX/PDF retired). Governance: [AGENTS.md](../../../AGENTS.md), [gold/AGENTS.md](../../../gold/AGENTS.md), [DAILY_FORMAT_SPEC.md](../../../gold/daily/DAILY_FORMAT_SPEC.md), [clear-technical-writing](../clear-technical-writing/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md).

## Core Invariants
- `gold/data_snapshot.json` is SSOT. Verify `gold_dual_track.input_receipts` & both caps before drafting. Only `518660`/`518850` qualify for authorized Track A; right-side lock covers miners & leverage; never infer permission from 4 gates alone.
- Keep both cutoffs inside named slot (`0≤eq−gold≤6h`). Manual cross-market notes are separate from joint editions.

## Step 0–5 Pipeline
1. [Steps 0–2](../../../AGENTS.md): read snapshots, prior report, calendar, playbook, last 5 RSI entries, scorecard, changelog; complete 10+1 research (gold-only never replaces joint edition).
2. After `advance <token> gold`: write snapshot, report (≥4,500 ZH chars, 3 SVGs, 1–2 `DAILY_VISUAL`, 6 verdict rows, 4 scenarios=100%, dates, all eligible news) & scorecard.
3. Archive prior-month ledgers (`--archive-gold-ledgers`), prepend `_ledger_patch.json` (`--prepend-gold-ledgers`), pass `python3 gold/lint_readability.py --strict <daily.md>` (`0/0`) before equity handoff.
4. Inspect candidate, obtain blind review, append gold then equity, complete [Step 5](../../../AGENTS.md). **Auto-delivery**: when asked to complete/publish a report or note, run `git add/commit/push` → watch Actions → live verify without pausing to ask permission.

## References
[editorial-charter-and-personas.md](./references/editorial-charter-and-personas.md) · [directives-and-snapshot-schema.md](./references/directives-and-snapshot-schema.md) · [pure-web-gates-and-svg-engine.md](./references/pure-web-gates-and-svg-engine.md) · [research-and-red-team-playbook.md](./references/research-and-red-team-playbook.md) · [cross_market_note_sop.md](../equity-report-publishing/references/cross_market_note_sop.md)
