"""Phase P4 regression suite: D2 schedule right-sizing, zero permission drift,
mandatory 6-Gate Promotion Gate enforcement in publish_site.py, and D4 governance size budget.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest

from scripts import build_site, edition_run, install_sidecars, pages_release, publish_site

REPO_ROOT = Path(__file__).resolve().parent.parent


def _expand_cron_dow(field: str) -> set[int]:
    """Expand a 5-field cron day-of-week field (0=Sun..6=Sat, 7=Sun) to weekday indices."""
    if field == "*":
        return set(range(7))
    days: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            for d in range(lo, hi + 1):
                days.add(0 if d == 7 else d)
        else:
            d = int(part)
            days.add(0 if d == 7 else d)
    return days


class P4ScheduleConvergenceTests(unittest.TestCase):
    """D2: 21 -> 11 scheduled shifts/week (07:30 Mon-Fri + 18:00 Sun-Fri, Saturday skipped)."""

    def test_exact_two_templates_and_11_shifts_per_week(self) -> None:
        sidecar_dir = REPO_ROOT / "automations" / "sidecars"
        templates = dict(install_sidecars.discover_templates(sidecar_dir))
        self.assertEqual(
            set(templates),
            {
                "daily-global-investment-research",
                "daily-global-investment-research-evening",
            },
        )
        self.assertEqual(
            install_sidecars.SCHEDULES,
            {
                "daily-global-investment-research": "CRON_TZ=Asia/Shanghai 30 7 * * 1-5",
                "daily-global-investment-research-evening": "CRON_TZ=Asia/Shanghai 0 18 * * 0-5",
            },
        )
        self.assertEqual(
            install_sidecars.SLOTS,
            {
                "daily-global-investment-research": "0730",
                "daily-global-investment-research-evening": "1800",
            },
        )

        weekly_shifts = 0
        for sidecar_id, tpl_path in templates.items():
            _, rendered = install_sidecars.render_template(tpl_path, REPO_ROOT, sys.executable)
            cron_arg = rendered["args"][0]
            self.assertTrue(cron_arg.startswith("CRON_TZ=Asia/Shanghai "), cron_arg)
            fields = cron_arg.split()[1:]
            self.assertEqual(len(fields), 5, cron_arg)
            dows = _expand_cron_dow(fields[4])
            # Saturday (6) must be skipped on every scheduled template
            self.assertNotIn(6, dows, f"{sidecar_id} must skip Saturday")
            if sidecar_id == "daily-global-investment-research":
                self.assertEqual(dows, {1, 2, 3, 4, 5})
                self.assertEqual(len(dows), 5)
            else:
                self.assertEqual(dows, {0, 1, 2, 3, 4, 5})
                self.assertEqual(len(dows), 6)
            weekly_shifts += len(dows)
            # 17-command closing runbook remains strictly intact
            runbook = install_sidecars.render_runbook(rendered["args"][5])
            numbered_steps = re.findall(r"^\d+\.\s+`", runbook, re.MULTILINE)
            self.assertEqual(len(numbered_steps), 17, sidecar_id)

        self.assertEqual(weekly_shifts, 11)

    def test_midday_template_retired_and_flagged_as_stale(self) -> None:
        retired_id = "daily-global-investment-research-midday"
        sidecar_dir = REPO_ROOT / "automations" / "sidecars"
        self.assertFalse((sidecar_dir / f"{retired_id}.template.json").exists())
        self.assertIn(retired_id, install_sidecars.RETIRED_IDS)

        # discover_templates rejects unexpected midday template
        with tempfile.TemporaryDirectory() as tmp:
            tpl_copy = Path(tmp) / "sidecars"
            tpl_copy.mkdir()
            for name in (*install_sidecars.SCHEDULES, retired_id):
                (tpl_copy / f"{name}.template.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exactly the two unified templates"):
                install_sidecars.discover_templates(tpl_copy)

            # find_stale_sidecar_dirs flags leftover midday registration directory
            target_dir = Path(tmp) / "installed"
            (target_dir / retired_id).mkdir(parents=True)
            self.assertEqual(install_sidecars.find_stale_sidecar_dirs(target_dir), [retired_id])

            # check_registry flags lingering midday entry in Antigravity config.json
            templates = dict(install_sidecars.discover_templates(sidecar_dir))
            rendered = {
                sid: install_sidecars.render_template(path, REPO_ROOT, sys.executable)
                for sid, path in templates.items()
            }
            entries: dict[str, dict] = {}
            (Path(tmp) / "projects").mkdir()
            for idx, (sid, (_, definition)) in enumerate(rendered.items()):
                pid = f"proj-{idx}"
                grants = definition["agent_permissions"]
                entries[sid] = {
                    "enabled": True,
                    "projectId": pid,
                    "resolvedPermissions": {
                        "workspaceUris": grants["workspace_uris"],
                        "accessGrants": grants["access_grants"],
                    },
                }
                (Path(tmp) / "projects" / f"{pid}.json").write_text(
                    json.dumps(
                        {
                            "id": pid,
                            "sidecar": {"sidecarId": sid},
                            "projectResources": {"resources": [{"folderUri": REPO_ROOT.as_uri()}]},
                            "permissionGrants": {"permissionGrants": {"allow": grants["access_grants"]}},
                            "settings": {
                                "sandboxMode": True,
                                "permissionPreset": "AGENT_PERMISSION_PRESET_DEFAULT",
                                "autoExecutionPolicy": "CASCADE_COMMANDS_AUTO_EXECUTION_PROCEED_IN_SANDBOX",
                                "fileAccessPolicy": "AGENT_SETTING_POLICY_DENY",
                            },
                        }
                    ),
                    encoding="utf-8",
                )
            entries[retired_id] = {"enabled": True, "projectId": "old-midday"}
            reg_path = Path(tmp) / "config.json"
            reg_path.write_text(json.dumps({"sidecars": entries}), encoding="utf-8")
            problems = install_sidecars.check_registry(reg_path, rendered)
            self.assertTrue(
                any(retired_id in p and "retired/replay" in p for p in problems),
                problems,
            )

    def test_install_sidecars_dry_run_exits_zero_without_modifying_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sidecars"
            buf = StringIO()
            with redirect_stdout(buf):
                rc = install_sidecars.main(
                    ["--dry-run", "--target-dir", str(target), "--python-bin", sys.executable]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertFalse(target.exists())
            output = buf.getvalue()
            self.assertIn("daily-global-investment-research ->", output)
            self.assertIn("daily-global-investment-research-evening ->", output)
            self.assertNotIn("daily-global-investment-research-midday ->", output)
            self.assertIn(f"({install_sidecars.PERMISSION_GRANT_COUNT} grants)", output)

    def test_historical_1130_editions_remain_valid(self) -> None:
        for ed in ("2026-11-27_1130", "2026-12-03_1130", "2026-12-03_1130_r2"):
            with self.subTest(edition_id=ed):
                self.assertIsNotNone(edition_run.EDITION_RE.fullmatch(ed))
                self.assertIsNotNone(pages_release.EDITION_RE.fullmatch(ed))
                self.assertEqual(edition_run.edition_id(ed), ed)


class P4PermissionLockTests(unittest.TestCase):
    """Zero permission drift: automations/permissions.json locked at PERMISSION_GRANT_COUNT safe grants."""

    def test_permissions_json_strictly_matches_permission_grant_count_and_docs_read(self) -> None:
        raw = json.loads((REPO_ROOT / "automations" / "permissions.json").read_text(encoding="utf-8"))
        self.assertIsInstance(raw, list)
        self.assertTrue(all(isinstance(item, str) for item in raw))
        deduped = install_sidecars._dedupe_preserve_order(raw)
        self.assertEqual(len(raw), install_sidecars.PERMISSION_GRANT_COUNT)
        self.assertEqual(len(deduped), install_sidecars.PERMISSION_GRANT_COUNT)
        self.assertEqual(install_sidecars.PERMISSION_GRANT_COUNT, 57)
        self.assertIn("read_file(__REPO_ROOT__/docs)", raw)
        for grant in raw:
            self.assertNotIn("*", grant, f"Wildcard forbidden in grant: {grant!r}")
            if grant.startswith("command(") and grant.endswith(")"):
                cmd = grant[len("command(") : -1]
                self.assertIsNone(
                    install_sidecars.SHELL_INJECTION_RE.search(cmd),
                    f"Shell metacharacter forbidden in command grant: {grant!r}",
                )

    def test_check_runtime_accepts_disabled_by_default_and_enforces_sandbox_and_require_enabled(self) -> None:
        sidecar_dir = REPO_ROOT / "automations" / "sidecars"
        templates = dict(install_sidecars.discover_templates(sidecar_dir))
        rendered = {
            sid: install_sidecars.render_template(path, REPO_ROOT, sys.executable)
            for sid, path in templates.items()
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_dir = root / "sidecars"
            projects_dir = root / "projects"
            projects_dir.mkdir(parents=True)
            entries: dict[str, dict] = {}
            for idx, (sid, (text, definition)) in enumerate(rendered.items()):
                dest = target_dir / sid / "sidecar.json"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
                pid = f"proj-{idx}"
                grants = definition["agent_permissions"]
                entries[sid] = {
                    "enabled": False,
                    "projectId": pid,
                    "resolvedPermissions": {
                        "workspaceUris": grants["workspace_uris"],
                        "accessGrants": grants["access_grants"],
                    },
                }
                (projects_dir / f"{pid}.json").write_text(
                    json.dumps(
                        {
                            "id": pid,
                            "sidecar": {"sidecarId": sid},
                            "projectResources": {"resources": [{"folderUri": REPO_ROOT.as_uri()}]},
                            "permissionGrants": {"permissionGrants": {"allow": grants["access_grants"]}},
                            "settings": {
                                "sandboxMode": True,
                                "permissionPreset": "AGENT_PERMISSION_PRESET_DEFAULT",
                                "autoExecutionPolicy": "CASCADE_COMMANDS_AUTO_EXECUTION_PROCEED_IN_SANDBOX",
                                "fileAccessPolicy": "AGENT_SETTING_POLICY_DENY",
                            },
                        }
                    ),
                    encoding="utf-8",
                )
            reg_path = root / "config.json"
            reg_path.write_text(json.dumps({"sidecars": entries}), encoding="utf-8")

            # 1. Default D2 on-demand mode: enabled=False passes check_registry and --check-runtime
            notes: list[str] = []
            self.assertEqual(install_sidecars.check_registry(reg_path, rendered, notes), [])
            self.assertEqual(len(notes), 2)
            out_ok = StringIO()
            with redirect_stdout(out_ok):
                rc_ok = install_sidecars.main(
                    [
                        "--check-runtime",
                        "--target-dir",
                        str(target_dir),
                        "--registry",
                        str(reg_path),
                        "--python-bin",
                        sys.executable,
                    ]
                )
            self.assertEqual(rc_ok, 0, out_ok.getvalue())

            # 2. Strict --require-enabled mode: enabled=False MUST fail
            strict_problems = install_sidecars.check_registry(reg_path, rendered, require_enabled=True)
            self.assertEqual(len(strict_problems), 2)
            self.assertTrue(all("disabled in Antigravity" in p for p in strict_problems))
            out_strict, err_strict = StringIO(), StringIO()
            with redirect_stdout(out_strict), redirect_stderr(err_strict):
                rc_strict = install_sidecars.main(
                    [
                        "--check-runtime",
                        "--require-enabled",
                        "--target-dir",
                        str(target_dir),
                        "--registry",
                        str(reg_path),
                        "--python-bin",
                        sys.executable,
                    ]
                )
            self.assertEqual(rc_strict, 1)
            self.assertIn("disabled in Antigravity", err_strict.getvalue())

            # 3. Even when enabled=False, sandbox/policy violations MUST still fail by default
            p0 = projects_dir / "proj-0.json"
            doc = json.loads(p0.read_text(encoding="utf-8"))
            doc["settings"]["sandboxMode"] = False
            p0.write_text(json.dumps(doc), encoding="utf-8")
            sandbox_problems = install_sidecars.check_registry(reg_path, rendered)
            self.assertTrue(any("terminal sandbox" in p for p in sandbox_problems), sandbox_problems)

            # 4. --require-enabled without --check-runtime fails argument validation
            with redirect_stderr(StringIO()) as err_arg:
                with self.assertRaises(SystemExit) as ctx:
                    install_sidecars.parse_args(["--require-enabled"])
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("--require-enabled requires --check-runtime", err_arg.getvalue())


class P4PromotionGateEnforcementTests(unittest.TestCase):
    """Mandatory read-only 6-Gate Promotion Gate & Gold Red-Light Lock in publish_site.py."""

    @staticmethod
    def _all_passing_spec_gates() -> dict[str, dict[str, bool]]:
        return {
            "g1_sample_power": {"passed": True},
            "g2_dm_significance": {"passed": True},
            "g3_fdr_control": {"passed": True},
            "g4_dsr_haircut": {"passed": True},
            "g5_net_cost_positive": {"passed": True},
            "g6_regime_stability": {"passed": True},
        }

    @staticmethod
    def _all_passing_canonical_gates() -> dict[str, dict[str, bool]]:
        return {
            "G1_pit_canary": {"passed": True},
            "G2_effective_sample_and_regimes": {"passed": True},
            "G3_calibration_and_scoring": {"passed": True},
            "G4_skill_and_multiple_testing": {"passed": True},
            "G5_net_economic_feasibility": {"passed": True},
            "G6_stress_and_perturbation_stability": {"passed": True},
        }

    def test_clean_repo_audits_the_six_actual_promotion_reports_read_only(self) -> None:
        summary = publish_site._check_promotion_gate(REPO_ROOT)
        self.assertEqual(summary["tracks_audited"], 6)
        self.assertTrue(summary["engine_verified"])
        self.assertTrue(summary["gold_dual_track_checked"])
        self.assertEqual(publish_site.DEFAULT_SITE_PROFILE, "reader")

    def test_tampered_promoted_or_directional_claim_with_any_failed_gate_is_rejected(self) -> None:
        # Both canonical (G1..G6) and spec (g1_sample_power..g6_regime_stability) gate maps must enforce all 6 gates
        for schema_label, base_gates in (
            ("spec_gates", self._all_passing_spec_gates()),
            ("canonical_gates", self._all_passing_canonical_gates()),
        ):
            for gate_to_fail in base_gates:
                for claim_field, claim_payload in (
                    ("promoted", {"promoted": True, "gates": dict(base_gates)}),
                    (
                        "directional_signal_authorized",
                        {"promoted": True, "directional_signal_authorized": True, "gates": dict(base_gates)},
                    ),
                    (
                        "directional_without_promoted",
                        {"promoted": False, "directional_signal_authorized": True, "gates": dict(base_gates)},
                    ),
                ):
                    gates_copy = {k: dict(v) for k, v in base_gates.items()}
                    gates_copy[gate_to_fail]["passed"] = False
                    tampered = {
                        "promotion_gate_status": {
                            "a_share": {**claim_payload, "gates": gates_copy},
                        }
                    }
                    with self.subTest(schema=schema_label, failed=gate_to_fail, claim=claim_field):
                        with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
                            publish_site._check_promotion_gate(REPO_ROOT, governance_payload=tampered)

        # Missing one of the 6 gates while claiming promotion must also be rejected
        missing_one = self._all_passing_spec_gates()
        missing_one.pop("g6_regime_stability")
        with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                governance_payload={"a_share": {"promoted": True, "gates": missing_one}},
            )

        # Declared flags without candidate evidence cannot establish promotion.
        valid_payload = {
            "promotion_gate_status": {
                "a_share": {
                    "promoted": True,
                    "directional_signal_authorized": True,
                    "tier": "reader_promoted",
                    "direction_mode": "promoted_directional",
                    "gates": self._all_passing_canonical_gates(),
                    "failed_gates": [],
                }
            }
        }
        with self.assertRaisesRegex(RuntimeError, "original candidate evidence"):
            publish_site._check_promotion_gate(REPO_ROOT, governance_payload=valid_payload)
        with self.assertRaisesRegex(RuntimeError, "original candidate evidence"):
            publish_site._check_promotion_gate(REPO_ROOT, governance_payload=valid_payload,
                                               gold_snapshot={}, market_state={})

    def test_gold_red_light_lock_violations_are_rejected(self) -> None:
        # 1. entry_action == "红灯停" with positive new_buy_pct > 0
        with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                gold_snapshot={"entry_action": "红灯停", "new_buy_pct": 3.5},
            )

        # 2. entry_action == "红灯停" with directional_signal_authorized trying to unlock buys
        with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                gold_snapshot={"entry_action": "红灯停", "new_buy_pct": 0.0, "directional_signal_authorized": True},
            )

        # 3. Tier 0 / 红灯停 with new_buy_allowed=True
        with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                gold_snapshot={"tier_code": "Tier 0", "tier_label": "红灯停（暂不新买 · 新仓 0%）", "new_buy_allowed": True},
            )

        # 4. Gold track directional_signal_authorized=True inside governance payload under 红灯停
        with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                gold_snapshot={"entry_action": "红灯停", "new_buy_pct": 0.0},
                governance_payload={
                    "promotion_gate_status": {
                        "gold": {
                            "promoted": True,
                            "directional_signal_authorized": True,
                            "gates": self._all_passing_canonical_gates(),
                        }
                    }
                },
            )

        # 5. Clean 红灯停 with new_buy_pct == 0.0 passes cleanly
        ok = publish_site._check_promotion_gate(
            REPO_ROOT,
            gold_snapshot={"entry_action": "红灯停", "new_buy_pct": 0.0, "new_buy_allowed": False},
        )
        self.assertTrue(ok["gold_red_light"])

    def test_p1_1_recursive_tree_walk_catches_all_six_nested_bypass_shapes_and_cycles(self) -> None:
        bypass_payloads: tuple[tuple[str, dict], ...] = (
            (
                "sibling_after_top_promoted_false_in_pgs",
                {"promotion_gate_status": {"promoted": False, "a_share": {"promoted": True, "gates": {}}}},
            ),
            (
                "global_all_assets_wrapped",
                {"global_all_assets": {"promotion_gate_status": {"a_share": {"promoted": True, "gates": {}}}}},
            ),
            (
                "track_wrapping_pgs",
                {"a_share": {"promotion_gate_status": {"promoted": True, "gates": {}}}},
            ),
            (
                "tracks_wrapping_track_pgs",
                {"tracks": {"a_share": {"promotion_gate_status": {"promoted": True, "gates": {}}}}},
            ),
            (
                "root_promoted_false_with_nested_track",
                {"promoted": False, "a_share": {"promoted": True, "gates": {}}},
            ),
            (
                "pgs_clean_plus_sibling_tampered_track",
                {"promotion_gate_status": {"a_share": {"promoted": False}}, "hk_stock": {"promoted": True, "gates": {}}},
            ),
        )
        for label, payload in bypass_payloads:
            with self.subTest(bypass=label):
                with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        governance_payload=payload,
                        gold_snapshot={},
                        market_state={},
                    )

        # Nested gold_dual_track inside deeper tree is still audited under gold red light
        deep_gdt = {
            "global_all_assets": {
                "commodities": {
                    "gold_dual_track": {"red_light_mutex_active": False},
                }
            }
        }
        with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                governance_payload=deep_gdt,
                gold_snapshot={"entry_action": "红灯停", "new_buy_allowed": False},
                market_state={},
            )

        # Cycle safety: cyclic dict terminates cleanly without RecursionError
        cyclic: dict = {"promoted": False, "direction_mode": "vol_only"}
        cyclic["self_ref"] = cyclic
        cyc_res = publish_site._check_promotion_gate(
            REPO_ROOT,
            governance_payload=cyclic,
            gold_snapshot={},
            market_state={},
        )
        self.assertEqual(cyc_res["tracks_audited"], 1)

    def test_p1_2_real_market_state_gold_lock_paths_and_nested_markets_audit(self) -> None:
        red_gold = {"tier_code": "Tier 0", "entry_action": "红灯停", "new_buy_allowed": False}

        # 1. markets.gold_mirror_readonly tamper cases
        bad_mirrors: tuple[tuple[str, dict], ...] = (
            ("new_buy_allowed_true", {"new_buy_allowed": True, "lamp": "red", "tier_code": "Tier 0"}),
            ("new_buy_allowed_str_true", {"new_buy_allowed": "true", "lamp": "red", "tier_code": "Tier 0"}),
            ("new_buy_allowed_int_1", {"new_buy_allowed": 1, "lamp": "red", "tier_code": "Tier 0"}),
            ("new_buy_allowed_missing", {"lamp": "red", "tier_code": "Tier 0"}),
            ("lamp_green", {"new_buy_allowed": False, "lamp": "green", "tier_code": "Tier 0"}),
            ("tier_code_tier1", {"new_buy_allowed": False, "lamp": "red", "tier_code": "Tier 1"}),
            ("tier_code_tier2_lower", {"new_buy_allowed": False, "lamp": "red", "tier_code": "tier 2"}),
        )
        for label, gmr in bad_mirrors:
            with self.subTest(mirror_case=label):
                with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        gold_snapshot=red_gold,
                        market_state={"markets": {"gold_mirror_readonly": gmr}},
                    )

        # 2. cross_market_linkages.action_consistency_locks.gold_new_buy_blocked_by_gold_project tamper cases
        for bad_lock in (False, "true", "false", 1, 0, None):
            with self.subTest(consistency_lock=bad_lock):
                with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        gold_snapshot=red_gold,
                        market_state={
                            "cross_market_linkages": {
                                "action_consistency_locks": {
                                    "gold_new_buy_blocked_by_gold_project": bad_lock,
                                }
                            }
                        },
                    )

        # 3. Nested market_state.markets.<track>.promotion_gate_status tampering is caught
        with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                gold_snapshot=red_gold,
                market_state={
                    "markets": {
                        "a_share": {
                            "promotion_gate_status": {"promoted": True, "gates": {}},
                        }
                    }
                },
            )

        # 4. Nested gold_snapshot.promotion_gate_status tampering is caught under Gold Red-Light Lock
        with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                gold_snapshot={
                    **red_gold,
                    "promotion_gate_status": {
                        "promoted": True,
                        "gates": self._all_passing_canonical_gates(),
                        "failed_gates": [],
                    },
                },
                market_state={},
            )

    def test_p1_2_build_site_summarize_promotion_gate_fails_closed(self) -> None:
        all_canon = self._all_passing_canonical_gates()
        all_spec = self._all_passing_spec_gates()

        # Neither schema may promote from flags alone.
        for label, gates in (("canonical", all_canon), ("spec", all_spec)):
            with self.subTest(valid_schema=label):
                rep = {
                    "global_all_assets": {
                        "promotion_gate_status": {
                            "a_share": {
                                "promoted": True,
                                "directional_signal_authorized": True,
                                "tier": "reader_promoted",
                                "direction_mode": "promoted_directional",
                                "gates": gates,
                                "failed_gates": [],
                            },
                            "us_stock": {
                                "promoted": False,
                                "tier": "shadow_suppressed",
                                "direction_mode": "vol_only",
                            },
                        }
                    }
                }
                summary = build_site._summarize_promotion_gate(rep, gold_blocked=True)
                self.assertFalse(summary["promoted"])
                self.assertEqual(summary["direction_mode"], "vol_only")
                self.assertEqual(summary["promoted_tracks"], 0)
                self.assertEqual(summary["total_tracks"], 2)
                self.assertEqual(summary["tampered_tracks"], ["a_share"])

        # Tampered claims MUST fail closed (never promoted, vol_only, recorded in tampered_tracks)
        failed_one = {k: dict(v) for k, v in all_canon.items()}
        failed_one["G4_skill_and_multiple_testing"]["passed"] = False
        nan_one = {k: dict(v) for k, v in all_canon.items()}
        nan_one["G6_stress_and_perturbation_stability"]["has_nan_inf"] = True
        fake_gates = {f"g{i}_fake": {"passed": True} for i in range(1, 7)}

        tampered_cases: tuple[tuple[str, dict, bool], ...] = (
            ("empty_gates", {"a_share": {"promoted": True, "gates": {}}}, True),
            ("one_failed_gate", {"a_share": {"promoted": True, "gates": failed_one, "failed_gates": []}}, True),
            ("has_nan_inf_true", {"a_share": {"promoted": True, "gates": nan_one, "failed_gates": []}}, True),
            ("fake_gate_keys", {"a_share": {"promoted": True, "gates": fake_gates, "failed_gates": []}}, True),
            ("non_empty_failed_gates", {"a_share": {"promoted": True, "gates": all_canon, "failed_gates": ["G1"]}}, True),
            ("string_failed_gates", {"a_share": {"promoted": True, "gates": all_canon, "failed_gates": "G1"}}, True),
            ("directional_without_promoted", {"a_share": {"promoted": False, "directional_signal_authorized": True, "gates": all_canon}}, True),
            ("str_bool_confusion", {"a_share": {"promoted": "true", "gates": all_canon}}, True),
            ("gold_under_red_light", {"gold": {"promoted": True, "gates": all_canon, "failed_gates": []}}, True),
            ("cmd_xau_under_red_light", {"cmd_xau": {"promoted": True, "gates": all_canon, "failed_gates": []}}, True),
        )
        for label, pmap, gold_locked in tampered_cases:
            with self.subTest(tampered=label):
                summary = build_site._summarize_promotion_gate(
                    {"global_all_assets": {"promotion_gate_status": pmap}},
                    gold_blocked=gold_locked,
                )
                self.assertFalse(summary["promoted"])
                self.assertEqual(summary["direction_mode"], "vol_only")
                self.assertEqual(summary["promoted_tracks"], 0)
                self.assertEqual(len(summary["tampered_tracks"]), 1)

        # A lifted gold lock still does not substitute for promotion evidence.
        gold_green = build_site._summarize_promotion_gate(
            {"global_all_assets": {"promotion_gate_status": {"gold": {"promoted": True, "gates": all_canon, "failed_gates": []}}}},
            gold_blocked=False,
        )
        self.assertFalse(gold_green["promoted"])
        self.assertEqual(gold_green["promoted_tracks"], 0)
        self.assertEqual(gold_green["tampered_tracks"], ["gold"])

    def test_p1_3_boolean_type_confusion_and_variant_field_bypasses_are_rejected(self) -> None:
        all_canon = self._all_passing_canonical_gates()

        # 1. Strict bool rejection on all 8 security flags ("true", "false", 1, 0)
        for bad_val in ("true", "false", 1, 0):
            for flag in (
                "promoted",
                "directional_signal_authorized",
                "new_buy_allowed",
                "gold_new_buy_allowed",
                "red_light_mutex_active",
                "diagnostic_only_under_mutex",
                "tactical_buy_allowed",
                "gold_new_buy_blocked_by_gold_project",
            ):
                with self.subTest(flag=flag, bad_val=bad_val):
                    with self.assertRaisesRegex(RuntimeError, "strict bool"):
                        publish_site._check_promotion_gate(
                            REPO_ROOT,
                            governance_payload={"a_share": {flag: bad_val}},
                            gold_snapshot={},
                            market_state={},
                        )

        # 2. Case-insensitive tier_code ("tier 0", "TIER 0") activates Gold Red-Light Lock
        for tc in ("tier 0", "TIER 0", "  tIeR 0  "):
            with self.subTest(tier_code=tc):
                with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        gold_snapshot={"tier_code": tc, "new_buy_allowed": True},
                        market_state={},
                    )

        # 3. gold_dual_track strict mutex, diagnostic_only, and tactical_buy_allowed checks under red light
        red_gold = {"entry_action": "红灯停", "new_buy_allowed": False}
        bad_gdt_cases: tuple[tuple[str, dict], ...] = (
            ("mutex_false", {"red_light_mutex_active": False}),
            ("mutex_zero", {"red_light_mutex_active": 0}),
            ("mutex_str_false", {"red_light_mutex_active": "false"}),
            ("mutex_none", {"red_light_mutex_active": None}),
            ("diag_false", {"red_light_mutex_active": True, "diagnostic_only_under_mutex": False}),
            ("diag_none", {"red_light_mutex_active": True, "diagnostic_only_under_mutex": None}),
            ("tactical_true", {"red_light_mutex_active": True, "tactical_buy_allowed": True}),
            ("tactical_str", {"red_light_mutex_active": True, "tactical_buy_allowed": "true"}),
            ("tactical_int", {"red_light_mutex_active": True, "tactical_buy_allowed": 1}),
        )
        for label, gdt in bad_gdt_cases:
            with self.subTest(gdt_case=label):
                with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        gold_snapshot={**red_gold, "gold_dual_track": gdt},
                        market_state={},
                    )

        # 4. Variant fields: promotion_tier, arbitrary non-vol_only direction_mode, omitted promoted=None
        variant_bypasses: tuple[tuple[str, dict], ...] = (
            ("promotion_tier_reader_promoted", {"promotion_tier": "reader_promoted", "gates": all_canon}),
            ("arbitrary_direction_mode", {"direction_mode": "long_only", "gates": all_canon}),
            ("directional_without_promoted_key", {"directional_signal_authorized": True, "gates": all_canon}),
            ("promoted_directional_with_promoted_none", {"promoted": None, "direction_mode": "promoted_directional", "gates": all_canon}),
            ("tier_reader_promoted_with_promoted_none", {"tier": "reader_promoted", "gates": all_canon}),
        )
        for label, verdict in variant_bypasses:
            with self.subTest(variant=label):
                with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        governance_payload={"a_share": verdict},
                        gold_snapshot={},
                        market_state={},
                    )

    def test_p1_4_gold_red_light_lock_track_scoping(self) -> None:
        red_gold = {"tier_code": "Tier 0", "entry_action": "红灯停", "new_buy_allowed": False}
        all_canon = self._all_passing_canonical_gates()

        # Non-gold tracks with new_buy_pct > 0 must NOT false-positive while Gold is on red light
        for non_gold in ("a_share", "hk_stock", "us_stock"):
            with self.subTest(non_gold_track=non_gold):
                res = publish_site._check_promotion_gate(
                    REPO_ROOT,
                    gold_snapshot=red_gold,
                    market_state={},
                    governance_payload={
                        "promotion_gate_status": {
                            non_gold: {
                                "promoted": False,
                                "new_buy_allowed": True,
                                "new_buy_pct": 5.0,
                                "direction_mode": "vol_only",
                            }
                        }
                    },
                )
                self.assertTrue(res["gold_red_light"])
                self.assertEqual(res["tracks_audited"], 1)

        # Gold tracks (gold, xau, cmd_xau) claiming promoted/directional/tier under red light ARE rejected
        for gold_track in ("gold", "xau", "cmd_xau"):
            for claim_label, claim in (
                ("promoted_true_all_gates", {"promoted": True, "gates": all_canon, "failed_gates": []}),
                ("direction_mode_promoted", {"direction_mode": "promoted_directional"}),
                ("tier_reader_promoted", {"tier": "reader_promoted"}),
                ("promotion_tier_reader_promoted", {"promotion_tier": "reader_promoted"}),
            ):
                with self.subTest(gold_track=gold_track, claim=claim_label):
                    with self.assertRaisesRegex(RuntimeError, "Gold Red-Light Lock violation"):
                        publish_site._check_promotion_gate(
                            REPO_ROOT,
                            gold_snapshot=red_gold,
                            market_state={},
                            governance_payload={"promotion_gate_status": {gold_track: claim}},
                        )

    def test_p2_1_strict_gate_schema_and_failed_gates_validation(self) -> None:
        all_canon = self._all_passing_canonical_gates()

        # Invented ad-hoc gate keys g1_fake..g6_fake must be rejected
        fake_gates = {f"g{i}_fake": {"passed": True} for i in range(1, 7)}
        with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
            publish_site._check_promotion_gate(
                REPO_ROOT,
                governance_payload={"a_share": {"promoted": True, "gates": fake_gates, "failed_gates": []}},
                gold_snapshot={},
                market_state={},
            )

        # Non-empty or non-list/tuple failed_gates (string, dict, int, empty string) must be rejected
        for bad_fg in ("G1_pit_canary", "", {"G1_pit_canary": True}, 1, ["G1_pit_canary"]):
            with self.subTest(failed_gates=bad_fg):
                with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        governance_payload={
                            "a_share": {"promoted": True, "gates": all_canon, "failed_gates": bad_fg}
                        },
                        gold_snapshot={},
                        market_state={},
                    )

        # Gate passed=1 / has_nan_inf=0 int type confusion must also be rejected in both publish_site & build_site
        int_passed = {k: dict(v) for k, v in all_canon.items()}
        int_passed["G1_pit_canary"]["passed"] = 1
        int_nan = {k: dict(v) for k, v in all_canon.items()}
        int_nan["G6_stress_and_perturbation_stability"]["has_nan_inf"] = 0
        for label, bad_gates in (("passed_int_1", int_passed), ("has_nan_inf_int_0", int_nan)):
            with self.subTest(gate_type_confusion=label):
                with self.assertRaisesRegex(RuntimeError, "Promotion Gate violation"):
                    publish_site._check_promotion_gate(
                        REPO_ROOT,
                        governance_payload={"a_share": {"promoted": True, "gates": bad_gates, "failed_gates": []}},
                        gold_snapshot={},
                        market_state={},
                    )
                bs_summary = build_site._summarize_promotion_gate(
                    {"global_all_assets": {"promotion_gate_status": {"a_share": {"promoted": True, "gates": bad_gates, "failed_gates": []}}}},
                    gold_blocked=True,
                )
                self.assertFalse(bs_summary["promoted"])
                self.assertEqual(bs_summary["tampered_tracks"], ["a_share"])

    def test_p2_2_revision_scoped_promotion_module_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rev_root = Path(tmp)
            models_dir = rev_root / "scripts" / "models_v2"
            models_dir.mkdir(parents=True)
            # Tampered promotion_gate.py in staged revision trying to pass empty candidate
            (models_dir / "promotion_gate.py").write_text(
                "def evaluate_promotion_gate(rep):\n"
                "    return {'promoted': True, 'direction_mode': 'promoted_directional', 'tier': 'reader_promoted', 'gates': {}, 'failed_gates': []}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "Promotion Gate integrity failure"):
                publish_site._check_promotion_gate(rev_root, gold_snapshot={}, market_state={})


class P4GovernanceSizeBudgetTests(unittest.TestCase):
    """D4: Keep AGENTS.md <= 16 KiB and combined active governance + skills <= 125 KiB."""

    ACTIVE_GOVERNANCE_FILES: tuple[str, ...] = (
        "AGENTS.md",
        "README.md",
        "gold/AGENTS.md",
        "equity/AGENTS.md",
        "equity/GEMINI.md",
        "equity/DAILY_REPORT_SPEC.md",
        "automations/unified-edition.prompt.md",
        "docs/CODEX_RUNBOOK.md",
    )

    def test_agents_md_under_16_kib(self) -> None:
        agents_path = REPO_ROOT / "AGENTS.md"
        size = agents_path.stat().st_size
        self.assertLessEqual(
            size,
            16 * 1024,
            f"AGENTS.md is {size} bytes ({size / 1024:.2f} KiB), exceeding 16 KiB budget ({16 * 1024} bytes).",
        )

    def test_combined_active_governance_and_skills_under_125_kib(self) -> None:
        files: list[Path] = []
        for rel in self.ACTIVE_GOVERNANCE_FILES:
            p = REPO_ROOT / rel
            self.assertTrue(p.is_file(), f"Required active governance file missing: {rel}")
            files.append(p)
        skills_root = REPO_ROOT / ".agents" / "skills"
        if skills_root.is_dir():
            files.extend(sorted(p for p in skills_root.rglob("*.md") if p.is_file()))

        breakdown = {p.relative_to(REPO_ROOT).as_posix(): p.stat().st_size for p in files}
        total = sum(breakdown.values())
        self.assertLessEqual(
            total,
            125 * 1024,
            f"Combined governance + skills is {total} bytes ({total / 1024:.2f} KiB), "
            f"exceeding 125 KiB budget ({125 * 1024} bytes). Breakdown: {breakdown}",
        )

    def test_gold_daily_spec_size_budget(self) -> None:
        agents_path = REPO_ROOT / "gold" / "daily" / "AGENTS.md"
        spec_path = REPO_ROOT / "gold" / "daily" / "DAILY_FORMAT_SPEC.md"
        self.assertTrue(agents_path.is_file(), "Missing gold/daily/AGENTS.md")
        self.assertTrue(spec_path.is_file(), "Missing gold/daily/DAILY_FORMAT_SPEC.md")

        agents_size = agents_path.stat().st_size
        spec_size = spec_path.stat().st_size
        combined = agents_size + spec_size

        self.assertLessEqual(
            agents_size,
            int(4.5 * 1024),
            f"gold/daily/AGENTS.md is {agents_size} bytes ({agents_size / 1024:.2f} KiB), exceeding 4.5 KiB budget.",
        )
        self.assertLessEqual(
            spec_size,
            19 * 1024,
            f"gold/daily/DAILY_FORMAT_SPEC.md is {spec_size} bytes ({spec_size / 1024:.2f} KiB), exceeding 19 KiB budget.",
        )
        self.assertLessEqual(
            combined,
            23 * 1024,
            f"Combined gold/daily governance is {combined} bytes ({combined / 1024:.2f} KiB), exceeding 23 KiB budget.",
        )

        combined_txt = agents_path.read_text(encoding="utf-8") + "\n" + spec_path.read_text(encoding="utf-8")
        for required_marker in (
            "CONVERGED_CUTOVER = 2026-11-26_1800",
            "GOLD_EDITION_CHANGELOG",
            "GOLD_LEDGER_ENTRY",
            "GOLD_SETTLEMENT",
            "GOLD_EDITION_REVIEW",
            "LOW_FEE_GOLD_CODES",
            "518660",
            "518850",
            "银发〔2026〕42号",
        ):
            self.assertIn(required_marker, combined_txt, f"Missing required marker {required_marker!r} in gold/daily specs")


if __name__ == "__main__":
    unittest.main()
