from contextlib import redirect_stdout
from datetime import datetime, timedelta
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from equity.edition_plan import parse_edition_id, requires_weekend_news
from scripts import edition_research, edition_run, news_candidates, patch_state_dbs, review_evidence


class ReviewEvidenceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.edition = "2026-11-29_0730"
        self.gold_daily = "gold/daily/2026-11-29_0730_早报_黄金深度研报.md"
        self.eq_daily = "equity/daily/archive/2026-11/2026-11-27_1800_a_share_r2.md"
        self.us_daily = "equity/daily/2026-11-29_0730_us_stock.md"
        self.verified_source = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"
        self.excerpt = "美国财政部在官方利率表上公布当日收益率。"
        self.calculation = "同口径的前后两个收益率相差 7 个基点。"
        self.inference = "若利率继续上行，久期风险可能扩大。"
        self.support_excerpt = "财政部的同口径原始数据见利率表。"
        self.counter_excerpt = "短端变化体现另一机制，见有效联邦基金利率。"
        self.weekend_fact = "官方日程列明下次开市前的宏观披露。"
        self.policy_briefs = [
            {"id": "rates", "headline": '报告使用 "上一交易日" 的同口径收益率。',
             "summary": "晚班报告只使用美国财政部公布的已完成交易日利率。",
             "source_url": self.verified_source, "home_featured": True},
            {"id": "fed", "headline": "纽约联储公布上一工作日的有效联邦基金利率。",
             "summary": "有效联邦基金利率按上一工作日的成交样本计算并由纽约联储发布。",
             "source_url": "https://www.newyorkfed.org/markets/reference-rates/effr", "home_featured": True},
            {"id": "unfeatured", "headline": "其他资讯只在相关市场页显示。",
             "summary": "相同利率在美股收盘时段的市场监测清单中也会展示。",
             "affected_markets": ["us_stock"], "source_url": self.verified_source, "home_featured": False},
            {"id": "internal", "headline": "非新闻页范围的观察只供数据库使用。",
             "summary": "这项区域国债观察暂不显示在新闻雷达。",
             "affected_markets": ["rates_bonds_core"],
             "source_url": self.verified_source, "home_featured": False},
        ]
        paths = {
            market: f"daily/2026-11-27_1800_{market}_r2.md" for market in review_evidence.MARKETS
        }
        paths["a_share"] = self.eq_daily.removeprefix("equity/")
        paths["us_stock"] = self.us_daily.removeprefix("equity/")
        for path in (*review_evidence.FIXED_PATHS, self.gold_daily, *(f"equity/{p}" for p in paths.values())):
            self.write(path, "Fixture content\n")
        for path in (self.gold_daily, self.us_daily):
            self.write(path, self.manuscript())
        self.write(review_evidence.GOLD_CALENDAR_PATH, json.dumps({
            "as_of": self.edition[:10], "timezone": "Asia/Shanghai", "calendar_overrides": [],
        }))
        self.write(review_evidence.POLICY_CALENDAR_PATH, json.dumps({"policy_briefs": self.policy_briefs}))
        self.write(review_evidence.STATE_PATH, json.dumps({
            "edition_id": self.edition, "calendar_overrides": [], "markets": {
                market: {"latest_daily": path} for market, path in paths.items()
            },
        }))
        self.metrics = "gold/daily/rsi_metrics.json"
        self.patch = "gold/daily/_rsi_patch.json"
        self.dimensions = tuple(f"dimension_{index}" for index in range(6))
        self.write(self.metrics, json.dumps({"score_dimensions": self.dimensions, "runs": []}))

    def write(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def manuscript(self, *, weekend=False):
        support = self.support_excerpt.replace("利率表", f"[利率表]({self.verified_source})")
        counter = self.counter_excerpt.replace(
            "有效联邦基金利率", f"[有效联邦基金利率]({self.policy_briefs[1]['source_url']})",
        )
        weekend_section = (
            f"\n{review_evidence.WEEKEND_NEWS_HEADING}\n"
            f"\n{self.weekend_fact} [原始日程]({self.verified_source})\n"
        ) if weekend else ""
        return (
            f"{self.excerpt} [利率表]({self.verified_source})\n"
            f"{weekend_section}"
            "\n## 关键结论与失效条件\n"
            f"- **核心判断**：{self.inference}\n"
            "- **传导机制**：贴现利率影响久期风险。\n"
            f"- **支持证据**：{support}\n"
            f"- **反面证据**：{counter}\n"
            f"- **复算**：{self.calculation}\n"
            "- **失效条件**：未来两个交易日内若收益率降至 3.1%，重审该判断。\n"
        )

    def receipt(self, candidate):
        weekend_reports = {
            review_evidence.PUBLIC_DAILY_PATTERNS["equity"].fullmatch(Path(path).name)[2]: path
            for path in candidate["current_manuscripts"] if path.startswith("equity/")
        } if requires_weekend_news(parse_edition_id(candidate["edition_id"])) else {}
        paths = list(dict.fromkeys((self.gold_daily, self.us_daily, *weekend_reports.values())))
        checks = {
            check: {"evidence": f"Reviewed {check}", "files": [self.gold_daily]}
            for check in review_evidence.CHECK_IDS
        }
        checks["cross_track"]["files"] = ["gold/data_snapshot.json", review_evidence.STATE_PATH]
        claims = [
            {
                "file": path, "excerpt": excerpt, "kind": kind, "source_file": path,
                "source_url": self.verified_source, "verification": "核对发布日期与对应交易日。",
            }
            for path in paths
            for kind, excerpt in (
                ("fact", self.excerpt), ("calculation", self.calculation), ("inference", self.inference),
            )
        ]
        claims.extend({
            "file": path, "excerpt": excerpt, "kind": "fact", "source_file": path, "source_url": url,
            "verification": "核对两项原表内容与适用日期。",
        } for path in paths for excerpt, url in (
            (self.support_excerpt, self.verified_source),
            (self.counter_excerpt, self.policy_briefs[1]["source_url"]),
        ))
        claims.extend({
            "file": path, "excerpt": self.weekend_fact, "kind": "fact", "source_file": path,
            "source_url": self.verified_source, "verification": "核对官源给出的下一次公告和开市时点。",
        } for path in weekend_reports.values())
        claims.extend({
            "file": review_evidence.POLICY_CALENDAR_PATH, "source_file": review_evidence.POLICY_CALENDAR_PATH,
            "excerpt": brief["summary"], "policy_brief_id": brief["id"], "kind": "fact",
            "source_url": brief["source_url"], "verification": "核对发布时点和原公告的统计范围。",
        } for brief in self.policy_briefs[:3])
        checks["primary_sources"].update({
            "files": [*paths, review_evidence.POLICY_CALENDAR_PATH],
            "source_urls": list(dict.fromkeys(claim["source_url"] for claim in claims)),
            "claims": claims,
        })
        if "required_news_topics" in candidate:
            end = candidate["news_cutoff_cst"]
            checks["primary_sources"]["news_review"] = {
                "moves": [], "topics": [
                    {"topic": topic, "scope": scope + "，检查近期发布信息及当日有效窗口。",
                     "window_start": candidate["news_search_floor_cst"], "window_end": end,
                     "checked_at": end, "status": "no_change",
                     "sources": [{"url": f"https://www.federalreserve.gov/releases/{topic}/index.html", "result": "opened",
                                  "note": f"复核{scope}期间内公告列表和对应项目的最新计划。"}]}
                    for topic, scope in candidate["required_news_topics"].items()
                ],
            }
        coverage = {
            lane: {
                "lane": lane, "status": "no_change", "scope": f"{scope}，范围为上一班截点至本班。",
                "note": "复查原始发布页，没有新增公告影响上次记录。",
                "source_urls": [self.verified_source],
            }
            for lane, scope in review_evidence.RESEARCH_LANES.items()
        }
        for lane in candidate.get("required_research_sample_counts", []):
            coverage[lane]["sample_counts"] = {"planned": 5, "checked": 3}
        for lane, path in (("gold", self.gold_daily), ("us_stock", self.us_daily)):
            coverage[lane].update(
                status="verified", note="前后收盘口径已在来源数据表交叉核对。",
                evidence={"file": path, "excerpt": self.excerpt, "source_url": self.verified_source},
            )
        for lane, path in weekend_reports.items():
            coverage[lane].update(
                status="verified", note="按官方发布日程核对下一次开市前的新信息。",
                evidence={"file": path, "excerpt": self.weekend_fact, "source_url": self.verified_source},
            )
        return {
            "run_id": self.edition,
            "scores": {dimension: 5 for dimension in self.dimensions},
            "total_score": 30,
            "max_score": 30,
            "review_closure": {
                "reviewer_completed": True,
                "findings": [],
                "candidate_sha256": candidate["candidate_sha256"],
                "checks": checks,
                "research_coverage": list(coverage.values()),
            },
        }

    def inspect(self):
        return patch_state_dbs.inspect_state_dbs(self.root, "review-candidate")

    def write_news_seal(self, state, *, collection=None):
        from tests.research_edition_fixture import bind_empty_research

        bind_empty_research(self.root, state)
        directory = edition_research.DIRECTORY / self.edition
        files = {}
        if collection:
            relative = (directory / edition_research.NEWS_CANDIDATES_FILE).as_posix()
            document = {"edition_id": self.edition, "collection": collection,
                        "collection_sha256": edition_research._news_candidate_digest(collection)}
            raw = json.dumps(document)
            self.write(relative, raw)
            files[relative] = sha256(raw.encode()).hexdigest()
        self.write((directory / "evidence.json").as_posix(), json.dumps({"edition_id": self.edition, "files": files}))
        self.write(review_evidence.BACKFILL_STATE_PATHS["gold"], "{}")
        self.write(review_evidence.STATE_PATH, json.dumps(state))

    def validate(self, closure, candidate):
        review_evidence.validate_receipt(closure, candidate, "Gold", read=lambda path: (self.root / path).read_bytes())

    def test_forward_news_gate_binds_actual_receipt_window_and_requires_original_and_counter(self):
        self.edition = "2026-12-04_0730"
        self.gold_daily = f"gold/daily/{self.edition}_早报_黄金深度研报.md"
        self.us_daily = f"equity/daily/{self.edition}_us_stock.md"
        for path in (self.gold_daily, self.us_daily):
            self.write(path, self.manuscript())
        state = json.loads((self.root / review_evidence.STATE_PATH).read_bytes())
        state["edition_id"] = self.edition
        price_url = "https://www.nasdaq.com/market-activity/index/sox/historical"
        state["markets"]["us_stock"].update(latest_daily=self.us_daily.removeprefix("equity/"), index_matrix=[
            {"code": "SOX", "value": 7000, "change_pct": -2.59, "observation_date": "2026-12-03",
             "as_of": "2026-12-03 16:00 EST 常规收盘", "quote_status": "官收", "source_url": price_url},
        ])
        collection = {"started_at": "2026-12-04T07:31:00+08:00", "finished_at": "2026-12-04T07:32:00+08:00",
                      "sources": [{"name": "fed_press", "state": "没有符合时窗的线索"}], "candidates": []}
        self.write_news_seal(state, collection=collection)
        candidate = self.inspect()
        self.assertEqual(set(candidate["required_news_topics"]), set(news_candidates.TOPIC_LIMITS))
        [receipt] = candidate["news_discovery_receipts"]
        self.assertFalse(receipt["within_cutoff"])
        self.assertIn(receipt["file"], candidate["files"])
        [move] = candidate["required_news_moves"]
        self.assertEqual((move["id"], move["session"]), ("us_stock:SOX", "close"))
        closure = self.receipt(candidate)["review_closure"]
        review = closure["checks"]["primary_sources"]["news_review"]
        with self.assertRaisesRegex(ValueError, "遗漏异动"):
            self.validate(closure, candidate)
        original = {"url": self.verified_source, "result": "opened", "note": "复核收盘价与前一个交易日的比较基准。"}
        counter = {**original, "url": self.policy_briefs[1]["source_url"], "note": "相反方向的短端利率不能单独解释本次变化。"}
        observed = datetime.fromisoformat("2026-12-03T16:00:00-05:00")
        entry = {"id": move["id"], "session": "close", "observation": move["observation"],
                 "price": [{**original, "url": price_url}], "primary": [original], "counter": [counter],
                 "attribution": "supported", "assessment": "外部利率与相对强弱只能支持有限的归因。",
                 "proof": {"file": self.us_daily, "excerpt": self.inference, "source_url": self.verified_source},
                 "known_at": observed.isoformat()}
        review["moves"] = [entry]
        with self.assertRaisesRegex(ValueError, "绑定的实际收件"):
            self.validate(closure, candidate)
        candidate = {**candidate, "published_policy_briefs": [*candidate["published_policy_briefs"], {
            "source_urls": [self.verified_source], "timing": {"project_known_at": observed.isoformat()},
        }]}
        self.validate(closure, candidate)
        linked = {**candidate, "published_policy_briefs": [*candidate["published_policy_briefs"], {
            "source_urls": [self.verified_source], "timing": {"project_known_at": (observed - timedelta(seconds=1)).isoformat()},
        }]}
        with self.assertRaisesRegex(ValueError, "绑定的实际收件"):
            self.validate(closure, linked)
        for field, value, error in (
            ("session", "pre_market", "报价时段"),
            ("counter", [original], "单独反证"),
            ("counter", [{**original, "url": original["url"] + "?utm_source=counter#section"}], "单独反证"),
            ("counter", [original, {**counter, "result": "unavailable"}], "已核反证"),
            ("counter", [{**counter, "result": "unavailable"}], "已核反证"),
            ("price", [*entry["price"], original], "截点前原件"),
            ("price", [*entry["price"], {**original, "url": original["url"] + "?role=price"}], "截点前原件"),
            ("known_at", "2026-12-04T07:30:00.000001+08:00", "截点前原件"),
        ):
            with self.subTest(field=field, value=value):
                review["moves"] = [{**entry, field: value}]
                with self.assertRaisesRegex(ValueError, error):
                    self.validate(closure, candidate)
        review["moves"] = [{**entry, "known_at": (observed + timedelta(microseconds=1)).isoformat()}]
        with self.assertRaisesRegex(ValueError, "不晚于报价观察"):
            self.validate(closure, candidate)
        review["moves"] = [entry]
        other_sources = review["topics"][1]["sources"]
        common = review["topics"][0]["sources"][0]
        alias = common["url"].replace("/releases/", "/./%72eleases/")
        review["topics"][1]["sources"] = [{**common, "url": alias + "?section_alias=duplicate&utm_source=test#section",
                                         "note": "将同一公告改换核查说明仍属于重复来源。"}]
        with self.assertRaisesRegex(ValueError, "本主题的独立检索"):
            self.validate(closure, candidate)
        review["topics"][1]["sources"] = other_sources
        review["moves"] = [entry]
        topic = review["topics"][0]
        topic["sources"] = [{**original, "result": "unavailable"}]
        with self.assertRaisesRegex(ValueError, "失败时不得填无新增"):
            self.validate(closure, candidate)
        topic.update(status="verified", sources=[original], known_at=receipt["received_at"],
                     proof={"file": self.us_daily, "excerpt": self.excerpt, "source_url": self.verified_source})
        with self.assertRaisesRegex(ValueError, "截点前已知"):
            self.validate(closure, candidate)
        topic["known_at"] = candidate["news_cutoff_cst"]
        with self.assertRaisesRegex(ValueError, "绑定的实际收件"):
            self.validate(closure, candidate)
        topic["known_at"] = observed.isoformat()
        self.validate(closure, candidate)
        self.write(receipt["file"], "changed after the independent candidate was sealed")
        with self.assertRaises(ValueError):
            self.inspect()

    def test_stale_receipt_fails_and_re_review_preserves_prior_result(self):
        first = self.receipt(self.inspect())
        self.write(self.patch, json.dumps(first))
        patch_state_dbs.append_gold_rsi(self.root, keep_patch=True)
        original_bytes = (self.root / self.metrics).read_bytes()
        patch_state_dbs.append_gold_rsi(self.root, keep_patch=True)
        self.assertEqual((self.root / self.metrics).read_bytes(), original_bytes)

        self.write(self.eq_daily, "Corrected close for the carried-forward market\n")
        with self.assertRaisesRegex(ValueError, "candidate digest differs"):
            patch_state_dbs.append_gold_rsi(self.root)
        self.assertEqual((self.root / self.metrics).read_bytes(), original_bytes)

        second = self.receipt(self.inspect())
        self.write(self.patch, json.dumps(second))
        patch_state_dbs.append_gold_rsi(self.root)
        [current] = json.loads((self.root / self.metrics).read_bytes())["runs"]
        self.assertEqual(current["review_closure"], second["review_closure"])
        self.assertEqual(current["superseded_reviews"], [first])

    def test_coverage_requires_every_lane_and_grounded_evidence_for_new_manuscripts(self):
        candidate = self.inspect()
        self.assertEqual(set(candidate["required_research_coverage"]), set(review_evidence.RESEARCH_LANES))
        self.validate(self.receipt(candidate)["review_closure"], candidate)
        for error, mutate in (
            ("missing lanes: focus_stocks", lambda rows: rows.pop()),
            ("exactly once", lambda rows: rows.append(rows[0])),
            ("valid status", lambda rows: rows[0].update(status={})),
            ("checked scope and result", lambda rows: rows[0].update(scope="unknown")),
            ("direct public HTTPS", lambda rows: rows[0].update(source_urls=["https://secure.gov/"])),
            ("relevant candidate file and source", lambda rows: rows[0]["evidence"].update(file=self.us_daily)),
            ("relevant candidate file and source", lambda rows: rows[0]["evidence"].update(excerpt=self.inference)),
        ):
            with self.subTest(error=error):
                closure = self.receipt(candidate)["review_closure"]
                mutate(closure["research_coverage"])
                with self.assertRaisesRegex(ValueError, error):
                    self.validate(closure, candidate)
        closure = self.receipt(candidate)["review_closure"]
        gold = closure["research_coverage"][0]
        del gold["evidence"]
        gold["status"] = "no_change"
        with self.assertRaisesRegex(ValueError, "new manuscript requires"):
            self.validate(closure, candidate)

    def test_current_research_requires_explicit_sample_counts_on_the_four_counted_lanes(self):
        self.edition = "2026-11-29_1130"
        self.gold_daily = f"gold/daily/{self.edition}_午报_黄金深度研报.md"
        self.write(self.gold_daily, self.manuscript())
        state = json.loads((self.root / review_evidence.STATE_PATH).read_text())
        state["edition_id"] = self.edition
        self.us_daily = f"equity/daily/{self.edition}_us_stock.md"
        self.write(self.us_daily, self.manuscript(weekend=True))
        state["markets"]["us_stock"]["latest_daily"] = self.us_daily.removeprefix("equity/")
        self.write(review_evidence.STATE_PATH, json.dumps(state))
        candidate = self.inspect()
        self.assertEqual(candidate["required_research_sample_counts"], list(review_evidence.COUNTED_RESEARCH_LANES))
        self.validate(self.receipt(candidate)["review_closure"], candidate)
        for counts in (None, {"planned": True, "checked": 1}, {"planned": 4, "checked": 5}, {"planned": 4, "checked": -1}):
            with self.subTest(counts=counts):
                closure = self.receipt(candidate)["review_closure"]
                etfs = next(row for row in closure["research_coverage"] if row["lane"] == "etfs")
                etfs["sample_counts"] = counts
                with self.assertRaisesRegex(ValueError, "etfs requires sample_counts"):
                    self.validate(closure, candidate)
        closure = self.receipt(candidate)["review_closure"]
        etfs = next(row for row in closure["research_coverage"] if row["lane"] == "etfs")
        etfs["sample_counts"]["checked"] = 0
        for status in ("no_change", "verified"):
            with self.subTest(status=status):
                etfs["status"] = status
                with self.assertRaisesRegex(ValueError, "cannot report a checked result without a checked item"):
                    self.validate(closure, candidate)
        etfs["status"] = "no_change"
        etfs["sample_counts"]["planned"] = 0
        self.validate(closure, candidate)

    def test_coverage_market_closed_requires_calendar_planned_reuse_and_exchange_source(self):
        candidate = self.inspect()
        self.assertEqual(candidate["market_closed_research_lanes"], ["a_share", "hk_stock"])
        closure = self.receipt(candidate)["review_closure"]
        hk = next(row for row in closure["research_coverage"] if row["lane"] == "hk_stock")
        hk.update(status="market_closed", note="香港交易所交易日历确认周日休市。")
        with self.assertRaisesRegex(ValueError, "official exchange calendar source"):
            self.validate(closure, candidate)
        hk["source_urls"] = ["https://www.hkex.com.hk/Services/Trading-Hours-and-Severe-Weather-Arrangements"]
        self.validate(closure, candidate)
        hk["lane"] = "etfs"
        with self.assertRaisesRegex(ValueError, "calendar-planned market reuse"):
            self.validate(closure, candidate)

    def test_future_weekend_cannot_report_exchange_closure_as_market_research(self):
        self.edition = "2026-12-26_0730"
        self.gold_daily = f"gold/daily/{self.edition}_早报_黄金深度研报.md"
        self.write(self.gold_daily, self.manuscript())
        state = json.loads((self.root / review_evidence.STATE_PATH).read_text())
        holiday = {
            "date_cst": "2026-12-25", "type": "half_day", "markets_affected": ["us_stock"],
            "mode": "mode_2_watch_brief", "affected_sessions": ["2026-12-25_1800", self.edition],
        }
        state.update(edition_id=self.edition, calendar_overrides=[holiday])
        self.write_news_seal(state)
        candidate = self.inspect()
        self.assertEqual(candidate["market_closed_research_lanes"], [])
        holiday["type"] = "full_holiday"
        self.write(review_evidence.STATE_PATH, json.dumps(state))
        self.assertEqual(self.inspect()["market_closed_research_lanes"], [])

    def test_weekend_market_lanes_require_same_line_fact_and_source_in_current_news_section(self):
        self.edition = "2026-12-06_1800"
        self.gold_daily = f"gold/daily/{self.edition}_晚报_黄金深度研报.md"
        self.write(self.gold_daily, self.manuscript())
        state = json.loads((self.root / review_evidence.STATE_PATH).read_text())
        state["edition_id"] = self.edition
        for market, row in state["markets"].items():
            row["latest_daily"] = f"daily/{self.edition}_{market}.md"
            self.write(f"equity/{row['latest_daily']}", self.manuscript(weekend=True))
        self.us_daily = f"equity/{state['markets']['us_stock']['latest_daily']}"
        self.write_news_seal(state)
        candidate = self.inspect()
        self.assertEqual(len(candidate["current_manuscripts"]), 4)
        self.assertEqual(candidate["market_closed_research_lanes"], [])
        self.validate(self.receipt(candidate)["review_closure"], candidate)

        for market in review_evidence.MARKETS:
            for excerpt in (self.excerpt, self.calculation):
                with self.subTest(market=market, excerpt=excerpt):
                    closure = self.receipt(candidate)["review_closure"]
                    coverage = next(row for row in closure["research_coverage"] if row["lane"] == market)
                    coverage["evidence"]["excerpt"] = excerpt
                    with self.assertRaisesRegex(ValueError, f"{market} requires a fact and its direct source"):
                        self.validate(closure, candidate)

        self.write(self.us_daily, self.manuscript(weekend=True).replace(
            f"{self.weekend_fact} [原始日程]", f"{self.weekend_fact}\n[原始日程]",
        ))
        candidate = self.inspect()
        with self.assertRaisesRegex(ValueError, "same line"):
            self.validate(self.receipt(candidate)["review_closure"], candidate)

        disclosure = "已尝试读取官方公告原文，该条资料尚不能核实。"
        state["data_caveats"] = [{
            "id": "weekend_us_notice", "market": "us_stock", "item": disclosure,
            "next_review": "2026-12-07_0730",
        }]
        self.write(review_evidence.STATE_PATH, json.dumps(state))
        for text, accepted in ((disclosure, True), ("", False), (f"<!-- {disclosure} -->", False)):
            with self.subTest(pending_section=text):
                self.write(self.us_daily, self.manuscript(weekend=True).replace(
                    f"{self.weekend_fact} [原始日程]({self.verified_source})", text,
                ))
                candidate = self.inspect()
                closure = self.receipt(candidate)["review_closure"]
                claims = closure["checks"]["primary_sources"]["claims"]
                claims[:] = [
                    claim for claim in claims if (claim["file"], claim["excerpt"]) != (self.us_daily, self.weekend_fact)
                ]
                coverage = next(row for row in closure["research_coverage"] if row["lane"] == "us_stock")
                del coverage["evidence"]
                coverage.update(status="pending", backfill={"track": "equity", "id": "weekend_us_notice"})
                if accepted:
                    self.validate(closure, candidate)
                else:
                    with self.assertRaisesRegex(ValueError, "requires a nonempty"):
                        self.validate(closure, candidate)

    def test_imminent_policy_events_require_matching_schedule_and_source_receipts(self):
        self.edition = "2026-11-30_0730"
        self.gold_daily = f"gold/daily/{self.edition}_早报_黄金深度研报.md"
        self.write(self.gold_daily, self.manuscript())
        state = json.loads((self.root / review_evidence.STATE_PATH).read_text())
        state["edition_id"] = self.edition
        self.us_daily = f"equity/daily/{self.edition}_us_stock.md"
        self.write(self.us_daily, self.manuscript())
        state["markets"]["us_stock"]["latest_daily"] = self.us_daily.removeprefix("equity/")
        self.write(review_evidence.STATE_PATH, json.dumps(state))
        url = "https://www.bls.gov/schedule/2026/12_sched.htm"
        event = {
            "event_id": "employment", "title": "下次公布职位空缺数据", "date_cst": "2026-12-01",
            "end_date_cst": "2026-12-01", "time_cst": "23:00", "date_precision": "exact", "source_url": url,
        }
        later = dict(event, event_id="later", date_cst="2026-12-07", end_date_cst="2026-12-07")
        self.write(review_evidence.POLICY_CALENDAR_PATH, json.dumps({
            "policy_briefs": self.policy_briefs, "events": [event, later],
        }))
        candidate = self.inspect()
        self.assertEqual(candidate["policy_events_to_verify"], [event])
        closure = self.receipt(candidate)["review_closure"]
        with self.assertRaisesRegex(ValueError, "missing imminent policy events: employment"):
            self.validate(closure, candidate)
        sources = closure["checks"]["primary_sources"]
        sources["source_urls"].append(url)
        check = {field: value for field, value in event.items() if field not in {"title", "date_precision"}}
        check["verification"] = "按官方排期确认当地时区及折算的北京时间。"
        sources["schedule_checks"] = [check]
        self.validate(closure, candidate)
        for field, bad in (("date_cst", "2026-12-02"), ("time_cst", "22:00"), ("source_url", self.verified_source)):
            with self.subTest(field=field):
                sources["schedule_checks"] = [dict(check, **{field: bad})]
                with self.assertRaisesRegex(ValueError, "outstanding event's date, time and source"):
                    self.validate(closure, candidate)

    def test_candidate_cli_keeps_review_scope_before_large_policy_inventory(self):
        policy_briefs = [
            dict(self.policy_briefs[0], id=f"brief-{index}", summary="较长的政策背景与待核摘要。" * 90)
            for index in range(60)
        ]
        self.write(review_evidence.POLICY_CALENDAR_PATH, json.dumps({"policy_briefs": policy_briefs}))
        output = StringIO()
        with patch.object(patch_state_dbs, "REPO_ROOT", self.root), redirect_stdout(output):
            self.assertEqual(patch_state_dbs.main(["--inspect", "review-candidate"]), 0)
        raw = output.getvalue()
        self.assertGreater(len(raw), 50_000)
        candidate = json.loads(raw)
        self.assertEqual(len(candidate["published_policy_briefs"]), 60)
        self.assertEqual(list(candidate)[:6], [
            "edition_id", "candidate_sha256", "current_manuscripts", "check_ids",
            "required_research_coverage", "market_closed_research_lanes",
        ])

    def test_coverage_pending_requires_scoped_current_disclosure_due_in_a_later_edition(self):
        caveat = {"id": "gold_close", "market": "gold", "item": "原始日表待公布", "next_review": "2026-11-29_1130"}
        path = review_evidence.BACKFILL_STATE_PATHS["gold"]
        self.write(path, json.dumps({"edition_id": self.edition, "data_caveats": [caveat]}))
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        gold = closure["research_coverage"][0]
        del gold["evidence"]
        gold.update(status="pending", backfill={"track": "gold", "id": "gold_close"})
        self.validate(closure, candidate)
        for field, value in (("market", "us_stock"), ("next_review", self.edition)):
            with self.subTest(field=field):
                self.write(path, json.dumps({"edition_id": self.edition, "data_caveats": [dict(caveat, **{field: value})]}))
                candidate = self.inspect()
                closure["candidate_sha256"] = candidate["candidate_sha256"]
                with self.assertRaisesRegex(ValueError, "matching disclosed data caveat"):
                    self.validate(closure, candidate)

    def test_source_outage_cannot_be_marked_no_change_and_uses_public_followup(self):
        self.edition = "2026-11-30_0730"
        self.gold_daily = f"gold/daily/{self.edition}_早报_黄金深度研报.md"
        self.write(self.gold_daily, self.manuscript())
        state = json.loads((self.root / review_evidence.STATE_PATH).read_text())
        outage = {
            "kind": "source_outage", "reason": "交易所公告服务中断", "backfill_id": "nyse_service",
            "evidence_url": "https://www.nyse.com/", "next_review_session": "2026-11-30_1130",
        }
        public = {
            "id": "pending_nyse_releases", "market": "us_stock", "item": "美股交易所公告暂不可取",
            "next_review": "2026-11-30_1800",
        }
        state.update(
            edition_id=self.edition, data_caveats=[public],
            publication_exceptions={"edition_id": self.edition, "markets": {"us_stock": outage}},
            pending_backfills=[{
                "id": outage["backfill_id"], "market": "us_stock", "item": outage["reason"],
                "due_session": outage["next_review_session"],
            }],
        )
        self.write(review_evidence.STATE_PATH, json.dumps(state))
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        us = next(row for row in closure["research_coverage"] if row["lane"] == "us_stock")
        del us["evidence"]
        us["status"] = "no_change"
        with self.assertRaisesRegex(ValueError, "source_outage requires pending"):
            self.validate(closure, candidate)
        us.update(
            status="pending", backfill={"track": "equity", "id": public["id"]},
            source_urls=["https://www.nyse.com/market-status"], note="交易所公告原始页面持续不可取。",
        )
        with self.assertRaisesRegex(ValueError, "corresponding equity disclosure's review slot"):
            self.validate(closure, candidate)
        public["next_review"] = outage["next_review_session"]
        self.write(review_evidence.STATE_PATH, json.dumps(state))
        candidate = self.inspect()
        closure["candidate_sha256"] = candidate["candidate_sha256"]
        self.validate(closure, candidate)

    def test_depth_review_checks_the_exact_calculation_and_judgment_from_the_visible_section(self):
        self.write(
            self.gold_daily,
            self.manuscript() + "\n## 另一个模型\n久期降低时，同口径两条利率相差十个基点。\n",
        )
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        gold_calculation = closure["checks"]["primary_sources"]["claims"][1]
        gold_calculation["excerpt"] = "久期降低时，同口径两条利率相差十个基点。"
        with self.assertRaisesRegex(ValueError, "exact 复算 as calculation"):
            self.validate(closure, candidate)
        gold_calculation["excerpt"] = self.calculation
        self.validate(closure, candidate)

    def test_depth_evidence_requires_both_complete_claims_with_sources_on_the_correct_rows(self):
        candidate = self.inspect()
        for path in (self.gold_daily, self.us_daily):
            for label, sentence, other_source in (
                ("支持证据", self.support_excerpt, self.policy_briefs[1]["source_url"]),
                ("反面证据", self.counter_excerpt, self.verified_source),
            ):
                with self.subTest(path=path, label=label):
                    closure = self.receipt(candidate)["review_closure"]
                    facts = closure["checks"]["primary_sources"]["claims"]
                    claim = next(row for row in facts if row["file"] == path and row["excerpt"] == sentence)
                    source = claim["source_url"]
                    facts.remove(claim)
                    with self.assertRaisesRegex(ValueError, f"exact {label} as fact"):
                        self.validate(closure, candidate)
                    facts.append(claim)
                    claim["source_url"] = other_source
                    with self.assertRaisesRegex(ValueError, f"exact {label} as fact"):
                        self.validate(closure, candidate)
                    claim["source_url"] = source
                    claim["source_file"] = self.us_daily if path == self.gold_daily else self.gold_daily
                    with self.assertRaisesRegex(ValueError, f"exact {label} as fact"):
                        self.validate(closure, candidate)
                    claim["source_file"] = path
                    claim["excerpt"] = sentence[:-1]
                    with self.assertRaisesRegex(ValueError, f"exact {label} as fact"):
                        self.validate(closure, candidate)
                    claim["excerpt"] = sentence
                    self.validate(closure, candidate)

    def test_each_visible_source_on_an_evidence_row_needs_its_own_review(self):
        extra = "https://fred.stlouisfed.org/series/DFII10"
        manuscript = self.manuscript().replace(
            "。\n- **反面证据**", f"；[实际收益率历史数据]({extra})。\n- **反面证据**",
        )
        self.write(self.gold_daily, manuscript)
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        sources = closure["checks"]["primary_sources"]
        support = next(
            row for row in sources["claims"] if row["file"] == self.gold_daily and row["excerpt"] == self.support_excerpt
        )
        support["excerpt"] = self.support_excerpt[:-1] + "；实际收益率历史数据。"
        with self.assertRaisesRegex(ValueError, "exact 支持证据 as fact.*DFII10"):
            self.validate(closure, candidate)
        sources["source_urls"].append(extra)
        sources["claims"].append(dict(support, source_url=extra))
        self.validate(closure, candidate)

    def test_publication_requires_the_same_coverage_on_both_tracks(self):
        candidate = self.inspect()
        gold_review = self.receipt(candidate)
        equity_review = self.receipt(candidate)
        equity_coverage = equity_review["review_closure"]["research_coverage"]
        equity_coverage.reverse()
        other_metrics_path = "equity/state/rsi_metrics.json"
        self.write(self.metrics, json.dumps({"runs": [gold_review]}))
        self.write(other_metrics_path, json.dumps({"runs": [equity_review]}))
        edition_run.check_edition_reviews(self.edition, root=self.root)
        equity_coverage[0]["note"] = "另一份台账将核对范围缩减为公告首页。"
        self.write(other_metrics_path, json.dumps({"runs": [equity_review]}))
        with self.assertRaisesRegex(ValueError, "research_coverage differs"):
            edition_run.check_edition_reviews(self.edition, root=self.root)

    def test_shared_review_reader_rejects_ambiguous_keys_and_nonfinite_numbers(self):
        for raw in (b'{"runs":[],"runs":[]}', b'{"runs":[{"score":1e400}]}'):
            with self.assertRaises(ValueError):
                review_evidence.read_review_book(raw)

    def test_shared_receipt_binds_only_the_same_signed_gold_candidate(self):
        candidate = self.inspect()
        gold = self.receipt(candidate)
        equity = self.receipt(candidate)
        closure = equity["review_closure"]
        del closure["checks"]["primary_sources"]
        del closure["research_coverage"]
        closure[review_evidence.GOLD_RECEIPT_REF] = review_evidence.gold_receipt_digest(gold)
        other = "equity/state/rsi_metrics.json"
        self.write(self.metrics, json.dumps({"runs": [gold]}))
        self.write(other, json.dumps({"runs": [equity]}))
        edition_run.check_edition_reviews(self.edition, root=self.root)
        for field, value in ((review_evidence.GOLD_RECEIPT_REF, "a" * 64), ("research_coverage", []),
                             ("candidate_sha256", "f" * 64), ("reuse_gold_source_evidence", True)):
            with self.subTest(field=field):
                tampered = {**equity, "review_closure": {**closure, field: value}}
                self.write(other, json.dumps({"runs": [tampered]}))
                with self.assertRaises(ValueError):
                    edition_run.check_edition_reviews(self.edition, root=self.root)
        self.write(other, json.dumps({"runs": [equity]}))
        # A replacement with valid but different evidence is still a different signature.
        original = json.dumps({"runs": [gold]})
        gold["review_closure"]["checks"]["cross_track"]["evidence"] += "补充检查。"
        self.write(self.metrics, json.dumps({"runs": [gold]}))
        with self.assertRaisesRegex(ValueError, "gold source receipt digest"):
            edition_run.check_edition_reviews(self.edition, root=self.root)

        def tree():
            subprocess.check_call(["git", "add", "gold", "equity"], cwd=self.root)
            return subprocess.check_output(["git", "write-tree"], cwd=self.root, text=True).strip()

        subprocess.check_call(["git", "init", "-q"], cwd=self.root)
        bad_tree = tree()
        self.write(self.metrics, original)
        good_tree = tree()
        with patch.object(edition_run, "ROOT", self.root):
            edition_run.check_edition_reviews(self.edition, sha=good_tree)
            with self.assertRaisesRegex(ValueError, "gold source receipt digest"):
                edition_run.check_edition_reviews(self.edition, sha=bad_tree)

    def test_superseded_gold_is_available_to_history_but_not_for_current_signoff(self):
        candidate = self.inspect()
        previous = self.receipt(candidate)
        equity = self.receipt(candidate)
        current = self.receipt(candidate)
        previous["review_closure"]["candidate_sha256"] = "1" * 64
        current["superseded_reviews"] = [previous]
        old = self.receipt(candidate)
        old["review_closure"]["candidate_sha256"] = "1" * 64
        for item, source in ((equity, current), (old, previous)):
            closure = item["review_closure"]
            del closure["research_coverage"]
            del closure["checks"]["primary_sources"]
            closure[review_evidence.GOLD_RECEIPT_REF] = review_evidence.gold_receipt_digest(source)
        equity["superseded_reviews"] = [old]
        review_evidence.check_shared_review_history({"runs": [equity]}, {"runs": [current]})
        with self.assertRaisesRegex(ValueError, "gold source receipt digest"):
            review_evidence.resolve_equity_receipt(old, current)
        previous["total_score"] = 8
        with self.assertRaisesRegex(ValueError, "gold source receipt digest"):
            review_evidence.check_shared_review_history({"runs": [equity]}, {"runs": [current]})

    def test_partial_and_out_of_candidate_check_evidence_are_rejected(self):
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        del closure["checks"]["primary_sources"]
        with self.assertRaisesRegex(ValueError, "exactly these five checks"):
            self.validate(closure, candidate)

        closure = self.receipt(candidate)["review_closure"]
        closure["checks"]["cross_track"]["files"] = ["not-reviewed.md"]
        with self.assertRaisesRegex(ValueError, "candidate file paths"):
            self.validate(closure, candidate)

        for url in (
            "https://example.invalid/notice", "https://financial.example.com/notice",
            "https://research.local/notice", "https://home.treasury.gov:bad/notice",
            "https://home.treasury.gov/",
            "https://www..treasury.gov/notice", "https://-www.treasury.gov/notice",
            "https://home.treasury.gov/%JH",
        ):
            with self.subTest(url=url):
                closure = self.receipt(candidate)["review_closure"]
                closure["checks"]["primary_sources"]["source_urls"] = [url]
                with self.assertRaisesRegex(ValueError, "public HTTPS source URLs"):
                    self.validate(closure, candidate)

    def test_claims_must_identify_real_excerpt_and_attached_source_for_each_new_manuscript(self):
        candidate = self.inspect()
        self.assertEqual(candidate["current_manuscripts"], [self.gold_daily, self.us_daily])
        for bad_key, value, message in (
            ("excerpt", "猜测下周一定上涨。", "excerpt does not match"),
            ("verification", "ok", "substantive excerpt and verification note"),
            ("kind", "confirmed_forecast", "requires kind"),
            ("source_url", self.verified_source.removesuffix("-rates"), "does not match a citation"),
        ):
            with self.subTest(bad_key=bad_key):
                closure = self.receipt(candidate)["review_closure"]
                sources = closure["checks"]["primary_sources"]
                sources["claims"][0][bad_key] = value
                if bad_key == "source_url":
                    sources["source_urls"].append(value)
                with self.assertRaisesRegex(ValueError, message):
                    self.validate(closure, candidate)

        closure = self.receipt(candidate)["review_closure"]
        claims = closure["checks"]["primary_sources"]["claims"]
        claims[:] = [entry for entry in claims if not (entry["file"] == self.us_daily and entry["kind"] == "calculation")]
        with self.assertRaisesRegex(ValueError, "must review a fact, calculation and inference"):
            self.validate(closure, candidate)
        claims[:] = [entry for entry in claims if entry["file"] != self.us_daily]
        with self.assertRaisesRegex(ValueError, "missing claims for current manuscripts"):
            self.validate(closure, candidate)

        self.write(self.gold_daily, f"<!-- {self.excerpt} {self.verified_source} -->\n")
        candidate = self.inspect()
        with self.assertRaisesRegex(ValueError, "excerpt does not match"):
            self.validate(self.receipt(candidate)["review_closure"], candidate)

        self.write(self.gold_daily, f"```text\n{self.excerpt}\n{self.verified_source}\n```\n")
        candidate = self.inspect()
        with self.assertRaisesRegex(ValueError, "excerpt does not match"):
            self.validate(self.receipt(candidate)["review_closure"], candidate)

    def test_published_policy_claims_must_check_the_card_summary_and_its_own_source(self):
        candidate = self.inspect()
        self.assertEqual(candidate["featured_policy_briefs"], [
            {"id": brief["id"], "headline": brief["headline"], "source_urls": [brief["source_url"]]}
            for brief in self.policy_briefs[:2]
        ])
        self.assertEqual(candidate["published_policy_briefs"], [
            {"id": brief["id"], "headline": brief["headline"], "summary": brief["summary"],
             "source_urls": [brief["source_url"]]}
            for brief in self.policy_briefs[:3]
        ])
        self.validate(self.receipt(candidate)["review_closure"], candidate)

        closure = self.receipt(candidate)["review_closure"]
        claims = closure["checks"]["primary_sources"]["claims"]
        claims[-2]["source_url"] = self.verified_source
        with self.assertRaisesRegex(ValueError, "source URL does not belong to policy brief fed"):
            self.validate(closure, candidate)

        closure = self.receipt(candidate)["review_closure"]
        claims = closure["checks"]["primary_sources"]["claims"]
        claims[-1]["excerpt"] = self.policy_briefs[0]["headline"]
        with self.assertRaisesRegex(ValueError, "headline or summary of its policy_brief_id"):
            self.validate(closure, candidate)

        closure = self.receipt(candidate)["review_closure"]
        claims = closure["checks"]["primary_sources"]["claims"]
        claims[-1]["kind"] = "inference"
        with self.assertRaisesRegex(ValueError, "missing summary facts for published policy briefs: unfeatured"):
            self.validate(closure, candidate)

        closure = self.receipt(candidate)["review_closure"]
        closure["checks"]["primary_sources"]["claims"][-1]["excerpt"] = self.policy_briefs[2]["headline"]
        with self.assertRaisesRegex(ValueError, "missing summary facts for published policy briefs: unfeatured"):
            self.validate(closure, candidate)

        closure = self.receipt(candidate)["review_closure"]
        closure["checks"]["primary_sources"]["claims"].pop()
        with self.assertRaisesRegex(ValueError, "missing summary facts for published policy briefs: unfeatured"):
            self.validate(closure, candidate)

    def test_one_excerpt_cannot_count_as_two_types_with_different_urls(self):
        source2 = self.policy_briefs[1]["source_url"]
        gold = self.root / self.gold_daily
        self.write(self.gold_daily, gold.read_text() + f"[辅助行情]({source2})\n")
        candidate = self.inspect()
        for excerpt in (self.excerpt, self.excerpt[:-1], self.excerpt[2:-2]):
            with self.subTest(excerpt=excerpt):
                closure = self.receipt(candidate)["review_closure"]
                calculation = closure["checks"]["primary_sources"]["claims"][1]
                calculation.update(excerpt=excerpt, source_url=source2)
                with self.assertRaisesRegex(ValueError, "same claim excerpt as multiple kinds"):
                    self.validate(closure, candidate)

    def test_policy_claim_can_quote_its_complete_multiline_summary(self):
        self.policy_briefs[0]["summary"] = "前一段汇总普通国债。\n\n之后的摘要说明实际利率。"
        self.write(review_evidence.POLICY_CALENDAR_PATH, json.dumps({"policy_briefs": self.policy_briefs}))
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        self.validate(closure, candidate)
        closure["checks"]["primary_sources"]["claims"][-3]["excerpt"] = self.policy_briefs[0]["summary"].splitlines()[0]
        with self.assertRaisesRegex(ValueError, "missing summary facts for published policy briefs: rates"):
            self.validate(closure, candidate)

    def test_every_published_policy_source_needs_its_own_fact_including_the_main_link(self):
        extra = "https://www.federalreserve.gov/releases/h41/current/"
        brief = self.policy_briefs[0]
        brief["source_urls"] = [extra]
        self.write(review_evidence.POLICY_CALENDAR_PATH, json.dumps({"policy_briefs": self.policy_briefs}))
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        with self.assertRaisesRegex(ValueError, r"unverified published policy source.*rates"):
            self.validate(closure, candidate)

        check = closure["checks"]["primary_sources"]
        original = next(row for row in check["claims"] if row.get("policy_brief_id") == "rates")
        extra_fact = dict(original, source_url=extra, excerpt="公布的已完成交易日利率")
        check["source_urls"].append(extra)
        check["claims"].append(extra_fact)
        self.validate(closure, candidate)

        # A full-summary receipt citing only the supplement must still review the main URL.
        original["source_url"] = extra
        with self.assertRaisesRegex(ValueError, r"unverified published policy source.*rates"):
            self.validate(closure, candidate)

    def test_resolved_backfill_must_link_the_exact_current_fact_and_source(self):
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        recheck = {
            "kind": "data_caveats", "id": "overnight_rates", "status": "resolved",
            "source_url": self.verified_source, "note": "已经核对待披露的原始利率表。",
        }
        closure["backfill_rechecks"] = [recheck]
        with self.assertRaisesRegex(ValueError, "resolved backfill overnight_rates.*file and excerpt"):
            self.validate(closure, candidate)

        recheck.update(file=self.gold_daily, excerpt=self.inference)
        with self.assertRaisesRegex(ValueError, "resolved backfill overnight_rates.*verified fact or calculation"):
            self.validate(closure, candidate)
        recheck.update(excerpt=self.excerpt, source_url=self.policy_briefs[1]["source_url"])
        with self.assertRaisesRegex(ValueError, "resolved backfill overnight_rates.*verified fact or calculation"):
            self.validate(closure, candidate)
        recheck["source_url"] = self.verified_source
        self.validate(closure, candidate)

    def test_distinct_claim_excerpts_can_share_part_of_their_text(self):
        self.excerpt = "已公布的当日收益率使用相同统计口径。"
        self.calculation = "使用相同统计口径复算后，二者相差七个基点。"
        for rel in (self.gold_daily, self.us_daily):
            self.write(rel, self.manuscript())
        candidate = self.inspect()
        self.validate(self.receipt(candidate)["review_closure"], candidate)

    def test_markdown_source_must_be_a_renderable_link_target(self):
        source2 = self.policy_briefs[1]["source_url"]
        for markup in (
            f"[同时提到 {self.verified_source} 的链接]({source2})",
            f"`[原始利率]({self.verified_source})`",
            f"[原始利率]`分隔内容`({self.verified_source})",
            f"[   ]({self.verified_source})",
            f"<code>[原始利率]({self.verified_source})</code>",
            f"<strong>[原始利率]({self.verified_source})</strong>",
            f"<{self.verified_source}>",
            f"原始文件 {self.verified_source}",
        ):
            with self.subTest(markup=markup):
                self.write(self.gold_daily, f"{self.excerpt} {markup}\n{self.calculation}\n{self.inference}\n")
                candidate = self.inspect()
                with self.assertRaisesRegex(ValueError, "does not match a citation link target"):
                    self.validate(self.receipt(candidate)["review_closure"], candidate)

    def test_markdown_claim_cannot_appear_only_in_the_hidden_link_target(self):
        hidden = "only-a-hidden-clause-in-a-link"
        before = (self.root / self.gold_daily).read_text()
        self.write(self.gold_daily, before + f"[背景]({self.verified_source}?q={hidden})\n")
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        closure["checks"]["primary_sources"]["claims"][0]["excerpt"] = hidden
        with self.assertRaisesRegex(ValueError, "excerpt does not match"):
            self.validate(closure, candidate)

    def test_backtick_code_uses_the_same_boundaries_as_the_portal(self):
        for rel in (self.gold_daily, self.us_daily):
            previous = (self.root / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                self.write(rel, f"{self.excerpt}\n    ```text\n[利率表]({self.verified_source})\n\t```\n"
                                f"{self.calculation}\n{self.inference}\n")
                candidate = self.inspect()
                with self.assertRaisesRegex(ValueError, "does not match a citation link target"):
                    self.validate(self.receipt(candidate)["review_closure"], candidate)
                self.write(rel, "````text\n示例代码\n```end\n" + previous)
                candidate = self.inspect()
                self.validate(self.receipt(candidate)["review_closure"], candidate)
            self.write(rel, previous)

    def test_historical_slot_revisions_keep_the_original_receipt_contract(self):
        candidate = self.inspect()
        closure = self.receipt(candidate)["review_closure"]
        primary = closure["checks"]["primary_sources"]
        primary["claims"] = [
            entry for entry in primary["claims"] if entry["file"] in (self.gold_daily, self.us_daily)
            and entry["excerpt"] in (self.excerpt, self.inference)
        ]
        primary["source_urls"] = [self.verified_source]
        for edition in ("2026-11-28_1800", "2026-11-28_1800_r2"):
            with self.subTest(edition=edition):
                legacy_candidate = {**candidate, "edition_id": edition}
                self.validate(closure, legacy_candidate)

    def test_backfill_recheck_is_required_before_ingestion_and_on_exact_commit(self):
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Review Test", "-c", "user.email=review@example.invalid", *args],
                cwd=self.root, text=True,
            ).strip()

        previous = "2026-11-28_1800"
        gold_path = review_evidence.BACKFILL_STATE_PATHS["gold"]
        equity_path = review_evidence.STATE_PATH
        current_equity = json.loads((self.root / equity_path).read_bytes())
        self.write(gold_path, json.dumps({"edition_id": previous, "data_caveats": [
            {"id": "overnight_rates", "market": "gold", "item": "等待利率原表", "next_review": "2026-11-30_1800"},
        ]}))
        self.write(equity_path, json.dumps({**current_equity, "edition_id": previous, "pending_backfills": [
            {"market": "us_stock", "item": "等待融资数据", "due_session": "2026-11-30_1800"},
        ]}))
        git("init", "-q")
        git("add", "gold", "equity")
        git("commit", "-qm", "Previous edition with pending source data")
        base = git("rev-parse", "HEAD")

        self.write(gold_path, json.dumps({"edition_id": self.edition, "data_caveats": []}))
        self.write(equity_path, json.dumps({**current_equity, "pending_backfills": [
            {"market": "us_stock", "item": "等待融资数据", "due_session": "2026-11-30_1800"},
        ]}))
        candidate = self.inspect()
        self.assertEqual(candidate["previous_backfills"]["gold"][0]["id"], "overnight_rates")
        self.assertTrue(candidate["previous_backfills"]["equity"][0]["id"].startswith("legacy-"))

        missing = self.receipt(candidate)
        self.write(self.patch, json.dumps(missing))
        with self.assertRaisesRegex(ValueError, "overnight_rates disappeared"):
            patch_state_dbs.append_gold_rsi(self.root)
        self.assertEqual(json.loads((self.root / self.metrics).read_bytes())["runs"], [])

        # A real commit with a valid candidate digest but missing closure must still fail.
        equity_metrics = "equity/state/rsi_metrics.json"
        for key in (self.metrics, equity_metrics):
            self.write(key, json.dumps({"score_dimensions": self.dimensions, "runs": [missing]}))
        git("add", "gold", "equity")
        git("commit", "-qm", "Incorrectly dropped a pending backfill")
        rejected = git("rev-parse", "HEAD")
        with patch.object(edition_run, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "overnight_rates disappeared"):
                edition_run.check_edition_reviews(self.edition, sha=rejected, base_sha=base)

        closed = self.receipt(candidate)
        closed["review_closure"]["backfill_rechecks"] = [{
            "kind": "data_caveats", "id": "overnight_rates", "status": "resolved",
            "source_url": self.verified_source, "note": "已核对上一个交易日的完整利率原表。",
            "file": self.gold_daily, "excerpt": self.excerpt,
        }]
        self.write(self.metrics, json.dumps({"score_dimensions": self.dimensions, "runs": [closed]}))
        git("add", self.metrics)
        git("commit", "-qm", "Record the verified disposition")
        accepted = git("rev-parse", "HEAD")
        with patch.object(edition_run, "ROOT", self.root):
            edition_run.check_edition_reviews(self.edition, sha=accepted, base_sha=base)

    def test_backfill_carry_and_roll_forward_preserve_market_identifier_and_evidence(self):
        legacy_edition = "2026-11-28_1800"
        row = {"market": "us_stock", "item": "等待融资数据", "due_session": self.edition}
        previous = json.dumps({"edition_id": legacy_edition, "pending_backfills": [row]}).encode()
        prior_id = next(iter(review_evidence.previous_backfills(self.edition, "equity", previous).values()))["id"]
        evidence = {"kind": "pending_backfills", "id": prior_id, "status": "still_pending",
                    "source_url": self.verified_source, "note": "原始网页仍未公布该交易日的完整数据。"}

        def verify(current_rows, decision=None, baseline=previous):
            closure = {"backfill_rechecks": [decision]} if decision else {}
            current = json.dumps({"edition_id": self.edition, "pending_backfills": current_rows}).encode()
            review_evidence.validate_backfill_rechecks(closure, self.edition, "equity", baseline, current)

        deferred = dict(row, due_session="2026-11-29_1130")
        with self.assertRaisesRegex(ValueError, "requires a still_pending recheck"):
            verify([deferred])
        verify([deferred], evidence)
        verify([dict(deferred, id=prior_id, item="补查原始融资公告")], evidence)
        with self.assertRaisesRegex(ValueError, "cannot change market"):
            verify([dict(deferred, id=prior_id, market="hk_stock")], evidence)
        with self.assertRaisesRegex(ValueError, "specific public HTTPS evidence"):
            verify([deferred], dict(evidence, source_url="https://home.treasury.gov/"))
        with self.assertRaisesRegex(ValueError, "slot after the current edition"):
            verify([row], evidence)
        with self.assertRaisesRegex(ValueError, "remain open after a resolved recheck"):
            verify([deferred], dict(evidence, status="resolved"))
        future = json.dumps({"edition_id": legacy_edition, "pending_backfills": [deferred]}).encode()
        verify([deferred], baseline=future)
        with self.assertRaisesRegex(ValueError, "requires a still_pending recheck"):
            verify([dict(deferred, id=prior_id, item="更换成下一周的申购资料")], baseline=future)
        verify([dict(deferred, id=prior_id, item="等待  融资数据")], evidence, baseline=future)
        self.assertEqual(review_evidence.previous_backfills("2026-11-28_1800_r2", "gold", b"legacy history"), {})

    def test_current_backfills_are_checked_without_prior_items(self):
        previous = b'{"edition_id":"2026-11-28_1800"}'
        row = {"market": "us_stock", "item": "首次登记融资资料", "due_session": self.edition}
        current = json.dumps({"edition_id": self.edition, "pending_backfills": [row]}).encode()
        with self.assertRaisesRegex(ValueError, "slot after the current edition"):
            review_evidence.validate_backfill_rechecks({}, self.edition, "equity", previous, current)
        with self.assertRaisesRegex(ValueError, "backfill_rechecks must be an array"):
            review_evidence.validate_backfill_rechecks({"backfill_rechecks": {}}, self.edition, "equity", previous, current)

    def test_backfill_review_window_must_reach_the_announced_source_release(self):
        schedule = {
            "not_before_cst": "2026-12-01 04:30",
            "source_url": "https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm",
        }
        row = {"id": "gold-cot", "market": "gold", "item": "等待假日后公布的持仓周报",
               "next_review": "2026-11-30_1800", "release_schedule": schedule}
        previous = b'{"edition_id":"2026-11-28_1800"}'

        def check(item, prior=previous, closure=None):
            current = json.dumps({"edition_id": self.edition, "data_caveats": [item]}).encode()
            review_evidence.validate_backfill_rechecks(closure or {}, self.edition, "gold", prior, current)

        with self.assertRaisesRegex(ValueError, "review window ends before the scheduled source release"):
            check(row)
        corrected = {**row, "next_review": "2026-12-01_0730"}
        check(corrected)
        check({**row, "release_schedule": {**schedule, "not_before_cst": "2026-12-01 00:00"}})
        with self.assertRaisesRegex(ValueError, "invalid Beijing release time"):
            check({**row, "release_schedule": {**schedule, "not_before_cst": "2026-11-31 04:30"}})
        with self.assertRaisesRegex(ValueError, "official direct URL"):
            check({**row, "release_schedule": {**schedule, "source_url": "https://www.cftc.gov/"}})
        with self.assertRaisesRegex(ValueError, "still_pending recheck"):
            check(corrected, json.dumps({"edition_id": "2026-11-28_1800",
                                         "data_caveats": [{key: value for key, value in corrected.items()
                                                           if key != "release_schedule"}]}).encode())

    def test_caveat_rewording_cannot_change_reader_disclosure_without_recheck(self):
        row = {"id": "awaiting-daily", "market": "gold", "item": "等待原始日表", "next_review": "2026-11-29_1130",
               "detail": "原表尚未发布。", "impact": "暂不能判断当日价格。", "category": "delayed_official", "severity": "info"}
        previous = json.dumps({"edition_id": "2026-11-28_1800", "data_caveats": [row]}).encode()
        evidence = {"kind": "data_caveats", "id": row["id"], "status": "still_pending",
                    "source_url": self.verified_source, "note": "原始交易日表仍待公布，复核了对价格使用的影响。"}
        for field in ("detail", "impact", "category", "severity"):
            with self.subTest(field=field):
                current = json.dumps({"edition_id": self.edition, "data_caveats": [{**row, field: "changed"}]}).encode()
                with self.assertRaisesRegex(ValueError, "still_pending recheck"):
                    review_evidence.validate_backfill_rechecks({}, self.edition, "gold", previous, current)
                review_evidence.validate_backfill_rechecks(
                    {"backfill_rechecks": [evidence]}, self.edition, "gold", previous, current,
                )

    def test_same_slot_revision_cannot_drop_backfills_from_published_edition(self):
        row = {"id": "awaiting-daily", "market": "gold", "item": "等待原始日表", "next_review": "2026-11-29_1130"}
        previous = json.dumps({"edition_id": self.edition, "data_caveats": [row]}).encode()
        revised = self.edition + "_r2"
        current = json.dumps({"edition_id": revised, "data_caveats": []}).encode()
        with self.assertRaisesRegex(ValueError, "awaiting-daily disappeared"):
            review_evidence.validate_backfill_rechecks({}, revised, "gold", previous, current)

    def test_publication_review_gate_reads_the_exact_commit_and_rejects_changed_candidate(self):
        older = "equity/daily/archive/2026-11/2026-11-20_1800_hk_stock.md"
        self.write(older, "Reviewed older Hong Kong report\n")
        receipt = self.receipt(self.inspect())
        for path in (self.metrics, "equity/state/rsi_metrics.json"):
            self.write(path, json.dumps({"runs": [receipt]}))
        self.write("gold/daily/scratch/" + Path(self.gold_daily).name, "Draft outside the publication tree\n")
        edition_run.check_edition_reviews(self.edition, root=self.root)

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Review Test", "-c", "user.email=review@example.invalid", *args],
                cwd=self.root, text=True,
            ).strip()

        git("init", "-q")
        git("add", "gold", "equity")
        git("commit", "-qm", "Reviewed content")
        accepted = git("rev-parse", "HEAD")
        self.write(older, "Changed older Hong Kong report\n")
        git("add", older)
        git("commit", "-qm", "Changed an archived report outside the latest group")
        changed_archive = git("rev-parse", "HEAD")
        self.write(self.gold_daily, "Later correction，复核后再提交。\n")
        git("add", self.gold_daily)
        git("commit", "-qm", "Changed candidate")
        rejected = git("rev-parse", "HEAD")

        with self.assertRaisesRegex(ValueError, "candidate digest differs"):
            edition_run.check_edition_reviews(self.edition, root=self.root)
        with patch.object(edition_run, "ROOT", self.root):
            edition_run.check_edition_reviews(self.edition, sha=accepted)
            for sha in (changed_archive, rejected):
                with self.subTest(sha=sha), self.assertRaisesRegex(ValueError, "candidate digest differs"):
                    edition_run.check_edition_reviews(self.edition, sha=sha)

    def test_archive_move_is_not_an_edit_but_any_historical_change_invalidates_the_receipt(self):
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Review Test", "-c", "user.email=review@example.invalid", *args],
                cwd=self.root, text=True,
            ).strip()

        day = "2026-11-20_1800"
        old_gold = f"gold/daily/{day}_晚报_黄金深度研报.md"
        old_equity = f"equity/daily/archive/2026-11/{day}_us_stock.md"
        archive_gold = f"gold/daily/archive/2026-11/{Path(old_gold).name}"
        self.write("gold/data_snapshot.json", json.dumps({"edition_id": self.edition}))
        self.write(old_gold, "历史黄金稿原文\n")
        self.write(old_equity, "历史美股稿原文\n")
        git("init", "-q")
        git("add", "gold", "equity")
        git("commit", "-qm", "Earlier daily reports")

        original = self.inspect()
        self.assertIn(old_gold, original["files"])
        self.assertIn(old_equity, original["files"])
        self.assertEqual(original["changed_historical_manuscripts"], [])
        (self.root / archive_gold).parent.mkdir(parents=True, exist_ok=True)
        (self.root / old_gold).rename(self.root / archive_gold)
        moved = self.inspect()
        self.assertEqual(moved["changed_historical_manuscripts"], [])
        self.assertEqual(moved["files"][archive_gold], original["files"][old_gold])

        closure = self.receipt(moved)["review_closure"]
        self.write(archive_gold, "移档时意外修改黄金历史稿\n")
        self.write(old_equity, "另一篇权益历史稿也被修改\n")
        edited = self.inspect()
        self.assertEqual(edited["changed_historical_manuscripts"], [
            {"path": old_equity, "status": "modified"},
            {"path": archive_gold, "status": "modified"},
        ])
        with self.assertRaisesRegex(ValueError, "candidate digest differs"):
            self.validate(closure, edited)

        self.write("gold/daily/scratch/" + Path(old_gold).name, "站点不构建的临时稿\n")
        self.assertEqual(self.inspect()["candidate_sha256"], edited["candidate_sha256"])
        (self.root / old_equity).unlink()
        self.assertIn({"path": old_equity, "status": "removed"}, self.inspect()["changed_historical_manuscripts"])

    def test_historical_addition_requires_claim_and_removal_reason_at_ingestion_and_published_commit(self):
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Review Test", "-c", "user.email=review@example.invalid", *args],
                cwd=self.root, text=True,
            ).strip()

        old = "gold/daily/2026-11-20_1800_晚报_黄金深度研报.md"
        added = "equity/daily/archive/2026-11/2026-11-20_1800_hk_stock.md"
        self.write("gold/data_snapshot.json", json.dumps({"edition_id": self.edition}))
        self.write(old, "旧稿将随勘误移除。\n")
        git("init", "-q")
        git("add", "gold", "equity")
        git("commit", "-qm", "Approved baseline")
        base = git("rev-parse", "HEAD")
        (self.root / old).unlink()
        self.write(added, f"{self.excerpt} [利率表]({self.verified_source})\n")
        candidate = self.inspect()
        draft = self.receipt(candidate)
        self.write(self.patch, json.dumps(draft))
        with self.assertRaisesRegex(ValueError, "must cite evidence for a claim in the changed historical manuscript"):
            patch_state_dbs.append_gold_rsi(self.root)
        for rel in (self.metrics, "equity/state/rsi_metrics.json"):
            self.write(rel, json.dumps({"score_dimensions": self.dimensions, "runs": [draft]}))
        git("add", "gold", "equity")
        git("commit", "-qm", "Attempt to bypass older report review")
        with patch.object(edition_run, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "must cite evidence for a claim in the changed historical manuscript"):
                edition_run.check_edition_reviews(self.edition, sha=git("rev-parse", "HEAD"), base_sha=base)

        closure = draft["review_closure"]
        primary = closure["checks"]["primary_sources"]
        primary["files"].append(added)
        primary["claims"].append({**primary["claims"][0], "file": added, "source_file": added})
        for rel in (self.metrics, "equity/state/rsi_metrics.json"):
            self.write(rel, json.dumps({"score_dimensions": self.dimensions, "runs": [draft]}))
        git("add", self.metrics, "equity/state/rsi_metrics.json")
        git("commit", "-qm", "Fill missing article evidence")
        with patch.object(edition_run, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "must document why this historical manuscript was removed"):
                edition_run.check_edition_reviews(self.edition, sha=git("rev-parse", "HEAD"), base_sha=base)

        closure["historical_removals"] = [{"file": old, "reason": "旧稿交易日期错误，复核后撤下并在档案页保留更正说明。"}]
        for rel in (self.metrics, "equity/state/rsi_metrics.json"):
            self.write(rel, json.dumps({"score_dimensions": self.dimensions, "runs": [draft]}))
        git("add", self.metrics, "equity/state/rsi_metrics.json")
        git("commit", "-qm", "Record the reviewed archive correction and removal")
        with patch.object(edition_run, "ROOT", self.root):
            edition_run.check_edition_reviews(self.edition, sha=git("rev-parse", "HEAD"), base_sha=base)

    def test_archived_ledgers_rendered_in_scorecard_are_part_of_the_digest(self):
        read_by_scorecard = (
            "gold/daily/archive/CHANGELOG_2026_11.md",
            "gold/daily/archive/2026/old/AUDIT_LOG_2026_11.md",
            "equity/daily/archive/2026-11/CHANGELOG_2026_11.md",
        )
        for path in read_by_scorecard:
            self.write(path, "历史账本原文。\n")
        self.write("equity/daily/archive/AUDIT_LOG_2026_11.md", "不发布的权益审计文件。\n")
        original = self.inspect()
        self.assertTrue(set(read_by_scorecard) <= set(original["files"]))
        self.assertNotIn("equity/daily/archive/AUDIT_LOG_2026_11.md", original["files"])
        closure = self.receipt(original)["review_closure"]
        for path in read_by_scorecard:
            with self.subTest(path=path):
                self.write(path, "晚于盲审写入的账本改动。\n")
                with self.assertRaisesRegex(ValueError, "candidate digest differs"):
                    self.validate(closure, self.inspect())
                self.write(path, "历史账本原文。\n")

    def test_compact_rsi_metrics_lossless_cas_hydration_and_cross_track_dedup(self):
        from scripts import compact_rsi_metrics
        from scripts.gir_core import cas

        cand = self.inspect()
        base_run = self.receipt(cand)
        old_run = json.loads(json.dumps(base_run))
        old_run["run_id"] = "2026-11-30_1800"
        old_run["review_closure"]["research_coverage"] = [
            {"lane": "gold", "status": "no_change", "scope": "覆盖黄金主要数据与公告核验", "note": "核验结论一致无新增变化", "source_urls": [self.verified_source]}
        ]
        superseded = json.loads(json.dumps(old_run))
        superseded["review_closure"]["candidate_sha256"] = "b" * 64
        old_run["superseded_reviews"] = [superseded]

        recent_run = json.loads(json.dumps(base_run))
        recent_run["run_id"] = self.edition
        recent_run["review_closure"]["research_coverage"] = [
            {"lane": "gold", "status": "no_change", "scope": "覆盖当班黄金主要数据与公告核验", "note": "最新一期核验一致", "source_urls": [self.verified_source]}
        ]

        gold_book = {
            "schema_version": "1.0",
            "score_dimensions": list(self.dimensions),
            "runs": [old_run, recent_run],
        }
        equity_book = {
            "schema_version": "1.0",
            "score_dimensions": list(self.dimensions),
            "runs": [json.loads(json.dumps(old_run)), json.loads(json.dumps(recent_run))],
        }
        self.write("gold/daily/rsi_metrics.json", json.dumps(gold_book, indent=2, ensure_ascii=False))
        self.write("equity/state/rsi_metrics.json", json.dumps(equity_book, indent=2, ensure_ascii=False))

        # Apply compaction keeping only latest 1 run inline
        plan = compact_rsi_metrics.apply_compaction(self.root, keep_inline=1)
        self.assertGreater(plan["saved_bytes"], 0)
        self.assertEqual(plan["stats"]["equity_gold_ref_deduped"], 2)
        self.assertEqual(plan["stats"]["equity_superseded_gold_ref_deduped"], 1)
        self.assertEqual(plan["stats"]["primary_sources_offloaded"], 1)
        self.assertEqual(plan["stats"]["research_coverage_offloaded"], 1)
        self.assertEqual(plan["stats"]["superseded_offloaded"], 2)

        # Raw disk ledger has CAS refs on old run and keeps latest 1 run inline
        raw_gold = review_evidence.load_rsi_metrics(
            self.root / "gold/daily/rsi_metrics.json", root=self.root, hydrate=False, allow_repo_fallback=False
        )
        self.assertIn(review_evidence.PRIMARY_SOURCES_CAS_REF, raw_gold["runs"][0]["review_closure"]["checks"])
        self.assertIn(review_evidence.RESEARCH_COVERAGE_CAS_REF, raw_gold["runs"][0]["review_closure"])
        self.assertIn(review_evidence.SUPERSEDED_REVIEWS_CAS_REF, raw_gold["runs"][0])
        self.assertIn("primary_sources", raw_gold["runs"][1]["review_closure"]["checks"])
        self.assertIn("research_coverage", raw_gold["runs"][1]["review_closure"])

        # One-run-per-line formatting check: runs lines == 2 compact lines
        gold_lines = (self.root / "gold/daily/rsi_metrics.json").read_text(encoding="utf-8").splitlines()
        run_lines = [line for line in gold_lines if line.startswith('    {"run_id":')]
        self.assertEqual(len(run_lines), 2)

        # Full hydration restores bit-for-bit identical gold book & valid cross-track digests
        hydrated_gold = review_evidence.load_rsi_metrics(
            self.root / "gold/daily/rsi_metrics.json", root=self.root, hydrate=True, allow_repo_fallback=False
        )
        self.assertEqual(hydrated_gold, gold_book)
        self.assertEqual(
            review_evidence.gold_receipt_digest(raw_gold["runs"][0], root=self.root),
            review_evidence.gold_receipt_digest(old_run),
        )

        # Equity book verifies cross-track history & expands identically via resolve_equity_receipt
        raw_equity = review_evidence.load_rsi_metrics(
            self.root / "equity/state/rsi_metrics.json", root=self.root, hydrate=False, allow_repo_fallback=False
        )
        review_evidence.check_shared_review_history(raw_equity, raw_gold, root=self.root)
        expanded_old = review_evidence.resolve_equity_receipt(raw_equity["runs"][0], raw_gold["runs"][0], root=self.root)
        self.assertEqual(expanded_old, old_run["review_closure"])

        # Idempotent second apply + verify_compaction pass cleanly
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=1)
        verified = compact_rsi_metrics.verify_compaction(self.root)
        self.assertTrue(verified["verified"])
        self.assertEqual(verified["gold_source_receipt_refs"], 3)

        # Tampering with a sharded CAS blob fails verification immediately
        ps_sha = raw_gold["runs"][0]["review_closure"]["checks"][review_evidence.PRIMARY_SOURCES_CAS_REF]
        blob_path = review_evidence.review_receipt_path(self.root, ps_sha)
        blob_path.write_bytes(cas.compress_json_gz(b'{"tampered":true}\n'))
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            compact_rsi_metrics.verify_compaction(self.root)

    def test_commit_tree_sha_hydrates_from_git_tree_never_working_tree(self):
        import shutil
        from scripts import compact_rsi_metrics
        from scripts.gir_core import cas

        cand = self.inspect()
        gold_run = self.receipt(cand)
        equity_run = self.receipt(cand)
        self.write("gold/daily/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": [gold_run]}))
        self.write("equity/state/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": [equity_run]}))

        # Offload all closure receipts to equity/state/review_receipts/
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=0)
        raw_gold = review_evidence.load_rsi_metrics(
            self.root / "gold/daily/rsi_metrics.json", root=self.root, hydrate=False
        )
        ps_sha = raw_gold["runs"][0]["review_closure"]["checks"][review_evidence.PRIMARY_SOURCES_CAS_REF]
        blob_path = review_evidence.review_receipt_path(self.root, ps_sha)
        self.assertTrue(blob_path.is_file())

        def write_tree() -> str:
            subprocess.check_call(["git", "add", "-A", "gold", "equity"], cwd=self.root)
            return subprocess.check_output(["git", "write-tree"], cwd=self.root, text=True).strip()

        subprocess.check_call(["git", "init", "-q"], cwd=self.root)
        good_tree = write_tree()

        # Tamper blob and build a bad_tree
        good_blob_bytes = blob_path.read_bytes()
        blob_path.write_bytes(cas.compress_json_gz(b'{"tampered":true}\n'))
        bad_tree = write_tree()

        # Remove entire working-tree review_receipts directory: good_tree must STILL pass via git blobs!
        shutil.rmtree(self.root / "equity/state/review_receipts")
        with patch.object(edition_run, "ROOT", self.root):
            edition_run.check_edition_reviews(self.edition, sha=good_tree)

        # Restore valid working-tree blob: bad_tree must STILL fail (never leaks working-tree bytes!)
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        blob_path.write_bytes(good_blob_bytes)
        with patch.object(edition_run, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                edition_run.check_edition_reviews(self.edition, sha=bad_tree)

    def test_alternate_root_isolation_disables_repo_fallback_by_default(self):
        from scripts import compact_rsi_metrics

        cand = self.inspect()
        gold_run = self.receipt(cand)
        self.write("gold/daily/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": [gold_run]}))
        self.write("equity/state/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": [gold_run]}))
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=0)

        raw_bytes = (self.root / "gold/daily/rsi_metrics.json").read_bytes()
        raw_book = json.loads(raw_bytes)
        raw_run = raw_book["runs"][0]
        raw_closure = raw_run["review_closure"]
        ps_sha = raw_closure["checks"][review_evidence.PRIMARY_SOURCES_CAS_REF]

        with tempfile.TemporaryDirectory() as other_tmp:
            alt_root = Path(other_tmp)
            # Even if REPO_ROOT has the blob (patch REPO_ROOT -> self.root), explicit alt_root MUST NOT fall back!
            with patch.object(review_evidence, "REPO_ROOT", self.root):
                with self.assertRaises(FileNotFoundError):
                    review_evidence.read_review_receipt_blob(ps_sha, root=alt_root)
                with self.assertRaises(FileNotFoundError):
                    review_evidence.hydrate_closure(raw_closure, root=alt_root)
                with self.assertRaises(FileNotFoundError):
                    review_evidence.hydrate_run(raw_run, root=alt_root)
                with self.assertRaises(FileNotFoundError):
                    review_evidence.hydrate_review_book(raw_book, root=alt_root)
                with self.assertRaises(FileNotFoundError):
                    review_evidence.read_review_book(raw_bytes, root=alt_root)

                # Explicit allow_repo_fallback=True still works when intentionally requested
                hydrated = review_evidence.read_review_book(raw_bytes, root=alt_root, allow_repo_fallback=True)
                self.assertIn("primary_sources", hydrated["runs"][0]["review_closure"]["checks"])

    def test_append_rsi_metrics_compact_formatting_and_superseded_sha256_preservation(self):
        from scripts import compact_rsi_metrics

        # 1. First append produces one-run-per-line compact formatting
        first = self.receipt(self.inspect())
        self.write(self.patch, json.dumps(first))
        patch_state_dbs.append_gold_rsi(self.root)
        lines = (self.root / self.metrics).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len([line for line in lines if line.startswith('    {"run_id":')]), 1)

        # 2. Second review supersedes first; then compact so existing run uses CAS refs + superseded_reviews_sha256
        self.write(self.eq_daily, "Updated carry-forward manuscript v2\n")
        second = self.receipt(self.inspect())
        self.write(self.patch, json.dumps(second))
        patch_state_dbs.append_gold_rsi(self.root, keep_patch=True)
        self.write("equity/state/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": []}))
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=0)

        compacted_bytes = (self.root / self.metrics).read_bytes()
        compacted_run = json.loads(compacted_bytes)["runs"][0]
        self.assertIn(review_evidence.SUPERSEDED_REVIEWS_CAS_REF, compacted_run)
        self.assertNotIn("superseded_reviews", compacted_run)

        # 3. Idempotent retry of the same second receipt keeps compacted bytes intact & does not lose superseded_reviews_sha256
        patch_state_dbs.append_gold_rsi(self.root, keep_patch=True)
        self.assertEqual((self.root / self.metrics).read_bytes(), compacted_bytes)

        # 4. Third review on the compacted run preserves BOTH first (hydrated from superseded_reviews_sha256) and second
        self.write(self.eq_daily, "Updated carry-forward manuscript v3\n")
        third = self.receipt(self.inspect())
        self.write(self.patch, json.dumps(third))
        patch_state_dbs.append_gold_rsi(self.root)

        final_lines = (self.root / self.metrics).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len([line for line in final_lines if line.startswith('    {"run_id":')]), 1)
        final_run = json.loads((self.root / self.metrics).read_bytes())["runs"][0]
        self.assertEqual(final_run["review_closure"], third["review_closure"])
        self.assertEqual(final_run["superseded_reviews"], [first, second])

    def test_cas_trailing_newline_symlink_parents_max_depth_and_compact_hygiene(self):
        from scripts import compact_rsi_metrics
        from scripts.gir_core import cas
        from scripts.gir_core.json_io import canonical_bytes, sha256_bytes

        # 1. Trailing newline rejected by cas.validate_sha256
        with self.assertRaises(ValueError):
            cas.validate_sha256("a" * 64 + "\n")
        with self.assertRaises(ValueError):
            cas.validate_sha256("A" * 64)

        # 2. _r0 / _r1 rejected by tightened review_evidence regexes
        self.assertIsNone(review_evidence.GOLD_DAILY_RE.fullmatch("2026-12-01_0730_早报_黄金深度研报_r0.md"))
        self.assertIsNone(review_evidence.GOLD_DAILY_RE.fullmatch("2026-12-01_0730_早报_黄金深度研报_r1.md"))
        self.assertIsNotNone(review_evidence.GOLD_DAILY_RE.fullmatch("2026-12-01_0730_早报_黄金深度研报_r2.md"))
        self.assertIsNone(review_evidence.PUBLIC_DAILY_PATTERNS["equity"].fullmatch("2026-12-01_0730_a_share_r0.md"))
        self.assertIsNone(review_evidence.PUBLIC_DAILY_PATTERNS["equity"].fullmatch("2026-12-01_0730_a_share_r1.md"))
        self.assertIsNotNone(review_evidence.PUBLIC_DAILY_PATTERNS["equity"].fullmatch("2026-12-01_0730_a_share_r2.md"))
        self.assertEqual(review_evidence._equity_edition("equity/daily/2026-12-01_0730_a_share_r2.md"), "2026-12-01_0730_r2")

        # 3. Intermediate symlink parent guard in cas.py & review_evidence.py
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            real_store = base / "real_store"
            digest, target, disk_bytes = cas.write_cas_json(real_store, {"ok": True}, compress=True)
            real_shard = real_store / digest[:2]
            real_shard.mkdir(parents=True)
            real_blob = real_shard / target.name
            real_blob.write_bytes(disk_bytes)

            link_parent = base / "link_parent"
            link_parent.symlink_to(real_store)
            with self.assertRaisesRegex(ValueError, "symlink"):
                cas.cas_path(link_parent / digest[:2], digest, root=base)
            with self.assertRaisesRegex(ValueError, "symlink"):
                cas.checked_object_bytes(link_parent / digest[:2] / target.name, root=base)

            # Symlinked review_receipts dir in review_evidence.read_review_receipt_blob
            (base / "equity/state").mkdir(parents=True)
            (base / "equity/state/review_receipts").symlink_to(real_store)
            with self.assertRaisesRegex(ValueError, "symlink"):
                review_evidence.read_review_receipt_blob(digest, root=base)

        # 4. hydrate_run max_depth recursion guard for superseded_reviews_sha256
        def write_receipt(payload) -> str:
            raw = canonical_bytes(payload)
            d = sha256_bytes(raw)
            p = review_evidence.review_receipt_path(self.root, d)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(cas.compress_json_gz(raw))
            return d

        node = {"run_id": self.edition, "level": 9}
        for lvl in range(8, -1, -1):
            ref = write_receipt([node])
            node = {"run_id": self.edition, "level": lvl, review_evidence.SUPERSEDED_REVIEWS_CAS_REF: ref}
        with self.assertRaisesRegex(ValueError, "max_depth"):
            review_evidence.hydrate_run(node, root=self.root)
        # Increasing max_depth allows deeper valid chain
        hydrated_deep = review_evidence.hydrate_run(node, root=self.root, max_depth=10)
        self.assertEqual(hydrated_deep["level"], 0)

        # 5. compact_rsi_metrics: misplaced shard blob, broken symlink, and empty shard pruning
        cand = self.inspect()
        gold_run = self.receipt(cand)
        self.write("gold/daily/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": [gold_run]}))
        self.write("equity/state/rsi_metrics.json", json.dumps({"score_dimensions": list(self.dimensions), "runs": [gold_run]}))
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=0)
        raw_gold = review_evidence.load_rsi_metrics(self.root / "gold/daily/rsi_metrics.json", root=self.root, hydrate=False)
        ps_sha = raw_gold["runs"][0]["review_closure"]["checks"][review_evidence.PRIMARY_SOURCES_CAS_REF]
        valid_blob = review_evidence.review_receipt_path(self.root, ps_sha)

        # Misplaced shard blob (wrong 2-char prefix) must fail verify_compaction
        wrong_prefix = "00" if ps_sha[:2] != "00" else "ff"
        misplaced = self.root / review_evidence.REVIEW_RECEIPTS_DIR / wrong_prefix / valid_blob.name
        misplaced.parent.mkdir(parents=True, exist_ok=True)
        misplaced.write_bytes(valid_blob.read_bytes())
        with self.assertRaisesRegex(ValueError, "Misplaced"):
            compact_rsi_metrics.verify_compaction(self.root)

        # Applying compaction cleans up stale/misplaced blob AND prunes empty 2-char shard dir!
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=0)
        self.assertFalse(misplaced.exists())
        self.assertFalse(misplaced.parent.exists())

        # Broken symlink inside review_receipts must fail verify_compaction
        broken_link = self.root / review_evidence.REVIEW_RECEIPTS_DIR / "aa" / "broken.json.gz"
        broken_link.parent.mkdir(parents=True, exist_ok=True)
        broken_link.symlink_to(self.root / "does_not_exist.json.gz")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            compact_rsi_metrics.verify_compaction(self.root)
        broken_link.unlink()
        broken_link.parent.rmdir()

    def test_gold_lint_readability_verifies_cas_receipt_hydration(self):
        import importlib.util
        from scripts import compact_rsi_metrics
        from scripts.gir_core import cas

        spec = importlib.util.spec_from_file_location("gold_lint_cas_test", Path(__file__).resolve().parents[1] / "gold/lint_readability.py")
        lint_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lint_mod)

        cand = self.inspect()
        gold_run = self.receipt(cand)
        gold_run["scores"] = dict.fromkeys(lint_mod.RSI_REQUIRED_SCORE_KEYS, 5)
        self.write("gold/daily/RSI_PLAYBOOK.md", "# Playbook\nTier B / Tier C\n")
        self.write("gold/daily/rsi_metrics.json", json.dumps({"score_dimensions": list(lint_mod.RSI_REQUIRED_SCORE_KEYS), "runs": [gold_run]}))
        self.write("equity/state/rsi_metrics.json", json.dumps({"score_dimensions": list(lint_mod.RSI_REQUIRED_SCORE_KEYS), "runs": []}))
        compact_rsi_metrics.apply_compaction(self.root, keep_inline=0)

        with patch.object(lint_mod, "RSI_PLAYBOOK_PATH", self.root / "gold/daily/RSI_PLAYBOOK.md"), \
             patch.object(lint_mod, "RSI_METRICS_PATH", self.root / "gold/daily/rsi_metrics.json"):
            errs, warns = [], []
            lint_mod.check_rsi_artifacts(errs, warns)
            self.assertEqual(errs, [], errs)

            # Corrupt CAS blob -> gold linter MUST report error
            raw_gold = json.loads((self.root / "gold/daily/rsi_metrics.json").read_bytes())
            ps_sha = raw_gold["runs"][0]["review_closure"]["checks"][review_evidence.PRIMARY_SOURCES_CAS_REF]
            review_evidence.review_receipt_path(self.root, ps_sha).write_bytes(cas.compress_json_gz(b'{"bad":1}\n'))
            errs2, warns2 = [], []
            lint_mod.check_rsi_artifacts(errs2, warns2)
            self.assertTrue(any("CAS" in e for e in errs2), errs2)


if __name__ == "__main__":
    unittest.main()
