import unittest
from pathlib import Path

from scripts import build_site, edition_data_bundle, market_risk_cards, patch_state_dbs


REPO_ROOT = Path(__file__).resolve().parent.parent

SAMPLE_ECB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <Cube>
    <Cube time="2026-12-01">
      <Cube currency="USD" rate="1.0907"/>
      <Cube currency="JPY" rate="174.37"/>
    </Cube>
    <Cube time="2026-11-30">
      <Cube currency="USD" rate="1.0940"/>
      <Cube currency="JPY" rate="174.55"/>
    </Cube>
    <Cube time="2026-11-27">
      <Cube currency="USD" rate="1.0955"/>
      <Cube currency="JPY" rate="174.65"/>
    </Cube>
    <Cube time="2026-11-26">
      <Cube currency="USD" rate="1.0975"/>
      <Cube currency="JPY" rate="174.79"/>
    </Cube>
  </Cube>
</gesmes:Envelope>
"""


class CodexHandoffAndFxProofTests(unittest.TestCase):
    def test_equity_agents_and_readme_codex_guide_present(self):
        eq_agents = (REPO_ROOT / "equity/AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("GEMINI.md", eq_agents)
        self.assertIn("DAILY_REPORT_SPEC.md", eq_agents)
        self.assertIn("../AGENTS.md", eq_agents)
        self.assertIn("patch_state_dbs.py", eq_agents)

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("OpenAI Codex", readme)
        self.assertIn("equity/AGENTS.md", readme)
        self.assertIn("install_sidecars.py --dry-run", readme)
        self.assertIn("project_doc_max_bytes = 65536", readme)
        self.assertIn("docs/CODEX_RUNBOOK.md", readme)
        # Ensure README documents the true non-backwards order: fetch_kline_data -> close -> review-candidate -> append-gold-rsi
        pos_kline = readme.index("fetch_kline_data.py --scope all")
        pos_close = readme.index("--refresh-research close")
        pos_cand = readme.index("--inspect review-candidate")
        pos_rsi = readme.index("--append-gold-rsi")
        self.assertLess(pos_kline, pos_close)
        self.assertLess(pos_close, pos_cand)
        self.assertLess(pos_cand, pos_rsi)

        root_agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("docs/CODEX_RUNBOOK.md", root_agents[:2000])
        self.assertIn("project_doc_max_bytes = 65536", root_agents[:2000])

        runbook = (REPO_ROOT / "docs/CODEX_RUNBOOK.md").read_text(encoding="utf-8")
        for token in ("project_doc_max_bytes = 65536", "complete-superseded", "--inspect review-candidate", "fetch_kline_data.py --scope all"):
            self.assertIn(token, runbook)

    def test_ecb_usdjpy_3d_parser_passes_market_risk_cards_exact(self):
        cutoff = "2026-12-02T13:18:00+08:00"
        payload = edition_data_bundle.parse_ecb_usdjpy_3d_evidence(SAMPLE_ECB_XML, cutoff, received_at=cutoff)
        self.assertEqual(payload["usdjpy_level"], 159.87)
        self.assertEqual(payload["usdjpy_3d_evidence"]["start"]["date"], "2026-11-26")
        self.assertEqual(payload["usdjpy_3d_evidence"]["end"]["date"], "2026-12-01")

        state = {
            "as_of_cst": cutoff,
            "cross_market_linkages": {
                "crisis_correlation_brake": {
                    **payload,
                    "usdjpy_3d_drop_brake_pct": -3.0,
                }
            },
        }
        cond = market_risk_cards.conditions(state, {})["jpy"]
        self.assertIs(cond.reached, False)
        self.assertIn("三日变动 +0.38%", cond.observation)
        self.assertNotIn("三日变动待核", cond.observation)

    def test_patch_state_dbs_catches_usdjpy_precision_drift(self):
        cutoff = "2026-12-02T13:18:00+08:00"
        payload = edition_data_bundle.parse_ecb_usdjpy_3d_evidence(SAMPLE_ECB_XML, cutoff, received_at=cutoff)
        ok_state = {
            "edition_id": "2026-12-02_1800",
            "cross_market_linkages": {"crisis_correlation_brake": dict(payload)},
        }
        self.assertEqual(
            patch_state_dbs._validate_market_state_fx_proof(ok_state, edition_id="2026-12-02_1800"),
            [],
        )
        drifted = {
            "edition_id": "2026-12-02_1800",
            "cross_market_linkages": {
                "crisis_correlation_brake": {
                    **payload,
                    "usdjpy_3d_change_pct": 0.3816634183892266,
                }
            },
        }
        errs = patch_state_dbs._validate_market_state_fx_proof(drifted, edition_id="2026-12-02_1800")
        self.assertEqual(len(errs), 1)
        self.assertIn("三日变动待核", errs[0])

    def test_etf_compact_cell_and_channel_kline_close_label(self):
        raw = "2026-12-02 收盘折溢价平稳。往期观察（见原日期）：11/27 尾盘波动记录。"
        self.assertEqual(build_site._compact_etf_cell_text(raw), "2026-12-02 收盘折溢价平稳。")
        self.assertEqual(build_site._compact_etf_cell_text("单纯描述"), "单纯描述")

        manifest = {
            "edition_id": "2026-12-02_1800",
            "catalog": [
                {
                    "id": "etf_510300",
                    "code": "510300",
                    "market": "a-share",
                    "currency": "CNY",
                    "stale": False,
                    "latest_date": "2026-12-02",
                    "latest_close": 4.123,
                    "change_pct": 1.25,
                }
            ],
        }
        lookup = build_site._build_etf_kline_lookup(manifest, "2026-12-02_1800")
        lbl = build_site._resolve_etf_kline_close_label(
            {"code": "510300", "channel": "境内A股ETF"},
            lookup,
            as_of_cst="2026-12-02T18:10:00+08:00",
        )
        self.assertEqual(lbl, "2026-12-02 官收 4.123 元 (+1.25%)")


if __name__ == "__main__":
    unittest.main()
