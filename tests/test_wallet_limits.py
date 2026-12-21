"""Run the shipped JavaScript in Node, including the input and copy handlers."""
from pathlib import Path
import shutil
import subprocess
import unittest

APP = (Path(__file__).resolve().parents[1] / "scripts/web_assets/app.js").read_text(encoding="utf8")


@unittest.skipUnless(shutil.which("node"), "Node required for wallet tests")
class WalletLimitTests(unittest.TestCase):
    def run_js(self, code):
        result = subprocess.run(["node"], input="""
const isFiniteNum = Number.isFinite, escHtml = String;
Date.now = () => Date.parse("2026-12-15T22:10:00+08:00");
const expiry = "2026-12-16T00:00:00+08:00";
const assert = require("node:assert/strict");
""" + code, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_whole_yuan_caps_and_bucket_conservation(self):
        plan = APP[APP.index("const PROFILES = {"):APP.index("    function currentWalletPlan()")]
        self.run_js(plan + """
const wCfg = {gold_left_ok:true,gold_codes:["518660","518850"],expires_at:expiry, gold_left_cap_pct:3.27, eq_cap_pct:28.83};
let curWan = 10, curProfile = 'balanced';
assert.equal(computeWalletPlan().goldAmt,3270);
assert.equal(computeWalletPlan(2800).goldNewAmt,470);
assert.equal(computeWalletPlan(3269.10).goldNewAmt,0);
assert.equal(computeWalletPlan(3270).goldNewAmt,0);
assert.equal(computeWalletPlan(3271).goldAmt,3271);
for (const bad of [NaN,-1,100001]) assert.ok(computeWalletPlan(bad).error);
curWan = 1;
assert.equal(computeWalletPlan().goldAmt,327);
assert.equal(computeWalletPlan().trancheText,"¥98.10、¥130.80、¥98.10");
for (curProfile of Object.keys(PROFILES)) {
  for (const total of [1000, 1001, 1099, 10000, 130005, 99999999, 100000000]) {
    curWan = total / 10000;
    for (const bp of [0, 29, 327, 700, 804]) {
      wCfg.gold_left_cap_pct = bp/100;
      const limit = Math.floor(total * Math.min(bp > 700 ? 0 : bp,PROFILES[curProfile].goldSlot*100)/10000);
      for (const held of [0,limit,limit+1,total-2,total-1,total]) {
        const p = computeWalletPlan(held);
        assert.equal(p.goldNewAmt, Math.max(0,limit-held));
        assert.equal(p.goldAmt,held+p.goldNewAmt);
        assert.equal(p.goldAmt+p.stabAmt+p.eqAmt+p.multiAmt+p.liqAmt,total);
        assert.ok(p.stabAmt >= 0 && p.eqAmt <= total*2883/10000);
      }
    }
  }
}
""")

    def test_wallet_render_and_copy(self):
        wallet = APP[APP.index("const walletDataEl ="):APP.index("     17. QDII")].rsplit("/*", 1)[0]
        self.run_js("""
const inputs = {};
for (const name of ["copy","gold-held","amount","hasgold","buckets","rules","emergency-months","monthly-expense"]) {
  inputs[name] = { value: "", parentElement:{style:{}}, addEventListener(k,fn){this[k] = fn;},
    get valueAsNumber(){return this.value === "" ? NaN : Number(this.value);} };
}
const box = {querySelector:s=>inputs[s.slice(12,-1)],querySelectorAll:()=>[]};
const cfg = {gold_left_ok:true,gold_codes:["518660","518850"],expires_at:expiry,gold_left_cap_pct:3.27,gold_lot_rmb:759.5,gold_quote_date:'2026-12-15'};
const document = {querySelector:()=>box,getElementById:()=>({textContent:JSON.stringify(cfg)})};
const window = {clearTimeout(){},setTimeout(){}};
let copied = "";
const navigator = {clipboard:{writeText(text){copied=text; return Promise.resolve();}}};
function mountWallet() {
""" + wallet + """
}
mountWallet();
assert.match(inputs.buckets.innerHTML,/3.27%/);
assert.match(inputs.buckets.innerHTML,/¥3,270/);
inputs.hasgold.checked = true;
inputs.hasgold.change();
assert.equal(inputs.copy.disabled,true);
const held = inputs["gold-held"];
held.value = "2800"; held.input();
assert.equal(inputs.copy.disabled,false);
assert.match(inputs.rules.innerHTML,/最多新增 ¥470/);
assert.match(inputs.rules.innerHTML,/¥759.50/);
assert.match(inputs.rules.innerHTML,/已超过剩余额度/);
inputs.copy.click();
assert.match(copied,/最多新增 ¥470/);
assert.match(copied,/518660.518850/);
// Emergency reserve shortfall triggers lock AND includes shortfall warning in copied summary
inputs["emergency-months"].value = "6";
inputs["monthly-expense"].value = "20000";
inputs["monthly-expense"].input();
inputs.copy.click();
assert.match(copied,/应急刚性支出红线触发/);
assert.match(copied,/缺口/);
assert.match(copied,/最多新增 ¥0/);
assert.match(copied,/应急红线触发期间暂停新增/);
inputs["emergency-months"].value = "";
inputs["monthly-expense"].value = "";
inputs["monthly-expense"].input();
cfg.gold_codes = ["518850"];
mountWallet(); inputs.copy.click();
assert.match(inputs.rules.innerHTML,/518850 每 100 份/);
assert.doesNotMatch(inputs.rules.innerHTML+copied,/518660/);
cfg.gold_codes = [];
mountWallet(); inputs.copy.click();
assert.match(copied,/最多新增 ¥0/);
cfg.gold_codes = ["518660","518850"];
mountWallet();
held.value = "0"; held.input();
inputs.amount.value = "1"; inputs.amount.input();
assert.match(inputs.buckets.innerHTML,/最多新增 ¥327/);
Date.now = () => Date.parse(expiry);
held.input(); inputs.copy.click();
assert.match(inputs.rules.innerHTML,/当时剩余额度 ¥327/);
assert.match(inputs.buckets.innerHTML,/最多新增 ¥0/);
assert.match(copied,/当前黄金新增按 0 元处理/);
assert.doesNotMatch(copied,/518660|518850|三批预算/);
inputs.amount.value = "0.09"; inputs.amount.input();
assert.equal(inputs.copy.disabled,true);
""")
        self.assertNotIn("localStorage.setItem", wallet)

    def test_only_authorized_low_fee_funds(self):
        rules = APP[APP.index("  function effectiveEtfFee("):APP.index("  function etfRolePillDisplay(")]
        self.run_js(rules + """
const editionGold = {left_codes:["518660","518850"]};
const goldExpired = () => false;
const item = {code:"518660",fee_num:0.2,gold_locked:true,
  dual_track:{gold_sub_type:"physical",left_tier:"strong_dip"}};
assert.ok(isEtfPhysicalGoldLeftOpen(item));
assert.ok(isEtfPhysicalGoldLeftOpen({...item, code:"518850"}));
for (const change of [{code:"518880"}, {risk_flags:["fee_basis_disputed"]}, {fee_num:null}, {fee_num:-1}, {lookthrough_ter_pct:0.21},
                      {dual_track:{...item.dual_track,hard_block:true}}]) {
  assert.equal(isEtfPhysicalGoldLeftOpen({...item,...change}),false);
}
assert.equal(visibleEtfTracks({...item,code:"518880"}),null);
editionGold.left_codes = ["518850"];
assert.equal(isEtfPhysicalGoldLeftOpen(item),false);
assert.equal(visibleEtfTracks(item),null);
""")

    def test_joint_risk_cap_reserves_existing_positions_before_new_money(self):
        plan = APP[APP.index("const PROFILES = {"):APP.index("    function currentWalletPlan()")]
        self.run_js(plan + """
const wCfg={gold_left_ok:true,gold_codes:["518660","518850"],expires_at:expiry,gold_left_cap_pct:3.27,eq_cap_pct:40,a_left_budget_pct:35,a_right_budget_pct:0};
let curWan=10,curProfile='aggressive';
for (curProfile of Object.keys(PROFILES)) {
  for (const held of [0,9999,30000,34999,35000,39999,39999.8,40000,65000,100000]) {
    const p=computeWalletPlan(0,held);
    assert.ok(p.eqAmt+p.multiAmt<=Math.max(0,40000-Math.ceil(held)));
    assert.ok(p.eqAmt<=Math.max(0,35000-Math.ceil(held)));
    assert.equal(p.riskHeldAmt+p.eqAmt+p.multiAmt+p.goldAmt+p.stabAmt+p.liqAmt,100000);
    assert.ok(p.stabAmt>=0);
  }
}
for(const v of [NaN,Infinity,-1,100001]) assert.ok(computeWalletPlan(0,v).error);
assert.ok(computeWalletPlan(3000,98000).error);
wCfg.eq_cap_pct=null;
assert.equal(computeWalletPlan().multiAmt+computeWalletPlan().eqAmt,0);
""")

    def test_emergency_carveout_lock_and_no_double_deduction(self):
        plan = APP[APP.index("const PROFILES = {"):APP.index("    function currentWalletPlan()")]
        self.run_js(plan + """
const wCfg={gold_left_ok:true,gold_codes:["518660","518850"],expires_at:expiry,gold_left_cap_pct:3.27,eq_cap_pct:40,a_left_budget_pct:35,a_right_budget_pct:0};
let curWan=10,curProfile='balanced';
// 1. Shortfall: totalCash=100k < 6 * 20k = 120k => strictly lock new equity, multi & gold to ¥0
const locked = computeWalletPlan(0, 0, 6, 20000);
assert.equal(locked.emergencyLocked, true);
assert.equal(locked.emergencyTarget, 120000);
assert.equal(locked.emergencyShortfallAmt, 20000);
assert.equal(locked.eqAmt, 0);
assert.equal(locked.multiAmt, 0);
assert.equal(locked.goldNewAmt, 0);
assert.equal(locked.liqAmt, 100000);
assert.equal(locked.stabAmt, 0);
assert.equal(locked.liqAmt + locked.stabAmt + locked.eqAmt + locked.multiAmt + locked.goldAmt + locked.riskHeldAmt, 100000);

// 2. Met emergency carve-out: 9m * 6k = 54k <= 100k => liqAmt >= 54k and exact 1-yuan conservation
const met = computeWalletPlan(0, 0, 9, 6000);
assert.equal(met.emergencyLocked, false);
assert.equal(met.emergencyTarget, 54000);
assert.ok(met.liqAmt >= 54000);
assert.equal(met.liqAmt + met.stabAmt + met.eqAmt + met.multiAmt + met.goldAmt + met.riskHeldAmt, 100000);

// 3. Pending risk + existing risk never double-deducted
curWan = 20;
const splitRisk = computeWalletPlan(0, 15000, 6, 10000, 5000);
const combinedRisk = computeWalletPlan(0, 20000, 6, 10000, 0);
for (const k of ["riskHeldAmt", "eqAmt", "multiAmt", "goldAmt", "liqAmt", "stabAmt"]) {
  assert.equal(splitRisk[k], combinedRisk[k]);
}
assert.equal(splitRisk.riskHeldAmt + splitRisk.eqAmt + splitRisk.multiAmt + splitRisk.goldAmt + splitRisk.liqAmt + splitRisk.stabAmt, 200000);
""")
