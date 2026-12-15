---
name: gold-research-publishing
description: "Gold daily and master web reports. Use for dual-track authorization, input receipts, audit ledgers, scorecards, visual checks and handoff to equities."
---

# Gold Research Publishing (`gold-research-publishing`)

Pure-web pipeline (`<REPO_ROOT>/gold`; DOCX/PDF/OOXML retired). Governance: `AGENTS.md`, `gold/AGENTS.md`, `gold/daily/DAILY_FORMAT_SPEC.md`, [clear-technical-writing](../clear-technical-writing/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md).

## Core invariants

- `gold/data_snapshot.json` is the live source. Follow [the daily contract](../../../gold/daily/DAILY_FORMAT_SPEC.md). Verify `gold_dual_track.input_receipts` and both caps before drafting. Only `518660` and `518850` qualify for authorized Track A. A right-side lock covers miners and leverage. Never infer permission from four gates alone.
- Keep both cutoffs within the named slot, with equity 0–6 hours after gold. Use the market calendar. The manual cross-market note is separate from a joint edition.

## Step 0–5 pipeline

1. Follow [root Steps 0–2](../../../AGENTS.md). Read the two snapshots, prior report, calendar, playbook, last five RSI entries, scorecard and recent changelog. Check pending evidence. Complete 10+1 research. A gold-only research exercise cannot replace joint publication.
2. After `advance <token> gold`, prepare snapshot, report and scorecard. Target 4,500 Chinese characters, three SVGs and 1–2 `DAILY_VISUAL` widgets. Include six verdict rows, four scenarios totaling 100%, upcoming dates and all eligible news.
3. Archive prior-month ledgers first (`_archive_patch.json`, `archive_period`). Then prepend `_ledger_patch.json` (`edition_id,changelog_entry_md,audit_review_block_md`) via `patch_state_dbs.py --prepend-gold-ledgers`. Require `python3 gold/lint_readability.py --strict <daily.md>` at 0/0 before equity handoff.
4. After joint verification, inspect the candidate and obtain independent review. Append gold first, then equity. Complete [root Step 5](../../../AGENTS.md).

## References
[editorial-charter-and-personas.md](./references/editorial-charter-and-personas.md) · [directives-and-snapshot-schema.md](./references/directives-and-snapshot-schema.md) · [pure-web-gates-and-svg-engine.md](./references/pure-web-gates-and-svg-engine.md) · [research-and-red-team-playbook.md](./references/research-and-red-team-playbook.md)
