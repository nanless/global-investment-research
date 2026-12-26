/* ==========================================================================
   Global Investment Research Portal — Interactive Client Engine (Zero Deps)
   Features: Obsidian Dark Mode, Font Scaler, Reading Progress & Back-to-Top,
             TOC ScrollSpy (rAF) & Mobile Drawer, Command-K Quick Jump Palette,
             Chart Lightbox + Shortcuts, 231-Stock Screener, Scorecard Tabs,
             Multi-Facet Archive Search, Dual-Mode Channel Filter & Four-Bucket
             Jump, Global ETF Radar + Channel Detail ETF Modal, Glossary Popover
             & Beginner Guide Search
   ========================================================================== */
(function () {
  "use strict";

  const root = document.documentElement;
  const prefersReducedMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function swallowViewTransitionPromises(vt) {
    if (!vt || typeof vt !== "object") return vt;
    const noop = function () {};
    try {
      if (vt.ready && typeof vt.ready.catch === "function") vt.ready.catch(noop);
      if (vt.finished && typeof vt.finished.catch === "function") vt.finished.catch(noop);
      if (vt.updateCallbackDone && typeof vt.updateCallbackDone.catch === "function") {
        vt.updateCallbackDone.catch(noop);
      }
    } catch (_) {}
    return vt;
  }

  if (typeof document !== "undefined" && typeof document.startViewTransition === "function" && !document._girVtWrapped) {
    const nativeStartVt = document.startViewTransition.bind(document);
    try {
      document.startViewTransition = function () {
        return swallowViewTransitionPromises(nativeStartVt.apply(document, arguments));
      };
      document._girVtWrapped = true;
    } catch (_) {}
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    const onNavViewTransition = function (ev) {
      if (ev && ev.viewTransition) swallowViewTransitionPromises(ev.viewTransition);
    };
    window.addEventListener("pagereveal", onNavViewTransition);
    window.addEventListener("pageswap", onNavViewTransition);
    window.addEventListener("unhandledrejection", function (ev) {
      const reason = ev && ev.reason;
      const msg = String((reason && (reason.message || reason)) || "");
      const name = String((reason && reason.name) || "");
      if (
        /Transition was skipped|Skipped ViewTransition/i.test(msg) ||
        (name === "AbortError" && /view.?transition|transition/i.test(msg))
      ) {
        if (typeof ev.preventDefault === "function") ev.preventDefault();
      }
    });
  }

  function escHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeDecode(s) {
    try {
      return decodeURIComponent(s);
    } catch (_) {
      return s;
    }
  }

  function isEditableElement(el) {
    if (!el) return false;
    const tag = (el.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!el.isContentEditable;
  }

  function isFiniteNum(v) {
    return typeof v === "number" && isFinite(v);
  }

  const editionGold = (function () {
    try { return JSON.parse(document.getElementById("gold-policy").textContent) || {}; }
    catch (_) { return {}; }
  })();
  const goldExpiry = Date.parse(editionGold.expires_at);
  const goldExpired = () => !Number.isFinite(goldExpiry) || Date.now() >= goldExpiry;
  const goldHistoryNote = "历史预算仅供复盘。当前黄金新增额度待核，按 0 元处理。";
  function evaluateGoldPolicyDecision() {
    const policy = editionGold && typeof editionGold === "object" ? editionGold : {};
    const expired = goldExpired();
    const bodyRed = !!(document.body && document.body.getAttribute("data-gold-red-light") === "1");
    const hardHalted = policy.hard_halted === true;
    const rightLocked = expired || hardHalted || policy.right_locked === true || bodyRed;
    const cap = Number(policy.left_cap_pct);
    const codes = Array.isArray(policy.left_codes)
      ? policy.left_codes.map(function (c) { return String(c || "").trim().toUpperCase(); }).filter(Boolean)
      : [];
    const leftAllowed = !expired && !hardHalted && policy.right_locked === true &&
      isFiniteNum(cap) && cap > 0 && cap <= 7 && codes.length > 0;
    return {
      expired: expired,
      hardHalted: hardHalted,
      rightLocked: rightLocked,
      leftAllowed: leftAllowed,
      leftCapPct: leftAllowed ? cap : 0,
      leftCodes: leftAllowed ? codes : [],
      mode: expired ? "expired_halt" : hardHalted ? "full_red_halt" : leftAllowed ? "left_base_only" : rightLocked ? "full_red_halt" : "open",
    };
  }
  function syncGoldAlertPills(decision) {
    const d = decision || evaluateGoldPolicyDecision();
    document.querySelectorAll(".compact-alert-pill").forEach(function (pill) {
      const txt = String(pill.textContent || "");
      if (!/黄金|Track\s*A|实物金/.test(txt) && !pill.dataset.goldAlertOrig) return;
      if (!pill.dataset.goldAlertOrig) pill.dataset.goldAlertOrig = txt;
      if (d.expired) {
        pill.textContent = "⛔ 黄金授权已过本刊截点：新增预算统一按 0% 处理，历史预算仅复盘参考";
        pill.dataset.goldExpiredSynced = "1";
      } else if (d.hardHalted) {
        pill.textContent = "🛑 黄金全线暂停期：新增预算统一按 0% 处理，金及金矿仅观察参考";
        pill.dataset.goldExpiredSynced = "1";
      }
    });
  }
  function refreshGoldWindow() {
    const decision = evaluateGoldPolicyDecision();
    syncGoldAlertPills(decision);
    const notice = document.querySelector("[data-gold-expiry]");
    if (notice) {
      notice.hidden = !decision.expired;
      if (!notice.hidden) {
        notice.textContent = goldHistoryNote;
      }
    }
    if (decision.expired) {
      window.dispatchEvent(new CustomEvent("gir-gold-expired"));
    }
  }
  refreshGoldWindow();
  if (!goldExpired()) {
    window.setTimeout(refreshGoldWindow, Math.min(2147483647, goldExpiry - Date.now() + 10));
    window.addEventListener("pageshow", refreshGoldWindow);
    document.addEventListener("visibilitychange", refreshGoldWindow);
  }

  const RESEARCH_FIELD_LABELS = {
    baseline_note: "基线记录", moat: "业务与竞争", financials: "财务", valuation_anchor: "估值",
    shareholder_flow: "股东与分红", catalysts: "事件", bear_case: "风险情景", action_etf: "研究观点",
    name: "基金身份", channel: "交易通道", category: "产品类型", tracking_index: "跟踪指数",
    aum: "规模", fee_total_pct: "年费率", liquidity: "交易与流动性", yield_or_pe: "收益或估值",
    top_holdings: "持仓", premium_note: "折溢价", tax_and_rules: "税费与规则", thesis_deep: "产品结构",
    risk_boundary: "风险", otc_feeder: "场外联接",
  };

  function researchEvidenceHtml(entries) {
    const sources = (Array.isArray(entries) ? entries : []).map(function (item) {
      if (!item || !Object.hasOwn(RESEARCH_FIELD_LABELS, item.field) || typeof item.source_url !== "string") return "";
      let url;
      try { url = new URL(item.source_url); } catch (_) { return ""; }
      if (url.protocol !== "https:" || url.username || url.password) return "";
      const description = RESEARCH_FIELD_LABELS[item.field] + " · " + item.as_of + " · " + item.note;
      return '<li>' + escHtml(description) + ' <a href="' + escHtml(url.href) +
        '" target="_blank" rel="noopener noreferrer">查看原始出处</a></li>';
    }).filter(Boolean);
    if (!sources.length) return '<p class="sec-sub">该档案暂未附可定位的原始出处。</p>';
    return '<section class="dossier-dim"><h4>原始出处</h4><p class="sec-sub">各出处仅覆盖所列资料。</p><ul>' +
      sources.join("") + '</ul></section>';
  }

  function stockQuoteProvenance(stock) {
    return [stock.price_updated_at, stock.price_source].filter(Boolean).join(" · ");
  }

  function dualTrackToneCls(t) {
    const s = String(t || "neutral").trim().toLowerCase();
    if (s === "ok" || s === "left" || s === "right" || s === "warn" || s === "danger" || s === "neutral") {
      return "dt-pill-" + s;
    }
    return "dt-pill-neutral";
  }

  function dualTrackLeftTone(tier) {
    if (tier === "strong_dip") return "left";
    if (tier === "staged_value") return "ok";
    if (tier === "watch_wait") return "neutral";
    return "danger";
  }

  function dualTrackRightTone(tier) {
    if (tier === "right_go") return "right";
    if (tier === "right_probe") return "warn";
    return "neutral";
  }

  function renderDualTrackMiniRow(dt, hide) {
    if (hide || !dt || typeof dt !== "object") return "";
    if (dt.hard_block) {
      return (
        '<div class="dt-mini-row">' +
        '<span class="dt-pill dt-pill-danger">⛔ 硬排雷禁抄底 · 0%</span>' +
        "</div>"
      );
    }
    const lCls = dualTrackToneCls(dualTrackLeftTone(dt.left_tier));
    const rCls = dualTrackToneCls(dualTrackRightTone(dt.right_tier));
    const lScore = isFiniteNum(dt.left_score) ? " " + Math.round(dt.left_score) + "分" : "";
    const rScore = isFiniteNum(dt.right_score) ? " " + Math.round(dt.right_score) + "分" : "";
    return (
      '<div class="dt-mini-row">' +
      '<span class="dt-pill ' + lCls + '">左 ' + escHtml((dt.left_badge || "待核") + lScore) + "</span>" +
      '<span class="dt-pill ' + rCls + '">右 ' + escHtml((dt.right_badge || "待核") + rScore) + "</span>" +
      "</div>"
    );
  }

  function renderDualTrackModalBox(dt, hide) {
    if (hide || !dt || typeof dt !== "object") return "";
    if (dt.hard_block) {
      return (
        '<div class="dt-modal-box">' +
        '<div class="dt-modal-head"><strong>🎯 左右双轨与反接飞刀诊断</strong>' +
        '<span class="dt-pill dt-pill-danger">⛔ 硬排雷禁买（0%）</span></div>' +
        '<div class="dt-modal-plan" style="margin-top:0;padding-top:0;border-top:none;color:var(--st-red-txt);"><strong>⛔ Layer-0 硬排雷护栏触发：</strong>' +
        escHtml(dt.hard_block_reason || "触发合规/溢价/财报硬红线，严格锁 0% 严禁左侧抄底或右侧追高。") + "</div>" +
        "</div>"
      );
    }
    const lCls = dualTrackToneCls(dualTrackLeftTone(dt.left_tier));
    const rCls = dualTrackToneCls(dualTrackRightTone(dt.right_tier));
    const cCls = dualTrackToneCls(dt.combined_tone);
    const lScore = isFiniteNum(dt.left_score) ? Math.round(dt.left_score) + "分" : "待核";
    const rScore = isFiniteNum(dt.right_score) ? Math.round(dt.right_score) + "分" : "待核";
    const triggers = Array.isArray(dt.left_triggers) ? dt.left_triggers.filter(Boolean) : [];
    const traps = Array.isArray(dt.anti_trap_flags) ? dt.anti_trap_flags.filter(Boolean) : [];
    const techParts = [];
    const drawdown = isFiniteNum(dt.dd_peak_pct) ? dt.dd_peak_pct : dt.dd_250d_pct;
    const windowLabel = Number.isInteger(dt.dd_window_bars) && dt.dd_window_bars > 0 ? "近" + dt.dd_window_bars + "个交易日" : "样本期";
    if (isFiniteNum(drawdown)) techParts.push(windowLabel + "收盘高点回撤 " + drawdown.toFixed(1) + "%");
    if (isFiniteNum(dt.dev_200d_pct)) techParts.push((dt.dev_200d_basis === "120d" ? "偏离120日线 " : "偏离200日线 ") + (dt.dev_200d_pct > 0 ? "+" : "") + dt.dev_200d_pct.toFixed(1) + "%");
    if (isFiniteNum(dt.rsi_14)) techParts.push("RSI14 " + Math.round(dt.rsi_14));
    return (
      '<div class="dt-modal-box">' +
      '<div class="dt-modal-head"><strong>🎯 价值与趋势观察</strong>' +
      '<span class="dt-pill ' + cCls + '">' + escHtml(dt.combined_label || "") + "</span></div>" +
      '<div class="dt-modal-grid">' +
      '<div class="dt-modal-col"><div class="dt-modal-lbl">左侧价值观察</div>' +
      '<div><span class="dt-pill ' + lCls + '">' + escHtml((dt.left_badge || "") + " · " + lScore) + "</span></div>" +
      (triggers.length
        ? '<p class="sec-sub">' + escHtml(triggers.join("；")) + "</p>"
        : '<p class="sec-sub">当前没有符合条件的左侧观察信号</p>') +
      "</div>" +
      '<div class="dt-modal-col"><div class="dt-modal-lbl">右侧趋势 / 动量轨</div>' +
      '<div><span class="dt-pill ' + rCls + '">' + escHtml((dt.right_badge || "") + " · " + rScore) + "</span></div>" +
      (techParts.length ? '<p class="sec-sub">' + escHtml(techParts.join(" · ")) + "</p>" : "") +
      "</div>" +
      "</div>" +
      (traps.length
        ? '<div class="dt-modal-plan"><strong>🛡️ 反接飞刀提示：</strong>' + escHtml(traps.join("；")) + "</div>"
        : "") +
      (dt.action_authorized === true && dt.left_tranche_plan
        ? '<div class="dt-modal-plan"><strong>🪜 分批执行方案：</strong>' + escHtml(dt.left_tranche_plan) + "</div>"
        : "") +
      "</div>"
    );
  }

  function companyDisclosuresHtml(scan) {
    const pending = '<section class="dossier-dim"><h4>公司公告</h4><p>公告索引待核。</p></section>';
    if (!scan || scan.status !== "checked") return pending;
    const items = (scan.documents || []).map(function (item) {
      const clock = item.precision === "day" ? item.at + "（仅披露日期）"
        : item.at.replace("T", " ").replace(/\+08:00$/, "（北京）");
      const printed = item.printed_date && !item.at.startsWith(item.printed_date)
        ? " · 文件日期 " + item.printed_date : "";
      return '<li><a href="' + escHtml(item.url) + '">' + escHtml(item.title) + '</a> <span class="sec-sub">' +
        escHtml(clock + printed) + '</span></li>';
    });
    return '<section class="dossier-dim"><h4>公司公告</h4><p>' + escHtml(scan.summary) + '。核查区间 ' +
      escHtml(scan.window) + '。</p>' + (items.length ? '<p class="sec-sub">以下为官方索引条目，具体影响需核对公告内容。</p><ul>' +
        items.join("") + '</ul>' : "") + (scan.candidate_count > items.length ? '<p>部分条目的正文地址待核。</p>' : '') + '</section>';
  }

  function stockFundamentalsHtml(assessment, heading) {
    const facts = assessment?.fundamentals;
    const changes = [
      ["营业收入同比", facts?.revenue_yoy_pct, "%"],
      ["利润同比", facts?.profit_yoy_pct, "%"],
      ["经营现金流同比", facts?.cash_flow_yoy_pct, "%"],
      ["利润率同比变化", facts?.profit_margin_change_pp, "个百分点"],
      ["经营现金流比率同比变化", facts?.cash_flow_margin_change_pp, "个百分点"],
    ];
    const confirmed = changes.some(function (change) { return isFiniteNum(change[1]); });
    let html = '<section class="dossier-dim"><h4>' + escHtml(heading || "本期经营证据") + '</h4>';
    if (confirmed) {
      const period = facts.period || {};
      const current = period.start && period.end ? period.start + " 至 " + period.end : period.end;
      const previous = period.prior_start && period.prior_end ? period.prior_start + " 至 " + period.prior_end : "";
      const basis = [current, previous ? "与 " + previous + " 比较" : "", period.accounting].filter(Boolean).join(" · ");
      html += (basis ? '<p class="sec-sub">' + escHtml(basis) + '</p>' : '') +
        '<ul>' + changes.map(function (change) {
          const value = change[1];
          const text = isFiniteNum(value) ? (value > 0 ? "+" : "") + value.toFixed(2) + change[2] : "待核";
          return '<li>' + escHtml(change[0] + ' ' + text) + '</li>';
        }).join('') + '</ul>';
      if (/^https:\/\//.test(facts.source?.url || "")) {
        const source = facts.source;
        const roundedReceipt = source.receipt_precision === "second_upper_bound" && source.original_recorded_at;
        const clocks = [source.published_on ? "公布 " + source.published_on : "",
          roundedReceipt ? "收件记录（精确到秒） " + source.original_recorded_at.replace("T", " ") : "",
          source.received_at ? (roundedReceipt ? "最早可用 " : "收到 ") + source.received_at.replace("T", " ") : ""].filter(Boolean).join(" · ");
        html += '<p><a href="' + escHtml(source.url) + '">核对财务公告</a> ' + escHtml(clocks) + '</p>';
      }
      if (facts.cash_flow_exception) html += '<p>' + escHtml(facts.cash_flow_exception) + '</p>';
      const business = (facts.business_observations || []).map(function (item) {
        const value = isFiniteNum(item.value) ? item.value.toLocaleString("zh-CN") : "待核";
        const change = isFiniteNum(item.yoy_pct) ? "，同比 " + item.yoy_pct.toFixed(2) + "%" : "";
        return '<li>' + escHtml(item.label + " " + value + " " + item.unit + change) + '</li>';
      });
      const operations = (facts.business_events || []).map(function (event) {
        const at = event.event_day ? "，事件日 " + event.event_day : "，实际起始日待核";
        return '<li>' + escHtml(event.label + at + "。" + event.exposure) + '</li>';
      });
      if (business.length || operations.length) html += '<ul>' + business.concat(operations).join('') + '</ul>';
      if (assessment.decision_basis?.conclusion === "conflicting_evidence") {
        html += '<p>估值与经营数据指向不同，继续核查利润和现金流变化。</p>';
      }
    } else {
      html += '<p>近期可比期间的财务数据待核。</p>';
    }
    const windows = [5, 20].map(function (days) {
      const window = assessment?.event_windows?.[days];
      if (!window) return "";
      const status = window.active === true ? "观察中" : window.active === false ? "观察期结束" : "观察窗口待核";
      return '<li>' + escHtml(days + ' 日经营消息观察 · ' + status) + '</li>';
    }).filter(Boolean);
    if (windows.length) html += '<ul>' + windows.join('') + '</ul>';
    return html + '</section>';
  }

  function sourceLink(source, label) {
    const url = source?.url || source?.source_url || "";
    return /^https:\/\//.test(url) ? ' <a href="' + escHtml(url) + '">' + escHtml(label) + '</a>' : "";
  }

  function fundBenchmark(st) {
    return st.fund_assessment?.benchmark_exposure?.label || st.tracking_index || "基准凭证待核";
  }

  function currencyUnitZh(currency) {
    const c = String(currency || "").trim().toUpperCase();
    if (!c || c === "CNY" || c === "RMB" || c === "元") return "元";
    if (c === "HKD" || c === "港元" || c === "港币") return "港元";
    if (c === "USD" || c === "美元") return "美元";
    if (c === "EUR" || c === "欧元") return "欧元";
    if (c === "GBP" || c === "英镑") return "英镑";
    if (c === "JPY" || c === "日元") return "日元";
    return String(currency || "").trim();
  }

  function formatTurnoverCn(val, currency) {
    if (!isFiniteNum(val)) return "待核";
    const unit = currencyUnitZh(currency);
    const abs = Math.abs(val);
    const sign = val < 0 ? "-" : "";
    if (abs >= 1e8) {
      return sign + (abs / 1e8).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " 亿" + unit;
    }
    if (abs >= 1e4) {
      return sign + (abs / 1e4).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " 万" + unit;
    }
    return sign + abs.toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + " " + unit;
  }

  function formatRawTurnoverText(text) {
    return String(text || "").replace(
      /(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{5,}(?:\.\d+)?)\s*(CNY|RMB|HKD|USD|EUR|GBP|JPY)\b/gi,
      function (match, numStr, cur) {
        const n = parseFloat(String(numStr).replace(/,/g, ""));
        return Number.isFinite(n) ? formatTurnoverCn(n, cur) : match;
      }
    );
  }

  function isStaleEtfLiquidity(rawLiq, st) {
    if (!rawLiq || rawLiq === "当日成交金额待核" || rawLiq === "待核") return true;
    if (/(?:官收|人民币收盘|常规盘收盘|收盘\s*\d|收盘尚未取得|往期观察)/.test(rawLiq)) return true;
    const hasNewerClose = Boolean(
      (st && st.kline_close_label) ||
      (st && st.fund_assessment && st.fund_assessment.verified_close && st.fund_assessment.verified_close.day)
    );
    if (hasNewerClose) {
      if (rawLiq.indexOf("收盘") !== -1) return true;
      const closeRef = String(
        (st.fund_assessment && st.fund_assessment.verified_close && st.fund_assessment.verified_close.day) ||
        st.kline_close_label ||
        ""
      );
      const cm = closeRef.match(/(\d{4})-(\d{2})-(\d{2})/);
      const lm = rawLiq.match(/(?:^|[^\d])(\d{1,2})\s*(?:\/|月)\s*(\d{1,2})(?:日|\b)/);
      if (cm && lm) {
        const closeMd = parseInt(cm[2], 10) * 100 + parseInt(cm[3], 10);
        const liqMd = parseInt(lm[1], 10) * 100 + parseInt(lm[2], 10);
        if (liqMd !== closeMd) {
          const diff = closeMd - liqMd;
          if ((diff > 0 && diff < 600) || diff < -600) return true;
        }
      }
    }
    if (/(?:^|[^\d])(?:11\/\d{1,2}|12\/0?[123]|11月\d{1,2}日|12月[123]日)/.test(rawLiq)) {
      return true;
    }
    return false;
  }

  function fundLiquidity(st) {
    const row = st && st.fund_assessment ? st.fund_assessment.liquidity : null;
    if (row && row.status === "verified" && isFiniteNum(row.value)) {
      return [row.day, "成交", formatTurnoverCn(row.value, row.currency)].join(" ");
    }
    const rawLiq = String((st && st.liquidity) || "").trim();
    if (rawLiq && !isStaleEtfLiquidity(rawLiq, st)) {
      return formatRawTurnoverText(rawLiq);
    }
    return "交易所成交额待补";
  }

  function isLabSiteProfile() {
    return !!(
      typeof document !== "undefined" &&
      document.body &&
      typeof document.body.getAttribute === "function" &&
      document.body.getAttribute("data-site-profile") === "lab"
    );
  }

  function assetEvidenceLink(identifier, basePrefix) {
    if (!identifier || !isLabSiteProfile()) return "";
    const href = (basePrefix || "") + "asset-news.html?asset_id=" + encodeURIComponent(identifier) + "#asset-news-index";
    return '<a class="btn btn-sm" href="' + escHtml(href) + '">核对该标的新闻、估值与预测 →</a>';
  }

  function fundCausalChips(model, it) {
    if (!model || typeof model !== "object") return "";
    const chips = [];
    if (isFiniteNum(model.mispricing_pct)) {
      const value = model.mispricing_pct;
      chips.push("本期估值 " + (value > 0 ? "+" : "") + value.toFixed(1) + "%");
    } else if (model.valuation_label) {
      chips.push(model.valuation_label);
    }
    if (model.horizon_txt) chips.push(model.horizon_txt);
    if (model.gold_locked) {
      const isPhysLeft = isEtfPhysicalGoldLeftOpen(it);
      chips.push(isPhysLeft ? "实物金左侧Track A · 右侧锁0%" : "红灯停·新仓0%");
    }
    return chips.length ? '<div class="val-chips">' + chips.map(function (chip) {
      return '<span class="val-chip">' + escHtml(chip) + "</span>";
    }).join("") + "</div>" : "";
  }

  function fundAssessmentHtml(assessment, it) {
    if (!assessment) return "";
    const benchmark = assessment.benchmark_exposure || {};
    const holdings = benchmark.holdings || {};
    const nav = assessment.nav_comparison || {};
    const liquidity = assessment.liquidity || {};
    const fee = assessment.fees || {};
    const trade = assessment.execution || {};
    const primary = trade.primary || {};
    const fieldLock = trade.secondary?.status === "gold_locked";
    const isPhysLeft = isEtfPhysicalGoldLeftOpen(it);
    const previous = nav.latest_official_reference;
    const events = assessment.events?.items || [];
    const entries = [
      ["底层基准", escHtml([benchmark.label || "待核", benchmark.proxy].filter(Boolean).join(" · ")) + sourceLink(benchmark.source, "基准出处")],
      ["披露持仓", escHtml(holdings.day
        ? [holdings.day, isFiniteNum(holdings.asset_funds_pct) ? "基金投资占资产 " + holdings.asset_funds_pct + "%" : ""].filter(Boolean).join(" · ")
        : (holdings.as_of ? "目录所引资料 " + holdings.as_of : "待核")) + sourceLink(holdings.source || holdings, "持仓出处")],
      ["收盘与单位净值", escHtml(nav.detail || "待核") + (previous
        ? '<br>' + escHtml('近期已核单位净值 ' + previous.day + ' ' + previous.value + ' ' + previous.currency) + sourceLink(previous.sources?.[0], "单位净值出处") : "")],
      ["当日成交金额", escHtml(liquidity.status === "verified" && isFiniteNum(liquidity.value)
        ? [liquidity.day, formatTurnoverCn(liquidity.value, liquidity.currency)].join(" ")
        : formatRawTurnoverText(liquidity.detail || "待核")) + sourceLink(liquidity.source, "交易所行情")],
      ["费用", escHtml(fee.label || fee.detail || "待核") + sourceLink(fee.source, "费用出处")],
      ["二级市场", escHtml(!fieldLock ? trade.secondary?.detail || "交易安排待核" : "交易安排待核")],
      ["一级申购与赎回", escHtml(primary.status === "documented"
        ? [primary.session_date, primary.creation_allowed ? "可申购" : "暂停申购", primary.redemption_allowed ? "可赎回" : "暂停赎回"].filter(Boolean).join(" · ")
        : primary.catalogue_reference ? "目录提示，申赎清单待核。" + primary.catalogue_reference.label : "当期状态待核") + sourceLink(primary.source, "申赎清单")],
      ["方向与风险", escHtml(assessment.forecast?.detail || "继续核对底层资产、汇率及费用")],
    ];
    if (fieldLock) {
      entries.push([
        "项目黄金配置",
        escHtml(
          isPhysLeft
            ? "左右双轨解耦：本基金属低费实物金通道，开放左侧 Track A 底仓（逢回调分 3 批限价），右侧追涨与高弹性金矿仍严格红灯锁 0%。"
            : trade.secondary.detail
        ),
      ]);
    }
    const eventStates = { scheduled: "待生效", effective: "当期生效", expired: "公示适用期已结束" };
    const references = (assessment.events?.catalogue_references || []).map(function (item) {
      return '<li>' + escHtml([item.as_of, "目录提示，公告待核", item.label].join(" · ")) +
        sourceLink(item.source_url ? {url: item.source_url} : null, "查阅公告") + "</li>";
    }).join("");
    const eventList = references + events.map(function (item) {
      const dates = item.start_date === item.end_date ? item.start_date : item.start_date + " 至 " + item.end_date;
      return '<li>' + escHtml([item.label, dates, eventStates[item.status]].filter(Boolean).join(" · ")) +
        sourceLink(item.source, "公告") + '</li>';
    }).join('');
    return '<section class="dossier-dim"><h4>本期逐项核对</h4><dl>' + entries.map(function (entry) {
      return '<dt>' + entry[0] + '</dt><dd>' + entry[1] + '</dd>';
    }).join('') + '</dl><h4>产品事件</h4>' + (eventList ? '<ul>' + eventList + '</ul>' : '<p>本期产品专属公告待核。</p>') + '</section>';
  }

  /* ------------------------------------------------------------------------
     1. Theme Toggle (SVG-Aware — Preserves Inner <svg> Icons)
     ------------------------------------------------------------------------ */
  function getTheme() {
    return root.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  function applyTheme(theme, persist) {
    const next = theme === "dark" ? "dark" : "light";
    root.setAttribute("data-theme", next);
    if (persist) {
      try {
        localStorage.setItem("gir_theme", next);
      } catch (_) {}
    }

    const btn = document.getElementById("theme-toggle");
    if (btn) {
      const lbl = next === "dark" ? "切换浅色纸感模式" : "切换深色黑曜石模式";
      btn.setAttribute("aria-label", lbl);
      btn.setAttribute("aria-pressed", next === "dark" ? "true" : "false");
      btn.title = lbl;
    }

    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) {
      metaTheme.setAttribute("content", next === "dark" ? "#0f131a" : "#f6f3ec");
    }
  }

  const themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    applyTheme(getTheme(), false);
    themeBtn.addEventListener("click", function () {
      applyTheme(getTheme() === "dark" ? "light" : "dark", true);
    });
  }
  if (window.matchMedia) {
    const colorSchemeMq = window.matchMedia("(prefers-color-scheme: dark)");
    const onSchemeChange = function (e) {
      let saved = null;
      try {
        saved = localStorage.getItem("gir_theme");
      } catch (_) {}
      if (!saved) {
        applyTheme(e.matches ? "dark" : "light", false);
      }
    };
    if (typeof colorSchemeMq.addEventListener === "function") {
      colorSchemeMq.addEventListener("change", onSchemeChange);
    } else if (typeof colorSchemeMq.addListener === "function") {
      colorSchemeMq.addListener(onSchemeChange);
    }
  }

  /* ------------------------------------------------------------------------
     2. Auto-Scroll Active Mobile Nav Pill, Subnav Pill & Sticky Scroll Offset
     ------------------------------------------------------------------------ */
  function getStickyOffset() {
    const hdr = document.querySelector(".site-header");
    const hdrH = (hdr && hdr.offsetHeight) || 60;
    const subnav = document.querySelector(".subnav-bar");
    const subH =
      subnav && window.getComputedStyle && window.getComputedStyle(subnav).position === "sticky"
        ? subnav.offsetHeight || 0
        : 0;
    return hdrH + subH + 12;
  }

  function centerActiveScrollPill(containerSel, pillSel) {
    const container = document.querySelector(containerSel);
    if (!container) return;
    const activePill = container.querySelector(pillSel);
    if (activePill && container.scrollWidth > container.clientWidth + 2) {
      const targetLeft = Math.max(0, activePill.offsetLeft - (container.clientWidth - activePill.offsetWidth) / 2);
      container.scrollLeft = targetLeft;
    }
  }
  /* Keep sticky table thead flush beneath .toolbar-sticky on wide desktop */
  const stickyToolbarEl = document.querySelector(".toolbar-sticky");
  if (stickyToolbarEl) {
    const syncStickyThTop = function () {
      const hdr = document.querySelector(".site-header");
      const hdrH = (hdr && hdr.offsetHeight) || 61;
      const tbH = stickyToolbarEl.offsetHeight || 96;
      document.documentElement.style.setProperty("--sticky-th-top", hdrH + tbH + 2 + "px");
    };
    syncStickyThTop();
    if (typeof ResizeObserver === "function") {
      try {
        new ResizeObserver(syncStickyThTop).observe(stickyToolbarEl);
      } catch (_) {}
    }
    window.addEventListener("resize", syncStickyThTop, { passive: true });
  }

  centerActiveScrollPill(".main-nav", ".nav-pill.active");
  centerActiveScrollPill(".subnav-inner", ".subnav-link.active");
  centerActiveScrollPill(".ch-switcher", ".ch-switch-pill.active");

  /* ------------------------------------------------------------------------
     2B. Grouped Desktop Nav Dropdowns (.nav-group / .nav-drop-btn / .nav-dropdown)
     ------------------------------------------------------------------------ */
  const navGroups = Array.from(document.querySelectorAll(".nav-group"));

  function closeAllNavDropdowns(exceptGroup) {
    let closedAny = false;
    navGroups.forEach(function (grp) {
      if (exceptGroup && grp === exceptGroup) return;
      const btn = grp.querySelector(".nav-drop-btn");
      const menu = grp.querySelector(".nav-dropdown");
      const wasOpen = (menu && !menu.hidden) || grp.classList.contains("open");
      if (wasOpen) closedAny = true;
      if (menu) menu.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
      grp.classList.remove("open");
    });
    return closedAny;
  }

  if (navGroups.length > 0) {
    navGroups.forEach(function (grp) {
      const btn = grp.querySelector(".nav-drop-btn");
      const menu = grp.querySelector(".nav-dropdown");
      if (!btn || !menu) return;
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        const willOpen = menu.hidden;
        closeAllNavDropdowns(willOpen ? grp : null);
        menu.hidden = !willOpen;
        btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
        grp.classList.toggle("open", willOpen);
      });
      grp.addEventListener("focusout", function (e) {
        if (!grp.contains(e.relatedTarget)) {
          menu.hidden = true;
          btn.setAttribute("aria-expanded", "false");
          grp.classList.remove("open");
        }
      });
      grp.addEventListener("keydown", function (e) {
        const items = Array.from(menu.querySelectorAll("a"));
        if (!items.length) return;
        if (e.key === "ArrowDown") {
          e.preventDefault();
          if (menu.hidden) {
            closeAllNavDropdowns(grp);
            menu.hidden = false;
            btn.setAttribute("aria-expanded", "true");
            grp.classList.add("open");
            items[0].focus();
          } else {
            const idx = items.indexOf(document.activeElement);
            items[(idx + 1) % items.length].focus();
          }
        } else if (e.key === "ArrowUp" && !menu.hidden) {
          e.preventDefault();
          const idx = items.indexOf(document.activeElement);
          items[idx <= 0 ? items.length - 1 : idx - 1].focus();
        }
      });
    });

    document.addEventListener("click", function (e) {
      if (!e.target.closest(".nav-group")) {
        closeAllNavDropdowns(null);
      }
    });
  }

  /* ------------------------------------------------------------------------
     3. Font Size Scaler (A- / A+)
     ------------------------------------------------------------------------ */
  const MIN_SCALE = 0.88;
  const MAX_SCALE = 1.24;
  let readScale = 1.0;
  try {
    const saved = parseFloat(localStorage.getItem("gir_read_scale") || "1");
    if (!isNaN(saved) && saved >= MIN_SCALE && saved <= MAX_SCALE) {
      readScale = saved;
    }
  } catch (_) {}

  const decBtn = document.getElementById("font-dec");
  const incBtn = document.getElementById("font-inc");

  function applyScale(val) {
    readScale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Math.round(val * 100) / 100));
    root.style.setProperty("--read-scale", String(readScale));
    if (decBtn) decBtn.disabled = readScale <= MIN_SCALE + 0.001;
    if (incBtn) incBtn.disabled = readScale >= MAX_SCALE - 0.001;
    try {
      localStorage.setItem("gir_read_scale", String(readScale));
    } catch (_) {}
  }
  applyScale(readScale);

  if (decBtn) decBtn.addEventListener("click", function () { applyScale(readScale - 0.06); });
  if (incBtn) incBtn.addEventListener("click", function () { applyScale(readScale + 0.06); });

  /* ------------------------------------------------------------------------
     4. Reading Progress Bar, TOC % Readout & Back-to-Top Visibility
     ------------------------------------------------------------------------ */
  const progressBar = document.getElementById("reading-progress");
  const tocPctEl = document.getElementById("toc-pct");
  const backToTopBtn = document.getElementById("back-to-top");

  let progressRaf = 0;
  function updateScrollMetrics() {
    progressRaf = 0;
    const docH = document.documentElement.scrollHeight - window.innerHeight;
    const pct = docH > 0 ? Math.max(0, Math.min(100, (window.scrollY / docH) * 100)) : 0;
    if (progressBar) {
      progressBar.style.width = pct.toFixed(1) + "%";
    }
    if (tocPctEl) {
      tocPctEl.textContent = Math.round(pct) + "%";
    }
    if (backToTopBtn) {
      backToTopBtn.classList.toggle("visible", window.scrollY > 480);
    }
  }

  function scheduleScrollMetrics() {
    if (!progressRaf) {
      progressRaf = window.requestAnimationFrame(updateScrollMetrics);
    }
  }

  window.addEventListener("scroll", scheduleScrollMetrics, { passive: true });
  window.addEventListener("resize", scheduleScrollMetrics, { passive: true });
  updateScrollMetrics();

  function scrollPageTop() {
    window.scrollTo({ top: 0, behavior: prefersReducedMotion ? "auto" : "smooth" });
  }

  document.querySelectorAll("[data-action='scroll-top']").forEach(function (el) {
    el.addEventListener("click", scrollPageTop);
  });
  if (backToTopBtn && backToTopBtn.getAttribute("data-action") !== "scroll-top") {
    backToTopBtn.addEventListener("click", scrollPageTop);
  }

  function revealHomeTarget(target) {
    if (!target) return;
    let node = target;
    while (node && node !== document.documentElement) {
      if (node.tagName === "DETAILS") {
        node.open = true;
      }
      node = node.parentElement;
    }
    const hiddenSection = target.closest('[data-pro-section="1"], #sec-kline-deck');
    if (hiddenSection) hiddenSection.dataset.requestedSection = "1";
  }

  function restoreHomeTarget() {
    if (!document.querySelector(".home-jump-bar")) return;
    const target = document.getElementById(safeDecode(location.hash.slice(1)));
    if (!target) return;
    revealHomeTarget(target);
    requestAnimationFrame(function () {
      if (!target.getClientRects().length) return;
      if (!target.matches('a[href],button,input,select,textarea,[tabindex]')) target.tabIndex = -1;
      target.focus({preventScroll: true});
      window.scrollTo(0, Math.max(0, window.scrollY + target.getBoundingClientRect().top - getStickyOffset()));
    });
  }
  window.addEventListener("hashchange", restoreHomeTarget);
  window.addEventListener("load", restoreHomeTarget, {once: true});

  // Keyboard users need the scrolling container, not just its first column.
  function markOverflow(tableWrap) {
    if (!tableWrap.clientWidth || tableWrap.scrollWidth <= tableWrap.clientWidth + 1) {
      if (tableWrap.dataset.scrollRegion) {
        ["tabindex", "role", "aria-label", "data-scroll-region"].forEach(a => tableWrap.removeAttribute(a));
      }
      return;
    }
    if (tableWrap.hasAttribute("tabindex") || tableWrap.hasAttribute("role") ||
        tableWrap.hasAttribute("aria-label")) return;
    const first = tableWrap.querySelector("caption,th");
    tableWrap.dataset.scrollRegion = "1";
    tableWrap.tabIndex = 0;
    tableWrap.setAttribute("role", "region");
    tableWrap.setAttribute("aria-label", (first ? first.textContent.trim() : "数据表") + "，可用左右键滚动");
  }
  const tableObserver = typeof ResizeObserver === "function"
    ? new ResizeObserver(entries => entries.forEach(entry => markOverflow(entry.target))) : null;
  document.querySelectorAll(".table-wrap,.screener-table-wrap").forEach(function (wrap) {
    if (tableObserver) tableObserver.observe(wrap);
    else markOverflow(wrap);
  });

  /* Delegated Smooth Scroll for Same-Page Anchor Links (replaces global CSS scroll-behavior) */
  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
      return;
    }
    const link = e.target.closest('a[href^="#"]');
    if (!link) return;
    const href = link.getAttribute("href") || "";
    if (href.length <= 1 || href.indexOf("=") !== -1) return;
    const targetId = safeDecode(href.slice(1));
    const targetEl = targetId ? document.getElementById(targetId) : null;
    if (!targetEl || targetEl.classList.contains("tab-panel")) return;
    e.preventDefault();
    revealHomeTarget(targetEl);
    window.requestAnimationFrame(function () {
      const anchorTop = window.scrollY + targetEl.getBoundingClientRect().top - getStickyOffset();
      if (!targetEl.matches('a[href], button, input, select, textarea, [tabindex]')) {
        targetEl.setAttribute("tabindex", "-1");
      }
      targetEl.focus({ preventScroll: true });
      window.scrollTo({ top: Math.max(0, anchorTop), behavior: prefersReducedMotion ? "auto" : "smooth" });
    });
    if (history.replaceState) {
      try {
        history.replaceState(null, "", "#" + encodeURIComponent(targetId));
      } catch (_) {}
    }
  });

  /* ------------------------------------------------------------------------
     5. Shared Accessible Modal / Dialog Focus Manager
     ------------------------------------------------------------------------ */
  let modalReturnFocus = null;
  const modalFocusable =
    "input:not([disabled]), button:not([disabled]), a[href], select:not([disabled]), [tabindex='0']";

  function visibleDialogTargets(dialog) {
    return Array.from(dialog.querySelectorAll(modalFocusable)).filter(function (el) {
      return el.tabIndex >= 0 && el.getClientRects().length > 0 && getComputedStyle(el).visibility === "visible";
    });
  }

  function showDialog(dialog, preferredFocus) {
    if (!dialog) return;
    if (!document.querySelector('[aria-modal="true"].open')) {
      modalReturnFocus = document.activeElement;
    }
    dialog.classList.add("open");
    document.body.style.overflow = "hidden";
    const target = preferredFocus || visibleDialogTargets(dialog)[0];
    if (target) {
      try {
        target.focus({ preventScroll: true });
      } catch (_) {
        target.focus();
      }
    }
  }

  function hideDialog(dialog) {
    if (!dialog || !dialog.classList.contains("open")) return;
    dialog.classList.remove("open");
    if (!document.querySelector('[aria-modal="true"].open')) {
      document.body.style.overflow = "";
      if (modalReturnFocus && modalReturnFocus.isConnected) {
        modalReturnFocus.focus();
      }
      modalReturnFocus = null;
    }
  }

  /* ------------------------------------------------------------------------
     6. TOC ScrollSpy (rAF-Throttled Desktop Sidebar + Parent-H2 Mobile Strip)
     ------------------------------------------------------------------------ */
  const tocLinks = Array.from(document.querySelectorAll(".toc-sidebar .toc-link"));
  const mobileTocPills = Array.from(document.querySelectorAll(".mobile-toc-strip .mobile-toc-pill"));

  if (tocLinks.length > 0 || mobileTocPills.length > 0) {
    const sourceLinks = tocLinks.length > 0 ? tocLinks : mobileTocPills;
    let lastH2Id = "";
    const headings = sourceLinks
      .map(function (a) {
        const href = a.getAttribute("href") || "";
        const id = href.replace(/^#/, "");
        const el = document.getElementById(id);
        const isLvl3 = a.classList.contains("lvl-3");
        if (!isLvl3 && el) lastH2Id = id;
        return {
          id: id,
          el: el,
          parentH2Id: isLvl3 ? (lastH2Id || id) : id,
        };
      })
      .filter(function (x) { return !!x.el; });

    let activeId = "";
    let activeMobileId = "";
    let tocRaf = 0;

    function syncToc() {
      tocRaf = 0;
      if (headings.length === 0) return;
      const offset = getStickyOffset() + 16;
      let current = headings[0];
      for (let i = 0; i < headings.length; i++) {
        if (headings[i].el.getBoundingClientRect().top <= offset) {
          current = headings[i];
        } else {
          break;
        }
      }
      if (!current) return;

      if (current.id !== activeId) {
        activeId = current.id;
        const sidebar = document.querySelector(".toc-sidebar");
        tocLinks.forEach(function (link) {
          const isAct = (link.getAttribute("href") || "") === "#" + activeId;
          link.classList.toggle("active", isAct);
          if (isAct && sidebar && sidebar.scrollHeight > sidebar.clientHeight) {
            const top = link.offsetTop - sidebar.clientHeight / 2;
            sidebar.scrollTo({ top: Math.max(0, top), behavior: "auto" });
          }
        });
      }

      const mobTargetId = current.parentH2Id || current.id;
      if (mobTargetId !== activeMobileId) {
        activeMobileId = mobTargetId;
        const mobileStrip = document.querySelector(".mobile-toc-strip");
        mobileTocPills.forEach(function (pill) {
          const isAct = (pill.getAttribute("href") || "") === "#" + activeMobileId;
          pill.classList.toggle("active", isAct);
          if (isAct && mobileStrip && mobileStrip.scrollWidth > mobileStrip.clientWidth + 2) {
            const left = pill.offsetLeft - mobileStrip.clientWidth / 2 + pill.clientWidth / 2;
            mobileStrip.scrollTo({ left: Math.max(0, left), behavior: "auto" });
          }
        });
      }
    }

    function scheduleSyncToc() {
      if (!tocRaf) {
        tocRaf = window.requestAnimationFrame(syncToc);
      }
    }

    window.addEventListener("scroll", scheduleSyncToc, { passive: true });
    syncToc();
  }

  const tocBackdrop = document.getElementById("toc-backdrop");
  function setTocDrawer(open) {
    if (!tocBackdrop) return;
    if (open) showDialog(tocBackdrop);
    else hideDialog(tocBackdrop);
  }
  document.querySelectorAll("[data-action='open-toc']").forEach(function (btn) {
    btn.addEventListener("click", function () { setTocDrawer(true); });
  });
  document.querySelectorAll("[data-action='close-toc']").forEach(function (btn) {
    btn.addEventListener("click", function () { setTocDrawer(false); });
  });
  if (tocBackdrop) {
    tocBackdrop.addEventListener("click", function (e) {
      if (e.target === tocBackdrop) setTocDrawer(false);
    });
    tocBackdrop.querySelectorAll("a.toc-link").forEach(function (a) {
      a.addEventListener("click", function () { setTocDrawer(false); });
    });
  }

  /* ------------------------------------------------------------------------
     7. Command-K Quick Jump Palette (#cmd-palette)
     ------------------------------------------------------------------------ */
  const cmdPalette = document.getElementById("cmd-palette");
  const cmdOpenBtn = document.getElementById("cmd-open");
  const cmdInput = document.getElementById("cmd-input");
  const cmdList = document.getElementById("cmd-list");
  const cmdDataEl = document.getElementById("cmd-nav-data");
  let cmdItems = [];
  let cmdKlineItems = [];
  let cmdKlineLoaded = false;
  let cmdKlineLoading = false;
  let cmdFiltered = [];
  let cmdIndex = 0;
  let lastKeyNavTs = 0;

  const CMD_SLUG_LABELS = {
    "a-share": "A股",
    "a_share": "A股",
    "hk-stock": "港股",
    "hk_stock": "港股",
    "us-stock": "美股",
    "us_stock": "美股",
    "multi-asset": "多资产渠道",
    "multi_asset": "多资产渠道",
    "global": "全球市场",
    "non-us-global": "非美全球",
    "non_us_global": "非美全球",
    "gold": "黄金",
    "a_index": "A股指数",
    "hk_index": "港股指数",
    "us_index": "美股指数",
    "rates": "债市利率",
    "commodities": "大宗商品",
    "fx": "外汇汇率",
    "crypto": "加密温度计(只读)",
  };

  function formatCmdMetaLabel(raw) {
    const s = String(raw || "").trim();
    if (!s) return "";
    return s.replace(/\b(a-share|a_share|hk-stock|hk_stock|us-stock|us_stock|multi-asset|multi_asset|non-us-global|non_us_global|global|gold|a_index|hk_index|us_index|rates|commodities|fx|crypto)\b/gi, function (m) {
      return CMD_SLUG_LABELS[m.toLowerCase()] || m;
    });
  }

  if (cmdList && !cmdList.getAttribute("role")) {
    cmdList.setAttribute("role", "listbox");
  }
  if (cmdList && cmdList.parentElement && !cmdList.parentElement.querySelector(".cmd-foot-hints")) {
    const footHint = document.createElement("div");
    footHint.className = "cmd-foot-hints";
    footHint.setAttribute("aria-hidden", "true");
    footHint.style.cssText =
      "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 14px;" +
      "border-top:1px solid var(--border);font-size:12px;color:var(--ink-3);background:var(--surface-subtle);";
    footHint.innerHTML = "<span>↑↓ 切换 · Enter 打开 · Esc 关闭</span><span>⌘K / Ctrl+K 快捷跳转</span>";
    cmdList.parentElement.appendChild(footHint);
  }

  if (cmdDataEl) {
    try {
      const raw = JSON.parse(cmdDataEl.textContent || "[]");
      if (Array.isArray(raw)) {
        cmdItems = raw.map(function (it) {
          const rawMeta = String(it.meta || it.sub || it.group || it.category || "").trim();
          return {
            title: String(it.title || it.label || it.name || "").trim(),
            meta: formatCmdMetaLabel(rawMeta),
            href: String(it.href || it.url || "#").trim(),
            keywords: [String(it.keywords || it.tags || "").trim(), rawMeta].filter(Boolean).join(" "),
          };
        }).filter(function (it) { return !!it.title; });
      }
    } catch (_) {
      cmdItems = [];
    }
  }
  if (cmdItems.length === 0) {
    cmdItems = Array.from(document.querySelectorAll(".main-nav .nav-pill, .main-nav .nav-dropdown a")).map(function (a) {
      return {
        title: (a.textContent || "").trim(),
        meta: "导航",
        href: a.getAttribute("href") || "#",
        keywords: a.getAttribute("data-nav") || "",
      };
    });
  }

  let sharedManifestCache = null;
  let sharedManifestPromise = null;
  function fetchSiteManifest(basePrefix) {
    if (sharedManifestCache) return Promise.resolve(sharedManifestCache);
    // Both the quote clock and id maps are part of a usable manifest.
    if (sharedManifestPromise) return sharedManifestPromise;
    sharedManifestPromise = ensureKlineScript(basePrefix)
      .then(function (api) { return api ? api.loadManifest(basePrefix) : null; })
      .then(function (manifest) {
        if (manifest) sharedManifestCache = manifest;
        return manifest;
      })
      .catch(function () { return null; })
      .finally(function () { sharedManifestPromise = null; });
    return sharedManifestPromise;
  }

  let klineScriptPromise = null;
  function ensureKlineScript(basePrefix) {
    if (window.GIRKline && typeof window.GIRKline.mount === "function") {
      return Promise.resolve(window.GIRKline);
    }
    if (klineScriptPromise) return klineScriptPromise;
    klineScriptPromise = new Promise(function (resolve) {
      const s = document.createElement("script");
      s.src = document.querySelector("[data-kline-deck=home]")?.dataset.moduleSrc || basePrefix + "assets/kline.js";
      s.async = true;
      s.onload = function () { resolve(window.GIRKline || null); };
      s.onerror = function () { klineScriptPromise = null; resolve(null); };
      document.head.appendChild(s);
    });
    return klineScriptPromise;
  }

  const homeDeck = document.querySelector("[data-kline-deck=home]");
  if (homeDeck) {
    const base = document.body.dataset.basePrefix || "";
    if ("IntersectionObserver" in window) {
      const observer = new IntersectionObserver(function (entries) {
        if (!entries.some(e => e.isIntersecting) || !homeDeck.getClientRects().length) return;
        observer.disconnect();
        ensureKlineScript(base);
      }, {rootMargin: "650px"});
      observer.observe(homeDeck);
    } else if (homeDeck.getClientRects().length) {
      ensureKlineScript(base);
    }
    document.addEventListener("click", function (event) {
      if (window.GIRKline || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const btn = event.target.closest("[data-kline-jump],[data-deck-tab],[data-deck-sym]");
      if (!btn) return;
      event.preventDefault();
      const jump = btn.dataset.klineJump;
      const fallback = base + "charts.html" + (jump ? "#sym=" + encodeURIComponent(jump) : "");
      if (!homeDeck.getClientRects().length) { location.href = fallback; return; }
      ensureKlineScript(base).then(function (api) {
        if (api) btn.click();
        else location.href = fallback;
      });
    });
  }

  function ensureCmdKlineItems() {
    if (cmdKlineLoaded || cmdKlineLoading) return;
    cmdKlineLoading = true;
    const basePrefix = document.body.getAttribute("data-base-prefix") || "";
    fetchSiteManifest(basePrefix).then(function (manifest) {
      cmdKlineLoading = false;
      if (!manifest || !Array.isArray(manifest.catalog)) return;
      cmdKlineLoaded = true;
      cmdKlineItems = manifest.catalog
        .filter(function (c) { return c && c.id && c.name; })
        .map(function (c) {
          const idStr = String(c.id);
          const codeStr = String(c.code || "");
          const nameStr = String(c.name || "");
          const isEtf = idStr.startsWith("etf_");
          const isStk = idStr.startsWith("stk_");
          const kindLbl = isEtf ? "ETF K线" : isStk ? "个股 K线" : "指数/宏观 K线";
          let chgStr = "";
          if (window.GIRKline && typeof window.GIRKline.catalogQuoteChange === "function") {
            const move = window.GIRKline.catalogQuoteChange(c);
            chgStr = move.value == null ? "" : move.text;
          } else if (c.bars_count !== 1 && isFiniteNum(c.latest_close) && isFiniteNum(c.prev_close)) {
            const isRate = /^(rate_|spread_)/.test(idStr);
            const diff = c.latest_close - c.prev_close;
            const value = isRate ? diff * (c.unit === "bp" ? 1 : 100) :
              (c.prev_close > 0 ? diff / c.prev_close * 100 : null);
            if (isFiniteNum(value)) {
              const rounded = Number(value.toFixed(2));
              chgStr = (rounded > 0 ? "+" : "") + rounded.toFixed(2) + (isRate ? " bp" : "%");
            }
          }
          const day = c.latest_date ? "行情日 " + c.latest_date : "行情日待核";
          return {
            title: "📈 " + nameStr + (codeStr ? " (" + codeStr + ")" : ""),
            meta: [kindLbl, formatCmdMetaLabel(c.market || ""), chgStr, day, c.stale ? "沿用旧缓存" : ""].filter(Boolean).join(" · "),
            href: basePrefix + "charts.html#sym=" + encodeURIComponent(idStr),
            keywords: [idStr, codeStr, nameStr, c.market || "", c.group || "", c.dossier_key || ""].join(" "),
            _idStr: idStr,
            _code: codeStr,
            _name: nameStr,
            _codeLow: codeStr.toLowerCase(),
            _nameLow: nameStr.toLowerCase(),
            _hayLow: [idStr, codeStr, nameStr, c.market || "", c.group || "", c.dossier_key || ""].join(" ").toLowerCase(),
            _priority: isFiniteNum(c.priority) ? c.priority : 9999,
            _isEtf: isEtf,
            _isStk: isStk,
          };
        });
      if (cmdPalette && cmdPalette.classList.contains("open") && cmdInput && cmdInput.value.trim()) {
        renderCmdList(cmdInput.value);
      }
    });
  }

  function matchCmdSymbols(rawQ, tokens, basePrefix) {
    if (tokens.length === 0 || cmdKlineItems.length === 0) return [];
    const rawLow = rawQ.toLowerCase();
    const scored = [];
    for (let i = 0; i < cmdKlineItems.length; i++) {
      const it = cmdKlineItems[i];
      if (!tokens.every(function (tk) { return it._hayLow.indexOf(tk) !== -1; })) continue;
      let rank = 3;
      if (it._codeLow === rawLow || it._nameLow === rawLow) rank = 0;
      else if (it._codeLow.startsWith(rawLow) || it._nameLow.startsWith(rawLow)) rank = 1;
      else if (it._nameLow.indexOf(rawLow) !== -1) rank = 2;
      scored.push({ item: it, rank: rank });
    }
    scored.sort(function (a, b) {
      if (a.rank !== b.rank) return a.rank - b.rank;
      if (a.item._priority !== b.item._priority) return a.item._priority - b.item._priority;
      return a.item._name.length - b.item._name.length;
    });
    const out = [];
    const top = scored.slice(0, 6);
    for (let i = 0; i < top.length && out.length < 6; i++) {
      const it = top[i].item;
      out.push({
        title: it.title,
        meta: it.meta,
        href: it.href,
        keywords: it.keywords,
      });
      if (i === 0 && top.length <= 4 && out.length < 6 && (it._isStk || it._isEtf)) {
        const qTerm = it._code || it._name;
        out.push({
          title: it._isEtf
            ? "📋 " + it._name + " (" + it._code + ") · ETF 7 维拆解"
            : "📋 " + it._name + " (" + it._code + ") · 7 维档案",
          meta: it._isEtf ? "直达 ETF 雷达" : "直达 231 股池",
          href: basePrefix + (it._isEtf ? "etfs.html#q=" : "screener.html#q=") + encodeURIComponent(qTerm),
          keywords: "",
        });
      }
    }
    return out;
  }

  function renderCmdList(query) {
    if (!cmdList) return;
    const rawQ = String(query || "").trim();
    const tokens = rawQ.toLowerCase().split(/\s+/).filter(Boolean);
    const staticMatches = cmdItems.filter(function (it) {
      if (tokens.length === 0) return true;
      const hay = (it.title + " " + it.meta + " " + it.keywords + " " + it.href).toLowerCase();
      return tokens.every(function (tk) { return hay.indexOf(tk) !== -1; });
    });
    const basePrefix = document.body.getAttribute("data-base-prefix") || "";
    const symbolMatches = matchCmdSymbols(rawQ, tokens, basePrefix);
    const jumpActions = rawQ.length >= 2
      ? [
          {
            title: "在 K 线图表终端搜索「" + rawQ + "」→",
            meta: "直达全市场 K 线",
            href: basePrefix + "charts.html#q=" + encodeURIComponent(rawQ),
            keywords: "",
          },
          {
            title: "在 231 股池搜索「" + rawQ + "」→",
            meta: "直达筛选器",
            href: basePrefix + "screener.html#q=" + encodeURIComponent(rawQ),
            keywords: "",
          },
          {
            title: "在 ETF 雷达搜索「" + rawQ + "」→",
            meta: "直达 ETF 雷达",
            href: basePrefix + "etfs.html#q=" + encodeURIComponent(rawQ),
            keywords: "",
          },
          {
            title: "在新手词典搜索「" + rawQ + "」→",
            meta: "直达指南词条",
            href: basePrefix + "guide.html#q=" + encodeURIComponent(rawQ),
            keywords: "",
          },
        ]
      : [];
    cmdFiltered = staticMatches.concat(symbolMatches, jumpActions);
    cmdIndex = 0;

    if (cmdFiltered.length === 0) {
      cmdList.innerHTML = '<div class="cmd-empty">未找到匹配的页面或报告，试试输入「黄金」「A股」「新手」「筛选」</div>';
      syncCmdActive(true);
      return;
    }

    cmdList.innerHTML = cmdFiltered
      .map(function (it, idx) {
        return (
          '<a class="cmd-item" role="option" id="cmd-option-' + idx + '" tabindex="-1" data-cmd-idx="' + idx + '" href="' + escHtml(it.href) + '">' +
          '<span class="cmd-item-title">' + escHtml(it.title) + "</span>" +
          (it.meta ? '<span class="cmd-item-meta">' + escHtml(it.meta) + "</span>" : "") +
          "</a>"
        );
      })
      .join("");
    syncCmdActive(true);
  }

  function syncCmdActive(fromMouse) {
    if (!cmdList) return;
    const els = cmdList.querySelectorAll(".cmd-item");
    if (cmdInput) {
      const chosen = els[cmdIndex];
      const expanded = !!chosen && cmdPalette.classList.contains("open");
      cmdInput.setAttribute("aria-expanded", String(expanded));
      if (expanded) cmdInput.setAttribute("aria-activedescendant", chosen.id);
      else cmdInput.removeAttribute("aria-activedescendant");
    }
    els.forEach(function (el, idx) {
      const isAct = idx === cmdIndex;
      el.classList.toggle("active", isAct);
      el.setAttribute("aria-selected", isAct ? "true" : "false");
      if (isAct && !fromMouse && el.scrollIntoView) {
        el.scrollIntoView({ block: "nearest" });
      }
    });
  }

  function openCmdPalette() {
    if (!cmdPalette) return;
    ensureCmdKlineItems();
    if (cmdInput) cmdInput.value = "";
    renderCmdList("");
    showDialog(cmdPalette, cmdInput);
    syncCmdActive(true);
  }

  function closeCmdPalette() {
    if (!cmdPalette) return;
    hideDialog(cmdPalette);
    syncCmdActive(true);
  }

  if (cmdOpenBtn) {
    cmdOpenBtn.addEventListener("click", openCmdPalette);
  }
  document.querySelectorAll("[data-action='close-cmd']").forEach(function (btn) {
    btn.addEventListener("click", closeCmdPalette);
  });
  if (cmdPalette) {
    cmdPalette.addEventListener("click", function (e) {
      if (e.target === cmdPalette) closeCmdPalette();
    });
  }
  if (cmdInput) {
    cmdInput.addEventListener("input", function () {
      renderCmdList(cmdInput.value);
    });
    cmdInput.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        if (cmdFiltered.length > 0) {
          e.preventDefault();
          lastKeyNavTs = Date.now();
          cmdIndex = (cmdIndex + 1) % cmdFiltered.length;
          syncCmdActive(false);
        }
      } else if (e.key === "ArrowUp") {
        if (cmdFiltered.length > 0) {
          e.preventDefault();
          lastKeyNavTs = Date.now();
          cmdIndex = (cmdIndex - 1 + cmdFiltered.length) % cmdFiltered.length;
          syncCmdActive(false);
        }
      } else if (e.key === "Enter") {
        const chosen = cmdFiltered[cmdIndex];
        if (chosen && chosen.href) {
          e.preventDefault();
          closeCmdPalette();
          window.location.href = chosen.href;
        }
      }
    });
  }
  if (cmdList) {
    cmdList.addEventListener("mousemove", function (e) {
      if (Date.now() - lastKeyNavTs < 350) return;
      const item = e.target.closest(".cmd-item");
      if (!item) return;
      const idx = parseInt(item.getAttribute("data-cmd-idx") || "-1", 10);
      if (!isNaN(idx) && idx >= 0 && idx !== cmdIndex) {
        cmdIndex = idx;
        syncCmdActive(true);
      }
    });
    cmdList.addEventListener("click", function (e) {
      if (e.target.closest(".cmd-item")) {
        closeCmdPalette();
      }
    });
  }

  /* ------------------------------------------------------------------------
     8. Chart Lightbox Fullscreen Zoom Modal (Mobile Scroll-Safe 100% Default)
     ------------------------------------------------------------------------ */
  const chartModal = document.getElementById("chart-modal");
  const chartModalTitle = document.getElementById("chart-modal-title");
  const chartModalCanvas = document.getElementById("chart-modal-canvas");
  const chartModalStage = chartModal ? chartModal.querySelector(".chart-modal-stage") : null;
  let zoomPct = 100;

  function applyChartZoom(pct) {
    zoomPct = Math.max(70, Math.min(240, pct));
    if (chartModalCanvas) {
      if (zoomPct === 100) {
        chartModalCanvas.style.width = "min(1080px, 94vw)";
      } else {
        chartModalCanvas.style.width = Math.round(1080 * (zoomPct / 100)) + "px";
      }
    }
    const zLbl = document.getElementById("chart-zoom-readout");
    if (zLbl) zLbl.textContent = zoomPct + "%";
  }

  function getChartSvg(chartBox) {
    return (
      chartBox.querySelector(".svg-scroll svg, .chart-svg-stage svg") ||
      chartBox.querySelector("svg:not(.zoom-icon)")
    );
  }

  function openChartModal(chartBox) {
    if (!chartModal || !chartModalCanvas) return;
    const svg = getChartSvg(chartBox);
    if (!svg) return;
    const titleEl = chartBox.querySelector(".chart-title");
    if (chartModalTitle) {
      chartModalTitle.textContent = titleEl ? titleEl.textContent.trim() : "图表放大视图";
    }
    chartModalCanvas.innerHTML = "";
    const clone = svg.cloneNode(true);
    clone.removeAttribute("style");
    clone.removeAttribute("width");
    clone.removeAttribute("height");
    chartModalCanvas.appendChild(clone);
    applyChartZoom(100);
    if (chartModalStage) {
      chartModalStage.scrollLeft = 0;
      chartModalStage.scrollTop = 0;
    }
    showDialog(chartModal);
  }

  function closeChartModal() {
    if (!chartModal) return;
    hideDialog(chartModal);
  }

  const ZOOM_ICON_HTML =
    '<svg class="zoom-icon" viewBox="0 0 16 16" width="13" height="13" fill="none" ' +
    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<circle cx="7" cy="7" r="4.6"></circle><path d="M10.5 10.5L14 14"></path></svg><span>放大</span>';

  document.querySelectorAll(".chart-box").forEach(function (box) {
    const svg = getChartSvg(box);
    if (!svg) return;
    if (!box.querySelector(".chart-zoom-btn")) {
      const zbtn = document.createElement("button");
      zbtn.type = "button";
      zbtn.className = "chart-zoom-btn";
      zbtn.innerHTML = ZOOM_ICON_HTML;
      zbtn.addEventListener("click", function () { openChartModal(box); });
      box.insertBefore(zbtn, box.firstChild);
    }
    svg.addEventListener("click", function () { openChartModal(box); });
  });

  if (chartModal) {
    document.querySelectorAll("[data-action='close-chart']").forEach(function (b) {
      b.addEventListener("click", closeChartModal);
    });
    document.querySelectorAll("[data-action='zoom-in']").forEach(function (b) {
      b.addEventListener("click", function () { applyChartZoom(zoomPct + 25); });
    });
    document.querySelectorAll("[data-action='zoom-out']").forEach(function (b) {
      b.addEventListener("click", function () { applyChartZoom(zoomPct - 25); });
    });
    document.querySelectorAll("[data-action='zoom-reset']").forEach(function (b) {
      b.addEventListener("click", function () {
        applyChartZoom(100);
        if (chartModalStage) {
          chartModalStage.scrollLeft = 0;
          chartModalStage.scrollTop = 0;
        }
      });
    });
    chartModal.addEventListener("click", function (e) {
      if (e.target === chartModal || e.target.classList.contains("chart-modal-stage")) {
        closeChartModal();
      }
    });
  }

  /* ------------------------------------------------------------------------
     9. Global Zero-Dependency Glossary Tooltip Popover (All Pages)
     ------------------------------------------------------------------------ */
  const GLOSSARY_DICT = {
    four_buckets: {
      term: "四笔钱规划（活钱 / 稳钱 / 长钱 / 保障）",
      plain: "按「什么时候要用这笔钱」把积蓄分成四份：0–6 个月活钱、1–3 年稳钱、3–5 年以上长钱，外加先兜底的基础保障。",
      avoid: "避坑提醒：最常见的亏损不是买错产品，而是把半年内要用的房租或首付拿去买股票（短钱长投）。",
    },
    traffic_light: {
      term: "红绿灯信号与左右双轨（风险限制 / 估值 / 趋势）",
      plain: "先查合规和交易限制，再看价格相对估值和近期趋势的位置。账户上限是风险边界。",
      avoid: "估值低或近期上涨，都不能自动解除风险限制。",
    },
    dual_track: {
      term: "左右双轨观察（左侧估值与右侧趋势）",
      plain: "左侧看估值与回撤，右侧看均线与动量。两种分数可帮助比较价格状态。",
      avoid: "分数不等于涨跌概率，双轨筛选不能替代账户授权。",
    },
    anti_knife: {
      term: "硬排雷与反接飞刀护栏（Layer-0）",
      plain: "先过 5 道硬红线：央行 42 号涉币禁令、退市警示、场内高溢价 ≥+2%、未落地财报/信用死线、亏损/周期顶伪低估，触发即锁 0%。",
      avoid: "避坑提醒：跌得多 ≠ 便宜，踩中硬排雷标的跌再深也绝不能左侧接刀。",
    },
    gold_track_ab: {
      term: "黄金左右双轨（Track A 实物底仓 vs Track B 右侧动量）",
      plain: "Track A 仅针对低费实物金 ETF，极值出清且无极端熔断时允许小比例左侧分批底仓；Track B 追涨与高弹性金矿股须等四关全过。",
      avoid: "避坑提醒：实物金左侧底仓开放不代表金矿股解锁，紫金/山东黄金/517520/GDX 右侧红灯期仍锁 0%。",
    },
    rsi14: {
      term: "14 日相对强弱指标（RSI14）",
      plain: "衡量近 14 个交易日涨跌力量对比（0–100）。跌破 30–35 为超卖区，冲上 68–70 为短期超买过热区。",
      avoid: "避坑提醒：单看超卖容易接飞刀，须结合估值锚与反接飞刀护栏综合判断。",
    },
    cot_pctile: {
      term: "CFTC 投机持仓分位（COT 分位）",
      plain: "统计美期监会每周投机基金净多头在近 138 周历史中的百分位：低分位代表筹码出清、高分位代表多头极度拥挤。",
      avoid: "避坑提醒：大宗抄底同时须核查场内 ETF 实时折溢价与展期磨损。",
    },
    pit_backtest: {
      term: "严格时点样本外回测（PIT 回测）",
      plain: "每日决策严格只使用当日收盘之前已公开的数据（零未来函数），计入真实交易成本并做 ±20% 参数稳定性扰动检验。",
      avoid: "避坑提醒：不扣滑点或偷看未来财报的回测结果不具实盘意义。",
    },
    dfii10: {
      term: "10 年美债真实利率（DFII10）",
      plain: "扣除美国未来通胀预期后，买 10 年期美国国债能拿到手的「真实利息」。黄金不生息，因此真实利率越高，黄金承压越重。",
      avoid: "避坑提醒：只要真实利率仍高悬在过关线之上，就别凭感觉猜底抢跑新买黄金。",
    },
    erp: {
      term: "股权风险溢价（ERP）",
      plain: "买一篮子股票的盈利收益率减去无风险国债利率的差值，可以理解为「冒风险买股票比买国债多拿的性价比补贴」，数值越高越划算。",
      avoid: "避坑提醒：高 ERP 代表长期赔率好，但不代表明天立刻大涨，仍需配合趋势与仓位上限分批进场。",
    },
    hibor: {
      term: "香港银行同业拆息（HIBOR）",
      plain: "香港各家银行之间互相借港元的批发利率。它走高说明香港资金变紧、股票估值承压；走低说明市场流动性偏宽松。",
      avoid: "避坑提醒：关注港股时要同时看 HIBOR 和美元兑港元汇率是否逼近 7.85 弱方保证线。",
    },
    hkma_bal: {
      term: "香港金管局总结余",
      plain: "香港银行体系放在金管局账户里的「港元总水池」。水位越浅，一旦外部抽水，港元利率越容易突然跳涨。",
      avoid: "避坑提醒：当总结余逼近低水位警戒线时，港股高估值板块容易放大波动，不宜加杠杆。",
    },
    vix: {
      term: "美股恐慌指数（VIX）",
      plain: "由标普 500 期权价格算出来的市场「紧张度温度计」。20 以下偏平静，超过 30 说明全球资金正剧烈避险。",
      avoid: "避坑提醒：VIX 急飙突破 30 时各类资产容易一起被抛售变现，切忌在高波动盘中盲目重仓抄底。",
    },
    us10y: {
      term: "10 年期美债收益率（US10Y）",
      plain: "全球资产定价的「无风险锚」。它飙升会直接抬高全球借贷成本，压制高估值科技股和新兴市场资产。",
      avoid: "避坑提醒：若 10 年美债持续高企甚至触发熔断线，科技成长股新增仓位应保持克制。",
    },
    ah_premium: {
      term: "A/H 溢价与倒挂",
      plain: "同一家公司在 A 股和港股同时上市时的价格差。正值代表 A 股比港股贵；负值（倒挂）代表 A 股反而比港股便宜。",
      avoid: "避坑提醒：别只看表面便宜就换港股，用内地港股通买标准 H 股分红扣 20% 红利税（个别发行人的源头代扣须查当期分派公告），务必算税后净股息。",
    },
    etf_vs_feeder: {
      term: "场内 ETF vs 场外联接基金",
      plain: "场内 ETF 在券商 App 像股票一样实时交易、费率极低；场外联接在支付宝或银行按收盘净值申购，无需股票账户且绝不买到场内溢价。",
      avoid: "避坑提醒：跨境美股 ETF 场内抢购溢价高时，优先用场外联接按净值分批定投，别在场内当高溢价接盘侠。",
    },
    class_a_c: {
      term: "基金 A 类与 C 类费用",
      plain: "比较同一基金各份额的申购费、销售服务费和赎回费。费用随持有期、购买渠道与合同而变。",
      avoid: "避坑提醒：适用普通规则的份额持有不足7天赎回费至少1.5%，7至29天至少1%，30至179天至少0.5%。指数、债券等例外看合同。",
    },
    premium_discount: {
      term: "场内折价与溢价（参考净值 IOPV）",
      plain: "场内价格高于同一时点的参考净值（IOPV）称为溢价。跨境市场休市时参考值可能滞后，不能视作可成交价格。",
      avoid: "避坑提醒：项目对跨境及商品基金采用场内溢价达到2%即回避的规则，交易状态或估值待核时另查公告。",
    },
    duration: {
      term: "债券久期（Duration）",
      plain: "衡量债券对利率变化有多敏感的「暴脾气系数」。久期 1 年以下像平稳直线，30 年国债久期近 20 年，利率微涨就能跌 5% 以上。",
      avoid: "避坑提醒：千万别把 30 年超长国债 ETF 当成保本稳健存款重仓，它属于高波动波段与对冲工具。",
    },
    nav_break: {
      term: "银行理财破净与真净值化",
      plain: "资管新规后银行理财不再保本，每天按底层债券和股票市价算净值；「破净」就是净值跌破 1 元本金线。",
      avoid: "避坑提醒：业绩比较基准不是保本承诺。比较储蓄国债的提前兑取规则，以及同一存款人在同一家投保机构的被保险存款本息合计 50 万元偿付上限。",
    },
    t0_t1: {
      term: "T+0 / T+1 与「可用 / 可取」",
      plain: "T+0 当天买当天能卖（债券/跨境/转债/商品 ETF）；T+1 次交易日才能卖（A 股普通股与 A 股股票 ETF）。资金「可用」指能买证券，「可取」指能提现回银行卡。",
      avoid: "避坑提醒：做国债逆回购务必点「卖出（借钱）」；周四借 1 天期吃 3 天息，周五借 1 天期周末白闲置，且到期次日才可提现。",
    },
    deposit_insurance: {
      term: "50 万元存款保险与单法人上限",
      plain: "同一存款人在同一家独立法人银行的所有普通存款和大额存单，本金加利息合计 50 万元以内由存款保险全额保障。",
      avoid: "避坑提醒：同一家银行的不同支行合并计算，实操单行控制在 45–47 万以内留出利息缓冲；理财、基金和保险不在存保范围内。",
    },
    dividend_tax: {
      term: "红利税与通道税费差异",
      plain: "A 股持股超 1 年免红利税。港股通标准 H 股股息通常代扣 20%（其他发行人的源头代扣须另查分派公告）。基金取得的企业债券利息，由发行人在付息时代扣 20% 个人所得税，具体税项见基金定期报告。",
      avoid: "避坑提醒：股息要算税后到手额。核对债券基金时要区分底层代扣、增值税和持有人税务，短融 ETF 511360 同样应查基金披露。境外账户所得按适用规定申报。",
    },
    mrf_hedged: {
      term: "香港互认基金（MRF）对冲累计份额",
      plain: "经两地监管批准在内地合法销售的香港公募基金。「人民币对冲」用于锁住汇率波动，「累计份额」把利息滚入净值。",
      avoid: "避坑提醒：MRF 现金派息强制代扣 20% 个税，买卖价差暂免个税，认准「对冲 + 累计」份额，并核实未暂停申购。",
    },
    lof_delist: {
      term: "QDII / 商品 LOF 退市回归净值",
      plain: "交易所征求意见稿拟调整部分跨境和商品期货 LOF 的上市安排。单只基金是否终止上市、何时停止场内交易及后续申赎方式，以正式规则和基金公告为准。",
      avoid: "避坑提醒：二级市场价格高于净值时，赎回按基金规则和净值口径办理。若场内交易渠道关闭，溢价可能无法兑现。",
    },
    cb_call: {
      term: "可转债强赎与「Z 标识」",
      plain: "正股大涨触发条款后，公司有权按约 100.5 元强行买回转债。临近强赎或到期停牌最后阶段，行情软件会亮出「Z」警示标识。",
      avoid: "避坑提醒：忘记卖出或转股会被低价强赎瞬间亏掉 25%–50%；而已到期停牌的转债切忌误点转股。新手可优先选投资级转债 ETF 自动分散排雷。",
    },
    reits_irr: {
      term: "公募 REITs 分派率 vs 中债真实 IRR",
      plain: "产权类 REITs（保租房/商场）像买房收租看分派率与出租率；特许经营权类（高速/能源）到期资产无偿移交，高分派里混有本金归还。",
      avoid: "避坑提醒：绝不能把高速 REITs 8%–12% 的表面分派率当成高股息，必须核对中债真实内部收益率（IRR）与薄量限价挂单。",
    },
    dxy: {
      term: "美元指数（DXY）",
      plain: "衡量美元相对欧元、日元、英镑等一篮子主要货币综合强弱的标尺。美元走强往往意味着全球流动性偏紧，压制黄金与非美股市；走弱则利于非美资产回暖。",
      avoid: "避坑提醒：美元指数偏强或汇兑价差较大时，切忌冲动新换汇做外币定存或重仓未锁汇的境外资产，务必把汇率波动算进总收益。",
    },
    cot: {
      term: "期货大资金持仓报告（COT）",
      plain: "美国商品期货交易委员会（CFTC）每周公布的机构与投机资金持仓明细，可用来观察黄金、原油和美债期货里的多空拥挤程度。",
      avoid: "避坑提醒：当投机多头净持仓极端拥挤时，哪怕基本面未变也很容易因获利回吐触发急跌，切忌在极端拥挤区追高。",
    },
    cds: {
      term: "债务违约保险费率（CDS）",
      plain: "给公司债或主权债买的「违约保险」年保费（通常按基点计）。费率越低说明市场认为还本付息越稳，飙升则预示信用违约风险快速升温。",
      avoid: "避坑提醒：当某发行主体或行业的信用违约保险费率急剧跳升时，切忌只盯着高票面利率去接盘高收益债或弱资质可转债。",
    },
    w8ben: {
      term: "非美居民税务表（W-8BEN）",
      plain: "中国大陆等非美国税务居民在合规离岸券商开户时签署的税务身份声明表，用于享受中美税收协定优惠，把美股股息预扣税从 30% 降至 10%。",
      avoid: "避坑提醒：W-8BEN 通常有效至签署年后的第三个日历年末，个人情况改变时应更新。美股直投还须按美国所在地资产和适用赠与合计核对非美国公民、非美国住所者的 6 万美元遗产税申报门槛。",
    },
    crs: {
      term: "金融账户涉税信息自动交换（CRS）",
      plain: "全球百余个税务管辖区（含中国大陆、香港、新加坡、英国等）之间自动交换非居民金融账户余额、股息与处置收益信息的国际透明机制。",
      avoid: "避坑提醒：离岸账户早已进入全球税务透明时代，中国居民个人须按适用所得类别、税收协定和抵免凭证核算申报境外所得，切勿听信「离岸免查」误导。",
    },
    low_water: {
      term: "港股期指低水（贴水）",
      plain: "香港市场把期货价格低于现货指数叫做「低水」（A 股称贴水）。除息旺季分红扣点或避险对冲盘偏重时，恒指期货往往呈现明显低水。",
      avoid: "避坑提醒：看到期指大幅低水先区分是成分股集中除息扣点，还是机构集中做空避险，切忌仅凭盘前低水情绪化杀跌或盲目抄底。",
    },
    high_water: {
      term: "港股期指高水（升水）",
      plain: "香港市场把期货价格高于现货指数叫做「高水」（A 股称升水），通常反映市场做多情绪偏热、资金愿意加价提前锁筹或预期后续上行。",
      avoid: "避坑提醒：盘中情绪躁动拉出大幅高水后极易出现冲高回落，切忌在期指极端高水时追高进场。",
    },
    ex_div: {
      term: "除净（除权除息）",
      plain: "港股把上市公司分红或送股后、股价按派息金额等额下调的交易日称为「除净日」。除净当天买入不再享有本次分红，参考价会直接扣除每股派息额。",
      avoid: "避坑提醒：高额特别息或年度分红除净当日，软件显示的参考价低开并非暴跌打折，切勿把除净扣价误当抄底良机；内地港股通持仓收标准 H 股息须扣 20% 红利税（非 H 股的源头代扣须查当期分派公告）。",
    },
    discount_ex_div: {
      term: "贴权（除净后走弱）",
      plain: "股票除权除息后，股价不仅没有涨回除息前的价格（填权），反而继续下跌，导致「赚了股息却亏了本金价差」的现象。",
      avoid: "避坑提醒：切忌在除净前一天冲着高股息去短线抢权分红，不仅容易遭遇除净后贴权亏损，还要白白缴纳红利税（A 股持股不满 1 个月补扣 20%）。",
    },
    margin_hk: {
      term: "孖展（港股保证金融资）",
      plain: "香港券商对「保证金融资借钱买股或打新」（英文 Margin 粤语音译）的统称，相当于把已有股票抵押给券商借钱加杠杆。",
      avoid: "避坑提醒：高波动市况下用孖展加杠杆，一旦股价跌破维持保证金比例会被券商强制平仓（斩仓）且利息高昂，普通投资者严禁借钱或开孖展买股打新。",
    },
    official_settle: {
      term: "官结（期货官方结算价）",
      plain: "交易所每日收市后按加权成交或收盘区间正式公布的官方结算基准价（有别于最后 1 秒撮合收盘价），用于期货盯市保证金清算与次日涨跌停基准。",
      avoid: "避坑提醒：核对原油、黄金、国债与股指期货涨跌幅时，务必分清「官方结算价」与「实时最新成交价」，避免误把跨口径差额当成大涨大跌。",
    },
    basis_spread: {
      term: "平水 / 升水 / 贴水",
      plain: "衡量期货价与现货价差别的标尺：期货高于现货叫「升水」，低于现货叫「贴水」，两者几乎相等叫「平水」。",
      avoid: "避坑提醒：商品期货长期大幅升水（如原油常见结构）在每次换月时都会持续磨损净值，切勿把带高升水磨损的品种当成长线躺赢标的。",
    },
    bps: {
      term: "基点（bp / bps）",
      plain: "金融市场计量利率与利差微小变动的最小常用单位：1 个基点 = 0.01%，100 个基点 = 1 个百分点（1%）。",
      avoid: "避坑提醒：别小看「几十个基点」——对 30 年超长国债而言，收益率上行 25 个基点就足以带来约 4%–5% 的债券价格回撤。",
    },
    limit_order: {
      term: "限价单（防滑点挂单）",
      plain: "下单时自己写死最高买入价或最低卖出价，只有市场成交价满足你设定的价格才成交，绝不按盘口高价盲扫。",
      avoid: "避坑提醒：买公募 REITs、冷门债券 ETF 或港股薄量中小盘时严禁市价一键扫单，否则瞬间吃掉 1%–3% 买卖价差滑点。",
    },
    discount_placement: {
      term: "折价配售（港股闪电配股）",
      plain: "港股上市公司向机构投资者以低于前一日市价（常见折价 5%–10%）发行新股快速募资，类似「打折批发增发」，短线常带来抛压与摊薄效应。",
      avoid: "避坑提醒：盘前突现大额折价配售公告时，切勿急着按前日高价追买或盲目接飞刀，应先等股价在配售价附近充分消化抛压并企稳后再评估。",
    },
    cbbc_zone: {
      term: "牛熊证重货区",
      plain: "香港衍生品市场中大量散户牛证或熊证集中扎堆的强制收回价格区间。大盘逼近该区间时，做市商对冲盘容易引发短线急杀或急拉（俗称「屠牛/屠熊」）。",
      avoid: "避坑提醒：普通投资者严禁直接买带强制收回机制的港股牛熊证；看盘时仅把它当短线波动预警信号，不在急杀扫损瞬间情绪化操作。",
    },
    hkd_weak_peg: {
      term: "联汇弱方保证（7.85 港元）",
      plain: "香港联系汇率制规定美元兑港元汇率波动区间为 7.75–7.85；一旦触及 7.85 弱方兑换保证线，金管局须被动买入港元回收流动性，令总结余下降、拆息跳涨。",
      avoid: "避坑提醒：美元兑港元贴近 7.85 且金管局总结余逼近低水位时，港股高估值成长股往往承压加大，切忌逆势加杠杆。",
    },
    closing_auction: {
      term: "收市竞价（港股 U 盘）",
      plain: "港股 16:00–16:10 的收市竞价时段（俗称 U 盘），专门承接指数基金调仓、北水尾盘成交与机构大宗定价，最后在 16:08–16:10 随机收市。",
      avoid: "避坑提醒：指数季检调仓日（如 MSCI/恒指生效日）尾盘竞价常现放量异动与瞬间跳价，普通散户无须在 U 盘跟风挂市价单凑热闹。",
    },
    margin_ratio: {
      term: "两融与降保（融资保证金比例）",
      plain: "「两融」指券商向投资者借钱买股（融资）或借股卖出（融券）；监管下调融资保证金比例（「降保」）可放大杠杆上限，但高企的两融余额也意味着市场筹码更脆弱。",
      avoid: "避坑提醒：两融余额高位且行情急跌时极易触发连锁平仓踩踏；普通投资者坚决坚持全额自有资金投资，严禁开通融资加杠杆。",
    },
    pboc_omo: {
      term: "央行逆回购（OMO 流动性操作）",
      plain: "中国人民银行每天上午 09:20 通过公开市场操作（OMO）向银行体系投放短期流动性的工具（与个人在券商借钱的国债逆回购方向相反），净投放代表补水、净回笼代表抽水。",
      avoid: "避坑提醒：月末、季末与税期紧盯央行净投放节奏，若资金面阶段性收敛，短端逆回购收益走高但股市短线波动也会放大。",
    },
    ann_basis: {
      term: "年化贴水与期指基差",
      plain: "把股指期货（如中证 500/1000 期货 IC/IM）低于现货指数的贴水幅度折算成年化百分比。贴水越深，说明机构对冲抛压或悲观预期越浓。",
      avoid: "避坑提醒：贴水扩大时用「贴水负号」读懂真实方向（负基差 = 贴水），切忌把深度贴水误读成升水看多信号。",
    },
    top20_short: {
      term: "前 20 席位净空（期指机构持仓）",
      plain: "中金所每日收盘后公布的前 20 家期货公司会员多单与空单净差额，常用来追踪量化对冲与大型机构在股指期货上的套保力度变化。",
      avoid: "避坑提醒：前 20 席位长期净空很大程度来自量化中性基金的现货套保，不能孤立当作单边看空信号，应重点看单日增减幅度与基差联动。",
    },
    ins_research_rate: {
      term: "保险预定利率研究值",
      plain: "中国保险行业协会按季度结合 5 年期以上 LPR、国债收益率与定存利率发布的行业基准参考值，用于动态约束新发传统险、分红险与万能险的预定利率上限。",
      avoid: "避坑提醒：切勿被营销员「最后一天炒停售」话术逼单；买储蓄险先核对合同保证现价 IRR，确认是 10 年以上绝对不用的闲钱再决策。",
    },
    cornerstone_mech_b: {
      term: "港股基石投资者与回拨机制 B",
      plain: "港股新股发行中，提前锁定 6 个月禁售期的大机构叫「基石投资者」；「机制 B」是 2025 年港交所新规下取消强制大幅回拨散户的分配模式，使机构筹码更集中、首日流通盘偏薄。",
      avoid: "避坑提醒：机制 B 新股首日易被资金炒高、6 个月基石解禁期抛压集中，普通人打新切忌借孖展重押，上市后也不宜高估值盲目追炒。",
    },
    creditwatch: {
      term: "信用观察（CreditWatch / 负面观察）",
      plain: "标普、穆迪、惠誉等权威评级机构把某公司或主权主体列入短期重点复核名单（通常 90 天内定夺），「负面信用观察」代表降级风险显著升温。",
      avoid: "避坑提醒：重仓高负债公司或可转债前务必核查近 24 小时评级观察公告，一旦被纳入负面观察，债务再融资成本跃升常先于股价暴雷。",
    },
    redemption_gate: {
      term: "赎回闸门（私募 / 半开放基金限赎）",
      plain: "部分私募、海外私募信贷或半开放基金在单季/单月净赎回超过约定比例（如 5%）时启动的暂停或按比例限制赎回条款。",
      avoid: "避坑提醒：高息宣传的私募信贷或非标类产品在市场恐慌时最易触发赎回闸门导致「看得见净值却取不出钱」，切勿拿短期周转钱去碰限赎产品。",
    },
    equal_weight: {
      term: "等权指数（如标普 500 等权 RSP）",
      plain: "给指数里每家成分股分配完全相同权重（例如 500 家各占 0.2%），而不按市值大小倾斜，用来分散少数超大科技巨头集中度过高的风险。",
      avoid: "避坑提醒：当市场宽度极端收窄、前十大科技股占市值比重过高时，可用等权指数对照观察真实市场健康度，但也要留意其换手率与费率略高于市值加权宽基。",
    },
  };

  let activeTermPop = null;
  let activeTermTrigger = null;
  let activeTermOpenY = 0;
  let activeTermOpenAt = 0;

  function closeTermPopover(restoreFocus) {
    const prevTrigger = activeTermTrigger;
    if (activeTermPop && activeTermPop.parentNode) {
      activeTermPop.parentNode.removeChild(activeTermPop);
    }
    if (prevTrigger) {
      prevTrigger.setAttribute("aria-expanded", "false");
      prevTrigger.removeAttribute("aria-controls");
    }
    activeTermPop = null;
    activeTermTrigger = null;
    if (restoreFocus && prevTrigger && prevTrigger.isConnected && typeof prevTrigger.focus === "function") {
      prevTrigger.focus();
    }
  }

  function positionTermPopover(pop, trigger) {
    const rect = trigger.getBoundingClientRect();
    const margin = 12;
    const hdr = document.querySelector(".site-header");
    const headerH = (hdr && hdr.offsetHeight) || 60;
    const topSafe = headerH + 8;
    const mobileTab = document.querySelector(".mobile-tabbar");
    const tabH = window.innerWidth <= 768 ? ((mobileTab && mobileTab.offsetHeight) || 58) : 0;
    const bottomSafe = tabH > 0 ? tabH + 12 : 12;
    const maxH = Math.max(150, window.innerHeight - topSafe - bottomSafe);

    pop.style.position = "fixed";
    pop.style.maxHeight = Math.round(maxH) + "px";
    pop.style.overflowY = "auto";
    pop.style.right = "";
    pop.style.bottom = "";
    pop.style.width = "";

    if (window.innerWidth <= 480) {
      pop.style.left = margin + "px";
      pop.style.right = margin + "px";
      pop.style.width = "auto";
      const popH = Math.min(pop.offsetHeight || 190, maxH);
      const sheetTop = window.innerHeight - bottomSafe - popH;
      if (rect.bottom > sheetTop - 6 && rect.top - popH - 8 >= topSafe) {
        pop.style.top = Math.round(rect.top - popH - 8) + "px";
        pop.style.bottom = "auto";
      } else {
        pop.style.top = "auto";
        pop.style.bottom = Math.round(bottomSafe) + "px";
      }
      return;
    }

    const popW = Math.min(pop.offsetWidth || 340, window.innerWidth - margin * 2);
    const popH = Math.min(pop.offsetHeight || 180, maxH);
    let left = rect.left + rect.width / 2 - popW / 2;
    left = Math.max(margin, Math.min(window.innerWidth - popW - margin, left));
    let top = rect.bottom + 8;
    if (top + popH > window.innerHeight - bottomSafe && rect.top - popH - 8 >= topSafe) {
      top = rect.top - popH - 8;
    } else {
      top = Math.max(topSafe, Math.min(Math.max(topSafe, window.innerHeight - popH - bottomSafe), top));
    }
    pop.style.left = Math.round(left) + "px";
    pop.style.top = Math.round(top) + "px";
  }

  function openTermPopover(trigger) {
    const key = trigger.getAttribute("data-term") || "";
    const entry = GLOSSARY_DICT[key];
    if (!entry) return;
    if (activeTermTrigger === trigger && activeTermPop) {
      closeTermPopover(true);
      return;
    }
    closeTermPopover(false);

    const basePrefix = document.body.getAttribute("data-base-prefix") || "";
    const pop = document.createElement("div");
    pop.className = "term-popover";
    pop.id = "term-popover";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", entry.term);
    pop.innerHTML =
      '<div class="term-pop-head">' +
      '<div class="term-pop-title">' + escHtml(entry.term) + "</div>" +
      '<button type="button" class="term-pop-close" aria-label="关闭解释">×</button>' +
      "</div>" +
      '<p class="term-pop-plain">' + escHtml(entry.plain) + "</p>" +
      '<div class="term-pop-avoid">' + escHtml(entry.avoid) + "</div>" +
      '<div class="term-pop-foot"><a href="' + escHtml(basePrefix + "guide.html#term-" + key) + '">在《新手 3 分钟指南》查看全部术语 →</a></div>';

    document.body.appendChild(pop);
    positionTermPopover(pop, trigger);

    const closeBtn = pop.querySelector(".term-pop-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", function () {
        closeTermPopover(true);
      });
    }
    pop.addEventListener("focusout", function (event) {
      if (event.relatedTarget && !pop.contains(event.relatedTarget)) closeTermPopover(false);
    });
    trigger.setAttribute("aria-expanded", "true");
    trigger.setAttribute("aria-controls", pop.id);
    activeTermPop = pop;
    activeTermTrigger = trigger;
    activeTermOpenY = window.scrollY || window.pageYOffset || 0;
    activeTermOpenAt = Date.now();
    if (closeBtn) closeBtn.focus({ preventScroll: true });
  }

  document.addEventListener("click", function (e) {
    const tip = e.target.closest(".term-tip[data-term]");
    if (tip) {
      e.preventDefault();
      e.stopPropagation();
      openTermPopover(tip);
      return;
    }
    if (activeTermPop && !activeTermPop.contains(e.target)) {
      closeTermPopover(false);
    }
  });
  window.addEventListener("resize", function () { closeTermPopover(false); }, { passive: true });
  document.addEventListener(
    "scroll",
    function (e) {
      if (!activeTermPop) return;
      if (Date.now() - activeTermOpenAt < 250) return;
      if (e.target === document || e.target === document.documentElement || e.target === document.body) {
        const curY = window.scrollY || window.pageYOffset || 0;
        if (Math.abs(curY - activeTermOpenY) > 40) {
          closeTermPopover(false);
        }
      } else if (!activeTermPop.contains(e.target)) {
        closeTermPopover(false);
      }
    },
    { capture: true, passive: true }
  );

  /* Global Keyboard Dispatcher (Cmd/Ctrl+K, Chart Shortcuts, Modal Escape/Tab/Arrows) */
  function closeAllModalsAndDrawers() {
    closeAllNavDropdowns(null);
    closeTermPopover(true);
    closeCmdPalette();
    closeChartModal();
    setTocDrawer(false);
    if (typeof closeWatchDrawer === "function") closeWatchDrawer();
    const dModal = document.getElementById("dossier-modal");
    if (dModal) {
      if (typeof dModal._girClose === "function") dModal._girClose();
      else hideDialog(dModal);
    }
    const eModal = document.getElementById("etf-modal");
    if (eModal) {
      if (typeof eModal._girClose === "function") eModal._girClose();
      else hideDialog(eModal);
    }
  }

  document.addEventListener("keydown", function (e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k" && cmdPalette) {
      e.preventDefault();
      if (cmdPalette.classList.contains("open")) {
        closeCmdPalette();
      } else {
        closeAllModalsAndDrawers();
        openCmdPalette();
      }
      return;
    }

    if (chartModal && chartModal.classList.contains("open")) {
      if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        applyChartZoom(zoomPct + 25);
        return;
      }
      if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        applyChartZoom(zoomPct - 25);
        return;
      }
      if (e.key === "0") {
        e.preventDefault();
        applyChartZoom(100);
        return;
      }
    }

    if (e.key === "Escape" && activeTermPop) {
      e.preventDefault();
      closeTermPopover(true);
      return;
    }

    const dialog = document.querySelector('[aria-modal="true"].open');
    if (dialog) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeAllModalsAndDrawers();
      } else if (
        (e.key === "ArrowUp" || e.key === "ArrowDown") &&
        !e.metaKey && !e.ctrlKey && !e.altKey &&
        !isEditableElement(document.activeElement) &&
        typeof dialog._girStep === "function"
      ) {
        e.preventDefault();
        dialog._girStep(e.key === "ArrowDown" ? 1 : -1);
      } else if (e.key === "Tab") {
        const targets = visibleDialogTargets(dialog);
        const first = targets[0];
        const last = targets[targets.length - 1];
        if (!first) return;
        if (
          !dialog.contains(document.activeElement) ||
          (e.shiftKey && document.activeElement === first) ||
          (!e.shiftKey && document.activeElement === last)
        ) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
        }
      }
      return;
    }

    const watchDrawerEl = document.getElementById("watch-drawer");
    if (e.key === "Escape" && watchDrawerEl && (!watchDrawerEl.hidden || watchDrawerEl.classList.contains("open"))) {
      e.preventDefault();
      if (typeof closeWatchDrawer === "function") closeWatchDrawer();
      return;
    }

    if (e.key === "Escape") {
      const openNavGrp = navGroups.find(function (g) {
        const m = g.querySelector(".nav-dropdown");
        return (m && !m.hidden) || g.classList.contains("open");
      });
      if (openNavGrp) {
        e.preventDefault();
        const focusedInside = openNavGrp.contains(document.activeElement);
        closeAllNavDropdowns(null);
        if (focusedInside) {
          const dropBtn = openNavGrp.querySelector(".nav-drop-btn");
          if (dropBtn) dropBtn.focus();
        }
        return;
      }
    }

    if (e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey && !isEditableElement(document.activeElement)) {
      const searchBox =
        document.getElementById("kline-search") ||
        document.getElementById("scr-search") ||
        document.getElementById("etf-search") ||
        document.getElementById("arc-search") ||
        document.getElementById("sc-search") ||
        document.getElementById("guide-term-search");
      if (searchBox) {
        e.preventDefault();
        if (searchBox.id === "guide-term-search") {
          const panel = searchBox.closest(".filter-panel") || searchBox;
          const rect = panel.getBoundingClientRect();
          const stickyOff = getStickyOffset();
          if (rect.top < stickyOff || rect.bottom > window.innerHeight - 140) {
            const top = window.scrollY + rect.top - stickyOff;
            window.scrollTo({ top: Math.max(0, top), behavior: "auto" });
          }
        }
        searchBox.focus({ preventScroll: searchBox.id === "guide-term-search" });
        searchBox.select();
      }
    }
  });

  /* ------------------------------------------------------------------------
     9B. Universal Watchlist Store (`localStorage.gir_watchlist`)
     ------------------------------------------------------------------------ */
  const WATCH_STORAGE_KEY = "gir_watchlist";

  function watchKey(item) {
    const raw = String(item.klineId || item.id || item.code || "").trim();
    if (!raw) return "";
    if (/^(?:stk|etf|idx|cmd|rate|fx|crypto)_/i.test(raw)) return raw;
    if (/^(a-share|hk-stock|us-stock):/i.test(raw)) return "stk_" + raw.split(":")[1];
    if (item.kind === "stock" || item.kind === "etf") {
      return (item.kind === "stock" ? "stk_" : "etf_") + (item.code || raw);
    }
    return raw;
  }

  function uniqueWatchItems(list) {
    const byKey = new Map();
    list.forEach(function (item) {
      if (!item || typeof item !== "object") return;
      const key = watchKey(item);
      if (key && !byKey.has(key)) byKey.set(key, Object.assign({}, item, {klineId: key}));
    });
    return Array.from(byKey.values());
  }

  function readWatchlistRaw() {
    try {
      const raw = localStorage.getItem(WATCH_STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return uniqueWatchItems(parsed);
      }
    } catch (_) {}
    return [];
  }

  function writeWatchlistRaw(list) {
    const items = uniqueWatchItems(list);
    try {
      const saved = localStorage.getItem(WATCH_STORAGE_KEY);
      if (saved && !Array.isArray(JSON.parse(saved))) throw new Error("Invalid saved list");
      const data = JSON.stringify(items);
      localStorage.setItem(WATCH_STORAGE_KEY, data);
      if (localStorage.getItem(WATCH_STORAGE_KEY) !== data) throw new Error("Write not verified");
    } catch (_) {
      window.alert("自选保存失败。请检查浏览器存储权限、空间或原有清单格式。");
      return false;
    }
    window.dispatchEvent(new CustomEvent("gir:watchlist-change", { detail: { items: items } }));
    return true;
  }

  function mergeWatchItems(rows) {
    const incoming = [];
    if (!Array.isArray(rows)) throw new Error("Invalid backup");
    for (const row of rows) {
      if (!row || typeof row !== "object" || Array.isArray(row) ||
          !["stock", "etf", "index"].includes(row.kind) ||
          ["id", "code", "klineId", "name"].some(k => row[k] != null && typeof row[k] !== "string")) {
        throw new Error("Invalid item");
      }
      const key = watchKey(row);
      if (!/^[a-z]+_[a-z0-9._-]+$/i.test(key) || /^crypto_/i.test(key)) throw new Error("Invalid key");
      const known = (window.GIRWatchCatalog || {})[key];
      if (known && known.kind !== row.kind) throw new Error("Mismatched item");
      incoming.push({ kind: row.kind, id: row.id || key, klineId: key,
        code: row.code || "", name: row.name || row.code || key });
    }
    const old = readWatchlistRaw();
    const merged = uniqueWatchItems(old.concat(incoming));
    const count = merged.length - old.length;
    if (!count) { window.alert("没有需要新增的自选。"); return 0; }
    if (!window.confirm("新增 " + count + " 项自选，保留原有 " + old.length + " 项。确认合并？")) return 0;
    return writeWatchlistRaw(merged) ? count : 0;
  }

  const WatchlistStore = {
    getAll: function () {
      return readWatchlistRaw();
    },
    has: function (idOrKline) {
      const key = String(idOrKline || "").trim();
      if (!key) return false;
      return readWatchlistRaw().some(function (x) {
        return x.klineId === key;
      });
    },
    toggle: function (entry) {
      if (!entry || (!entry.id && !entry.code && !entry.klineId)) return false;
      const list = readWatchlistRaw();
      const targetId = String(entry.id || entry.klineId || entry.code).trim();
      const targetKline = watchKey(entry);
      const idx = list.findIndex(function (x) {
        return x.klineId === targetKline;
      });
      let added = false;
      if (idx >= 0) {
        list.splice(idx, 1);
      } else {
        list.push({
          kind: String(entry.kind || "stock"),
          id: targetId,
          klineId: targetKline || targetId,
          code: String(entry.code || "").trim(),
          name: String(entry.name || entry.code || targetId).trim(),
        });
        added = true;
      }
      return writeWatchlistRaw(list) && added;
    },
    clear: function () {
      writeWatchlistRaw([]);
    },
    encodeShareHash: function () {
      const items = readWatchlistRaw();
      const packed = items.map(x => [x.kind, x.klineId, x.code || ""].join(":")).join(",");
      return packed ? "#wl=" + encodeURIComponent(packed) : "";
    },
    importFromHash: function (hashStr) {
      const part = String(hashStr || "").match(/(?:^#|&)wl=([^&]*)/);
      if (!part) return 0;
      try {
        const rows = decodeURIComponent(part[1]).split(",").map(function (token) {
          const fields = token.split(":");
          if (fields.length !== 3) throw new Error("Invalid link");
          const [kind, id, code] = fields;
          return {kind, id, code};
        });
        return mergeWatchItems(rows);
      } catch (_) {
        window.alert("自选链接格式有误，原清单保持不变。");
        return 0;
      }
    },
    runXRay: function (items) {
      const list = Array.isArray(items) ? items : readWatchlistRaw();
      const notes = [];
      if (!list.length) return notes;
      const goldLocked = document.body.getAttribute("data-gold-red-light") === "1";
      const metadata = window.GIRWatchCatalog || {};
      const aiCodes = new Set(["NVDA", "TSM", "AVGO", "AMD", "MSFT", "META", "GOOGL", "SMH", "SOXX", "588000", "688981", "688256", "002371", "300308"]);
      let usEstateCount = 0;
      let unknownDomicile = 0;
      let aiCount = 0;
      let goldCount = 0;
      let investable = 0;
      let stockCount = 0;
      let missing = 0;
      uniqueWatchItems(list).forEach(function (w) {
        const row = metadata[watchKey(w)];
        if (!row) { missing++; return; }
        if (row.gold) goldCount++;
        if (row.kind !== "stock" && row.kind !== "etf") return;
        investable++;
        if (row.kind === "stock") stockCount++;
        if (aiCodes.has(String(w.code).toUpperCase())) aiCount++;
        if (row.domicile === "US") usEstateCount++;
        else if (row.us_listing && !row.domicile) unknownDomicile++;
      });
      if (missing) notes.push("有 " + missing + " 项尚未匹配本期目录，相关风险待核。");
      if (stockCount && investable < 13) {
        notes.push("集中度情景：若等权分配给自选中的 " + investable + " 只股票和基金，每只股票约占 " +
          (100 / investable).toFixed(1) + "%。实际持仓权重取决于投入金额。");
      }
      if (aiCount >= 3) {
        notes.push("⚠️ 科技/算力共振预警：自选含 " + aiCount + " 只 AI/半导体高弹性标的，留意主题总暴露不超组合 20% 红线。");
      }
      const gd = evaluateGoldPolicyDecision();
      if (goldCount > 0 && (gd.rightLocked || gd.expired)) {
        if (gd.expired) {
          notes.push(goldHistoryNote);
        } else if (gd.leftAllowed) {
          const owned = gd.leftCodes.filter(code => list.some(w => watchKey(w) === "etf_" + code));
          notes.push(
            "本刊左侧实物底仓仅限 " + gd.leftCodes.join("/") + "，合计上限 " + gd.leftCapPct.toFixed(2) +
            "%，已有持仓计入上限。" + (owned.length ? "自选中适用 " + owned.join("/") + "。" : "自选中没有符合条件的品种。") +
            "右侧追涨、杠杆与金矿新增均为 0 元。"
          );
        } else {
          notes.push("本期黄金全线暂停新增（0 元），右侧追涨、杠杆与金矿均锁 0%。");
        }
      }
      if (usEstateCount > 0) {
        notes.push("有 " + usEstateCount + " 项目录标注为美国设立。请按证券法律结构、身份和死亡时资产核对遗产申报条件。");
      }
      if (unknownDomicile) notes.push("有 " + unknownDomicile + " 项在美国上市，注册地或资产所在地仍须核对。");
      if (!notes.length) notes.push(investable ? "自选体检基于目录信息，实际集中度需结合持仓金额。" :
        "当前清单为观察指标，不计入持仓集中度。");
      return notes;
    },
    syncButtons: function () {
      const list = readWatchlistRaw();
      const set = new Set(list.map(watchKey));
      document.querySelectorAll("[data-watch-toggle]").forEach(function (btn) {
        const key = watchKey({id: btn.dataset.watchId, kind: btn.dataset.watchKind,
          klineId: btn.dataset.watchKline, code: btn.dataset.watchCode});
        const on = set.has(key);
        btn.classList.toggle("active", on);
        btn.setAttribute("aria-pressed", on ? "true" : "false");
        btn.textContent = on ? "★" : "☆";
      });
      document.querySelectorAll("[data-watch-count]").forEach(function (el) {
        el.textContent = list.length > 0 ? " (" + list.length + ")" : "";
      });
    },
  };

  window.GIRWatchlist = WatchlistStore;

  document.addEventListener("click", function (e) {
    const btn = e.target.closest("[data-watch-toggle]");
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    WatchlistStore.toggle({
      kind: btn.getAttribute("data-watch-kind") || "stock",
      id: btn.getAttribute("data-watch-id") || "",
      klineId: btn.getAttribute("data-watch-kline") || "",
      code: btn.getAttribute("data-watch-code") || "",
      name: btn.getAttribute("data-watch-name") || "",
    });
  });

  let watchManifestData = null;
  let watchManifestPromise = null;

  function lookupWatchQuote(w) {
    if (!watchManifestData || !w) return null;
    const candidates = [
      w.klineId,
      w.id,
      w.code,
      w.kind === "etf" && w.code ? "etf_" + w.code : "",
      w.kind === "stock" && w.code ? "stk_" + w.code : "",
    ];
    for (let i = 0; i < candidates.length; i++) {
      const cand = String(candidates[i] || "").trim();
      if (!cand) continue;
      if (window.GIRKline && typeof window.GIRKline.resolveCatalogItem === "function") {
        const hit = window.GIRKline.resolveCatalogItem(watchManifestData, cand);
        if (hit) return hit;
      } else if (watchManifestData._byId && watchManifestData._byId.has(cand)) {
        return watchManifestData._byId.get(cand);
      } else if (watchManifestData._byCode && watchManifestData._byCode.has(cand.toUpperCase())) {
        return watchManifestData._byCode.get(cand.toUpperCase());
      }
    }
    return null;
  }

  function fmtWatchQuotePrice(item) {
    if (!item || !isFiniteNum(item.latest_close)) return "";
    if (window.GIRKline && typeof window.GIRKline.fmtPrice === "function") {
      return window.GIRKline.fmtPrice(item.latest_close, item.unit);
    }
    const abs = Math.abs(item.latest_close);
    const dp = abs < 2 ? 4 : abs < 20 ? 3 : abs > 100000 ? 1 : 2;
    return item.latest_close.toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp });
  }

  function renderWatchQuoteChange(item, cls) {
    if (!item || !isFiniteNum(item.latest_close)) return "";
    let val = null;
    let txt = "";
    if (window.GIRKline && typeof window.GIRKline.catalogQuoteChange === "function") {
      const move = window.GIRKline.catalogQuoteChange(item);
      val = move.value;
      txt = move.text;
    } else if (isFiniteNum(item.change_pct)) {
      val = item.change_pct;
      txt = (val >= 0 ? "+" : "") + val.toFixed(2) + "%";
    }
    if (val == null) return "";
    return ' <span class="' + cls + (val >= 0 ? ' chg-up' : ' chg-dn') + '">' + escHtml(txt) + "</span>";
  }

  function ensureWatchManifest() {
    if (watchManifestData || watchManifestPromise) return;
    const bp = document.body.getAttribute("data-base-prefix") || "";
    watchManifestPromise = fetchSiteManifest(bp).then(function (manifest) {
      watchManifestPromise = null;
      if (!manifest) return;
      watchManifestData = manifest;
      renderHomeWatchlistBar();
      if (watchDrawer && !watchDrawer.hidden) {
        renderWatchDrawerBody();
      }
    });
  }

  function renderHomeWatchlistBar() {
    const bar = document.getElementById("home-watchlist-bar");
    const listWrap = document.getElementById("home-watchlist-items");
    const cntEl = document.getElementById("home-watchlist-cnt");
    if (!bar || !listWrap) return;
    const items = WatchlistStore.getAll();
    if (items.length === 0) {
      bar.hidden = true;
      return;
    }
    ensureWatchManifest();
    let idxMap = {};
    const idxEl = document.getElementById("home-watch-index");
    if (idxEl) {
      try {
        const parsed = JSON.parse(idxEl.textContent || "{}");
        if (parsed && typeof parsed === "object") idxMap = parsed;
      } catch (_) {}
    }
    bar.hidden = false;
    if (cntEl) cntEl.textContent = String(items.length);
    let pillsHtml = items
      .slice(0, 12)
      .map(function (w) {
        const meta = idxMap[w.id] || idxMap[w.code] || null;
        const quote = lookupWatchQuote(w);
        const name = (meta && meta.name) || (quote && quote.name) || w.name || w.code || w.id;
        const code = window.GIRWatchCatalog?.[watchKey(w)]?.listing_code || (meta && meta.code) || (quote && quote.code) || w.code || "";
        const chartPrice = fmtWatchQuotePrice(quote);
        const fallbackPrice = w.kind === "stock" && meta && meta.price;
        const price = chartPrice || fallbackPrice || "报价待核";
        const attribution = chartPrice && window.GIRKline
          ? window.GIRKline.catalogQuoteAttribution(quote)
          : fallbackPrice ? [meta.price_date || "行情日待核", "个股档案参考"].join(" · ") : "";
        const role = (meta && meta.role) || "";
        const kHref = "charts.html#sym=" + encodeURIComponent(w.klineId || w.id);
        const detailHref = w.kind === "etf"
          ? "etfs.html#q=" + encodeURIComponent(code || name)
          : w.kind === "stock"
          ? "screener.html#q=" + encodeURIComponent(code || name)
          : kHref;
        return (
          '<div class="watch-pill">' +
          '<a class="watch-pill-main" href="' + escHtml(detailHref) + '">' +
          "<strong>" + escHtml(name) + "</strong>" +
          (code ? ' <span class="code-tag">' + escHtml(code) + "</span>" : "") +
          ' <span class="watch-pill-meta">' + escHtml(price) + "</span>" +
          renderWatchQuoteChange(quote, "watch-pill-chg") +
          (attribution ? ' <span class="watch-pill-meta">' + escHtml(attribution) + "</span>" : "") +
          (role ? ' <span class="watch-pill-role">' + escHtml(role) + "</span>" : "") +
          "</a>" +
          '<a class="kline-quick-btn" href="' + escHtml(kHref) + '" title="查看交互 K 线">📈</a>' +
          '<button type="button" class="star-btn active" data-watch-toggle="1" data-watch-kind="' + escHtml(w.kind) +
          '" data-watch-id="' + escHtml(w.id) + '" data-watch-kline="' + escHtml(w.klineId) +
          '" data-watch-code="' + escHtml(code) + '" data-watch-name="' + escHtml(name) + '" aria-label="移出自选">★</button>' +
          "</div>"
        );
      })
      .join("");
    if (items.length > 12) {
      pillsHtml +=
        '<button type="button" class="watch-pill watch-pill-more" data-action="open-watch-drawer">+' +
        (items.length - 12) +
        " 查看全部</button>";
    }
    listWrap.innerHTML = pillsHtml;
  }

  function syncHeaderWatchCount() {
    const cnt = WatchlistStore.getAll().length;
    const badge = document.getElementById("hdr-watch-cnt");
    if (badge) {
      badge.textContent = String(cnt);
    }
    const openBtn = document.getElementById("watch-drawer-open");
    if (openBtn) {
      openBtn.classList.toggle("has-items", cnt > 0);
      openBtn.setAttribute("aria-label", cnt > 0 ? "打开我的自选（" + cnt + " 项）" : "打开我的自选");
    }
  }

  /* Global Right Slide-Over Watchlist Drawer (#watch-drawer) */
  const watchDrawer = document.getElementById("watch-drawer");
  const watchDrawerOpenBtn = document.getElementById("watch-drawer-open");
  const watchDrawerBody = document.getElementById("watch-drawer-body");
  let watchDrawerTab = "holdings";
  let watchRiskCacheKey = "";
  let watchRiskCacheData = null;
  let watchRiskLoadingKey = "";

  function renderWatchRiskMetricsHtml(metrics) {
    if (!metrics) {
      return '<div class="wxray-note">正在按需读取本地静态 K 线分片测算相关性与 150 日回撤…</div>';
    }
    if (metrics.status === "unavailable") {
      return '<div class="wxray-note">' + escHtml(metrics.message || "暂缺重叠历史 K 线分片，已降级跳过相关性与回撤测算。") + "</div>";
    }
    const ddKpi = isFiniteNum(metrics.maxDrawdownPct)
      ? metrics.maxDrawdownPct.toFixed(2) + "%"
      : "—";
    const curDdKpi = isFiniteNum(metrics.currentDrawdownPct)
      ? metrics.currentDrawdownPct.toFixed(2) + "%"
      : "—";
    const volKpi = isFiniteNum(metrics.annualizedVolPct)
      ? metrics.annualizedVolPct.toFixed(1) + "%"
      : "—";
    const spanTxt = metrics.sampleDays ? "近 " + metrics.sampleDays + " 个交易日（含 " + metrics.coveredCount + " 项标的）" : "";
    const peakTxt = metrics.peakDate && metrics.troughDate
      ? "最大回撤区间：" + metrics.peakDate + " → " + metrics.troughDate
      : "";
    const highPairs = Array.isArray(metrics.highCorrPairs) ? metrics.highCorrPairs : [];
    const corrHtml = highPairs.length
      ? '<div class="wxray-flags" style="margin-top:8px;">' +
        highPairs.slice(0, 6).map(function (p) {
          return (
            '<div class="wxray-flag wxray-flag-warn">' +
            "<strong>⚠️ 高度相关伪分散（ρ = " + (p.corr >= 0 ? "+" : "") + p.corr.toFixed(2) + "）：</strong>" +
            escHtml(p.nameA) + " × " + escHtml(p.nameB) + "（重叠 " + p.overlapDays + " 日，相关性 ≥ 0.75，易同涨同跌）" +
            "</div>"
          );
        }).join("") +
        "</div>"
      : '<div class="wxray-flags" style="margin-top:8px;"><div class="wxray-flag wxray-flag-ok">' +
        "<strong>✅ 两两相关性分散度良好：</strong>已覆盖标的中未检出 ρ ≥ 0.75 的高度同频伪分散组合。" +
        "</div></div>";
    return (
      '<div class="wxray-drag-grid">' +
      '<div class="wxray-drag-kpi"><div class="wxray-drag-lbl">近150日等权最大回撤</div><div class="wxray-drag-val">' + escHtml(ddKpi) + "</div></div>" +
      '<div class="wxray-drag-kpi"><div class="wxray-drag-lbl">当前水下回撤</div><div class="wxray-drag-val">' + escHtml(curDdKpi) + "</div></div>" +
      '<div class="wxray-drag-kpi"><div class="wxray-drag-lbl">等权年化波动率</div><div class="wxray-drag-val">' + escHtml(volKpi) + "</div></div>" +
      "</div>" +
      corrHtml +
      '<p class="wxray-note">' + escHtml([spanTxt, peakTxt, "全部在本地静态分片计算，零数据上传。"].filter(Boolean).join(" · ")) + "</p>"
    );
  }

  function ensureWatchRiskMetrics(items) {
    const riskSlot = watchDrawerBody && watchDrawerBody.querySelector("[data-watch-risk-metrics]");
    if (!riskSlot) return;
    const investableItems = uniqueWatchItems(items).filter(function (w) {
      const key = watchKey(w);
      if (/^(?:idx|cmd|rate|fx|crypto)_/i.test(key)) return false;
      const row = (window.GIRWatchCatalog && window.GIRWatchCatalog[key]) || null;
      const k = String((row && row.kind) || w.kind || "").toLowerCase();
      return !k || k === "stock" || k === "etf";
    }).slice(0, 15);
    const sig = investableItems.map(watchKey).sort().join("|");
    if (!sig) {
      riskSlot.innerHTML = renderWatchRiskMetricsHtml({
        status: "unavailable",
        message: "当前清单仅含观察基准，暂无可交易标的用于测算组合相关性与回撤。",
      });
      return;
    }
    if (watchRiskCacheKey === sig && watchRiskCacheData) {
      riskSlot.innerHTML = renderWatchRiskMetricsHtml(watchRiskCacheData);
      return;
    }
    if (watchRiskLoadingKey === sig) return;
    watchRiskLoadingKey = sig;
    riskSlot.innerHTML = renderWatchRiskMetricsHtml(null);
    const basePrefix = document.body.getAttribute("data-base-prefix") || "";
    const calcFn =
      (window.GIRWatchlistXRay && window.GIRWatchlistXRay.computePortfolioCorrelationAndDrawdown) ||
      (window.GIRCalculators && window.GIRCalculators.computePortfolioCorrelationAndDrawdown);
    if (typeof calcFn !== "function") {
      watchRiskLoadingKey = "";
      riskSlot.innerHTML = renderWatchRiskMetricsHtml({ status: "unavailable" });
      return;
    }
    ensureKlineScript(basePrefix).then(function (api) {
      if (!api || typeof api.loadSeries !== "function") {
        return null;
      }
      return Promise.all(investableItems.map(function (w) {
        const key = watchKey(w);
        return api.loadSeries(key, basePrefix).then(function (res) {
          if (!res || res.status !== "ok" || !Array.isArray(res.bars) || res.bars.length < 5) return null;
          const nm = cleanEtfDisplayText((res.meta && res.meta.name) || w.name || w.code || key);
          return { id: key, name: nm, code: w.code || (res.meta && res.meta.code) || "", bars: res.bars };
        }).catch(function () { return null; });
      }));
    }).then(function (loaded) {
      if (watchRiskLoadingKey !== sig) return;
      watchRiskLoadingKey = "";
      const validSeries = Array.isArray(loaded) ? loaded.filter(Boolean) : [];
      const result = validSeries.length
        ? calcFn(validSeries, { lookbackDays: 150, corrThreshold: 0.75, minOverlapDays: 20 })
        : { status: "unavailable", message: "未加载到可用静态 K 线分片，相关性与回撤测算已安全降级。" };
      watchRiskCacheKey = sig;
      watchRiskCacheData = result;
      const curSlot = watchDrawerBody && watchDrawerBody.querySelector("[data-watch-risk-metrics]");
      if (curSlot) curSlot.innerHTML = renderWatchRiskMetricsHtml(result);
    }).catch(function () {
      if (watchRiskLoadingKey === sig) watchRiskLoadingKey = "";
      const curSlot = watchDrawerBody && watchDrawerBody.querySelector("[data-watch-risk-metrics]");
      if (curSlot) curSlot.innerHTML = renderWatchRiskMetricsHtml({ status: "unavailable" });
    });
  }

  function renderWatchDrawerBody() {
    if (!watchDrawerBody) return;
    const items = WatchlistStore.getAll();
    const basePrefix = document.body.getAttribute("data-base-prefix") || "";
    if (items.length === 0) {
      watchDrawerBody.innerHTML =
        '<div class="empty-state watch-drawer-empty" style="padding:28px 16px;">' +
        '<div class="empty-title">☆ 自选清单暂无标的</div>' +
        '<button type="button" class="btn btn-sm" data-watch-import="1">导入 JSON 或自选链接</button>' +
        '<div class="empty-sub">在 231 股池、ETF 雷达或全屏 K 线终端点击任意标的旁的 <strong>☆</strong> 即可加入自选，跨页面自动同步（仅保存在本机浏览器）。</div>' +
        '<div style="display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin-top:12px;">' +
        '<a class="btn btn-sm" href="' + escHtml(basePrefix + "screener.html") + '">浏览 231 股池 →</a>' +
        '<a class="btn btn-sm" href="' + escHtml(basePrefix + "etfs.html") + '">浏览 ETF 雷达 →</a>' +
        '<a class="btn btn-sm" href="' + escHtml(basePrefix + "charts.html") + '">K 线终端 →</a>' +
        "</div>" +
        "</div>";
      return;
    }
    ensureWatchManifest();

    const rowsHtml = items
      .map(function (w) {
        const quote = lookupWatchQuote(w);
        const name = cleanEtfDisplayText((quote && quote.name) || w.name || w.code || w.id);
        const code = window.GIRWatchCatalog?.[watchKey(w)]?.listing_code || (quote && quote.code) || w.code || "";
        const chartPrice = fmtWatchQuotePrice(quote);
        const quoteLineHtml = chartPrice
          ? '<span class="watch-drawer-quote" style="display:inline-flex;align-items:center;gap:5px;font-size:12.5px;font-variant-numeric:tabular-nums;">' +
            '<strong>' + escHtml(chartPrice) + "</strong>" +
            renderWatchQuoteChange(quote, "watch-drawer-chg") + "</span>" +
            (window.GIRKline ? ' <span class="sec-sub">' + escHtml(window.GIRKline.catalogQuoteAttribution(quote)) + "</span>" : "")
          : ' <span class="sec-sub">报价待核</span>';
        const kHref = basePrefix + "charts.html#sym=" + encodeURIComponent(w.klineId || w.id);
        const isEtf = w.kind === "etf";
        const isStock = w.kind === "stock";
        const detailHref = isEtf
          ? basePrefix + "etfs.html#q=" + encodeURIComponent(code || name)
          : isStock
          ? basePrefix + "screener.html#q=" + encodeURIComponent(code || name)
          : "";
        const detailLbl = isEtf ? "ETF 详情" : isStock ? "7 维档案" : "";
        const kindLbl = isEtf ? "ETF" : isStock ? "个股" : "基准";
        return (
          '<div class="watch-drawer-item" style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-warm);">' +
          '<div style="min-width:0;display:flex;flex-direction:column;gap:5px;">' +
          '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;font-size:13.5px;color:var(--ink);">' +
          '<span class="etf-chan-tag">' + escHtml(kindLbl) + "</span>" +
          "<strong>" + escHtml(name) + "</strong>" +
          (code ? '<span class="code-tag">' + escHtml(code) + "</span>" : "") +
          quoteLineHtml +
          "</div>" +
          '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:8px;font-size:12px;">' +
          '<a class="kline-quick-btn" href="' + escHtml(kHref) + '">📈 K线</a>' +
          (detailHref
            ? '<a href="' + escHtml(detailHref) + '" style="font-weight:700;">' + escHtml(detailLbl) + " →</a>"
            : "") +
          "</div>" +
          "</div>" +
          '<button type="button" class="ctrl-btn watch-drawer-remove" data-watch-remove="1" ' +
          'data-watch-kind="' + escHtml(w.kind) + '" data-watch-id="' + escHtml(w.id) + '" ' +
          'data-watch-kline="' + escHtml(w.klineId) + '" data-watch-code="' + escHtml(code) + '" ' +
          'data-watch-name="' + escHtml(name) + '" aria-label="从自选移除 ' + escHtml(name) + '">移除</button>' +
          "</div>"
        );
      })
      .join("");

    const gd = evaluateGoldPolicyDecision();
    const xrayNotes = WatchlistStore.runXRay(items);
    const xrayApi = (window.GIRWatchlistXRay && window.GIRWatchlistXRay.computeWatchlistXRay) ||
      (window.GIRCalculators && window.GIRCalculators.computeWatchlistXRay) || null;
    let xrayRichHtml = "";
    let alertBadgeCount = 0;
    if (typeof xrayApi === "function") {
      const xr = xrayApi(items, window.GIRWatchCatalog || {}, {
        goldRedLight: gd.rightLocked,
        goldExpired: gd.expired,
        goldPolicy: Object.assign({}, editionGold, {
          hard_halted: gd.hardHalted || gd.expired,
          right_locked: gd.rightLocked,
          left_cap_pct: gd.leftCapPct,
          left_codes: gd.leftCodes,
        }),
      });
      alertBadgeCount = (xr.complianceFlags || []).filter(function (f) {
        return f && (f.severity === "stop" || f.severity === "warn");
      }).length;
      const renderBars = function (rows) {
        if (!rows || !rows.length) return '<p class="wxray-note">暂无可穿透持仓项</p>';
        return '<div class="wxray-bars">' + rows.map(function (r) {
          const pct = Math.max(0, Math.min(100, Number(r.weightPct) || 0));
          return (
            '<div class="wxray-bar-row">' +
            '<span class="wxray-bar-lbl">' + escHtml(r.label) + "</span>" +
            '<span class="wxray-bar-track" aria-hidden="true"><span class="wxray-bar-fill" style="width:' + pct.toFixed(1) + '%;"></span></span>' +
            '<span class="wxray-bar-val">' + pct.toFixed(1) + "%（" + r.count + "项）</span>" +
            "</div>"
          );
        }).join("") + "</div>";
      };
      const flagsHtml = (xr.complianceFlags || []).length
        ? '<div class="wxray-flags">' + xr.complianceFlags.map(function (fl) {
            const cls = fl.severity === "stop" ? "wxray-flag-stop" : (fl.severity === "warn" ? "wxray-flag-warn" : "wxray-flag-ok");
            return '<div class="wxray-flag ' + cls + '"><strong>' + escHtml(fl.title) + "：</strong>" + escHtml(fl.detail) + "</div>";
          }).join("") + "</div>"
        : '<div class="wxray-flags"><div class="wxray-flag wxray-flag-ok"><strong>合规初筛通过：</strong>未检出涉币、高溢价或拟退市风险标的。</div></div>';
      const drag = xr.feeAndTaxDrag || {};
      const dragHtml =
        '<div class="wxray-drag-grid">' +
        '<div class="wxray-drag-kpi"><div class="wxray-drag-lbl">加权年费率 (TER)</div><div class="wxray-drag-val">' + (Number(xr.weightedTerPct) || 0).toFixed(2) + "%</div></div>" +
        '<div class="wxray-drag-kpi"><div class="wxray-drag-lbl">估算年税负拖累</div><div class="wxray-drag-val">' + (Number(drag.weightedTaxDragPct) || 0).toFixed(2) + "%</div></div>" +
        '<div class="wxray-drag-kpi"><div class="wxray-drag-lbl">10年费税复利拖累(每10万)</div><div class="wxray-drag-val">' + Math.round(Number(drag.compoundDragRmb) || 0).toLocaleString("zh-CN") + " 元</div></div>" +
        "</div>";
      const bmNoteHtml = xr.benchmarkCount > 0
        ? '<p class="wxray-note">已自动排除 ' + xr.benchmarkCount + ' 项不可直接交易的指数/大宗/利率基准，仅对可交易持仓测算权重与费税。</p>'
        : "";
      xrayRichHtml =
        '<div class="wxray-panel">' +
        bmNoteHtml +
        '<div class="wxray-section"><div class="wxray-sec-title">区域集中度分布</div>' + renderBars(xr.regionBreakdown) + "</div>" +
        '<div class="wxray-section"><div class="wxray-sec-title">底层穿透币种暴露</div>' + renderBars(xr.currencyExposure) + "</div>" +
        '<div class="wxray-section"><div class="wxray-sec-title">合规与风控红线核验</div>' + flagsHtml + "</div>" +
        '<div class="wxray-section"><div class="wxray-sec-title">本地相关性预警（ρ ≥ 0.75）与近 150 日等权回撤</div><div data-watch-risk-metrics="1"></div></div>' +
        '<div class="wxray-section"><div class="wxray-sec-title">10 年费率与税负复利拖累模拟（按年化 6% / 10 万元等权测算）</div>' + dragHtml +
        '<p class="wxray-note">全部计算均在本机浏览器离线完成，不向任何服务器上传自选数据。</p></div>' +
        "</div>";
    }

    const xrayHtml =
      '<div class="watch-xray-box"><div class="watch-xray-title">🩺 本地持仓组合体检（纯本地零上传）</div>' +
      (xrayNotes.length
        ? '<ul class="watch-xray-list">' +
          xrayNotes.map(function (n) { return "<li>" + escHtml(n) + "</li>"; }).join("") +
          "</ul>"
        : "") +
      xrayRichHtml +
      "</div>";

    const isXray = watchDrawerTab === "xray";
    const riskBadgeHtml = alertBadgeCount > 0
      ? ' <span class="watch-tab-badge" style="display:inline-flex;align-items:center;justify-content:center;min-width:18px;height:18px;padding:0 5px;border-radius:999px;font-size:12px;font-weight:800;margin-left:4px;' +
        (isXray ? "border:1px solid currentColor;color:currentColor;background:transparent;" : "background:var(--stance-stop-bg);color:var(--stance-stop-ink);") +
        '">' + alertBadgeCount + "</span>"
      : "";

    watchDrawerBody.innerHTML =
      '<div class="watch-drawer-meta" style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:12.5px;color:var(--ink-3);padding-bottom:6px;border-bottom:1px solid var(--border);">' +
      '<span>已收藏 <strong style="color:var(--ink);">' + items.length + "</strong> 项标的</span>" +
      '<a href="' + escHtml(basePrefix + "charts.html#group=watchlist") + '" style="font-weight:700;">在 K 线终端全屏查看 →</a>' +
      "</div>" +
      '<div class="watch-tabs" role="tablist" aria-label="自选抽屉视图切换">' +
      '<button type="button" role="tab" class="watch-tab-btn' + (!isXray ? " active" : "") + '" data-watch-tab="holdings" aria-selected="' + (!isXray ? "true" : "false") + '">持仓清单（' + items.length + "）</button>" +
      '<button type="button" role="tab" class="watch-tab-btn' + (isXray ? " active" : "") + '" data-watch-tab="xray" aria-selected="' + (isXray ? "true" : "false") + '">组合 X-Ray' + riskBadgeHtml + "</button>" +
      "</div>" +
      '<div class="watch-tab-panel" data-watch-panel="holdings" role="tabpanel"' + (isXray ? " hidden" : "") + ">" +
      '<div class="watch-drawer-list" style="display:flex;flex-direction:column;gap:8px;">' + rowsHtml + "</div>" +
      '<div class="watch-drawer-tools" style="margin-top:10px;">' +
      '<button type="button" class="btn btn-sm" data-watch-share="1">🔗 复制跨设备 #wl= 链接</button>' +
      '<button type="button" class="btn btn-sm" data-watch-export="1">📤 导出 JSON</button>' +
      '<button type="button" class="btn btn-sm" data-watch-import="1">📥 导入 JSON</button>' +
      "</div>" +
      '<div class="watch-drawer-foot" style="display:flex;justify-content:flex-end;padding-top:8px;margin-top:8px;border-top:1px solid var(--border);">' +
      '<button type="button" class="btn btn-sm" data-watch-clear-all="1">清空全部自选</button>' +
      "</div>" +
      "</div>" +
      '<div class="watch-tab-panel" data-watch-panel="xray" role="tabpanel"' + (!isXray ? " hidden" : "") + ">" +
      xrayHtml +
      "</div>";

    if (isXray) {
      ensureWatchRiskMetrics(items);
    }
  }

  function openWatchDrawer() {
    if (!watchDrawer) return;
    closeAllNavDropdowns(null);
    closeTermPopover(false);
    watchDrawerTab = "holdings";
    renderWatchDrawerBody();
    watchDrawer.hidden = false;
    void watchDrawer.offsetWidth;
    showDialog(watchDrawer, watchDrawer.querySelector("[data-action='close-watch-drawer']"));
    if (watchDrawerOpenBtn) watchDrawerOpenBtn.setAttribute("aria-expanded", "true");
  }

  function closeWatchDrawer() {
    if (!watchDrawer) return;
    watchDrawer.hidden = true;
    hideDialog(watchDrawer);
    if (watchDrawerOpenBtn) watchDrawerOpenBtn.setAttribute("aria-expanded", "false");
  }

  if (watchDrawerOpenBtn && watchDrawer) {
    watchDrawerOpenBtn.addEventListener("click", function () {
      if (watchDrawer.hidden) openWatchDrawer();
      else closeWatchDrawer();
    });
  }
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-action='open-watch-drawer']")) {
      e.preventDefault();
      openWatchDrawer();
    }
  });
  if (watchDrawer) {
    document.querySelectorAll("[data-action='close-watch-drawer']").forEach(function (b) {
      b.addEventListener("click", closeWatchDrawer);
    });
    watchDrawer.addEventListener("click", function (e) {
      if (e.target === watchDrawer || e.target.classList.contains("watch-drawer-backdrop")) {
        closeWatchDrawer();
        return;
      }
      if (e.target.closest("a[href]")) {
        closeWatchDrawer();
        return;
      }
      const tabBtn = e.target.closest("[data-watch-tab]");
      if (tabBtn) {
        e.preventDefault();
        const nextTab = tabBtn.getAttribute("data-watch-tab") === "xray" ? "xray" : "holdings";
        if (watchDrawerTab !== nextTab) {
          watchDrawerTab = nextTab;
          renderWatchDrawerBody();
        }
        return;
      }
      const rmBtn = e.target.closest("[data-watch-remove]");
      if (rmBtn) {
        e.preventDefault();
        WatchlistStore.toggle({
          kind: rmBtn.getAttribute("data-watch-kind") || "stock",
          id: rmBtn.getAttribute("data-watch-id") || "",
          klineId: rmBtn.getAttribute("data-watch-kline") || "",
          code: rmBtn.getAttribute("data-watch-code") || "",
          name: rmBtn.getAttribute("data-watch-name") || "",
        });
        return;
      }
      const shareBtn = e.target.closest("[data-watch-share]");
      if (shareBtn) {
        e.preventDefault();
        const hash = WatchlistStore.encodeShareHash();
        const url = window.location.origin + window.location.pathname + hash;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(url).then(
            function () { shareBtn.textContent = "已复制 #wl= 链接 ✓"; },
            function () { window.prompt("复制以下跨设备自选链接：", url); }
          );
        } else {
          window.prompt("复制以下跨设备自选链接：", url);
        }
        return;
      }
      if (e.target.closest("[data-watch-export]")) {
        e.preventDefault();
        const blob = new Blob([JSON.stringify(WatchlistStore.getAll(), null, 2)], { type: "application/json" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "gir-watchlist.json";
        a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
        return;
      }
      if (e.target.closest("[data-watch-import]")) {
        e.preventDefault();
        const raw = window.prompt("请粘贴之前导出的 JSON 自选数组，或 #wl=... 链接：");
        if (!raw) return;
        if (/^(?:https?:[^#]+)?#(?:[^#]*&)?wl=/.test(raw.trim())) {
          WatchlistStore.importFromHash(raw.slice(raw.indexOf("#")));
        } else {
          try { mergeWatchItems(JSON.parse(raw)); }
          catch (_) { window.alert("备份格式有误，原清单保持不变。"); }
        }
        return;
      }
      if (e.target.closest("[data-watch-clear-all]")) {
        e.preventDefault();
        if (window.confirm("清空全部自选？此操作无法撤销。")) WatchlistStore.clear();
      }
    });
  }

  function consumeWatchLink() {
    const fragment = window.location.hash;
    if (!/(?:^#|&)wl=/.test(fragment)) return;
    const rest = fragment.slice(1).split("&").filter(s => !s.startsWith("wl=")).join("&");
    history.replaceState(history.state, "", location.pathname + location.search + (rest ? "#" + rest : ""));
    WatchlistStore.importFromHash(fragment);
  }
  window.addEventListener("hashchange", consumeWatchLink);
  window.addEventListener("gir-gold-expired", () => {
    if (watchDrawer && !watchDrawer.hidden) renderWatchDrawerBody();
  });

  window.addEventListener("gir:watchlist-change", function () {
    WatchlistStore.syncButtons();
    syncHeaderWatchCount();
    renderHomeWatchlistBar();
    if (watchDrawer && !watchDrawer.hidden) {
      renderWatchDrawerBody();
    }
  });
  window.addEventListener("storage", function (e) {
    if (e.key === WATCH_STORAGE_KEY) {
      window.dispatchEvent(new CustomEvent("gir:watchlist-change", { detail: { items: WatchlistStore.getAll() } }));
    }
  });
  consumeWatchLink();
  WatchlistStore.syncButtons();
  syncHeaderWatchCount();
  renderHomeWatchlistBar();

  /* ------------------------------------------------------------------------
     9C. Collapsible Advanced Filter Tray ([data-toggle-adv-filter] / .filter-adv-tray)
     ------------------------------------------------------------------------ */
  function setAdvFilterTrayOpen(panel, open) {
    if (!panel) return;
    const tray = panel.querySelector(".filter-adv-tray");
    const btn = panel.querySelector("[data-toggle-adv-filter], .filter-adv-btn");
    if (!tray) return;
    tray.hidden = !open;
    if (btn) {
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.textContent = open ? "收起精细筛选 ▴" : "展开精细筛选 ▾";
      btn.classList.toggle("active", !!open);
    }
  }

  document.querySelectorAll("[data-toggle-adv-filter], .filter-adv-btn").forEach(function (btn) {
    if (btn.dataset.advBound) return;
    btn.dataset.advBound = "1";
    btn.addEventListener("click", function () {
      const panel = btn.closest(".filter-panel") || btn.parentElement;
      const tray = panel ? panel.querySelector(".filter-adv-tray") : null;
      if (!tray) return;
      setAdvFilterTrayOpen(panel, tray.hidden);
    });
  });

  /* ------------------------------------------------------------------------
     9D. Client-Side Table & Card Paginator (25 rows/page + 显示全部)
     ------------------------------------------------------------------------ */
  function createPaginator(opts) {
    const pageSize = opts.pageSize || 25;
    const barEl = document.getElementById(opts.barId);
    const tbodyEl = opts.tbodyEl;
    const cardsEl = opts.cardsEl;
    const cardSel = opts.cardSelector;
    const scrollTargetEl = opts.scrollTargetEl || null;
    const onPageChange = typeof opts.onPageChange === "function" ? opts.onPageChange : null;
    const sliceMode = !!opts.sliceMode;
    const st = { page: 1, showAll: false, total: 0 };

    function getBounds(total) {
      if (!barEl || st.showAll || total <= pageSize) {
        return { start: 0, end: total, totalPages: 1 };
      }
      const totalPages = Math.max(1, Math.ceil(total / pageSize));
      if (st.page > totalPages) st.page = totalPages;
      if (st.page < 1) st.page = 1;
      const start = (st.page - 1) * pageSize;
      const end = Math.min(total, start + pageSize);
      return { start: start, end: end, totalPages: totalPages };
    }

    function applyClasses(total) {
      const bounds = getBounds(total);
      if (sliceMode) return bounds;
      if (tbodyEl && total > 0) {
        const trs = tbodyEl.querySelectorAll("tr");
        for (let i = 0; i < trs.length; i++) {
          trs[i].classList.toggle("pg-hidden", i < bounds.start || i >= bounds.end);
        }
      }
      if (cardsEl && total > 0) {
        const cards = cardsEl.querySelectorAll(cardSel);
        for (let i = 0; i < cards.length; i++) {
          cards[i].classList.toggle("pg-hidden", i < bounds.start || i >= bounds.end);
        }
      }
      return bounds;
    }

    function renderBar(total) {
      st.total = total;
      if (!barEl) return;
      if (total <= pageSize) {
        barEl.hidden = true;
        barEl.innerHTML = "";
        return;
      }
      const bounds = getBounds(total);
      barEl.hidden = false;
      const infoTxt = st.showAll
        ? "第 1–" + total + " / 共 " + total + " 项"
        : "第 " + (bounds.start + 1) + "–" + bounds.end + " / 共 " + total + " 项（第 " + st.page + "/" + bounds.totalPages + " 页）";
      const ctrlHtml = st.showAll
        ? '<button type="button" class="pg-btn pg-all-btn active" data-pg-act="collapse">恢复分页</button>'
        : '<button type="button" class="pg-btn" data-pg-act="prev"' +
          (st.page <= 1 ? " disabled" : "") +
          ">上一页</button>" +
          '<span class="pg-info" style="padding:0 4px;">' + st.page + " / " + bounds.totalPages + "</span>" +
          '<button type="button" class="pg-btn" data-pg-act="next"' +
          (st.page >= bounds.totalPages ? " disabled" : "") +
          ">下一页</button>" +
          '<button type="button" class="pg-btn pg-all-btn" data-pg-act="show-all">显示全部 (' +
          total +
          ")</button>";
      barEl.innerHTML =
        '<span class="pg-info" role="status" aria-live="polite" aria-atomic="true">' + escHtml(infoTxt) + "</span>" +
        '<div class="pg-actions" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' + ctrlHtml + "</div>";
    }

    function scrollToListTop() {
      const target = scrollTargetEl || (tbodyEl && tbodyEl.closest(".screener-table-wrap, .etf-table-wrap")) || barEl;
      if (!target) return;
      const rect = target.getBoundingClientRect();
      const offset = getStickyOffset();
      if (rect.top < offset) {
        const top = window.scrollY + rect.top - offset;
        window.scrollTo({ top: Math.max(0, top), behavior: prefersReducedMotion ? "auto" : "smooth" });
      }
    }

    function goToIndex(idx) {
      if (!isFiniteNum(idx) || idx < 0 || st.total <= 0) return;
      if (!barEl || st.showAll || st.total <= pageSize) return;
      const totalPages = Math.max(1, Math.ceil(st.total / pageSize));
      const targetPage = Math.max(1, Math.min(totalPages, Math.floor(idx / pageSize) + 1));
      if (targetPage !== st.page) {
        st.page = targetPage;
        const b = applyClasses(st.total);
        renderBar(st.total);
        if (onPageChange) onPageChange(b, st.total, st.showAll);
      }
    }

    if (barEl && !barEl.dataset.pgBound) {
      barEl.dataset.pgBound = "1";
      barEl.addEventListener("click", function (e) {
        const btn = e.target.closest("[data-pg-act]");
        if (!btn || btn.disabled) return;
        const act = btn.getAttribute("data-pg-act");
        const totalPages = Math.max(1, Math.ceil(st.total / pageSize));
        let didChange = false;
        if (act === "prev" && st.page > 1) {
          st.page -= 1;
          const b = applyClasses(st.total);
          renderBar(st.total);
          if (onPageChange) onPageChange(b, st.total, st.showAll);
          scrollToListTop();
          didChange = true;
        } else if (act === "next" && st.page < totalPages) {
          st.page += 1;
          const b = applyClasses(st.total);
          renderBar(st.total);
          if (onPageChange) onPageChange(b, st.total, st.showAll);
          scrollToListTop();
          didChange = true;
        } else if (act === "show-all") {
          st.showAll = true;
          const b = applyClasses(st.total);
          renderBar(st.total);
          if (onPageChange) onPageChange(b, st.total, st.showAll);
          didChange = true;
        } else if (act === "collapse") {
          st.showAll = false;
          st.page = 1;
          const b = applyClasses(st.total);
          renderBar(st.total);
          if (onPageChange) onPageChange(b, st.total, st.showAll);
          scrollToListTop();
          didChange = true;
        }
        if (didChange) {
          const nextFocus = barEl.querySelector('[data-pg-act="' + act + '"]:not(:disabled)')
            || barEl.querySelector('[data-pg-act]:not(:disabled)');
          if (nextFocus) nextFocus.focus({ preventScroll: true });
        }
      });
    }

    function formatCount(filteredLen, totalAll, unitLabel) {
      if (filteredLen <= 0) {
        return "显示 0 / " + totalAll + " " + unitLabel;
      }
      const b = getBounds(filteredLen);
      if (barEl && !st.showAll && filteredLen > pageSize) {
        if (filteredLen === totalAll) {
          return "显示第 " + (b.start + 1) + "–" + b.end + " / 共 " + totalAll + " " + unitLabel;
        }
        return "显示第 " + (b.start + 1) + "–" + b.end + " / 匹配 " + filteredLen + "（共 " + totalAll + " " + unitLabel + "）";
      }
      return "显示 " + filteredLen + " / " + totalAll + " " + unitLabel;
    }

    return {
      reset: function () {
        st.page = 1;
        st.showAll = false;
      },
      getBounds: getBounds,
      goToIndex: goToIndex,
      formatCount: formatCount,
      apply: function (total) {
        applyClasses(total);
        renderBar(total);
      },
      renderBar: renderBar,
    };
  }

  /* ------------------------------------------------------------------------
     10. Supercharged 231-Stock Global Screener (#screener-data)
     ------------------------------------------------------------------------ */
  const screenerDataEl = document.getElementById("screener-data");
  if (screenerDataEl) {
    let allStocks = [];
    try {
      const parsed = JSON.parse(screenerDataEl.textContent || "[]");
      if (Array.isArray(parsed)) {
        allStocks = parsed;
      }
    } catch (_) {
      allStocks = [];
    }

    const state = {
      q: "",
      market: "all",
      color: "all",
      sectors: new Set(),
      preset: "all",
      sortKey: "default",
      sortDir: 1,
      sectorsExpanded: false,
    };
    let pendingHashStock = "";
    let pendingHashTab = "dossier";

    const qInput = document.getElementById("scr-search");
    const clearBtn = document.getElementById("scr-clear");
    const sectorTray = document.getElementById("scr-sector-tray");
    const activeFiltersEl = document.getElementById("scr-active-filters");
    const mktBtns = Array.from(document.querySelectorAll("[data-filter-market]"));
    const colBtns = Array.from(document.querySelectorAll("[data-filter-color]"));
    const statTiles = Array.from(document.querySelectorAll("[data-stat-color]"));
    const presetBtns = Array.from(document.querySelectorAll("[data-preset]"));
    const countEl = document.getElementById("scr-count");
    const tbody = document.getElementById("scr-tbody");
    const cardsEl = document.getElementById("scr-cards");
    const resetBtn = document.getElementById("scr-reset");
    const hasData = allStocks.length > 0;
    let currentFilteredStocks = allStocks.slice();
    const scrPager = createPaginator({
      barId: "scr-pg-bar",
      tbodyEl: tbody,
      cardsEl: cardsEl,
      cardSelector: ".scr-mcard, .stock-card",
      scrollTargetEl: document.querySelector("#scr-view-pool .screener-bar") || countEl,
      sliceMode: true,
      onPageChange: function () {
        renderScreener(false, true);
      },
    });

    const COLOR_ORDER = { g: 1, y: 2, r: 3, b: 4 };
    const COLOR_MARK = { g: "●", b: "◆", y: "▲", r: "×" };
    const COLOR_NAMES = { g: "估值低于同行", y: "估值接近同行", r: "估值高于同行", b: "同业估值待核" };
    const MARKET_NAMES = { "a-share": "A股", "hk-stock": "港股", "us-stock": "美股" };
    const PRESET_NAMES = {
      base: "估值低于同行",
      "left-strong-dip": "🎯 估值与回撤高分",
      "left-value": "🧭 估值与回撤偏高分",
      "dual-resonance": "🔥 左右共振",
      "right-trend": "🚀 右侧趋势强",
      "causal-cheap": "🟢 因果偏低估",
      "causal-rich": "🔴 因果偏高估",
      "high-div": "全年分派率 ≥4%",
      "ah-inverted": "AH 倒挂",
      "hide-red": "隐藏估值高于同行",
      "new-disclosures": "索引有公告",
      watchlist: "★ 我的自选",
    };

    const sortHeaders = Array.from(document.querySelectorAll("table.screener-table th.sortable"));
    sortHeaders.forEach(function (th) {
      const btn = th.querySelector("button");
      if (btn) btn.disabled = !hasData;
      if (!th.dataset.baseLabel) {
        th.dataset.baseLabel = (th.textContent || "").replace(/\s*[⇅▲▼]\s*$/, "").trim();
      }
    });

    const CRYPTO_BANNED_CODES = new Set(["MSTR", "COIN"]);
    const VALUATION_PARADIGM_META = {
      banks_pb_rotce: {
        short: "银行·有形市净率",
        label: "银行/资本负债表金融（P/TBV vs ROTCE-Ke）",
        plain: "按有形市净率与有形净资产回报率、不良率及拨备覆盖率核验",
      },
      insurers_pev_nbv: {
        short: "保险·内含价值",
        label: "保险（P/EV + NBV增速 + 10Y利率敏感度）",
        plain: "按市含率（P/EV）、新业务价值增速与十年期国债利率敏感度核验",
      },
      reits_p_affo: {
        short: "REITs·现金流分派",
        label: "REITs与核心收租地产（P/AFFO + 隐含Cap Rate利差）",
        plain: "按可供分派现金流倍数（P/AFFO）及隐含资本化率减国债利差核验",
      },
      saas_rule_of_40: {
        short: "软件·40法则",
        label: "SaaS与AI软件（Rule of 40 + EV/Rev + 扣SBC自由现金流）",
        plain: "按营收增速加利润率（40 法则）、市销率及扣股权激励自由现金流核验",
      },
      semi_normalized_pe: {
        short: "半导体·跨周期PE",
        label: "半导体与算力硬件（跨周期正常化PE + EV/Sales + 资本开支/库存周期）",
        plain: "按跨周期正常化市盈率与库存、资本开支周期位置核验",
      },
      cyclical_mid_cycle: {
        short: "周期·中枢估值",
        label: "上游周期/航运/能源/矿业（周期中枢EV/EBITDA + 现金成本 + 顶峰PE陷阱门控）",
        plain: "按周期中枢估值与市净率核验，防范景气高点低市盈率陷阱",
      },
      utility_dividend_ddm: {
        short: "公用·股息利差",
        label: "公用事业/电信高股息（DDM + 税后股息率减10Y国债利差）",
        plain: "按税后股息率减十年期国债收益率利差及分红稳定性核验",
      },
      core_consumer_pharma: {
        short: "消费制造·核心PE",
        label: "核心消费/医药/互联网/工业制造（Core PE/EV-EBITDA + ROIC护城河 + FCF转化）",
        plain: "按核心市盈率、净资产回报率护城河与经营现金流转化核验",
      },
    };
    const VALUATION_SIGNAL_LABELS = {
      attractive_within_peer_group: "同范式偏有吸引力",
      fair_value_neutral: "同范式中位附近",
      expensive_or_weak_within_peer_group: "同范式偏贵或偏弱",
      cyclical_peak_caution: "周期景气高点警示",
      accounting_guardrail_caution: "会计/现金流护栏警示",
      gold_red_light_locked_zero_new_buy: "黄金红灯锁·新仓0%",
      insufficient_data: "估值资料待补",
      data_pending_neutral: "估值资料待补",
      loss_making_caution: "年度亏损",
      valuation_only_cheap_screen: "单项估值偏低（资料有限）",
      valuation_only_rich_screen: "单项估值偏高（资料有限）",
      valuation_only_neutral: "单项估值中性（资料有限）",
    };
    const VALUATION_GUARDRAIL_LABELS = {
      cyclical_peak_roe_trap_guard: "防范周期高点低PE陷阱",
      negative_fcf_guard: "自由现金流或经营现金流为负",
      interest_coverage_lt_2x_guard: "利息保障倍数不足两倍",
      bank_nim_compression_watch: "银行净息差承压",
      bank_npl_ratio_elevated: "银行不良率偏高",
      bank_provision_coverage_low: "银行拨备覆盖率偏低",
      roic_below_wacc_guard: "资本回报低于资金成本参考值",
      high_goodwill_or_pledge_guard: "商誉或股权质押较高",
      loss_making_or_extreme_multiple_guard: "亏损或极高倍数护栏",
      pseudo_defensive_high_pe_staple_cap: "伪防御高估值必选消费上限",
      gold_red_light_mutex: "黄金红灯互斥锁生效",
    };

    function isStockCryptoBanned(st) {
      if (!st) return false;
      if (st.is_crypto_banned === true || st.crypto_banned === true) return true;
      return CRYPTO_BANNED_CODES.has(String(st.code || "").trim().toUpperCase());
    }

    function resolveStockParadigm(st) {
      if (!st || typeof st !== "object") return null;
      const fund = st.fundamentals && typeof st.fundamentals === "object" ? st.fundamentals : null;
      const key = String(
        st.valuation_paradigm ||
        (fund && (fund.industry_paradigm || fund.valuation_paradigm)) ||
        ""
      ).trim();
      const meta = key && Object.hasOwn(VALUATION_PARADIGM_META, key) ? VALUATION_PARADIGM_META[key] : null;
      const sectorStr = String(st.sector || "");
      const isConsumerPharmaSector = /(?:消费|医药|医疗|药械|中药|食品|酿酒|家电|零售|保健|日化|餐旅|酒店)/.test(sectorStr);
      const customLabel = String(
        st.valuation_paradigm_label ||
        (fund && (fund.paradigm_label || fund.valuation_paradigm_label)) ||
        ""
      ).trim();
      const primaryMetric = String((fund && fund.primary_metric) || "").trim();
      const summary =
        (st.valuation_summary && typeof st.valuation_summary === "object" ? st.valuation_summary : null) ||
        (fund && fund.valuation_summary && typeof fund.valuation_summary === "object" ? fund.valuation_summary : null) ||
        (st.fundamentals_summary && typeof st.fundamentals_summary === "object" ? st.fundamentals_summary : null);
      if (!key && !customLabel && !fund && !summary) return null;
      let shortLbl = (meta && meta.short) || customLabel.split("（")[0] || key;
      let fullLbl = customLabel || (meta && meta.label) || key;
      if (key === "core_consumer_pharma" && !isConsumerPharmaSector) {
        shortLbl = "核心盈利·PE/现金流";
        if (!customLabel || /消费医药/.test(fullLbl)) {
          fullLbl = "核心盈利 · PE/现金流（Core PE/EV-EBITDA + ROIC护城河 + FCF转化）";
        }
      }
      return {
        key: key,
        short: shortLbl,
        label: fullLbl,
        plain: (meta && meta.plain) || "",
        primaryMetric: primaryMetric,
        fund: fund,
        summary: summary,
      };
    }

    function renderParadigmDrawerHtml(st, isCryptoBanned) {
      const info = resolveStockParadigm(st);
      if (!info) return "";
      const fund = info.fund || {};
      const summary = info.summary || {};
      const extra = fund.extra_verified_metrics && typeof fund.extra_verified_metrics === "object"
        ? fund.extra_verified_metrics
        : {};
      const metrics = [];
      if (info.primaryMetric) metrics.push("主核指标 " + info.primaryMetric);
      const pmHasPe = !!fund.pe_label && (info.primaryMetric || "").includes(fund.pe_label);
      const pmHasPb = /PB\s*\d/i.test(info.primaryMetric || "");
      const pmHasDiv = !!fund.dividend_label && (info.primaryMetric || "").includes(fund.dividend_label);
      if (fund.pe_label && isFiniteNum(fund.pe_ttm) && !pmHasPe) metrics.push(fund.pe_label + " " + fund.pe_ttm.toFixed(2) + " 倍");
      if (isFiniteNum(fund.pb) && !pmHasPb) metrics.push("市净率(PB) " + fund.pb.toFixed(2) + "x");
      const roeVal = isFiniteNum(fund.roe_pct) ? fund.roe_pct : (isFiniteNum(fund.roe) ? fund.roe : null);
      if (roeVal !== null) metrics.push("净资产收益率(ROE) " + roeVal.toFixed(1) + "%");
      const fcfVal = isFiniteNum(fund.fcf_yield_pct) ? fund.fcf_yield_pct : (isFiniteNum(fund.fcf_yield) ? fund.fcf_yield : null);
      if (fcfVal !== null) metrics.push("自由现金流收益率 " + fcfVal.toFixed(2) + "%");
      if (isFiniteNum(fund.ev_ebitda)) metrics.push("企业倍数(EV/EBITDA) " + fund.ev_ebitda.toFixed(1) + "x");
      if (fund.dividend_label && isFiniteNum(fund.dividend_yield_pct) && !pmHasDiv) metrics.push(fund.dividend_label + " " + fund.dividend_yield_pct.toFixed(2) + "%");
      if (isFiniteNum(fund.eps_ttm)) metrics.push("每股收益(EPS) " + fund.eps_ttm.toFixed(2));
      if (isFiniteNum(extra.rev_yoy_pct)) metrics.push("营收同比 " + (extra.rev_yoy_pct >= 0 ? "+" : "") + extra.rev_yoy_pct.toFixed(1) + "%");
      if (isFiniteNum(extra.ni_yoy_pct)) metrics.push("净利同比 " + (extra.ni_yoy_pct >= 0 ? "+" : "") + extra.ni_yoy_pct.toFixed(1) + "%");
      if (isFiniteNum(extra.nim_pct)) metrics.push("净息差 " + extra.nim_pct.toFixed(2) + "%");
      if (isFiniteNum(extra.npl_ratio_pct)) metrics.push("不良率 " + extra.npl_ratio_pct.toFixed(2) + "%");
      if (isFiniteNum(extra.provision_coverage_pct)) metrics.push("拨备覆盖率 " + extra.provision_coverage_pct.toFixed(0) + "%");
      if (isFiniteNum(extra.ocf_to_op_profit)) metrics.push("经营现金流/营业利润 " + extra.ocf_to_op_profit.toFixed(2) + "x");
      const guardrails = Array.isArray(summary.active_guardrails)
        ? summary.active_guardrails.map(function (g) {
            return VALUATION_GUARDRAIL_LABELS[g] || "财务风险待核";
          })
        : [];
      const rawSig = String(summary.action_signal || "").trim();
      const pillars = [
        ["valuation_z", "估值", 40], ["quality_z", "质量", 40], ["safety_z", "安全性", 20]
      ].filter(function (row) { return isFiniteNum(summary[row[0]]); });
      const weight = isFiniteNum(summary.available_weight) ? Math.round(summary.available_weight * 100) : null;
      const weightNote = weight === null ? "" : "可用权重 " + weight + "%" +
        (pillars.length === 1 ? "（单项）" : "") +
        (weight > 0 ? "，实际占比 " + pillars.map(function (row) {
          return row[1] + Math.round(row[2] * 100 / weight) + "%";
        }).join("、") : "");
      let sigLabel = VALUATION_SIGNAL_LABELS[rawSig] || "";
      if (weight === null || weight < 60) sigLabel = "资料有限，仅作参考";
      if (st.dual_track?.hard_block) sigLabel = "风险限制";
      if (isStockGoldLocked(st)) sigLabel = "黄金红灯锁·新仓0%";
      if (isCryptoBanned) sigLabel = "加密关联（42号禁配 · 0%）";
      const peerNote = isFiniteNum(summary.valuation_sample_size)
        ? (summary.valuation_sample_size >= 2 ? "同口径估值样本 " + summary.valuation_sample_size + " 家（含本公司）" : "同口径估值样本不足") : "";
      const zNote = !isCryptoBanned && isFiniteNum(summary.composite_z)
        ? "标准分 " + (summary.composite_z >= 0 ? "+" : "") + summary.composite_z.toFixed(2)
        : "";
      const asOfNote = fund.as_of_date ? "收盘日 " + fund.as_of_date : "";
      const compNote = isFiniteNum(fund.data_completeness)
        ? "核心字段完整度 " + Math.round(fund.data_completeness * 100) + "%"
        : "";
      const summaryLine = [sigLabel, zNote, weightNote, peerNote, compNote, asOfNote].filter(Boolean).join(" · ");
      const factors = {
        ptbv: "有形净资产与回报率", ey_bk: "盈利收益率（有形净资产待核）", inv_pev: "内含价值倍数",
        ey_ins: "盈利收益率（内含价值待核）", affo: "可分派现金流收益率与国债利差",
        dy_rt: "分派率与国债利差", inv_pb_rt: "市净率", ey_rt: "盈利收益率与国债利差", sbc_fcf: "扣股权激励自由现金流",
        r40_rev: "增长与利润率", ey_saas: "盈利收益率（软件经营指标待核）", norm_ey: "跨周期盈利收益率",
        semi_ey: "盈利收益率（跨周期数据待核）", mid_ev: "周期中值倍数", pb_ey: "市净率和经调整的盈利收益率",
        ey_cyc: "经调整的盈利收益率", inv_pb: "市净率", at_dy: "税后股息率与国债利差",
        ey_ut: "盈利收益率与国债利差", ey_fcf: "盈利与自由现金流收益率", ey: "盈利收益率",
        fcf: "自由现金流收益率", loss_cap: "亏损惩罚", rotce: "有形股本回报率", roe: "净资产收益率",
        r40: "收入增长与利润率", r40_eff: "扣股权激励40法则", roic: "投入资本回报率", op_mgn: "营业利润率", grw: "增长率",
        rev_yoy: "收入同比", bk_cap: "资本及拨备", fcf_y: "自由现金流收益率", ocf_op: "经营现金流与营业利润比",
        icov: "利息保障倍数", div: "股息率替代指标", acct_pen: "会计风险扣分"
      };
      const basis = summary.signal_basis || {};
      const factorNote = [["v", "估值"], ["q", "质量"], ["s", "安全性"]].map(function (row) {
        return row[1] + (factors[basis[row[0]]] ? "采用" + factors[basis[row[0]]] : "指标待核");
      }).join("，");
      return (
        '<section class="dossier-dim">' +
        "<h4>行业经济估值范式</h4>" +
        "<p><strong>" + escHtml(info.label) + "</strong>" +
        " · " + escHtml(factorNote) + "</p>" +
        (summaryLine ? '<p class="sec-sub">' + escHtml(summaryLine) + "</p>" : "") +
        (metrics.length ? '<div class="val-chips">' + metrics.map(function (m) {
          return '<span class="val-chip">' + escHtml(m) + "</span>";
        }).join("") + "</div>" : "") +
        (guardrails.length ? '<p class="sec-sub" style="color:var(--st-red-txt);margin-top:6px;">风控护栏：' + escHtml(guardrails.join(" · ")) + "</p>" : "") +
        "</section>"
      );
    }

    function parseLooseDateKey(raw) {
      const m = String(raw || "").match(/(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})/);
      if (!m) return 0;
      return parseInt(m[1], 10) * 10000 + parseInt(m[2], 10) * 100 + parseInt(m[3], 10);
    }

    function isStockGoldLocked(st) {
      if (!st || st.gold_new_buy_blocked === false) return false;
      const ce = st.causal_eval;
      return !!(st.is_gold_locked || st.gold_locked) || !!(ce && ce.gold_locked);
    }

    function effectiveStockColor(st) {
      if (isStockCryptoBanned(st)) return "r";
      const raw = st && st.rating_status ? st.color : ((st && st.color) || "b");
      if (isStockGoldLocked(st) && st && st.gold_new_buy_blocked !== false) {
        if (st.display_color && st.display_color !== "g") return st.display_color;
        if (raw === "g") return "y";
      }
      return raw;
    }

    function matchesPreset(st, preset) {
      if (!preset || preset === "all") return true;
      if (preset === "base") return effectiveStockColor(st) === "g" && !isStockGoldLocked(st) && !isStockCryptoBanned(st);
      if (preset === "left-strong-dip") {
        if (isStockCryptoBanned(st)) return false;
        const dt = st.dual_track;
        return !!(dt && !dt.hard_block && dt.left_tier === "strong_dip");
      }
      if (preset === "left-value") {
        if (isStockCryptoBanned(st)) return false;
        const dt = st.dual_track;
        return !!(dt && !dt.hard_block && (dt.left_tier === "strong_dip" || dt.left_tier === "staged_value"));
      }
      if (preset === "dual-resonance") {
        if (isStockCryptoBanned(st)) return false;
        const dt = st.dual_track;
        return !!(dt && !dt.hard_block && (dt.combined_tier === "dual_resonance" || dt.combined_tier === "value_tailwind"));
      }
      if (preset === "right-trend") {
        if (isStockCryptoBanned(st)) return false;
        const dt = st.dual_track;
        return !!(dt && !dt.hard_block && (dt.right_tier === "right_go" || dt.right_tier === "right_probe"));
      }
      if (preset === "new-disclosures") return !!st.company_disclosures?.candidate_count;
      if (preset === "causal-cheap") {
        if (isStockCryptoBanned(st)) return false;
        const mp = st.causal_eval && st.causal_eval.mispricing_pct;
        return isFiniteNum(mp) && mp >= 2.0 && !isStockGoldLocked(st);
      }
      if (preset === "causal-rich") {
        if (isStockCryptoBanned(st)) return false;
        const mp = st.causal_eval && st.causal_eval.mispricing_pct;
        return isFiniteNum(mp) && mp <= -10.0;
      }
      if (preset === "high-div") return isFiniteNum(st.div_pct) && st.div_pct >= 4.0;
      if (preset === "ah-inverted") return isFiniteNum(st.ah_pct) && st.ah_pct < 0;
      if (preset === "hide-red") return effectiveStockColor(st) !== "r";
      if (preset === "watchlist") return WatchlistStore.has("stk_" + st.code);
      return true;
    }

    function formatValuationChips(st) {
      let parts = [];
      if (Array.isArray(st.val_chips) && st.val_chips.length > 0) {
        parts = st.val_chips
          .map(function (p) { return String(p || "").trim(); })
          .filter(function (p) {
            if (!p || p === "—" || p === "-") return false;
            if (/^(?:股息|分红|AH|A\s*折\s*H)/i.test(p)) return false;
            if (/^[+\-−]?\d+(?:\.\d+)?%$/.test(p)) return false;
            return true;
          })
          .slice(0, 2);
      } else {
        const raw = String(st.valuation || "").trim();
        if (raw) {
          if (raw.indexOf("/") !== -1) {
            const segs = raw.split(/\s*\/\s*/).map(function (s) { return s.trim(); });
            const peRaw = segs[0] || "";
            const pbRaw = st.market === "a-share" && segs.length >= 2 ? segs[1] || "" : "";
            if (peRaw && peRaw !== "—" && peRaw !== "-") {
              const hasLabel = /(?:PE|PB|PS|EV|P\/B|P\/S|P\/FFO|FFO|市盈|市净|亏损|负值|不适用|N\/A)/i.test(peRaw);
              parts.push(hasLabel ? peRaw : "PE " + peRaw);
            }
            if (pbRaw && pbRaw !== "—" && pbRaw !== "-" && !/%/.test(pbRaw) && !/AH/i.test(pbRaw)) {
              const hasPbLabel = /(?:PB|P\/B|PEV|市净|估值)/i.test(pbRaw);
              parts.push(hasPbLabel ? pbRaw : "PB " + pbRaw);
            }
            if (st.market !== "a-share") {
              for (let i = 1; i < segs.length; i++) {
                const seg = segs[i];
                if (!seg || seg === "—" || seg === "-") continue;
                if (/%/.test(seg) || /(?:股息|分红|AH|A\s*折\s*H)/i.test(seg)) continue;
                parts.push(seg);
              }
            }
          } else {
            const segs = raw
              .split(/\s*[·｜|;；]\s*/)
              .map(function (p) { return p.trim(); })
              .filter(function (p) {
                if (!p || p === "—" || p === "-") return false;
                if (/(?:股息|分红|AH\s*(?:溢价|折价|倒挂)?|A\s*折\s*H)/i.test(p)) return false;
                if (/^[+\-−]?\d+(?:\.\d+)?%$/.test(p)) return false;
                return true;
              });
            segs.forEach(function (seg, idx) {
              if (idx === 0 && /^[~≈<>≤≥]?\s*\d+(?:\.\d+)?(?:\s*[–—\-~]\s*\d+(?:\.\d+)?)?\s*x\+?$/i.test(seg)) {
                parts.push("PE " + seg);
              } else {
                parts.push(seg);
              }
            });
          }
        }
      }
      const chips = [];
      if (parts.length > 0) {
        chips.push('<span class="val-chip">' + escHtml(parts.join(" · ")) + "</span>");
      }
      const isCryptoBanned = isStockCryptoBanned(st);
      if (isCryptoBanned) {
        chips.push('<span class="val-chip val-neg">加密关联（42号禁配）</span>');
      } else {
        const pInfo = resolveStockParadigm(st);
        if (pInfo && pInfo.short) {
          chips.push('<span class="val-chip" title="' + escHtml(pInfo.label) + '">' + escHtml(pInfo.short) + "</span>");
        }
        const ce = st && st.causal_eval;
        if (ce && typeof ce === "object") {
          if (isFiniteNum(ce.mispricing_pct)) {
            const mp = Number(ce.mispricing_pct);
            const sign = mp > 0 ? "+" : "";
            const cls = mp >= 2 ? " val-pos" : (mp <= -2 ? " val-neg" : "");
            chips.push('<span class="val-chip' + cls + '">因果估值 ' + sign + mp.toFixed(1) + "%</span>");
          }
          if (ce.cone_5d_txt) {
            chips.push('<span class="val-chip">5日 ' + escHtml(ce.cone_5d_txt) + "</span>");
          }
        }
      }
      const isGoldLock = isStockGoldLocked(st);
      if (isGoldLock) {
        chips.push('<span class="val-chip val-neg">黄金红灯停·新仓0%</span>');
      }
      if (chips.length === 0) return "";
      return '<div class="val-chips">' + chips.join("") + "</div>";
    }

    function formatDivAhCell(st) {
      const chips = [];
      if (st.div_label) {
        chips.push('<span class="val-chip">' + escHtml(st.div_label) + "</span>");
      } else if (isFiniteNum(st.div_pct)) {
        chips.push('<span class="val-chip">股息 ' + st.div_pct.toFixed(1) + "%</span>");
      }
      if (isFiniteNum(st.ah_pct)) {
        const sign = st.ah_pct > 0 ? "+" : "";
        const cls = st.ah_pct < 0 ? "ah-pill ah-disc" : "ah-pill ah-prem";
        chips.push('<span class="' + cls + '">AH ' + sign + st.ah_pct.toFixed(1) + "%</span>");
      }
      if (chips.length === 0) {
        return '<span class="sec-sub">' + (st.ah_paired ? "同日分派待核" : "单市场挂牌 · 分红见档案") + "</span>";
      }
      return '<div class="val-chips">' + chips.join("") + "</div>";
    }

    function stockRatingBadge(st) {
      if (isStockCryptoBanned(st)) {
        return '<span class="act-pill act-r">⛔ 42号禁配 · 0%</span>';
      }
      const isGoldLock = isStockGoldLocked(st);
      const goldBlocked = isGoldLock && st && st.gold_new_buy_blocked !== false;
      const color = effectiveStockColor(st);
      const mark = COLOR_MARK[color] || "●";
      let label = st.rating_status === "pending" ? "同业估值待核" : st.rating_label;
      if (goldBlocked && st.color === "g") {
        if (!label || label.indexOf("红灯锁") === -1) {
          label = (label || "估值低于同行") + "（红灯锁·新仓0%）";
        }
      } else if (goldBlocked && (!label || label.indexOf("红灯锁") === -1)) {
        label = (label || "同业估值待核") + " · 红灯锁";
      }
      return '<span class="act-pill act-' + escHtml(color) + '">' + mark + " " +
        escHtml(label || "同业估值待核") + "</span>";
    }

    function syncSortHeaders() {
      sortHeaders.forEach(function (th) {
        const key = th.getAttribute("data-sort");
        const base = th.dataset.baseLabel || "";
        const target = th.querySelector("button") || th;
        if (state.sortKey === key) {
          const dirStr = state.sortDir === 1 ? "asc" : "desc";
          th.setAttribute("data-sort-dir", dirStr);
          th.setAttribute("aria-sort", state.sortDir === 1 ? "ascending" : "descending");
          target.textContent = base + (state.sortDir === 1 ? " ▲" : " ▼");
        } else {
          th.removeAttribute("data-sort-dir");
          th.removeAttribute("aria-sort");
          target.textContent = base + " ⇅";
        }
      });
    }

    function syncControlStates() {
      mktBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-filter-market") || "all") === state.market);
      });
      colBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-filter-color") || "all") === state.color);
      });
      statTiles.forEach(function (t) {
        const c = t.getAttribute("data-stat-color") || "all";
        const isAct = c === state.color && (c !== "all" || state.preset === "all");
        t.classList.toggle("active", isAct);
        t.setAttribute("aria-pressed", isAct ? "true" : "false");
      });
      presetBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-preset") || "all") === state.preset);
      });
      if (clearBtn) {
        const hasQ = !!state.q;
        clearBtn.hidden = !hasQ;
        clearBtn.style.display = hasQ ? "" : "none";
      }
    }

    function syncUrlHash() {
      if (!history.replaceState) return;
      const params = [];
      if (state.market !== "all") params.push("market=" + encodeURIComponent(state.market));
      if (state.color !== "all") params.push("color=" + encodeURIComponent(state.color));
      if (state.preset !== "all") params.push("preset=" + encodeURIComponent(state.preset));
      if (state.sectors.size > 0) {
        params.push("sectors=" + encodeURIComponent(Array.from(state.sectors).join(",")));
      }
      if (state.q.trim()) params.push("q=" + encodeURIComponent(state.q.trim()));
      const nextUrl = params.length > 0
        ? "#" + params.join("&")
        : window.location.pathname + window.location.search;
      try {
        history.replaceState(null, "", nextUrl);
      } catch (_) {}
    }

    function applyHashToState(resetOnEmpty) {
      pendingHashStock = "";
      pendingHashTab = "dossier";
      const raw = (window.location.hash || "").replace(/^#/, "").trim();
      if (!raw) {
        if (!resetOnEmpty) return false;
        state.q = "";
        state.market = "all";
        state.color = "all";
        state.preset = "all";
        state.sectors.clear();
        if (qInput) qInput.value = "";
        return true;
      }
      state.q = "";
      state.market = "all";
      state.color = "all";
      state.preset = "all";
      state.sectors.clear();

      if (raw.indexOf("=") === -1) {
        const token = safeDecode(raw);
        if (["a-share", "hk-stock", "us-stock"].indexOf(token) !== -1) {
          state.market = token;
        } else if (Object.hasOwn(PRESET_NAMES, token)) {
          state.preset = token;
        }
      } else {
        raw.split("&").forEach(function (pair) {
          const eq = pair.indexOf("=");
          if (eq <= 0) return;
          const k = safeDecode(pair.slice(0, eq));
          const v = safeDecode(pair.slice(eq + 1));
          if (k === "market" && ["all", "a-share", "hk-stock", "us-stock"].indexOf(v) !== -1) {
            state.market = v;
          } else if (k === "color" && ["all", "g", "b", "y", "r"].indexOf(v) !== -1) {
            state.color = v;
          } else if (k === "preset" && (v === "all" || Object.hasOwn(PRESET_NAMES, v))) {
            state.preset = v;
          } else if (k === "sectors" && v) {
            v.split(",").map(function (s) { return s.trim(); }).filter(Boolean).forEach(function (s) {
              state.sectors.add(s);
            });
          } else if (k === "q") {
            state.q = v;
          } else if (k === "stock" && v) {
            pendingHashStock = v.trim();
          } else if (k === "tab" && (v === "kline" || v === "dossier")) {
            pendingHashTab = v;
          }
        });
      }
      if (state.preset === "hide-red" && state.color === "r") {
        state.preset = "all";
      }
      if (state.preset === "base" && state.color !== "all" && state.color !== "g") {
        state.preset = "all";
      }
      if (qInput) qInput.value = state.q;
      const scrAdvPanel = document.querySelector("#scr-view-pool .filter-panel") || document.querySelector(".filter-panel");
      if (scrAdvPanel) {
        const advTray = scrAdvPanel.querySelector(".filter-adv-tray");
        if (advTray) {
          const hasAdvHash =
            state.sectors.size > 0 ||
            (state.color !== "all" && !!advTray.querySelector("[data-filter-color]")) ||
            (state.market !== "all" && !!advTray.querySelector("[data-filter-market]"));
          if (hasAdvHash) setAdvFilterTrayOpen(scrAdvPanel, true);
        }
      }
      return true;
    }

    function renderSectorControls() {
      const counts = new Map();
      allStocks.forEach(function (st) {
        if (state.market !== "all" && st.market !== state.market) return;
        const sec = String(st.sector || "").trim();
        if (!sec) return;
        counts.set(sec, (counts.get(sec) || 0) + 1);
      });

      Array.from(state.sectors).forEach(function (sec) {
        if (!counts.has(sec)) state.sectors.delete(sec);
      });

      const list = Array.from(counts.entries()).sort(function (a, b) {
        if (b[1] !== a[1]) return b[1] - a[1];
        return a[0].localeCompare(b[0], "zh-Hans-CN");
      });

      if (sectorTray) {
        const limit = 14;
        const needToggle = list.length > limit;
        const visible = state.sectorsExpanded || !needToggle
          ? list
          : list.filter(function (entry, idx) {
              return idx < limit || state.sectors.has(entry[0]);
            });

        let html = visible
          .map(function (entry) {
            const sec = entry[0];
            const cnt = entry[1];
            const isAct = state.sectors.has(sec);
            return (
              '<button type="button" class="sector-chip' + (isAct ? " active" : "") + '" ' +
              'data-sector-chip="' + escHtml(sec) + '" aria-pressed="' + (isAct ? "true" : "false") + '">' +
              "<span>" + escHtml(sec) + '</span><span class="sector-cnt">' + cnt + "</span></button>"
            );
          })
          .join("");

        if (needToggle) {
          html +=
            '<button type="button" class="sector-chip" data-sector-toggle="1">' +
            (state.sectorsExpanded ? "收起赛道" : "展开全部 " + list.length + " 赛道") +
            "</button>";
        }
        sectorTray.innerHTML = html;
      }
    }

    function renderActiveFilters() {
      if (!activeFiltersEl) return;
      const chips = [];
      if (state.market !== "all") {
        chips.push(
          '<button type="button" class="active-chip" data-clear-filter="market">市场：' +
          escHtml(MARKET_NAMES[state.market] || state.market) + " ×</button>"
        );
      }
      if (state.color !== "all") {
        chips.push(
          '<button type="button" class="active-chip" data-clear-filter="color">同业估值 ' +
          escHtml(COLOR_NAMES[state.color] || state.color) + " ×</button>"
        );
      }
      if (state.preset !== "all") {
        chips.push(
          '<button type="button" class="active-chip" data-clear-filter="preset">快捷：' +
          escHtml(PRESET_NAMES[state.preset] || state.preset) + " ×</button>"
        );
      }
      state.sectors.forEach(function (sec) {
        chips.push(
          '<button type="button" class="active-chip" data-clear-sector="' + escHtml(sec) + '">赛道：' +
          escHtml(sec) + " ×</button>"
        );
      });
      if (state.q.trim()) {
        chips.push(
          '<button type="button" class="active-chip" data-clear-filter="q">搜索：“' +
          escHtml(state.q.trim()) + "” ×</button>"
        );
      }
      activeFiltersEl.innerHTML = chips.join("");
    }

    function resetScreener() {
      state.q = "";
      state.market = "all";
      state.color = "all";
      state.preset = "all";
      state.sectors.clear();
      state.sortKey = "default";
      state.sortDir = 1;
      if (qInput) qInput.value = "";
      renderSectorControls();
      renderScreener(true);
    }

    function renderScreener(syncHash, keepPage) {
      if (!hasData) return;
      if (!keepPage) scrPager.reset();
      syncControlStates();
      renderActiveFilters();
      if (syncHash !== false) syncUrlHash();

      const tokens = state.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
      let rows = allStocks.filter(function (st) {
        if (state.market !== "all" && st.market !== state.market) return false;
        if (state.color !== "all" && effectiveStockColor(st) !== state.color) return false;
        if (!matchesPreset(st, state.preset)) return false;
        if (state.sectors.size > 0 && !state.sectors.has(st.sector)) return false;
        if (tokens.length > 0) {
          const d = st.dossier || {};
          const pInfo = resolveStockParadigm(st);
          const dt = st.dual_track || {};
          const hay = (
            st.name + " " + st.code + " " + st.sector + " " + st.market_label + " " +
            st.summary + " " + st.rating_label + " " + st.valuation + " " +
            (dt.left_badge || "") + " " + (dt.right_badge || "") + " " + (dt.combined_label || "") + " " +
            (Array.isArray(dt.left_triggers) ? dt.left_triggers.join(" ") : "") + " " +
            (pInfo ? pInfo.short + " " + pInfo.label + " " : "") +
            (isStockCryptoBanned(st) ? "42号禁配 加密关联 " : "") +
            (d.moat || "") + " " + (d.financials || "") + " " + (d.catalysts || "")
          ).toLowerCase();
          if (!tokens.every(function (tk) { return hay.indexOf(tk) !== -1; })) return false;
        }
        return true;
      });

      if (state.sortKey !== "default") {
        const key = state.sortKey;
        const dir = state.sortDir;
        rows = rows.slice().sort(function (a, b) {
          if (key === "left_score" || key === "right_score") {
            const va = a.dual_track && !a.dual_track.hard_block && isFiniteNum(a.dual_track[key]) ? a.dual_track[key] : null;
            const vb = b.dual_track && !b.dual_track.hard_block && isFiniteNum(b.dual_track[key]) ? b.dual_track[key] : null;
            if (va === null && vb === null) return 0;
            if (va === null) return 1;
            if (vb === null) return -1;
            return (va - vb) * dir;
          }
          if (key === "causal_mp") {
            const va = !isStockCryptoBanned(a) && a.causal_eval ? a.causal_eval.mispricing_pct : null;
            const vb = !isStockCryptoBanned(b) && b.causal_eval ? b.causal_eval.mispricing_pct : null;
            const aOk = isFiniteNum(va);
            const bOk = isFiniteNum(vb);
            if (!aOk && !bOk) return 0;
            if (!aOk) return 1;
            if (!bOk) return -1;
            return (vb - va) * dir;
          }
          if (key === "pe_num" || key === "div_pct") {
            const va = a[key];
            const vb = b[key];
            const aOk = isFiniteNum(va);
            const bOk = isFiniteNum(vb);
            if (!aOk && !bOk) return 0;
            if (!aOk) return 1;
            if (!bOk) return -1;
            return (va - vb) * dir;
          }
          if (key === "color") {
            return ((COLOR_ORDER[effectiveStockColor(a)] || 9) - (COLOR_ORDER[effectiveStockColor(b)] || 9)) * dir;
          }
          const sa = String(a[key] || "");
          const sb = String(b[key] || "");
          return sa.localeCompare(sb, "zh-Hans-CN", { numeric: true }) * dir;
        });
      }
      currentFilteredStocks = rows;
      syncSortHeaders();
      document.querySelectorAll("[data-scr-quick-sort]").forEach(function (btn) {
        const k = btn.getAttribute("data-scr-quick-sort");
        btn.classList.toggle("active", state.sortKey === k);
        btn.setAttribute("aria-pressed", state.sortKey === k ? "true" : "false");
      });

      const pgBounds = scrPager.getBounds(rows.length);
      const pageRows = rows.slice(pgBounds.start, pgBounds.end);
      if (countEl) {
        countEl.textContent = scrPager.formatCount(rows.length, allStocks.length, "家龙头公司");
      }

      if (tbody) {
        if (rows.length === 0) {
          tbody.innerHTML =
            '<tr><td colspan="7"><div class="empty-state">' +
            '<div class="empty-title">未找到匹配的龙头公司</div>' +
            '<div class="empty-sub">尝试放宽筛选组合、更换关键词或切换市场</div>' +
            '<button type="button" class="btn btn-sm" data-action="scr-reset-all">清空所有筛选条件</button>' +
            "</div></td></tr>";
        } else {
          tbody.innerHTML = pageRows
            .map(function (st) {
              const dKey = st.market + ":" + st.code;
              const isStar = WatchlistStore.has("stk_" + st.code);
              const starBtn =
                '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" data-watch-kind="stock" ' +
                'data-watch-id="' + escHtml(dKey) + '" data-watch-kline="' + escHtml("stk_" + st.code) + '" ' +
                'data-watch-code="' + escHtml(st.code) + '" data-watch-name="' + escHtml(st.name) + '" aria-label="切换自选">' +
                (isStar ? "★" : "☆") + "</button>";
              const dBtn = st.dossier
                ? ' <button type="button" class="dossier-btn" data-dossier-key="' + escHtml(dKey) + '">7维深研</button>' +
                  ' <button type="button" class="kline-quick-btn" data-dossier-key="' + escHtml(dKey) + '" data-open-tab="kline" title="查看交互 K 线">📈 K线</button>'
                : "";
              const rowColor = effectiveStockColor(st);
              return (
                '<tr class="row-' + escHtml(rowColor) + '" data-market="' + escHtml(st.market) + '">' +
                '<td class="col-sticky"><span class="mkt-badge mkt-' + escHtml(st.market) + '">' + escHtml(st.market_label) + "</span></td>" +
                '<td>' + starBtn + ' <strong>' + escHtml(st.name) + '</strong> <span class="code-tag">' + escHtml(st.code) + "</span></td>" +
                '<td class="nw">' + escHtml(st.sector) +
                (isStockCryptoBanned(st) ? '<div class="sec-sub" style="color:var(--st-red-txt);font-weight:700;">加密关联（42号禁配）</div>' : "") + "</td>" +
                '<td><div><strong>' + escHtml(st.price) + "</strong></div>" +
                (stockQuoteProvenance(st) ? '<div class="sec-sub">' + escHtml(stockQuoteProvenance(st)) + '</div>' : '') +
                formatValuationChips(st) + "</td>" +
                "<td>" + formatDivAhCell(st) + "</td>" +
                "<td>" + stockRatingBadge(st) +
                renderDualTrackMiniRow(st.dual_track, isStockCryptoBanned(st)) +
                (st.rating_day ? '<div class="sec-sub">' + escHtml(st.rating_day) + "</div>" : "") + "</td>" +
                "<td>" + escHtml(st.rating_detail || st.summary) +
                (st.company_disclosures?.summary ? '<div class="sec-sub">' + escHtml(st.company_disclosures.summary) + "</div>" : "") + dBtn +
                ' <a href="' + escHtml(st.report_url) + '" class="nw">手册 →</a></td>' +
                "</tr>"
              );
            })
            .join("");
        }
      }

      if (cardsEl) {
        if (rows.length === 0) {
          cardsEl.innerHTML =
            '<div class="panel-card empty-state">' +
            '<div class="empty-title">未找到匹配的龙头公司</div>' +
            '<div class="empty-sub">尝试放宽筛选组合、更换关键词或切换市场</div>' +
            '<button type="button" class="btn btn-sm" data-action="scr-reset-all">清空所有筛选条件</button>' +
            "</div>";
        } else {
          cardsEl.innerHTML = pageRows
            .map(function (st) {
              const divAh = formatDivAhCell(st);
              const dKey = st.market + ":" + st.code;
              const isStar = WatchlistStore.has("stk_" + st.code);
              const starBtn =
                '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" data-watch-kind="stock" ' +
                'data-watch-id="' + escHtml(dKey) + '" data-watch-kline="' + escHtml("stk_" + st.code) + '" ' +
                'data-watch-code="' + escHtml(st.code) + '" data-watch-name="' + escHtml(st.name) + '" aria-label="切换自选">' +
                (isStar ? "★" : "☆") + "</button>";
              const cardColor = effectiveStockColor(st);
              return (
                '<div class="stock-card scr-mcard sc-' + escHtml(cardColor) + '">' +
                '<div class="sc-top">' +
                '<div class="sc-title">' +
                starBtn +
                '<span class="mkt-badge mkt-' + escHtml(st.market) + '">' + escHtml(st.market_label) + "</span>" +
                "<span>" + escHtml(st.name) + "</span>" +
                '<span class="code-tag">' + escHtml(st.code) + "</span>" +
                "</div>" +
                stockRatingBadge(st) +
                "</div>" +
                '<div class="sc-meta">' +
                "<span><strong>赛道：</strong>" + escHtml(st.sector) +
                (isStockCryptoBanned(st) ? ' · <strong style="color:var(--st-red-txt);">加密关联（42号禁配）</strong>' : "") + "</span>" +
                "<span><strong>最近行情：</strong>" + escHtml([st.price, stockQuoteProvenance(st)].filter(Boolean).join(" · ")) + "</span>" +
                "</div>" +
                formatValuationChips(st) +
                renderDualTrackMiniRow(st.dual_track, isStockCryptoBanned(st)) +
                divAh +
                '<div class="sc-summary">' + escHtml(st.rating_detail || st.summary) +
                (st.company_disclosures?.summary ? '<div class="sec-sub">' + escHtml(st.company_disclosures.summary) + "</div>" : "") + "</div>" +
                '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">' +
                '<div class="etf-act-row">' +
                (st.dossier
                  ? '<button type="button" class="dossier-btn" data-dossier-key="' + escHtml(dKey) + '">7 维档案</button>' +
                    '<button type="button" class="kline-quick-btn" data-dossier-key="' + escHtml(dKey) + '" data-open-tab="kline">📈 K线</button>'
                  : "") +
                "</div>" +
                '<a href="' + escHtml(st.report_url) + '" style="font-size:12.5px;font-weight:700;">全景手册 →</a>' +
                "</div>" +
                "</div>"
              );
            })
            .join("");
        }
      }
      scrPager.renderBar(rows.length);
    }

    let searchTimer = 0;
    if (qInput) {
      qInput.addEventListener("input", function () {
        state.q = qInput.value;
        if (clearBtn) {
          clearBtn.hidden = !state.q;
          clearBtn.style.display = state.q ? "" : "none";
        }
        window.clearTimeout(searchTimer);
        searchTimer = window.setTimeout(function () {
          renderScreener(true);
        }, 60);
      });
    }
    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        window.clearTimeout(searchTimer);
        state.q = "";
        if (qInput) {
          qInput.value = "";
          qInput.focus();
        }
        renderScreener(true);
      });
    }
    if (sectorTray) {
      sectorTray.addEventListener("click", function (e) {
        const toggleBtn = e.target.closest("[data-sector-toggle]");
        if (toggleBtn) {
          state.sectorsExpanded = !state.sectorsExpanded;
          renderSectorControls();
          return;
        }
        const chip = e.target.closest("[data-sector-chip]");
        if (!chip) return;
        const sec = chip.getAttribute("data-sector-chip");
        if (!sec) return;
        if (state.sectors.has(sec)) state.sectors.delete(sec);
        else state.sectors.add(sec);
        renderSectorControls();
        renderScreener(true);
      });
    }
    if (activeFiltersEl) {
      activeFiltersEl.addEventListener("click", function (e) {
        const secBtn = e.target.closest("[data-clear-sector]");
        if (secBtn) {
          state.sectors.delete(secBtn.getAttribute("data-clear-sector"));
          renderSectorControls();
          renderScreener(true);
          return;
        }
        const clrBtn = e.target.closest("[data-clear-filter]");
        if (!clrBtn) return;
        const field = clrBtn.getAttribute("data-clear-filter");
        if (field === "market") {
          state.market = "all";
          renderSectorControls();
        } else if (field === "color") {
          state.color = "all";
        } else if (field === "preset") {
          state.preset = "all";
        } else if (field === "q") {
          state.q = "";
          if (qInput) qInput.value = "";
        }
        renderScreener(true);
      });
    }
    mktBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.market = btn.getAttribute("data-filter-market") || "all";
        renderSectorControls();
        renderScreener(true);
      });
    });
    colBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const col = btn.getAttribute("data-filter-color") || "all";
        state.color = col;
        if (state.preset === "base" && col !== "g") state.preset = "all";
        if (state.preset === "hide-red" && col === "r") state.preset = "all";
        renderScreener(true);
      });
    });
    statTiles.forEach(function (tile) {
      function handleScreenerStatSelect() {
        const col = tile.getAttribute("data-stat-color") || "all";
        state.color = col !== "all" && state.color === col ? "all" : col;
        if (col === "all") state.preset = "all";
        else if (state.preset === "base" && state.color !== "g") state.preset = "all";
        else if (state.preset === "hide-red" && state.color === "r") state.preset = "all";
        renderScreener(true);
      }
      tile.addEventListener("click", handleScreenerStatSelect);
      tile.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleScreenerStatSelect();
        }
      });
    });
    presetBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const p = btn.getAttribute("data-preset") || "all";
        if (p === "all") {
          state.preset = "all";
          state.color = "all";
          if (state.sortKey === "left_score" || state.sortKey === "right_score") {
            state.sortKey = "default";
            state.sortDir = 1;
          }
        } else {
          state.preset = state.preset === p ? "all" : p;
          if (state.preset === "base") state.color = "all";
          if (state.preset === "hide-red" && state.color === "r") state.color = "all";
          if (state.preset === "left-strong-dip" || state.preset === "left-value" || state.preset === "dual-resonance") {
            state.sortKey = "left_score";
            state.sortDir = -1;
          } else if (state.preset === "right-trend") {
            state.sortKey = "right_score";
            state.sortDir = -1;
          }
        }
        renderScreener(true);
      });
    });
    document.querySelectorAll("[data-scr-quick-sort]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const key = btn.getAttribute("data-scr-quick-sort");
        if (state.sortKey === key) {
          state.sortKey = "default";
          state.sortDir = 1;
        } else {
          state.sortKey = key;
          state.sortDir = -1;
        }
        renderScreener(false);
      });
    });
    sortHeaders.forEach(function (th) {
      const target = th.querySelector("button") || th;
      target.addEventListener("click", function () {
        const key = th.getAttribute("data-sort");
        if (state.sortKey === key) {
          state.sortDir *= -1;
        } else {
          state.sortKey = key;
          state.sortDir = key === "div_pct" ? -1 : 1;
        }
        renderScreener(false);
      });
    });
    if (resetBtn) {
      resetBtn.addEventListener("click", resetScreener);
    }

    const dossierModal = document.getElementById("dossier-modal");
    const dossierTitle = document.getElementById("dossier-modal-title");
    const dossierSub = document.getElementById("dossier-modal-sub");
    const dossierBadges = document.getElementById("dossier-modal-badges");
    const dossierBody = document.getElementById("dossier-modal-body");
    const dossierFootLink = document.getElementById("dossier-modal-link");
    const dossierFootDate = document.getElementById("dossier-modal-date");
    const stockByKey = new Map();
    allStocks.forEach(function (st) {
      stockByKey.set(st.market + ":" + st.code, st);
    });

    function resolveStockKeyFromHash(rawKey) {
      const target = String(rawKey || "").trim();
      if (!target) return "";
      const direct = stockByKey.get(target);
      if (direct && direct.dossier) return direct.market + ":" + direct.code;
      const byDossierKey = allStocks.find(function (st) {
        return st && st.dossier && String(st.dossier_key || "") === target;
      });
      if (byDossierKey) return byDossierKey.market + ":" + byDossierKey.code;
      const targetUpper = target.toUpperCase();
      const byKeyCi = allStocks.find(function (st) {
        if (!st || !st.dossier) return false;
        const composite = (st.market + ":" + st.code).toUpperCase();
        const dKeyStr = String(st.dossier_key || "").toUpperCase();
        return composite === targetUpper || (dKeyStr && dKeyStr === targetUpper);
      });
      if (byKeyCi) return byKeyCi.market + ":" + byKeyCi.code;
      const bare = target.replace(/^stk_/i, "");
      const bareUpper = bare.toUpperCase();
      const byExactCode = allStocks.find(function (st) {
        return st && st.dossier && String(st.code || "") === bare;
      });
      if (byExactCode) return byExactCode.market + ":" + byExactCode.code;
      const byCodeCi = allStocks.find(function (st) {
        if (!st || !st.dossier) return false;
        const codeUpper = String(st.code || "").toUpperCase();
        if (codeUpper === bareUpper) return true;
        if (codeUpper.endsWith(".HK") && codeUpper.replace(/\.HK$/, "") === bareUpper.replace(/\.HK$/, "").padStart(5, "0")) {
          return true;
        }
        return false;
      });
      return byCodeCi ? byCodeCi.market + ":" + byCodeCi.code : "";
    }

    function openStockDossierFromHash(rawKey, tab) {
      const resolvedKey = resolveStockKeyFromHash(rawKey);
      if (!resolvedKey) return false;
      const listIdx = currentFilteredStocks.findIndex(function (s) {
        return s && (s.market + ":" + s.code) === resolvedKey;
      });
      if (listIdx >= 0 && scrPager && typeof scrPager.goToIndex === "function") {
        scrPager.goToIndex(listIdx);
      }
      const alreadyOpen = !!(dossierModal && dossierModal.classList.contains("open"));
      openStockDossier(resolvedKey, tab || "dossier", alreadyOpen);
      return true;
    }
    const DOSSIER_DIMS = [
      ["moat", "① 护城河与商业拆解"],
      ["financials", "② 财务质量、现金流与债墙"],
      ["valuation_anchor", "③ 当期估值核查与同业比较"],
      ["shareholder_flow", "④ 股东回报、回购与筹码微结构"],
      ["catalysts", "⑤ 核心催化与 90 天排雷日历"],
      ["bear_case", "⑥ 空头证伪与下行风险底线"],
      ["action_etf", "⑦ 执行纪律、风控锁与核对通道"],
    ];

    let activeDossierChart = null;
    let currentDossierKey = "";
    let currentDossierTab = "dossier";
    function destroyDossierChart() {
      if (activeDossierChart) {
        try { activeDossierChart.destroy(); } catch (_) {}
        activeDossierChart = null;
      }
    }

    function getStockNavList() {
      const filtered = currentFilteredStocks.filter(function (s) { return !!(s && s.dossier); });
      if (filtered.some(function (s) { return s.market + ":" + s.code === currentDossierKey; })) {
        return filtered;
      }
      return allStocks.filter(function (s) { return !!(s && s.dossier); });
    }

    function syncStockStepButtons() {
      if (!dossierModal) return;
      const navList = getStockNavList();
      const idx = navList.findIndex(function (s) { return s.market + ":" + s.code === currentDossierKey; });
      const prevBtn = dossierModal.querySelector('[data-drawer-step="-1"]');
      const nextBtn = dossierModal.querySelector('[data-drawer-step="1"]');
      const posEl = dossierModal.querySelector("[data-drawer-pos]");
      if (prevBtn) prevBtn.disabled = idx <= 0;
      if (nextBtn) nextBtn.disabled = idx < 0 || idx >= navList.length - 1;
      if (posEl) posEl.textContent = idx >= 0 ? (idx + 1) + " / " + navList.length : "";
    }

    function stepStockDossier(delta) {
      if (!dossierModal || !dossierModal.classList.contains("open")) return;
      const navList = getStockNavList();
      if (navList.length <= 1) return;
      const idx = navList.findIndex(function (s) { return s.market + ":" + s.code === currentDossierKey; });
      if (idx < 0) return;
      const nextIdx = idx + delta;
      if (nextIdx < 0 || nextIdx >= navList.length) return;
      const nextSt = navList[nextIdx];
      const nextKey = nextSt.market + ":" + nextSt.code;
      const listIdx = currentFilteredStocks.findIndex(function (s) { return s.market + ":" + s.code === nextKey; });
      scrPager.goToIndex(listIdx >= 0 ? listIdx : nextIdx);
      openStockDossier(nextKey, currentDossierTab, true);
    }

    function openStockDossier(key, initialTab, keepOpen) {
      const st = stockByKey.get(key);
      if (!st || !st.dossier || !dossierModal) return;
      destroyDossierChart();
      const d = st.dossier;
      const dKey = st.market + ":" + st.code;
      currentDossierKey = dKey;
      const klineSym = "stk_" + st.code;
      const isStar = WatchlistStore.has(klineSym);
      if (dossierTitle) dossierTitle.textContent = st.name + " (" + st.code + ")";
      if (dossierSub) {
        dossierSub.textContent =
          st.sector + " ｜ " + [st.price, stockQuoteProvenance(st)].filter(Boolean).join(" · ");
      }
      if (dossierBadges) {
        const isCore = d.depth_tier === "core_deep";
        dossierBadges.innerHTML =
          '<span class="mkt-badge mkt-' + escHtml(st.market) + '">' + escHtml(st.market_label) + "</span>" +
          stockRatingBadge(st) +
          '<span class="dossier-depth-badge ' + (isCore ? "depth-core" : "depth-std") + '">' +
          (isCore ? "核心旗舰 7 维全拆解" : "池内标准 7 维档案") + "</span>" +
          '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" data-watch-kind="stock" ' +
          'data-watch-id="' + escHtml(dKey) + '" data-watch-kline="' + escHtml(klineSym) + '" ' +
          'data-watch-code="' + escHtml(st.code) + '" data-watch-name="' + escHtml(st.name) + '" aria-label="切换自选">' +
          (isStar ? "★" : "☆") + "</button>";
      }
      const startTab = initialTab === "kline" ? "kline" : "dossier";
      currentDossierTab = startTab;
      if (dossierBody) {
        const citedFields = new Set((Array.isArray(d.evidence) ? d.evidence : []).map(function (item) {
          return item.field;
        }));
        const isCryptoBanned = isStockCryptoBanned(st);
        const ce = !isCryptoBanned && st.causal_eval && typeof st.causal_eval === "object" ? st.causal_eval : null;
        const priceBasis = ce?.evidence_assessment?.price_evidence || {};
        const historyThrough = priceBasis.risk_history_through;
        const riskNote = priceBasis.risk_status !== "current" && historyThrough
          ? '<p class="sec-sub">本期风险区间待核。历史样本截至 ' + escHtml(historyThrough) + '。</p>' : "";
        const cryptoBanModalHtml = isCryptoBanned
          ? '<div class="modal-causal-box" style="border-color:var(--st-red-brd);background:var(--st-red-bg);color:var(--st-red-txt);">' +
            '<div class="modal-causal-head" style="color:var(--st-red-txt);">⛔ 42号禁配 · 0%｜加密关联（42号禁配）</div>' +
            '<p style="margin:6px 0 0;font-size:13px;">依据央行《银发〔2026〕42号》文及境内合规红线，虚拟货币相关资产与高度加密关联标的严格执行 <strong>0% 配置</strong>；本系统隐藏因果估值偏离读数，仅保留只读观察档案。</p>' +
            "</div>"
          : "";
        const paradigmDrawerHtml = renderParadigmDrawerHtml(st, isCryptoBanned);
        const causalModalHtml = ce
          ? '<div class="modal-causal-box">' +
            '<div class="modal-causal-head">本期估值与风险依据</div>' +
            formatValuationChips(st) +
            (ce.drivers_txt ? '<div class="modal-causal-drv"><strong>主导因果因子：</strong>' + escHtml(ce.drivers_txt) + "</div>" : "") +
            riskNote +
            "</div>"
          : "";
        const dossierGridHtml =
          cryptoBanModalHtml +
          renderDualTrackModalBox(st.dual_track, isCryptoBanned) +
          paradigmDrawerHtml +
          companyDisclosuresHtml(st.company_disclosures) +
          (st.later_fundamentals ? stockFundamentalsHtml({ fundamentals: st.later_fundamentals }, "正文截点后的财报核查") : '') +
          stockFundamentalsHtml(ce?.evidence_assessment) +
          causalModalHtml +
          '<div class="dossier-dim"><h4>本次价格与估值核查</h4><p>' + escHtml(st.valuation) +
          (st.annual_source && /^https:\/\//i.test(st.annual_source) ? ' · <a href="' + escHtml(st.annual_source) + '">年报原件</a>' : "") +
          '</p>' +
          (st.research_benchmark ? '<p>相对表现的比较基准为' + escHtml(st.research_benchmark) + '。</p>' : '') +
          (st.price_note ? '<p>' + escHtml(st.price_note) + '</p>' : '') +
          (st.issuer_quote_source ? '<p><a href="' + escHtml(st.issuer_quote_source) + '">核对公司公布的行情或除息资料</a></p>' : '') +
          (st.confirmed_price_sources?.length ? '<p>' + st.confirmed_price_sources.map(function (url, index) {
            return sourceLink({ url: url }, "核对收盘来源 " + (index + 1));
          }).join(" · ") + '</p>' : '') +
          (st.rating_detail ? '<p>' + escHtml(st.rating_detail) + '</p>' : '') +
          '</div><h4>公司资料 · 档案编辑日 ' + escHtml(d.updated_at || "日期待核") + '</h4><p class="sec-sub">行情与研究资料分别更新，下列日期为各栏最近附证日期。</p>' +
          '<div class="dossier-grid">' +
          DOSSIER_DIMS.map(function (pair) {
            const key = pair[0];
            const rawVal = d[key];
            const fieldDate = (Array.isArray(d.evidence) ? d.evidence : [])
              .filter(function (item) { return item.field === key && item.as_of; })
              .map(function (item) { return item.as_of; }).sort().pop();
            let val = rawVal;
            let isLiveSynth = false;
            if (!val) {
              if (key === "valuation_anchor") {
                const liveParts = [
                  st.valuation,
                  st.rating_label ? "同业定位：" + st.rating_label : "",
                  st.rating_detail,
                  st.div_label,
                  isFiniteNum(st.ah_pct) ? "A/H 溢价 " + (st.ah_pct >= 0 ? "+" : "") + st.ah_pct.toFixed(1) + "%" : "",
                ].filter(Boolean);
                val = liveParts.length > 0
                  ? liveParts.join(" · ")
                  : "当期估值锚与同业分位核验待补（已隔离历史静态目标价，请以上方当期收盘与同业估值核查为准）。";
                isLiveSynth = true;
              } else if (key === "action_etf") {
                const isGl = isStockGoldLocked(st);
                const dtS = st.dual_track && typeof st.dual_track === "object" ? st.dual_track : null;
                const actParts = [];
                if (isCryptoBanned) {
                  actParts.push("⛔ 加密关联（42号禁配）：依据央行《银发〔2026〕42号》文，境内配置严格锁定 0%，仅作只读观察。");
                } else if (dtS && dtS.hard_block) {
                  actParts.push("⛔ Layer-0 硬排雷禁买（0%）：" + (dtS.hard_block_reason || "触发财报/信用/合规硬护栏，严禁左侧抄底或右侧追高。"));
                } else if (isGl && st.gold_new_buy_blocked !== false) {
                  actParts.push("🛑 黄金右侧红灯锁（金矿股 0%）：实物黄金底仓与金矿股分开，金矿股新仓上限为 0%。");
                } else if (dtS && dtS.combined_label) {
                  actParts.push(dtS.action_authorized === true ? dtS.combined_label : "仅作研究观察，不提供个股交易方案。");
                  if (st.action_label && st.action_label !== "评级待核" && st.action_label !== "评级暂待核验") {
                    actParts.push("当期同业定位：" + st.action_label);
                  }
                } else if (st.action_label) {
                  actParts.push("当期同业定位：" + st.action_label);
                }
                const discNote = st.disclosure_display || st.disclosure_summary;
                if (discNote) actParts.push(discNote);
                actParts.push("执行请严守当期所属市场仓位上限与单股集中度红线。");
                val = actParts.filter(Boolean).join(" · ");
                isLiveSynth = true;
              } else {
                val = "暂无补充";
              }
            }
            return (
              '<div class="dossier-dim">' +
              '<div class="dossier-dim-lbl">' + escHtml(pair[1]) +
              (rawVal && !isLiveSynth && fieldDate ? ' <span class="sec-sub">· ' + escHtml(fieldDate) + '</span>' : "") +
              (rawVal && !isLiveSynth && !citedFields.has(key) ? ' <span class="sec-sub">· 本栏未附直接出处</span>' : "") + "</div>" +
              '<div class="dossier-dim-txt">' + escHtml(val) + "</div>" +
              "</div>"
            );
          }).join("") +
          "</div>" + researchEvidenceHtml(d.evidence) + assetEvidenceLink(dKey) +
          (isLabSiteProfile()
            ? '<a class="btn btn-sm" href="equity-accuracy.html?stock=' + encodeURIComponent(st.code) + '#candidate-stocks">核对这只股票的估值与预测历史 →</a>'
            : "");
        dossierBody.innerHTML =
          '<div class="modal-tab-bar">' +
          '<div class="modal-tab-group" role="tablist" style="display:flex;gap:6px;flex-wrap:wrap;">' +
          '<button type="button" role="tab" aria-selected="' + (startTab === "dossier" ? "true" : "false") + '" class="modal-tab-btn' + (startTab === "dossier" ? " active" : "") + '" data-modal-tab="dossier">📋 7 维机构深研</button>' +
          '<button type="button" role="tab" aria-selected="' + (startTab === "kline" ? "true" : "false") + '" class="modal-tab-btn' + (startTab === "kline" ? " active" : "") + '" data-modal-tab="kline">📈 互动 K 线与技术指标</button>' +
          "</div>" +
          '<a class="btn btn-sm modal-tab-ext" href="charts.html#sym=' + encodeURIComponent(klineSym) + '">全屏终端 ↗</a>' +
          "</div>" +
          '<div class="modal-tab-pane" data-modal-pane="dossier"' + (startTab === "kline" ? " hidden" : "") + ">" + dossierGridHtml + "</div>" +
          '<div class="modal-tab-pane" data-modal-pane="kline"' + (startTab !== "kline" ? " hidden" : "") + ">" +
          '<div class="kline-mount" id="dossier-kline-mount"></div></div>';
        dossierBody.scrollTop = 0;

        function mountDossierKline() {
          const mountEl = document.getElementById("dossier-kline-mount");
          if (!mountEl || !window.GIRKline) return;
          if (!activeDossierChart) {
            activeDossierChart = window.GIRKline.mount(mountEl, {
              symbolId: klineSym,
              height: 310,
              mode: "modal",
              anchorLow: st.anchor_low,
              anchorHigh: st.anchor_high,
              goldLocked: isStockGoldLocked(st),
              dualTrack: isCryptoBanned ? null : (st.dual_track || null),
            });
          } else {
            activeDossierChart.resize();
          }
        }

        dossierBody.querySelectorAll("[data-modal-tab]").forEach(function (tBtn) {
          tBtn.addEventListener("click", function () {
            const target = tBtn.getAttribute("data-modal-tab");
            currentDossierTab = target === "kline" ? "kline" : "dossier";
            dossierBody.querySelectorAll("[data-modal-tab]").forEach(function (b) {
              const isAct = b === tBtn;
              b.classList.toggle("active", isAct);
              b.setAttribute("aria-selected", isAct ? "true" : "false");
            });
            dossierBody.querySelectorAll("[data-modal-pane]").forEach(function (p) {
              p.hidden = p.getAttribute("data-modal-pane") !== target;
            });
            if (target === "kline") {
              window.requestAnimationFrame(mountDossierKline);
            }
          });
        });
        if (startTab === "kline") {
          window.requestAnimationFrame(mountDossierKline);
        }
      }
      if (dossierFootLink) dossierFootLink.setAttribute("href", st.report_url || "#");
      if (dossierFootDate) {
        const fallbackDate = dossierFootDate.getAttribute("data-default-date") || "最新班次";
        const edDate = String(st.edition_as_of || "").trim();
        const bmDate = String(st.benchmark_time || "").trim();
        const edKey = parseLooseDateKey(edDate);
        const bmKey = parseLooseDateKey(bmDate);
        const fbKey = parseLooseDateKey(fallbackDate);
        let leadPrefix = "";
        if (edDate && edKey >= bmKey) {
          leadPrefix = "本刊截点：" + edDate + " ｜ ";
        } else if (fbKey > bmKey && fbKey > 0) {
          leadPrefix = "本刊截点：" + fallbackDate + " ｜ ";
        } else if (bmDate) {
          leadPrefix = "当期基线：" + bmDate + " ｜ ";
        }
        dossierFootDate.textContent = leadPrefix + "档案编辑日期：" + (d.updated_at || fallbackDate);
      }
      function resetDossierScroll() {
        if (dossierBody) dossierBody.scrollTop = 0;
        if (dossierModal) {
          dossierModal.scrollTop = 0;
          const dlg = dossierModal.querySelector(".dossier-dialog");
          if (dlg) dlg.scrollTop = 0;
        }
      }

      syncStockStepButtons();
      if (dossierBadges) dossierBadges.scrollLeft = 0;
      resetDossierScroll();
      if (!keepOpen || !dossierModal.classList.contains("open")) {
        const closeBtn = dossierModal.querySelector("[data-action='close-dossier']");
        showDialog(dossierModal, closeBtn);
      }
      resetDossierScroll();
      if (typeof window.requestAnimationFrame === "function") {
        window.requestAnimationFrame(resetDossierScroll);
      }
    }

    if (dossierModal) {
      dossierModal._girStep = stepStockDossier;
      dossierModal._girClose = function () { destroyDossierChart(); hideDialog(dossierModal); };
      document.querySelectorAll("[data-action='close-dossier']").forEach(function (b) {
        b.addEventListener("click", dossierModal._girClose);
      });
      dossierModal.addEventListener("click", function (e) {
        const stepBtn = e.target.closest("[data-drawer-step]");
        if (stepBtn && !stepBtn.disabled) {
          e.preventDefault();
          const delta = parseInt(stepBtn.getAttribute("data-drawer-step") || "0", 10);
          if (delta) stepStockDossier(delta);
          return;
        }
        if (e.target === dossierModal) { dossierModal._girClose(); }
      });
    }

    [tbody, cardsEl].forEach(function (container) {
      if (!container) return;
      container.addEventListener("click", function (e) {
        if (e.target.closest("[data-action='scr-reset-all']")) {
          resetScreener();
          return;
        }
        const dBtn = e.target.closest("[data-dossier-key]");
        if (dBtn) {
          openStockDossier(dBtn.getAttribute("data-dossier-key"), dBtn.getAttribute("data-open-tab") || "dossier");
          return;
        }
        if (container === tbody && !e.target.closest("button, a, input, select, label, .star-btn")) {
          if (window.getSelection && String(window.getSelection()).trim()) return;
          const tr = e.target.closest("tr");
          const rowBtn = tr ? tr.querySelector("[data-dossier-key]") : null;
          if (rowBtn) {
            openStockDossier(rowBtn.getAttribute("data-dossier-key"), "dossier");
          }
        }
      });
    });

    /* 10B. 27-Pair A/H After-Tax Dividend & Arbitrage Matrix View on screener.html */
    const scrViewBtns = Array.from(document.querySelectorAll("[data-scr-view]"));
    const scrSubnavLinks = Array.from(document.querySelectorAll('.subnav-bar a[href*="screener.html"]'));
    const scrPoolPane = document.getElementById("scr-view-pool");
    const scrAhPane = document.getElementById("scr-view-ah");
    const ahDataEl = document.getElementById("ah-matrix-data");
    const ahTbody = document.getElementById("ah-matrix-tbody");
    const ahCardsEl = document.getElementById("ah-matrix-cards");
    const ahCountEl = document.getElementById("ah-matrix-count");
    const ahFilterBtns = Array.from(document.querySelectorAll("[data-ah-filter]"));
    const ahHoldBtns = Array.from(document.querySelectorAll("[data-ah-hold]"));
    let ahRowsAll = [];
    let ahFilter = "all";
    let ahHold = ">1y";
    let ahSortKey = "ah_premium_pct";
    let ahSortDir = -1;
    let ahMobileSortBar = null;
    const ahDesktopSortHint = scrAhPane
      ? Array.from(scrAhPane.querySelectorAll(".screener-bar .sec-sub")).find(function (el) {
          return String(el.textContent || "").indexOf("点击表头") !== -1;
        }) || null
      : null;

    function syncAhMobileSortUI() {
      const isMobile = window.innerWidth <= 768;
      if (ahDesktopSortHint) {
        ahDesktopSortHint.hidden = isMobile;
      }
      if (!scrAhPane) return;
      if (!ahMobileSortBar) {
        const barHost = scrAhPane.querySelector(".screener-bar");
        if (barHost && barHost.parentNode) {
          ahMobileSortBar = document.createElement("div");
          ahMobileSortBar.className = "ah-mobile-sort-bar";
          ahMobileSortBar.setAttribute("role", "group");
          ahMobileSortBar.setAttribute("aria-label", "A/H 矩阵移动端排序");
          ahMobileSortBar.style.cssText = "display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:8px;";
          ahMobileSortBar.addEventListener("click", function (e) {
            const btn = e.target.closest("[data-ah-mobile-sort]");
            if (!btn) return;
            const k = btn.getAttribute("data-ah-mobile-sort");
            if (ahSortKey === k) ahSortDir *= -1;
            else { ahSortKey = k; ahSortDir = -1; }
            renderAhMatrix();
          });
          barHost.insertAdjacentElement("afterend", ahMobileSortBar);
        }
      }
      if (ahMobileSortBar) {
        ahMobileSortBar.hidden = !isMobile;
        ahMobileSortBar.style.display = isMobile ? "flex" : "none";
        const premAct = ahSortKey === "ah_premium_pct";
        const spreadAct = ahSortKey === "net_div_spread";
        ahMobileSortBar.innerHTML =
          '<span class="sec-sub">排序：</span>' +
          '<button type="button" class="filter-pill' + (premAct ? " active" : "") + '" data-ah-mobile-sort="ah_premium_pct" aria-pressed="' + String(premAct) + '">A/H 溢价率 ' + (premAct ? (ahSortDir === 1 ? "▲" : "▼") : "⇅") + "</button>" +
          '<button type="button" class="filter-pill' + (spreadAct ? " active" : "") + '" data-ah-mobile-sort="net_div_spread" aria-pressed="' + String(spreadAct) + '">税后息差 ' + (spreadAct ? (ahSortDir === 1 ? "▲" : "▼") : "⇅") + "</button>";
      }
    }

    function ahTaxRateForHold(bucket) {
      if (bucket === "<=1m") return 0.20;
      if (bucket === "1m-1y") return 0.10;
      return 0.0;
    }

    function ahHoldLabel(bucket) {
      if (bucket === "<=1m") return "A 持有≤1月(20%税)";
      if (bucket === "1m-1y") return "A 持有1月–1年(10%税)";
      return "A 持有>1年免税";
    }

    function ahEffectiveMetrics(r) {
      const aTax = ahTaxRateForHold(ahHold);
      const aNet = isFiniteNum(r.a_div_pct) ? r.a_div_pct * (1 - aTax) : null;
      const hNet = isFiniteNum(r.h_connect_after_tax_div) ? r.h_connect_after_tax_div : null;
      const effSpread =
        aNet != null && hNet != null && !r.h_local_cash && !r.h_tax_pending && !r.no_cash_dividend && !r.h_not_eligible
          ? Math.round((hNet - aNet) * 1000) / 1000
          : isFiniteNum(r.net_div_spread) && ahHold === ">1y"
          ? r.net_div_spread
          : null;
      return { aNet: aNet, effSpread: effSpread };
    }

    if (ahDataEl) {
      try {
        const parsedAh = JSON.parse(ahDataEl.textContent || "[]");
        if (Array.isArray(parsedAh)) ahRowsAll = parsedAh;
      } catch (_) {}
    }

    function renderAhMatrix() {
      if ((!ahTbody && !ahCardsEl) || ahRowsAll.length === 0) return;
      ahFilterBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-ah-filter") || "all") === ahFilter);
      });
      ahHoldBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-ah-hold") || ">1y") === ahHold);
      });
      document.querySelectorAll("[data-ah-sort]").forEach(function (th) {
        const k = th.getAttribute("data-ah-sort");
        const isAct = k === ahSortKey;
        th.setAttribute("aria-sort", isAct ? (ahSortDir === 1 ? "ascending" : "descending") : "none");
        th.setAttribute("data-sort-dir", isAct ? (ahSortDir === 1 ? "asc" : "desc") : "");
        const btn = th.querySelector("button");
        if (btn) {
          const base = btn.textContent.replace(/\s*[⇅▲▼]\s*$/, "");
          btn.textContent = base + " " + (isAct ? (ahSortDir === 1 ? "▲" : "▼") : "⇅");
        }
      });
      let rows = ahRowsAll.filter(function (r) {
        const m = ahEffectiveMetrics(r);
        if (ahFilter === "a-cheaper") return isFiniteNum(r.ah_premium_pct) && r.ah_premium_pct < 0;
        if (ahFilter === "hk-connect-wins") return isFiniteNum(m.effSpread) && m.effSpread > 0;
        if (ahFilter === "a-div-wins") return isFiniteNum(m.effSpread) && m.effSpread < 0;
        if (ahFilter === "high-prem") return isFiniteNum(r.ah_premium_pct) && r.ah_premium_pct >= 50;
        return true;
      });
      rows = rows.slice().sort(function (a, b) {
        const va = ahSortKey === "net_div_spread" ? ahEffectiveMetrics(a).effSpread : a[ahSortKey];
        const vb = ahSortKey === "net_div_spread" ? ahEffectiveMetrics(b).effSpread : b[ahSortKey];
        if (isFiniteNum(va) && isFiniteNum(vb)) {
          if (ahSortKey === "net_div_spread" && a.dividend_period !== b.dividend_period) {
            return String(b.dividend_period || "").localeCompare(String(a.dividend_period || ""));
          }
          return (va - vb) * ahSortDir;
        }
        if (isFiniteNum(va)) return -1;
        if (isFiniteNum(vb)) return 1;
        return String(a.name || "").localeCompare(String(b.name || ""), "zh-Hans-CN") * ahSortDir;
      });
      if (ahCountEl) {
        ahCountEl.textContent = "显示 " + rows.length + " / " + ahRowsAll.length + " 对 A/H 孪生股（" + ahHoldLabel(ahHold) + "）";
      }
      syncAhMobileSortUI();
      const prepared = rows.map(function (r) {
        const eff = ahEffectiveMetrics(r);
        const prem = isFiniteNum(r.ah_premium_pct) ? r.ah_premium_pct : null;
        const premCls = prem != null && prem < 0 ? "ah-pill ah-disc" : "ah-pill ah-prem";
        const premTxt = prem != null ? (prem >= 0 ? "+" : "") + prem.toFixed(1) + "%" : "—";
        const barPct = prem != null ? Math.min(100, Math.round((Math.abs(prem) / 120) * 100)) : 0;
        const barHtml =
          prem == null
            ? "—"
            : prem < 0
            ? '<div class="ah-bi-track"><div class="ah-bi-left"><span class="ah-bi-fill ah-bi-disc" style="width:' + barPct + '%;"></span></div><div class="ah-bi-right"></div></div>'
            : '<div class="ah-bi-track"><div class="ah-bi-left"></div><div class="ah-bi-right"><span class="ah-bi-fill ah-bi-prem" style="width:' + barPct + '%;"></span></div></div>';
        const aDiv = isFiniteNum(eff.aNet) ? eff.aNet.toFixed(2) + "%" : "—";
        const hValue = r.h_local_cash || r.h_tax_pending || r.no_cash_dividend ? r.h_div_pct : r.h_connect_after_tax_div;
        const hDividend = isFiniteNum(hValue) ? hValue.toFixed(2) + "%" : "—";
        let hDividendLabel = "H 港股通税后";
        if (r.h_local_cash) hDividendLabel = "H 香港登记股东税前";
        else if (r.h_tax_pending) hDividendLabel = "H 港股通税前";
        else if (r.no_cash_dividend) hDividendLabel = "H 本期现金股息";
        else if (r.h_not_eligible) hDividendLabel = "H 本期分派不适用";
        const taxTag = isFiniteNum(hValue) && !r.h_local_cash && !r.no_cash_dividend && r.h_tax_rate_pct
          ? "（按 " + r.h_tax_rate_pct + "% 测算）" : "";
        let spreadTxt = r.no_cash_dividend ? "两地本期均未派息" : "同口径股息待核";
        if (r.h_not_eligible) spreadTxt = "H 股本期未参与分派";
        if (isFiniteNum(eff.effSpread)) {
          const spread = eff.effSpread;
          spreadTxt = spread === 0 ? "税后息差持平"
            : (spread > 0 ? "港股通高 " : "A股高 ") + Math.abs(spread).toFixed(2) + " 个百分点";
        }
        const dividendSources = r.dividend_sources || {};
        const dividendNoteHtml = escHtml(r.dividend_basis || "股息资料待核") + ["a", "h"].map(function (side) {
          const urls = Array.isArray(dividendSources[side]) ? dividendSources[side] : [];
          return urls.map(function (url, index) {
            const label = side.toUpperCase() + " 股息来源" + (urls.length > 1 ? " " + (index + 1) : "");
            return typeof url === "string" && url.startsWith("https://")
              ? ' <a href="' + escHtml(url) + '">' + label + "</a>"
              : "";
          }).join("");
        }).join("");
        const hReceipt = r.h_quote_received_at && !r.quote_date
          ? '<div class="sec-sub">' + escHtml("港股交易日 " + r.h_quote_date + " · 收件 " + r.h_quote_received_at) +
            (typeof r.h_quote_url === "string" && r.h_quote_url.startsWith("https://")
              ? ' <a href="' + escHtml(r.h_quote_url) + '">H 收盘来源</a>' : "") + "</div>"
          : "";
        const quoteProvenance = escHtml([r.quote_date || "同日行情待核", r.quote_source].filter(Boolean).join(" · ")) +
          [["收盘来源", r.quote_urls], ["报价原始行", r.quote_replay_urls]].map(function (entry) {
            const urls = entry[1] || {};
            return ["a", "h"].map(function (side) {
              const url = urls[side];
              return typeof url === "string" && url.startsWith("https://")
                ? ' <a href="' + escHtml(url) + '">' + side.toUpperCase() + " " + entry[0] + "</a>"
                : "";
            }).join("");
          }).join("") + hReceipt;
        const btns = [];
        if (r.a_key) btns.push('<button type="button" class="dossier-btn" style="margin-left:0;" data-dossier-key="' + escHtml(r.a_key) + '">A 7维</button>');
        if (r.h_key) btns.push('<button type="button" class="dossier-btn" style="margin-left:0;" data-dossier-key="' + escHtml(r.h_key) + '">H 7维</button>');
        if (r.a_key) {
          btns.push('<button type="button" class="kline-quick-btn" data-dossier-key="' + escHtml(r.a_key) + '" data-open-tab="kline">📈 A股K线</button>');
        } else if (r.a_sym_id) {
          btns.push('<a class="kline-quick-btn" href="charts.html#sym=' + encodeURIComponent(r.a_sym_id) + '">📈 A股K线</a>');
        }
        if (r.h_key) {
          btns.push('<button type="button" class="kline-quick-btn" data-dossier-key="' + escHtml(r.h_key) + '" data-open-tab="kline">📈 H股K线</button>');
        } else if (r.h_sym_id) {
          btns.push('<a class="kline-quick-btn" href="charts.html#sym=' + encodeURIComponent(r.h_sym_id) + '">📈 H股K线</a>');
        }
        if (btns.length === 0) {
          btns.push('<span class="sec-sub">—</span>');
        }
        let verdictLabel = r.verdict_label || "均衡";
        let verdictTone = r.verdict_tone || "neutral";
        if (isFiniteNum(eff.effSpread) && ahHold !== ">1y") {
          if (eff.effSpread >= 0.35) {
            verdictLabel = "港股通税后占优";
            verdictTone = "hk";
          } else if (eff.effSpread <= -0.35) {
            verdictLabel = "A股税后占优";
            verdictTone = "a";
          } else {
            verdictLabel = "两地税后接近";
            verdictTone = "neutral";
          }
        }
        return {
          r: r,
          premCls: premCls,
          premTxt: premTxt,
          barHtml: barHtml,
          aDiv: aDiv,
          hDividend: hDividend,
          hDividendLabel: hDividendLabel,
          taxTag: taxTag,
          spreadTxt: spreadTxt,
          verdictLabel: verdictLabel,
          verdictTone: verdictTone,
          dividendNoteHtml: dividendNoteHtml,
          quoteProvenance: quoteProvenance,
          btnsHtml: btns.join(""),
        };
      });

      if (ahTbody) {
        if (prepared.length === 0) {
          ahTbody.innerHTML =
            '<tr><td colspan="6"><div class="empty-state">' +
            '<div class="empty-title">当前筛选条件下暂无匹配 A/H 孪生股</div>' +
            '<div class="empty-sub">点击「全部」查看完整 A/H 比价矩阵</div>' +
            "</div></td></tr>";
        } else {
          ahTbody.innerHTML = prepared
            .map(function (x) {
              const r = x.r;
              return (
                "<tr>" +
                '<td><strong>' + escHtml(r.name) + '</strong><div class="sec-sub">' + escHtml(r.a_code) + " / " + escHtml(r.h_code) + "</div></td>" +
                '<td><div>A: ' + escHtml(r.a_price || "—") + '</div><div>H: ' + escHtml(r.h_price || "—") + '</div><div class="sec-sub">' + x.quoteProvenance + "</div></td>" +
                '<td><span class="' + x.premCls + '">' + escHtml(x.premTxt) + "</span>" + x.barHtml + "</td>" +
                '<td><div>' + escHtml(ahHoldLabel(ahHold)) + ': <strong>' + escHtml(x.aDiv) + '</strong></div><div class="sec-sub">' + escHtml(x.hDividendLabel) + '：<strong>' + escHtml(x.hDividend) + "</strong>" + escHtml(x.taxTag) + '</div><div class="sec-sub">' + x.dividendNoteHtml + "</div></td>" +
                '<td><div><span class="ah-verdict-pill ah-v-' + escHtml(x.verdictTone) + '">' + escHtml(x.verdictLabel) + '</span></div><div class="sec-sub">' + escHtml(x.spreadTxt) + "</div></td>" +
                '<td><div class="etf-act-row">' + x.btnsHtml + "</div></td>" +
                "</tr>"
              );
            })
            .join("");
        }
      }

      if (ahCardsEl) {
        if (prepared.length === 0) {
          ahCardsEl.innerHTML =
            '<div class="panel-card empty-state">' +
            '<div class="empty-title">当前筛选条件下暂无匹配 A/H 孪生股</div>' +
            '<div class="empty-sub">点击「全部」查看完整 A/H 比价矩阵</div>' +
            "</div>";
        } else {
          ahCardsEl.innerHTML = prepared
            .map(function (x) {
              const r = x.r;
              return (
                '<article class="ah-mcard">' +
                '<div class="ah-mcard-head">' +
                '<div><strong>' + escHtml(r.name) + '</strong><div class="sec-sub">' + escHtml(r.a_code) + " / " + escHtml(r.h_code) + "</div></div>" +
                '<div style="text-align:right;"><span class="' + x.premCls + '">AH ' + escHtml(x.premTxt) + "</span>" + x.barHtml + "</div>" +
                "</div>" +
                '<div class="ah-mcard-grid">' +
                '<div><div>A 股参考：<strong>' + escHtml(r.a_price || "—") + '</strong></div><div>H 股参考：<strong>' + escHtml(r.h_price || "—") + '</strong></div><div class="sec-sub">' + x.quoteProvenance + "</div></div>" +
                '<div><div>' + escHtml(ahHoldLabel(ahHold)) + '：<strong>' + escHtml(x.aDiv) + '</strong></div><div>' + escHtml(x.hDividendLabel) + '：<strong>' + escHtml(x.hDividend) + "</strong>" + escHtml(x.taxTag) + '</div><div class="sec-sub">' + x.dividendNoteHtml + "</div></div>" +
                "</div>" +
                '<div class="ah-mcard-actions">' +
                '<div><span class="ah-verdict-pill ah-v-' + escHtml(x.verdictTone) + '">' + escHtml(x.verdictLabel) + '</span> <span class="sec-sub">' + escHtml(x.spreadTxt) + "</span></div>" +
                '<div class="etf-act-row">' + x.btnsHtml + "</div>" +
                "</div>" +
                "</article>"
              );
            })
            .join("");
        }
      }
    }

    function closeOpenDossierModal() {
      const dModal = document.getElementById("dossier-modal");
      if (dModal && dModal.classList.contains("open")) {
        if (typeof dModal._girClose === "function") dModal._girClose();
        else hideDialog(dModal);
      }
    }

    function setScreenerView(viewName, syncHash) {
      const isAh = viewName === "ah-matrix";
      if (isAh) closeOpenDossierModal();
      scrViewBtns.forEach(function (b) {
        const isAct = (b.getAttribute("data-scr-view") || "pool") === (isAh ? "ah-matrix" : "pool");
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", isAct ? "true" : "false");
      });
      scrSubnavLinks.forEach(function (a) {
        const href = a.getAttribute("href") || "";
        const isAhLink = href.indexOf("view=ah-matrix") !== -1;
        a.classList.toggle("active", isAh ? isAhLink : !isAhLink);
      });
      if (scrPoolPane) scrPoolPane.hidden = isAh;
      if (scrAhPane) scrAhPane.hidden = !isAh;
      if (isAh) renderAhMatrix();
      if (syncHash) {
        if (isAh && history.replaceState) {
          try { history.replaceState(null, "", "#view=ah-matrix"); } catch (_) {}
        } else if (!isAh) {
          syncUrlHash();
        }
      }
    }

    scrSubnavLinks.forEach(function (a) {
      a.addEventListener("click", function (e) {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
        const href = a.getAttribute("href") || "";
        const targetIsAh = href.indexOf("view=ah-matrix") !== -1;
        e.preventDefault();
        setScreenerView(targetIsAh ? "ah-matrix" : "pool", true);
      });
    });

    scrViewBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        setScreenerView(b.getAttribute("data-scr-view") || "pool", true);
      });
    });
    ahFilterBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        ahFilter = b.getAttribute("data-ah-filter") || "all";
        renderAhMatrix();
      });
    });
    ahHoldBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        ahHold = b.getAttribute("data-ah-hold") || ">1y";
        renderAhMatrix();
      });
    });
    document.querySelectorAll("[data-ah-sort]").forEach(function (th) {
      const btn = th.querySelector("button") || th;
      btn.addEventListener("click", function () {
        const k = th.getAttribute("data-ah-sort");
        if (ahSortKey === k) ahSortDir *= -1;
        else { ahSortKey = k; ahSortDir = -1; }
        renderAhMatrix();
      });
    });
    [ahTbody, ahCardsEl].forEach(function (el) {
      if (!el) return;
      el.addEventListener("click", function (e) {
        const dBtn = e.target.closest("[data-dossier-key]");
        if (dBtn) {
          openStockDossier(dBtn.getAttribute("data-dossier-key"), dBtn.getAttribute("data-open-tab") || "dossier");
        }
      });
    });

    window.addEventListener("gir:watchlist-change", function () {
      if (state.preset === "watchlist") renderScreener(false, true);
    });

    window.addEventListener("resize", syncAhMobileSortUI, { passive: true });
    window.addEventListener("hashchange", function () {
      if ((window.location.hash || "").indexOf("view=ah-matrix") !== -1) {
        closeOpenDossierModal();
        setScreenerView("ah-matrix", false);
        return;
      }
      setScreenerView("pool", false);
      if (applyHashToState(true)) {
        renderSectorControls();
        renderScreener(false);
        if (pendingHashStock) {
          openStockDossierFromHash(pendingHashStock, pendingHashTab);
        }
      }
    });

    if (hasData) {
      if ((window.location.hash || "").indexOf("view=ah-matrix") !== -1) {
        setScreenerView("ah-matrix", false);
      } else {
        applyHashToState();
      }
      renderSectorControls();
      renderScreener(false);
      root.classList.add("screener-enhanced");
      if (pendingHashStock) {
        openStockDossierFromHash(pendingHashStock, pendingHashTab);
      }
    }
  }

  /* ------------------------------------------------------------------------
     11. Scorecard & Changelog Tabs (Scrolls Gently to .tab-bar, Not top:0)
     ------------------------------------------------------------------------ */
  const tabBtns = Array.from(document.querySelectorAll("[data-tab-target]"));
  if (tabBtns.length > 0) {
    function keepTabBarVisible() {
      window.requestAnimationFrame(function () {
        const tabBar = document.querySelector(".tab-bar");
        if (!tabBar) return;
        const top = window.scrollY + tabBar.getBoundingClientRect().top - getStickyOffset();
        window.scrollTo({ top: Math.max(0, top), behavior: "auto" });
      });
    }

    function activateTab(tabId, updateHash) {
      if (tabId === "changelog") tabId = "equity-changelog";
      if (tabId === "audit-log") tabId = "gold-audit-log";
      const valid = tabBtns.some(function (b) { return b.getAttribute("data-tab-target") === tabId; });
      const targetId = valid ? tabId : tabBtns[0].getAttribute("data-tab-target");
      tabBtns.forEach(function (b) {
        const isAct = b.getAttribute("data-tab-target") === targetId;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", isAct ? "true" : "false");
      });
      document.querySelectorAll(".tab-panel").forEach(function (p) {
        p.classList.toggle("active", p.id === targetId);
      });
      if (typeof syncVerdictBarForTab === "function") syncVerdictBarForTab(targetId);
      if (updateHash && history.replaceState) {
        try {
          history.replaceState(null, "", "#" + targetId);
        } catch (_) {}
      }
      return valid;
    }

    const scSearchInput = document.getElementById("sc-search");
    const scClearBtn = document.getElementById("sc-clear");
    const scStatusEl = document.getElementById("sc-filter-status");
    let scSearchTimer = 0;

    function resetPanelVisibility(body) {
      if (!body) return;
      body.querySelectorAll("[data-sc-hidden]").forEach(function (el) {
        el.removeAttribute("data-sc-hidden");
        el.style.display = "";
      });
    }

    function setScHidden(el, hide) {
      if (!el) return;
      if (hide) {
        el.setAttribute("data-sc-hidden", "1");
        el.style.display = "none";
      } else {
        el.removeAttribute("data-sc-hidden");
        el.style.display = "";
      }
    }

    const scVerdictBtns = Array.from(document.querySelectorAll("[data-sc-verdict]"));
    const scVerdictRow = document.querySelector(".sc-verdict-row");
    let scVerdict = "all";
    function syncVerdictBarForTab(tabId) {
      const isScorecardTab = tabId === "equity-scorecard" || tabId === "gold-scorecard";
      if (scVerdictRow) scVerdictRow.hidden = !isScorecardTab;
      if (!isScorecardTab && scVerdict !== "all") {
        scVerdict = "all";
        scVerdictBtns.forEach(function (x) {
          x.classList.toggle("active", (x.getAttribute("data-sc-verdict") || "all") === "all");
        });
      }
      if (typeof applyScorecardFilter === "function") applyScorecardFilter();
    }
    scVerdictBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        scVerdict = b.getAttribute("data-sc-verdict") || "all";
        scVerdictBtns.forEach(function (x) {
          x.classList.toggle("active", (x.getAttribute("data-sc-verdict") || "all") === scVerdict);
        });
        applyScorecardFilter();
      });
    });

    function matchVerdictRow(tr) {
      if (scVerdict === "all") return true;
      if (scVerdict === "pass") return !!tr.querySelector(".st-pass");
      if (scVerdict === "warn") return !!tr.querySelector(".st-warn");
      if (scVerdict === "fail") return !!tr.querySelector(".st-fail");
      if (scVerdict === "wait") return !!tr.querySelector(".vt-wait");
      return true;
    }

    function applyScorecardFilter() {
      const q = scSearchInput ? scSearchInput.value.trim() : "";
      if (scClearBtn) {
        scClearBtn.hidden = !q;
        scClearBtn.style.display = q ? "" : "none";
      }
      document.querySelectorAll(".tab-panel .article-body").forEach(resetPanelVisibility);
      const activePanel = document.querySelector(".tab-panel.active .article-body");
      if ((!q && scVerdict === "all") || !activePanel) {
        if (scStatusEl) scStatusEl.textContent = "";
        return;
      }

      if (q || scVerdict !== "all") {
        activePanel.querySelectorAll("details.sc-older-fold, details.sc-errata-fold").forEach(function (d) {
          d.open = true;
        });
      }

      const tokens = q.toLowerCase().split(/\s+/).filter(Boolean);
      const matchText = function (txt) {
        if (tokens.length === 0) return true;
        const low = String(txt || "").toLowerCase();
        return tokens.every(function (tk) { return low.indexOf(tk) !== -1; });
      };

      if (scVerdict !== "all") {
        let vHits = 0;
        activePanel.querySelectorAll("table tbody tr").forEach(function (tr) {
          const ok = matchVerdictRow(tr) && matchText(tr.textContent);
          setScHidden(tr, !ok);
          if (ok) vHits++;
        });
        if (scStatusEl) {
          scStatusEl.textContent = vHits > 0 ? "筛选命中 " + vHits + " 条记录" : "当前标签页下暂无匹配结算记录";
        }
        return;
      }

      const children = Array.from(activePanel.children);
      const sections = [];
      let curSec = { head: null, items: [] };
      children.forEach(function (ch) {
        if (ch.tagName === "H2") {
          if (curSec.head || curSec.items.length > 0) sections.push(curSec);
          curSec = { head: ch, items: [] };
        } else {
          curSec.items.push(ch);
        }
      });
      if (curSec.head || curSec.items.length > 0) sections.push(curSec);

      let matchedCount = 0;
      sections.forEach(function (sec) {
        if (sec.head && matchText(sec.head.textContent)) {
          matchedCount += 1;
          return;
        }
        let secHits = 0;
        let pendingSubHeads = [];
        const flushSubHeads = function (keep) {
          pendingSubHeads.forEach(function (h) { setScHidden(h, !keep); });
          pendingSubHeads = [];
        };

        sec.items.forEach(function (el) {
          const tag = el.tagName;
          if (tag === "H1") {
            return;
          }
          if (tag === "HR") {
            setScHidden(el, true);
            return;
          }
          if (tag === "H3" || tag === "H4") {
            flushSubHeads(false);
            if (matchText(el.textContent)) {
              secHits += 1;
              matchedCount += 1;
            } else {
              pendingSubHeads.push(el);
            }
            return;
          }
          const table = tag === "TABLE" ? el : (el.classList.contains("table-wrap") ? el.querySelector("table") : null);
          if (table) {
            const rows = Array.from(table.querySelectorAll("tbody tr"));
            let rowHits = 0;
            rows.forEach(function (tr) {
              const ok = matchText(tr.textContent);
              setScHidden(tr, !ok);
              if (ok) rowHits += 1;
            });
            setScHidden(el, rowHits === 0);
            if (rowHits > 0) {
              flushSubHeads(true);
              secHits += rowHits;
              matchedCount += rowHits;
            }
            return;
          }
          if (tag === "UL" || tag === "OL") {
            const lis = Array.from(el.children).filter(function (c) { return c.tagName === "LI"; });
            let liHits = 0;
            lis.forEach(function (li) {
              const ok = matchText(li.textContent);
              setScHidden(li, !ok);
              if (ok) liHits += 1;
            });
            setScHidden(el, liHits === 0);
            if (liHits > 0) {
              flushSubHeads(true);
              secHits += liHits;
              matchedCount += liHits;
            }
            return;
          }
          const ok = matchText(el.textContent);
          setScHidden(el, !ok);
          if (ok) {
            flushSubHeads(true);
            secHits += 1;
            matchedCount += 1;
          }
        });
        flushSubHeads(false);
        if (sec.head) {
          setScHidden(sec.head, secHits === 0);
        }
      });

      if (scStatusEl) {
        scStatusEl.textContent =
          matchedCount > 0
            ? "当前标签匹配 " + matchedCount + " 条记录"
            : "当前标签未找到匹配项（可切换上方其他标签试试）";
      }
    }

    tabBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        activateTab(btn.getAttribute("data-tab-target"), true);
        applyScorecardFilter();
      });
    });
    if (scSearchInput) {
      scSearchInput.addEventListener("input", function () {
        if (scClearBtn) {
          const hasQ = !!scSearchInput.value;
          scClearBtn.hidden = !hasQ;
          scClearBtn.style.display = hasQ ? "" : "none";
        }
        window.clearTimeout(scSearchTimer);
        scSearchTimer = window.setTimeout(applyScorecardFilter, 60);
      });
    }
    if (scClearBtn) {
      scClearBtn.addEventListener("click", function () {
        window.clearTimeout(scSearchTimer);
        if (scSearchInput) {
          scSearchInput.value = "";
          scSearchInput.focus();
        }
        applyScorecardFilter();
      });
    }
    const initHash = (window.location.hash || "").replace(/^#/, "");
    const matchedInit = activateTab(initHash || tabBtns[0].getAttribute("data-tab-target"), false);
    if (initHash && matchedInit) {
      keepTabBarVisible();
      window.addEventListener("load", keepTabBarVisible, { once: true });
    }
    window.addEventListener("hashchange", function () {
      const h = (window.location.hash || "").replace(/^#/, "");
      if (h && activateTab(h, false)) {
        applyScorecardFilter();
        keepTabBarVisible();
      }
    });
  }

  /* ------------------------------------------------------------------------
     12. Supercharged Archive Chronological Filters + URL Hash Sync
     ------------------------------------------------------------------------ */
  const arcItems = Array.from(document.querySelectorAll("[data-arc-item]"));
  if (arcItems.length > 0) {
    const arcState = { market: "all", session: "all", editionType: "all", q: "", showSuperseded: false };
    const arcMktBtns = Array.from(document.querySelectorAll("[data-arc-market]"));
    const arcSesBtns = Array.from(document.querySelectorAll("[data-arc-session]"));
    const arcTypeBtns = Array.from(document.querySelectorAll("[data-arc-type]"));
    const arcSearchInput = document.getElementById("arc-search");
    const arcClearBtn = document.getElementById("arc-clear-x");
    const arcShowSupInput = document.getElementById("arc-show-superseded");
    const arcCountEl = document.getElementById("arc-count");
    const arcEmptyEl = document.getElementById("arc-empty");
    const arcResetBtn = document.getElementById("arc-reset");
    const arcEmptyResetBtn = document.getElementById("arc-empty-reset");
    const arcActiveTotal = arcItems.filter(function (el) {
      return el.getAttribute("data-superseded") !== "1";
    }).length;

    function normalizeEditionType(val) {
      const s = String(val || "main").trim().toLowerCase();
      if (s === "watch" || s === "holiday_watch" || s === "light") return "watch";
      return "main";
    }

    function syncArchiveUrlHash() {
      if (!history.replaceState) return;
      const nextUrl =
        arcState.market && arcState.market !== "all"
          ? "#" + encodeURIComponent(arcState.market)
          : window.location.pathname + window.location.search;
      try {
        history.replaceState(null, "", nextUrl);
      } catch (_) {}
    }

    const arcMonthBtns = Array.from(document.querySelectorAll("[data-arc-month]"));
    arcState.month = "all";
    function syncArchiveButtons() {
      arcMonthBtns.forEach(function (x) {
        x.classList.toggle("active", (x.getAttribute("data-arc-month") || "all") === arcState.month);
      });
      arcMktBtns.forEach(function (x) {
        x.classList.toggle("active", (x.getAttribute("data-arc-market") || "all") === arcState.market);
      });
      arcSesBtns.forEach(function (x) {
        x.classList.toggle("active", (x.getAttribute("data-arc-session") || "all") === arcState.session);
      });
      arcTypeBtns.forEach(function (x) {
        x.classList.toggle("active", (x.getAttribute("data-arc-type") || "all") === arcState.editionType);
      });
      if (arcShowSupInput) {
        arcShowSupInput.checked = !!arcState.showSuperseded;
      }
    }

    function applyArchiveFilter() {
      syncArchiveButtons();
      if (arcClearBtn) {
        const hasQ = !!arcState.q;
        arcClearBtn.hidden = !hasQ;
        arcClearBtn.style.display = hasQ ? "" : "none";
      }
      const tokens = arcState.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
      let shown = 0;

      arcItems.forEach(function (el) {
        const m = el.getAttribute("data-market") || "";
        const s = el.getAttribute("data-session") || "";
        const mo = el.getAttribute("data-month") || "";
        const ed = normalizeEditionType(el.getAttribute("data-edition-type"));
        const isSup = el.getAttribute("data-superseded") === "1";
        let ok =
          (!isSup || arcState.showSuperseded) &&
          (arcState.month === "all" || mo === arcState.month) &&
          (arcState.market === "all" || m === arcState.market) &&
          (arcState.session === "all" || s === arcState.session) &&
          (arcState.editionType === "all" || ed === arcState.editionType);

        if (ok && tokens.length > 0) {
          const hay = ((el.getAttribute("data-search") || "") + " " + (el.textContent || "")).toLowerCase();
          ok = tokens.every(function (tk) { return hay.indexOf(tk) !== -1; });
        }

        el.hidden = !ok;
        el.style.display = ok ? "" : "none";
        if (ok) shown++;
      });

      const resArchive = document.getElementById("research-archive");
      let resShown = 0;
      if (resArchive) {
        resArchive.querySelectorAll("li").forEach(function (li) {
          if (tokens.length === 0) {
            li.hidden = false;
            resShown++;
            return;
          }
          const hay = (li.textContent || "").toLowerCase();
          const okLi = tokens.every(function (tk) { return hay.indexOf(tk) !== -1; });
          li.hidden = !okLi;
          if (okLi) resShown++;
        });
      }

      document.querySelectorAll(".archive-day").forEach(function (day) {
        const dayVis = Array.from(day.querySelectorAll("[data-arc-item]")).filter(function (el) {
          return el.style.display !== "none" && !el.hidden;
        }).length;
        day.style.display = dayVis > 0 ? "" : "none";
        const cntEl = day.querySelector(".arc-day-cnt");
        if (cntEl) {
          cntEl.textContent = "（共 " + dayVis + " 期）";
        }
      });

      const baseTotal = arcState.showSuperseded ? arcItems.length : arcActiveTotal;
      if (arcCountEl) {
        arcCountEl.textContent = "共展示 " + shown + " / " + baseTotal + " 期历史日报" + (tokens.length > 0 && resShown > 0 ? "（另匹配专题归档 " + resShown + " 篇）" : "");
      }
      if (arcEmptyEl) {
        const anyMatch = shown > 0 || (tokens.length > 0 && resShown > 0);
        arcEmptyEl.hidden = anyMatch;
        arcEmptyEl.style.display = anyMatch ? "none" : "";
      }
    }

    function resetArchiveFilters() {
      arcState.month = "all";
      arcState.market = "all";
      arcState.session = "all";
      arcState.editionType = "all";
      arcState.q = "";
      arcState.showSuperseded = false;
      if (arcSearchInput) arcSearchInput.value = "";
      if (arcShowSupInput) arcShowSupInput.checked = false;
      syncArchiveUrlHash();
      applyArchiveFilter();
    }

    arcMonthBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        arcState.month = b.getAttribute("data-arc-month") || "all";
        applyArchiveFilter();
      });
    });

    if (arcShowSupInput) {
      arcShowSupInput.addEventListener("change", function () {
        arcState.showSuperseded = !!arcShowSupInput.checked;
        applyArchiveFilter();
      });
    }

    arcMktBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        arcState.market = b.getAttribute("data-arc-market") || "all";
        syncArchiveUrlHash();
        applyArchiveFilter();
      });
    });
    arcSesBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        arcState.session = b.getAttribute("data-arc-session") || "all";
        applyArchiveFilter();
      });
    });
    arcTypeBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        arcState.editionType = b.getAttribute("data-arc-type") || "all";
        applyArchiveFilter();
      });
    });

    let arcSearchTimer = 0;
    if (arcSearchInput) {
      arcSearchInput.addEventListener("input", function () {
        arcState.q = arcSearchInput.value;
        if (arcClearBtn) {
          const hasQ = !!arcState.q;
          arcClearBtn.hidden = !hasQ;
          arcClearBtn.style.display = hasQ ? "" : "none";
        }
        window.clearTimeout(arcSearchTimer);
        arcSearchTimer = window.setTimeout(applyArchiveFilter, 60);
      });
    }
    if (arcClearBtn) {
      arcClearBtn.addEventListener("click", function () {
        window.clearTimeout(arcSearchTimer);
        arcState.q = "";
        if (arcSearchInput) {
          arcSearchInput.value = "";
          arcSearchInput.focus();
        }
        applyArchiveFilter();
      });
    }
    if (arcResetBtn) arcResetBtn.addEventListener("click", resetArchiveFilters);
    if (arcEmptyResetBtn) arcEmptyResetBtn.addEventListener("click", resetArchiveFilters);

    function applyArchiveHash() {
      const hashMkt = (window.location.hash || "").replace(/^#/, "");
      if (["gold", "a-share", "hk-stock", "us-stock"].indexOf(hashMkt) !== -1) {
        arcState.market = hashMkt;
        return true;
      }
      if (!hashMkt) {
        arcState.market = "all";
        return true;
      }
      return false;
    }

    applyArchiveHash();
    applyArchiveFilter();
    window.addEventListener("hashchange", function () {
      if (applyArchiveHash()) {
        applyArchiveFilter();
      }
    });
  }

  /* ------------------------------------------------------------------------
     13. Multi-Asset Channels Dual-Mode Filter + Four Buckets + Capital Tier
     ------------------------------------------------------------------------ */
  const chCards = Array.from(document.querySelectorAll(".ch-overview-card[data-channel-cat], .channel-card[data-channel-cat]"));
  const chBucketBtns = Array.from(document.querySelectorAll("[data-ch-bucket]"));
  const chCatBtns = Array.from(document.querySelectorAll("[data-ch-cat]"));
  const chCount = document.getElementById("ch-count");
  const chCountInitText = chCount ? chCount.textContent : "";
  let homeChActiveBar = document.getElementById("home-ch-active-bar");
  let chResetBtn = document.getElementById("ch-reset-empty");
  let chBucket = "all";
  let chCat = "all";
  const HOME_BUCKET_LABELS = {
    liquid: "💧 第一笔：活钱应急池（0–6 个月）",
    stable: "🛡️ 第二笔：稳钱压舱池（1–3 年）",
    growth: "🌱 第三笔：长钱复利池（3–5 年+）",
    protection: "🏥 第四笔：保障与超长锁息（10 年+）",
  };

  function applyChFilter() {
    if (chCards.length === 0) return;
    let shown = 0;
    chBucketBtns.forEach(function (b) {
      const val = b.getAttribute("data-ch-bucket") || "all";
      const isAct = val === chBucket;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-pressed", String(isAct));
    });
    chCatBtns.forEach(function (b) {
      const val = b.getAttribute("data-ch-cat") || "all";
      const isAct = val === chCat;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-pressed", String(isAct));
    });
    document.querySelectorAll("[data-jump-bucket]").forEach(function (b) {
      b.classList.toggle("active", chBucket !== "all" && b.getAttribute("data-jump-bucket") === chBucket);
    });
    chCards.forEach(function (c) {
      const okBucket = chBucket === "all" || c.getAttribute("data-channel-bucket") === chBucket;
      const okCat = chCat === "all" || c.getAttribute("data-channel-cat") === chCat;
      const ok = okBucket && okCat;
      c.style.display = ok ? "" : "none";
      if (ok) shown++;
    });
    document.querySelectorAll(".ch-role-group").forEach(function (grp) {
      const grpCards = grp.querySelectorAll(".ch-overview-card, .channel-card");
      let visCnt = 0;
      grpCards.forEach(function (card) {
        if (card.style.display !== "none") visCnt++;
      });
      grp.style.display = visCnt === 0 ? "none" : "";
      const cntEl = grp.querySelector(".ch-role-count");
      if (cntEl) cntEl.textContent = visCnt + " 大渠道";
    });
    if (chBucketBtns.length === 0) {
      if (!homeChActiveBar) {
        const secHead = document.getElementById("sec-multi-channels");
        if (secHead && secHead.parentNode) {
          homeChActiveBar = document.createElement("div");
          homeChActiveBar.id = "home-ch-active-bar";
          homeChActiveBar.className = "home-ch-active-bar";
          homeChActiveBar.hidden = true;
          secHead.insertAdjacentElement("afterend", homeChActiveBar);
        }
      }
      if (homeChActiveBar) {
        if (chBucket !== "all" || chCat !== "all") {
          const activeParts = [];
          if (chBucket !== "all") activeParts.push(HOME_BUCKET_LABELS[chBucket] || chBucket);
          if (chCat !== "all") activeParts.push(chCat);
          const activeLabel = activeParts.join(" + ");
          homeChActiveBar.hidden = false;
          homeChActiveBar.style.display = "";
          homeChActiveBar.innerHTML =
            '<span class="home-ch-active-label">当前筛选：<strong>' +
            escHtml(activeLabel) +
            "</strong>（显示 " +
            shown +
            " / " +
            chCards.length +
            ' 大渠道）</span><button type="button" class="home-ch-reset-btn" data-action="home-ch-reset">显示全部 12 大渠道 ✕</button>';
        } else {
          homeChActiveBar.hidden = true;
          homeChActiveBar.style.display = "none";
          homeChActiveBar.innerHTML = "";
        }
      }
    }
    if (chCount) {
      if (shown === 0) {
        chCount.textContent = "未找到匹配渠道（0 / " + chCards.length + "）";
        if (!chResetBtn && chCount.parentNode) {
          chResetBtn = document.createElement("button");
          chResetBtn.type = "button";
          chResetBtn.id = "ch-reset-empty";
          chResetBtn.className = "btn btn-sm";
          chResetBtn.textContent = "重置筛选";
          chResetBtn.addEventListener("click", function () {
            chBucket = "all";
            chCat = "all";
            applyChFilter();
          });
          chCount.insertAdjacentElement("afterend", chResetBtn);
        }
        if (chResetBtn) {
          chResetBtn.hidden = false;
          chResetBtn.style.display = "";
        }
      } else {
        if (chBucket === "all" && chCat === "all" && chCountInitText) {
          chCount.textContent = chCountInitText;
        } else {
          const intersectTag = chBucket !== "all" && chCat !== "all" ? "（双条件交集）" : "";
          chCount.textContent = "显示 " + shown + " / " + chCards.length + " 大合规个人投资渠道" + intersectTag;
        }
        if (chResetBtn) {
          chResetBtn.hidden = true;
          chResetBtn.style.display = "none";
        }
      }
    }
  }

  if (chCards.length > 0) {
    chBucketBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        const nextBucket = b.getAttribute("data-ch-bucket") || "all";
        if (nextBucket === "all") {
          chBucket = "all";
        } else {
          chBucket = chBucket === nextBucket ? "all" : nextBucket;
        }
        applyChFilter();
      });
    });
    chCatBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        const nextCat = b.getAttribute("data-ch-cat") || "all";
        if (nextCat === "all") {
          chCat = "all";
        } else {
          chCat = chCat === nextCat ? "all" : nextCat;
        }
        applyChFilter();
      });
    });
    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-action='home-ch-reset']")) {
        chBucket = "all";
        chCat = "all";
        applyChFilter();
      }
    });
    applyChFilter();
  }

  /* Four Buckets Quick Jump to Filtered Channels */
  document.querySelectorAll("[data-jump-bucket]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const targetBucket = btn.getAttribute("data-jump-bucket") || "all";
      chBucket = targetBucket;
      chCat = "all";
      applyChFilter();
      const targetSec = document.getElementById("sec-multi-channels");
      if (targetSec) {
        const top = window.scrollY + targetSec.getBoundingClientRect().top - getStickyOffset();
        window.scrollTo({ top: Math.max(0, top), behavior: prefersReducedMotion ? "auto" : "smooth" });
      }
    });
  });

  /* Capital Tier Selector (Softly Dims Large CDs and Individually Verified Private Channels) */
  const capTierBtns = Array.from(document.querySelectorAll("[data-cap-tier]"));
  const capTierHint = document.getElementById("cap-tier-hint");
  const CAP_TIER_HINTS = {
    all: "当前展示全部档位：建议先留足 3–6 个月活钱与基础保障，再按期限匹配稳钱与长钱。",
    "1-5w": "1–5 万刚起步档：优先 1 元起投的活钱工具、短融/债券 ETF 与低费场外定投；已为您柔和淡化 20 万起购大额存单及 合格投资者渠道。",
    "10-20w": "10–20 万攒桶金档：可按四笔钱比例搭配活钱池 + 储蓄国债/债券 ETF/银行理财 + 低费宽基 ETF；已淡化需分别核验资格的私募与标品信托。",
    "30-50w": "30–50 万家庭配档：可全盘组合活钱、50 万单行存保线内存款、债券与跨境锁汇工具；需核验资格的私募与标品信托仍为您标示淡化提醒。",
  };

  if (capTierBtns.length > 0) {
    capTierBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const tier = btn.getAttribute("data-cap-tier") || "all";
        capTierBtns.forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        if (capTierHint && CAP_TIER_HINTS[tier]) {
          capTierHint.textContent = CAP_TIER_HINTS[tier];
        }
        chCards.forEach(function (card) {
          const minTier = card.getAttribute("data-min-tier") || "1w";
          let dim = false;
          if (tier === "1-5w") dim = minTier === "20w" || minTier === "300w";
          else if (tier === "10-20w" || tier === "30-50w") dim = minTier === "300w";
          card.classList.toggle("ch-dimmed", dim);
        });
      });
    });
  }

  /* ------------------------------------------------------------------------
     14. Shared ETF 7-Dim Modal + Interactive Global ETF Radar (etfs.html & channels/*.html)
     ------------------------------------------------------------------------ */
  const PREM_LABELS = { normal: "已核折溢价", watch: "折溢价待核", high_risk: "溢价风险" };
  const ETF_ASSET_CLASS_LABELS = {
    equity: "股票权益",
    fixed_income: "利率信用债",
    cash_mmf: "现金货币盾",
    gold: "黄金(实物/矿股)",
    commodity: "非金商品",
    convertible_bond: "可转债",
    reits: "REITs",
    fixed_income_plus: "固收/现金/转债/REITs",
    gold_commodity: "黄金与商品",
  };
  const ETF_COMPOSITE_ASSET_CLASSES = {
    fixed_income_plus: ["fixed_income", "cash_mmf", "convertible_bond", "reits"],
    gold_commodity: ["gold", "commodity"],
  };
  const ETF_REGION_LABELS = {
    cn: "中国境内",
    hk: "中国香港",
    us: "美国",
    jp: "日本",
    eu: "欧洲",
    apac_em: "亚太新兴",
    global: "全球",
    non_us: "非美海外",
  };
  const VALID_ETF_ASSET_CLASSES = [
    "all",
    "equity",
    "fixed_income",
    "cash_mmf",
    "gold",
    "commodity",
    "convertible_bond",
    "reits",
    "fixed_income_plus",
    "gold_commodity",
  ];
  const VALID_ETF_REGIONS = ["all", "cn", "hk", "us", "jp", "eu", "apac_em", "global", "non_us"];
  const VALID_ETF_PRESETS = ["all", "left-dip", "right-trend", "causal-cheap", "qdii", "low-fee", "base", "cash-shield", "high-risk", "hide-gold", "watchlist"];
  const ETF_PRESET_LABELS = {
    "left-dip": "🎯 左侧价值观察",
    "right-trend": "🚀 右侧趋势强",
    "causal-cheap": "因果偏低估",
    qdii: "境内 QDII",
    "low-fee": "低费 ≤0.20%",
    base: "红灯稳健底座",
    "cash-shield": "本外币现金盾",
    "high-risk": "高危预警",
    "hide-gold": "隐藏黄金红灯锁",
    watchlist: "我的自选",
  };
  const ETF_MARKET_LABELS = {
    "a-share": "中国 A 股",
    "hk-stock": "中国香港股市",
    "us-stock": "美国股市",
    global: "非美全球",
    "us-global": "美股与全球",
    "multi-asset": "多资产",
  };

  function buildEtfOrthoTag(it) {
    if (!it) return "";
    const parts = [];
    if (it.asset_class) parts.push(ETF_ASSET_CLASS_LABELS[it.asset_class] || it.asset_class);
    if (it.region) parts.push(ETF_REGION_LABELS[it.region] || it.region);
    if (parts.length === 0) return "";
    return '<span class="etf-ortho-tag">' + escHtml(parts.join(" · ")) + "</span>";
  }

  function cleanEtfDisplayText(txt) {
    return String(txt || "").replace(/[（(](?:红灯锁(?:[·・][^）)]{1,14})?|高危溢价！?)[）)]\s*$/, "").trim();
  }

  const ETF_LOF_DELISTING_FLAGS = new Set([
    "lof_delisting_risk",
    "lof_delisting_proposal",
    "szse_lof_delisting_proposal_2027",
    "silver_lof_high_risk",
  ]);
  const ETF_HIGH_PREMIUM_FLAGS = new Set([
    "high_premium",
    "high_premium_warning",
    "verified_high_premium",
  ]);
  const ETF_HIGH_RISK_FLAGS = new Set([
    "high_risk_avoid",
    "high_premium",
    "high_premium_warning",
    "verified_high_premium",
    "silver_lof_high_risk",
    "lof_delisting_risk",
    "lof_delisting_proposal",
    "szse_lof_delisting_proposal_2027",
  ]);

  function effectiveEtfFee(it) {
    if (!it) return NaN;
    if (it.risk_flags?.includes("fee_basis_disputed")) return null;
    if (it.lookthrough_ter_pct != null && typeof it.lookthrough_ter_pct === "number" && Number.isFinite(it.lookthrough_ter_pct)) {
      return it.lookthrough_ter_pct;
    }
    if (it.fee_num != null && typeof it.fee_num === "number" && Number.isFinite(it.fee_num)) {
      return it.fee_num;
    }
    return NaN;
  }

  function fmtEtfFeeParts(itOrRaw) {
    if (itOrRaw && typeof itOrRaw === "object") {
      const lt = itOrRaw.lookthrough_ter_pct;
      if (typeof lt === "number" && Number.isFinite(lt)) {
        const fn = itOrRaw.fee_num;
        const uf = itOrRaw.underlying_fee_pct;
        const fnOk = typeof fn === "number" && Number.isFinite(fn);
        const ufOk = typeof uf === "number" && Number.isFinite(uf);
        if (itOrRaw.risk_flags?.includes("fee_basis_disputed")) {
          return { main: "总费率待核", sub: fnOk && ufOk ? "名义管托" + fn.toFixed(2) + "%、底层" + uf.toFixed(2) + "%，计费基数有分歧" : "计费基数有分歧" };
        }
        const main = lt.toFixed(2) + "%";
        let sub = "（名义管托，直投无底层费）";
        if (ufOk && uf > 0 && fnOk) {
          sub = "（按满仓且无减免估算，境内" + fn.toFixed(2) + "%+底层" + uf.toFixed(2) + "%）";
        } else if (fnOk && lt > fn + 1e-6) {
          sub = "（综合运作费测算，境内名义管托" + fn.toFixed(2) + "%）";
        }
        return { main: main, sub: sub };
      }
      itOrRaw = itOrRaw.fee_total_pct;
    }
    const s = String(itOrRaw || "").trim();
    const m = s.match(/^([^（(]+?)\s*([（(].+)$/);
    if (m) return { main: m[1].trim(), sub: m[2].trim() };
    return { main: s, sub: "" };
  }

  function fmtEtfFeeTd(itOrRaw) {
    const p = fmtEtfFeeParts(itOrRaw);
    if (p.sub) {
      return '<td class="col-num"><strong>' + escHtml(p.main) + '</strong><div class="sec-sub">' + escHtml(p.sub) + "</div></td>";
    }
    return '<td class="col-num"><strong>' + escHtml(p.main) + "</strong></td>";
  }

  function fmtEtfFeeInline(it) {
    const p = fmtEtfFeeParts(it);
    return p.main + p.sub;
  }

  function isEtfHighRiskItem(it) {
    if (!it || it.gold_locked) return false;
    if (it.premium_status === "high_risk" || it.lof_delisting_risk === true) return true;
    if (
      Array.isArray(it.risk_flags) &&
      it.risk_flags.some(function (f) {
        return ETF_HIGH_RISK_FLAGS.has(String(f || "").trim());
      })
    ) {
      return true;
    }
    const r = String(it.structural_role || "") + " " + String(it.action_role || "");
    return r.indexOf("高危") !== -1 || r.indexOf("退市") !== -1;
  }

  function isEtfPhysicalGoldLeftOpen(it) {
    const dt = it && it.dual_track;
    if (!dt || dt.gold_sub_type !== "physical") return false;
    const fee = effectiveEtfFee(it);
    return !!(
      Array.isArray(editionGold.left_codes) && editionGold.left_codes.includes(String(it?.code)) &&
      !editionGold.hard_halted && !goldExpired() && Number.isFinite(fee) && fee >= 0 && fee <= 0.20 &&
      (dt.left_tier === "strong_dip" || dt.left_tier === "staged_value") &&
      !dt.hard_block
    );
  }

  function visibleEtfTracks(it) {
    if (it.gold_locked && !it.dual_track?.hard_block && !isEtfPhysicalGoldLeftOpen(it)) return null;
    return it.dual_track;
  }

  function etfRolePillDisplay(it) {
    const execNote = String((it && it.execution_note) || "").trim();
    const execStatus = String((it && it.execution_status) || "").trim();
    if (it && it.gold_locked) {
      if (isEtfPhysicalGoldLeftOpen(it)) {
        const leftSub = "低费实物金分批限价，追涨与金矿锁0%";
        return {
          text: "实物金左轨·右锁",
          sub: leftSub,
          title: execNote || leftSub,
        };
      }
      return { text: "红灯锁 · 新仓0%", sub: "", title: execNote };
    }
    if (isEtfHighRiskItem(it)) {
      const flags = new Set(
        Array.isArray(it.risk_flags)
          ? it.risk_flags.map(function (f) { return String(f || "").trim(); }).filter(Boolean)
          : []
      );
      const ar = String(it.action_role || "").trim();
      const sr = String(it.structural_role || "").trim();
      const hasLof =
        it.lof_delisting_risk === true ||
        Array.from(flags).some(function (f) { return ETF_LOF_DELISTING_FLAGS.has(f); }) ||
        (ar + " " + sr).indexOf("退市") !== -1;
      const hasPrem =
        Array.from(flags).some(function (f) { return ETF_HIGH_PREMIUM_FLAGS.has(f); }) ||
        (it.premium_status === "high_risk" && flags.size === 0);
      let pillTxt = "高危警戒 · 高危回避";
      if (hasLof && hasPrem) {
        pillTxt = "高危警戒 · 拟议退市/高溢价";
      } else if (hasLof) {
        pillTxt = "高危警戒 · 拟议退市风险";
      } else if (hasPrem) {
        pillTxt = "高危警戒 · 高溢价回避";
      } else if (ar && (ar.indexOf("高危") !== -1 || ar.indexOf("退市") !== -1)) {
        pillTxt = ar;
      }
      let subTxt = "";
      if (execStatus === "suspension_recorded") {
        subTxt = "以交易所最新停复牌及管理人公告为准";
      } else if (execNote && execNote !== pillTxt && execNote.indexOf("不能据此排除盘中临停") === -1 && execNote.length <= 24) {
        subTxt = execNote;
      }
      return { text: pillTxt, sub: subTxt, title: execNote || subTxt };
    }
    const pillTxt = shortenEtfRoleLabel(it);
    let subTxt = "";
    if (execStatus === "suspension_recorded") {
      subTxt = "近期有临停记录，见公告";
    } else if (execNote && execNote.indexOf("不能据此排除盘中临停") === -1 && execNote.length <= 24) {
      subTxt = execNote;
    }
    return { text: pillTxt, sub: subTxt, title: execNote || subTxt };
  }

  function shortenEtfRoleLabel(it) {
    const sr = String((it && it.structural_role) || "").trim();
    const srAliases = {
      "核对两层费用与折溢价": "QDII核验",
      "核对跟踪差和交易成本": "场内正常",
      "高费慎选·换低费平替": "高费慎选",
      "右侧红灯停，左侧仅限实物底仓": "实物金左轨",
    };
    if (Object.prototype.hasOwnProperty.call(srAliases, sr)) {
      return srAliases[sr];
    }
    if (sr && sr.indexOf("_") === -1 && /[\u4e00-\u9fff]/.test(sr)) {
      const clean = sr.split(/[，,。；;（(·/｜|]/)[0].trim();
      if (clean.length >= 2 && clean.length <= 8) return clean;
      if (clean) return clean.slice(0, 8);
    }
    const rl = String((it && it.rating_label) || "").trim();
    if (rl) {
      if (rl.indexOf("暂待核验") !== -1 || rl.indexOf("待核") !== -1) {
        return "评级待核";
      }
      if (rl.length >= 2 && rl.length <= 8 && rl.indexOf("_") === -1) {
        return rl;
      }
    }
    const ch = String((it && it.channel) || "").trim();
    const nm = String((it && it.name) || "");
    if (ch.toUpperCase().indexOf("QDII") !== -1 || nm.indexOf("互挂") !== -1) {
      return "QDII核验";
    }
    const ac = String((it && it.asset_class) || "").trim();
    const fallbackMap = {
      cash_mmf: "活钱现金盾",
      fixed_income: "债现防守",
      convertible_bond: "可转债工具",
      reits: "公募REITs",
      commodity: "商品卫星",
      gold: "黄金工具",
      equity: "场内正常",
    };
    return Object.prototype.hasOwnProperty.call(fallbackMap, ac) ? fallbackMap[ac] : "评级待核";
  }

  function renderEtfRolePillInline(it) {
    const d = etfRolePillDisplay(it);
    const tip = d.title || d.sub;
    const titleAttr = tip ? ' title="' + escHtml(tip) + '"' : "";
    return '<span class="role-pill ' + etfRoleClass(it) + '"' + titleAttr + ">" + escHtml(d.text) + "</span>";
  }

  function renderEtfRolePillBlock(it) {
    const d = etfRolePillDisplay(it);
    const tip = d.title || d.sub;
    const titleAttr = tip ? ' title="' + escHtml(tip) + '"' : "";
    const subHtml = d.sub ? '<div class="sec-sub">' + escHtml(d.sub) + "</div>" : "";
    return '<div><span class="role-pill ' + etfRoleClass(it) + '"' + titleAttr + ">" + escHtml(d.text) + "</span></div>" + subHtml;
  }

  function etfRoleClass(it) {
    if (it.gold_locked) return isEtfPhysicalGoldLeftOpen(it) ? "role-base" : "role-lock";
    if (isEtfHighRiskItem(it)) return "role-danger";
    const r = String(it.structural_role || "") + " " + String(it.action_role || "");
    if (r.indexOf("高危") !== -1 || r.indexOf("高费") !== -1) return "role-danger";
    if (r.indexOf("现金盾") !== -1) return "role-shield";
    if (r.indexOf("底座") !== -1 || r.indexOf("核心") !== -1 || r.indexOf("卫星") !== -1) return "role-base";
    return "role-watch";
  }

  function renderNavTierBadge(it) {
    if (!it || it.nav_tier == null || it.nav_tier === "") return "";
    const norm = String(it.nav_tier).trim().toLowerCase().replace(/^tier[\s_-]*(?=[123]$)/, "").replace(/[\s_-]+/g, "");
    let tierKey = "";
    let cssCls = "";
    let fallbackLabel = "";
    if (norm === "1" || norm === "sameday" || norm === "t0") {
      tierKey = "tier_1";
      cssCls = "nav-tier-1";
      fallbackLabel = "一级 · 同日官净";
    } else if (norm === "2" || norm === "tminus1" || norm === "t1") {
      tierKey = "tier_2";
      cssCls = "nav-tier-2";
      fallbackLabel = "二级 · 历史官净";
    } else if (norm === "3" || norm === "pending" || norm === "unverified") {
      tierKey = "tier_3";
      cssCls = "nav-tier-3";
      fallbackLabel = "三级 · 净值待核";
    } else {
      return "";
    }
    const rawLabel = typeof it.nav_tier_label === "string" ? it.nav_tier_label.trim() : "";
    const label = rawLabel && !/\btier\s*[0-3]\b/i.test(rawLabel) ? rawLabel : fallbackLabel;
    const rawTitle = typeof it.nav_tier_title === "string" ? it.nav_tier_title.trim() : "";
    const title = rawTitle && !/\btier\s*[0-3]\b/i.test(rawTitle) ? rawTitle : label;
    return (
      '<span class="nav-tier-badge ' + cssCls +
      '" data-nav-tier="' + escHtml(tierKey) +
      '" title="' + escHtml(title) + '">' +
      escHtml(label) + "</span>"
    );
  }

  function createEtfModalController(etfList, getNavList, onStep) {
    const etfModal = document.getElementById("etf-modal");
    const etfModalTitle = document.getElementById("etf-modal-title");
    const etfModalSub = document.getElementById("etf-modal-sub");
    const etfModalBadges = document.getElementById("etf-modal-badges");
    const etfModalBody = document.getElementById("etf-modal-body");
    const etfByCode = new Map();
    etfList.forEach(function (it) {
      if (it && it.code) etfByCode.set(String(it.code), it);
    });

    let activeEtfChart = null;
    let currentEtfCode = "";
    let currentEtfTab = "detail";
    function destroyEtfChart() {
      if (activeEtfChart) {
        try { activeEtfChart.destroy(); } catch (_) {}
        activeEtfChart = null;
      }
    }

    function resolveEtfNavList() {
      const candidate = typeof getNavList === "function" ? getNavList() : etfList;
      if (Array.isArray(candidate) && candidate.some(function (x) { return x && String(x.code) === currentEtfCode; })) {
        return candidate;
      }
      return etfList;
    }

    function syncEtfStepButtons() {
      if (!etfModal) return;
      const navList = resolveEtfNavList();
      const idx = navList.findIndex(function (x) { return x && String(x.code) === currentEtfCode; });
      const prevBtn = etfModal.querySelector('[data-drawer-step="-1"]');
      const nextBtn = etfModal.querySelector('[data-drawer-step="1"]');
      const posEl = etfModal.querySelector("[data-drawer-pos]");
      if (prevBtn) prevBtn.disabled = idx <= 0;
      if (nextBtn) nextBtn.disabled = idx < 0 || idx >= navList.length - 1;
      if (posEl) posEl.textContent = idx >= 0 ? (idx + 1) + " / " + navList.length : "";
    }

    function stepEtf(delta) {
      if (!etfModal || !etfModal.classList.contains("open")) return;
      const navList = resolveEtfNavList();
      if (navList.length <= 1) return;
      const idx = navList.findIndex(function (x) { return x && String(x.code) === currentEtfCode; });
      if (idx < 0) return;
      const nextIdx = idx + delta;
      if (nextIdx < 0 || nextIdx >= navList.length) return;
      if (typeof onStep === "function") onStep(nextIdx, navList[nextIdx]);
      openEtfModal(navList[nextIdx].code, currentEtfTab, true);
    }

    function openEtfModal(code, initialTab, keepOpen) {
      const it = etfByCode.get(String(code || ""));
      if (!it || !etfModal) return;
      destroyEtfChart();
      currentEtfCode = String(it.code);
      const basePrefix = document.body.getAttribute("data-base-prefix") || "";
      const klineSym = "etf_" + it.code;
      const isStar = WatchlistStore.has(klineSym);
      if (etfModalTitle) etfModalTitle.textContent = cleanEtfDisplayText(it.name) + " (" + (it.listing_code || it.code) + ")";
      if (etfModalSub) {
        etfModalSub.textContent =
          "基准：" + fundBenchmark(it);
      }
      if (etfModalBadges) {
        const modalOrtho = buildEtfOrthoTag(it);
        const modalNavTier = renderNavTierBadge(it);
        etfModalBadges.innerHTML =
          '<span class="mkt-badge mkt-' + escHtml(it.market) + '">' + escHtml(it.market_label) + "</span>" +
          '<span class="etf-chan-tag">' + escHtml(it.listing_channel || it.channel) + "</span>" +
          modalOrtho +
          '<span class="prem-pill prem-' + escHtml(it.premium_status) + '">' + escHtml(it.rating_label || PREM_LABELS[it.premium_status] || "折溢价待核") + "</span>" +
          modalNavTier +
          renderEtfRolePillInline(it) +
          '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" data-watch-kind="etf" ' +
          'data-watch-id="' + escHtml(it.code) + '" data-watch-kline="' + escHtml(klineSym) + '" ' +
          'data-watch-code="' + escHtml(it.listing_code || it.code) + '" data-watch-name="' + escHtml(cleanEtfDisplayText(it.name)) + '" aria-label="切换自选">' +
          (isStar ? "★" : "☆") + "</button>";
      }
      const startTab = initialTab === "kline" ? "kline" : "detail";
      currentEtfTab = startTab;
      if (etfModalBody) {
        const blocks = [
          ["挂牌柜台", it.listing_code ? [it.listing_venue, it.listing_code, it.quote_unit, it.isin].filter(Boolean).join(" · ") : ""],
          ["税务、门槛与制度", it.tax_and_rules],
          ["产品风险", it.risk_boundary],
          ["场外联接与同类产品", it.otc_feeder],
        ].filter(function (block) { return !!block[1]; });
        const ratingLinks = (it.rating_sources || []).filter(function (url) {
          return /^https:\/\//i.test(url);
        }).map(function (url, index) {
          return '<a href="' + escHtml(url) + '">评级依据 ' + (index + 1) + "</a>";
        }).join(" · ");
        const executionLink = /^https:\/\//i.test(it.execution_source_url || "")
          ? '<a href="' + escHtml(it.execution_source_url) + '">交易所公告</a>' : "";
        const detailGridHtml =
          fundAssessmentHtml(it.fund_assessment || it.causal_eval?.fund_assessment, it) +
          (ratingLinks ? '<p>' + ratingLinks + '</p>' : "") +
          (executionLink ? '<p>' + executionLink + '</p>' : "") +
          '<div class="dossier-grid">' +
          blocks.map(function (b) {
            return (
              '<div class="dossier-dim">' +
              '<div class="dossier-dim-lbl">' + escHtml(b[0]) + "</div>" +
              '<div class="dossier-dim-txt">' + escHtml(b[1]) + "</div>" +
              "</div>"
            );
          }).join("") +
          "</div>" + researchEvidenceHtml(it.evidence) + assetEvidenceLink(it.asset_news_id, basePrefix) +
          (isLabSiteProfile() && it.asset_class && it.asset_class !== "equity" ?
            '<a class="btn btn-sm" href="' + escHtml(basePrefix + "non-equity-research.html?fund=" + encodeURIComponent(it.code) + "#funds") + '">查看收盘相对正式净值的偏离 →</a>' : "");

        const ceEtf = it.causal_eval && typeof it.causal_eval === "object" ? it.causal_eval : null;
        const estimates = (ceEtf?.reference_cases || []).map(function (item) {
          const figure = (item.value > 0 ? "+" : "") + item.value.toFixed(2) + "%";
          const when = item.observation ? "报价日 " + item.observation : "报价日待核";
          return '<li>' + escHtml(item.label + " " + figure + " · " + when) + "</li>";
        }).join("");
        const etfCausalModalHtml = ceEtf
          ? '<div class="modal-causal-box">' +
            '<div class="modal-causal-head">本期份额估值与预测依据</div>' +
            fundCausalChips(ceEtf, it) +
            (estimates ? '<details><summary>核对不同模型的情景</summary><p>两种结果需要各自核对口径和输入。'
              + '本期份额估值与实际交易状态以产品证据为准。</p><ul>' + estimates + '</ul></details>' : "") +
            (ceEtf.drivers_txt ? '<div class="modal-causal-drv"><strong>主导因果因子：</strong>' + escHtml(ceEtf.drivers_txt) + "</div>" : "") +
            "</div>"
          : "";
        const etfLiveCloseHtml = it.kline_close_label
          ? '<div class="etf-live-close">' + escHtml(it.kline_close_label) + "</div>"
          : "";
        const detailGridHtmlWithCausal = etfLiveCloseHtml + renderDualTrackModalBox(visibleEtfTracks(it), false) + etfCausalModalHtml + detailGridHtml;

        etfModalBody.innerHTML =
          '<div class="modal-tab-bar">' +
          '<div class="modal-tab-group" role="tablist">' +
          '<button type="button" role="tab" aria-selected="' + (startTab === "detail" ? "true" : "false") + '" class="modal-tab-btn' + (startTab === "detail" ? " active" : "") + '" data-etf-modal-tab="detail">📋 详情与税费</button>' +
          '<button type="button" role="tab" aria-selected="' + (startTab === "kline" ? "true" : "false") + '" class="modal-tab-btn' + (startTab === "kline" ? " active" : "") + '" data-etf-modal-tab="kline">📈 互动 K 线与技术指标</button>' +
          "</div>" +
          '<a class="btn btn-sm modal-tab-ext" href="' + escHtml(basePrefix + "charts.html#sym=" + encodeURIComponent(klineSym)) + '">全屏终端 ↗</a>' +
          "</div>" +
          '<div class="modal-tab-pane" data-etf-modal-pane="detail"' + (startTab === "kline" ? " hidden" : "") + ">" + detailGridHtmlWithCausal + "</div>" +
          '<div class="modal-tab-pane" data-etf-modal-pane="kline"' + (startTab !== "kline" ? " hidden" : "") + ">" +
          '<div class="kline-mount" id="etf-kline-mount"></div></div>';
        etfModalBody.scrollTop = 0;

        function mountEtfKline() {
          const mountEl = document.getElementById("etf-kline-mount");
          if (!mountEl) return;
          if (!window.GIRKline) {
            mountEl.innerHTML = '<div class="sec-sub" style="padding:20px;text-align:center;">正在按需加载 K 线引擎…</div>';
            ensureKlineScript(basePrefix).then(function (kl) {
              const m2 = document.getElementById("etf-kline-mount");
              if (!m2 || currentEtfCode !== it.code) return;
              if (!kl) {
                m2.innerHTML = '<div class="sec-sub" style="padding:20px;text-align:center;">K 线模块加载失败，请<a href="' + escHtml(basePrefix + "charts.html#sym=" + encodeURIComponent(klineSym)) + '">前往全屏 K 线终端查看 →</a></div>';
                return;
              }
              mountEtfKline();
            });
            return;
          }
          if (!activeEtfChart) {
            activeEtfChart = window.GIRKline.mount(mountEl, {
              symbolId: klineSym,
              height: 310,
              mode: "modal",
              goldLocked: !!it.gold_locked,
              dualTrack: visibleEtfTracks(it) || null,
            });
          } else {
            activeEtfChart.resize();
          }
        }

        etfModalBody.querySelectorAll("[data-etf-modal-tab]").forEach(function (tBtn) {
          tBtn.addEventListener("click", function () {
            const target = tBtn.getAttribute("data-etf-modal-tab");
            currentEtfTab = target === "kline" ? "kline" : "detail";
            etfModalBody.querySelectorAll("[data-etf-modal-tab]").forEach(function (b) {
              const isAct = b === tBtn;
              b.classList.toggle("active", isAct);
              b.setAttribute("aria-selected", isAct ? "true" : "false");
            });
            etfModalBody.querySelectorAll("[data-etf-modal-pane]").forEach(function (p) {
              p.hidden = p.getAttribute("data-etf-modal-pane") !== target;
            });
            if (target === "kline") {
              window.requestAnimationFrame(mountEtfKline);
            }
          });
        });
        if (startTab === "kline") {
          window.requestAnimationFrame(mountEtfKline);
        }
      }
      etfModal._girStep = stepEtf;
      etfModal._girClose = function () { destroyEtfChart(); hideDialog(etfModal); };
      syncEtfStepButtons();
      if (etfModalBadges) etfModalBadges.scrollLeft = 0;
      if (!keepOpen || !etfModal.classList.contains("open")) {
        const closeBtn = etfModal.querySelector("[data-action='close-etf']");
        showDialog(etfModal, closeBtn);
      }
    }

    if (etfModal && !etfModal.dataset.boundClose) {
      etfModal.dataset.boundClose = "1";
      document.querySelectorAll("[data-action='close-etf']").forEach(function (b) {
        b.addEventListener("click", function () {
          if (typeof etfModal._girClose === "function") etfModal._girClose();
          else hideDialog(etfModal);
        });
      });
      etfModal.addEventListener("click", function (e) {
        const stepBtn = e.target.closest("[data-drawer-step]");
        if (stepBtn && !stepBtn.disabled) {
          e.preventDefault();
          const delta = parseInt(stepBtn.getAttribute("data-drawer-step") || "0", 10);
          if (delta && typeof etfModal._girStep === "function") etfModal._girStep(delta);
          return;
        }
        if (e.target === etfModal) {
          if (typeof etfModal._girClose === "function") etfModal._girClose();
          else hideDialog(etfModal);
        }
      });
    }

    return openEtfModal;
  }

  /* 14A. Channel Detail Pages Related ETFs Interactive Modal (#ch-etf-data) */
  const chEtfDataEl = document.getElementById("ch-etf-data");
  if (chEtfDataEl) {
    let chEtfs = [];
    try {
      const parsed = JSON.parse(chEtfDataEl.textContent || "[]");
      if (Array.isArray(parsed)) chEtfs = parsed;
    } catch (_) {
      chEtfs = [];
    }
    if (chEtfs.length > 0) {
      const openChEtfModal = createEtfModalController(chEtfs);
      const chEtfTable = document.getElementById("ch-related-etf-table");
      if (chEtfTable) {
        chEtfTable.querySelectorAll("tbody td .sec-sub").forEach(function (el) {
          const orig = el.textContent || "";
          const fmt = formatRawTurnoverText(orig);
          if (fmt !== orig) el.textContent = fmt;
        });
        chEtfTable.addEventListener("click", function (e) {
          const btn = e.target.closest("[data-etf-code]");
          if (btn) {
            openChEtfModal(btn.getAttribute("data-etf-code"), btn.getAttribute("data-open-tab") || "detail");
            return;
          }
          if (!e.target.closest("button, a, input, select, label, .star-btn")) {
            if (window.getSelection && String(window.getSelection()).trim()) return;
            const tr = e.target.closest("tbody tr");
            const rowBtn = tr ? tr.querySelector("[data-etf-code]") : null;
            if (rowBtn) {
              openChEtfModal(rowBtn.getAttribute("data-etf-code"), "detail");
            }
          }
        });
      }
    }
  }

  /* 14B. Full Global ETF Radar Page (#etf-data) */
  const etfDataEl = document.getElementById("etf-data");
  if (etfDataEl) {
    let allEtfs = [];
    try {
      const parsed = JSON.parse(etfDataEl.textContent || "[]");
      if (Array.isArray(parsed)) allEtfs = parsed;
    } catch (_) {
      allEtfs = [];
    }

    let currentFilteredEtfs = allEtfs.slice();
    let etfPager = null;
    const openEtfModal = createEtfModalController(
      allEtfs,
      function () { return currentFilteredEtfs; },
      function (nextIdx) { if (etfPager) etfPager.goToIndex(nextIdx); }
    );
    const etfState = {
      q: "",
      market: "all",
      assetClass: "all",
      region: "all",
      channel: "all",
      preset: "all",
      _qdiiPresetChannel: false,
      sortKey: "default",
      sortDir: 1,
    };

    const etfSearch = document.getElementById("etf-search");
    const etfClear = document.getElementById("etf-clear");
    const etfReset = document.getElementById("etf-reset");
    const etfCount = document.getElementById("etf-count");
    const etfActiveFiltersEl = document.getElementById("etf-active-filters");
    const etfAdvBtn = document.querySelector(".filter-panel [data-toggle-adv-filter], .filter-panel .filter-adv-btn");
    const etfTbody = document.getElementById("etf-tbody");
    const etfCardsEl = document.getElementById("etf-cards");
    etfPager = createPaginator({
      barId: "etf-pg-bar",
      tbodyEl: etfTbody,
      cardsEl: etfCardsEl,
      cardSelector: ".etf-mcard, .etf-card",
      scrollTargetEl: document.querySelector(".screener-bar") || etfCount,
      sliceMode: true,
      onPageChange: function () {
        renderEtfs(false, true);
      },
    });
    const etfStatOrthoTiles = Array.from(document.querySelectorAll("[data-etf-stat-ortho]"));
    const etfStatTiles = Array.from(document.querySelectorAll("[data-etf-stat-market]"));
    const etfMktBtns = Array.from(document.querySelectorAll("[data-etf-market]"));
    const etfAssetClassBtns = Array.from(document.querySelectorAll("[data-etf-asset-class]"));
    const etfRegionBtns = Array.from(document.querySelectorAll("[data-etf-region]"));
    const etfChanBtns = Array.from(document.querySelectorAll("[data-etf-channel]"));
    const etfPresetBtns = Array.from(document.querySelectorAll("[data-etf-preset]"));
    const etfSortThs = Array.from(document.querySelectorAll("table.etf-table th.sortable"));

    etfSortThs.forEach(function (th) {
      const btn = th.querySelector("button");
      if (btn) btn.disabled = allEtfs.length === 0;
      if (!th.dataset.baseLabel) {
        th.dataset.baseLabel = (th.textContent || "").replace(/\s*[⇅▲▼]\s*$/, "").trim();
      }
    });

    function matchesEtfPreset(it, p) {
      if (!p || p === "all") return true;
      const roleText = String(it.structural_role || "") + " " + String(it.action_role || "");
      if (p === "left-dip") {
        const dt = visibleEtfTracks(it);
        return it.asset_class !== "cash_mmf" && !isEtfHighRiskItem(it) && !!(dt && !dt.hard_block && (dt.left_tier === "strong_dip" || dt.left_tier === "staged_value"));
      }
      if (p === "right-trend") {
        if (it.gold_locked) return false;
        const dt = it && it.dual_track;
        return it.asset_class !== "cash_mmf" && !isEtfHighRiskItem(it) && !!(dt && !dt.hard_block && (dt.right_tier === "right_go" || dt.right_tier === "right_probe"));
      }
      if (p === "causal-cheap") {
        const ce = it && it.causal_eval;
        return !it.gold_locked && !!(ce && typeof ce.mispricing_pct === "number" && isFinite(ce.mispricing_pct) && ce.mispricing_pct >= 2.0);
      }
      if (p === "qdii") return it.channel === "境内QDII";
      if (p === "low-fee") {
        const ef = effectiveEtfFee(it);
        return isFiniteNum(ef) && ef <= 0.20;
      }
      if (p === "cash-shield") return roleText.indexOf("现金盾") !== -1 || it.asset_class === "cash_mmf";
      if (p === "base") {
        const allowGoldBase = isEtfPhysicalGoldLeftOpen(it);
        return (!it.gold_locked || allowGoldBase) && !isEtfHighRiskItem(it) && (
          allowGoldBase ||
          roleText.indexOf("底座") !== -1 ||
          roleText.indexOf("核心宽基") !== -1 ||
          (!it.structural_role && (it.asset_class === "fixed_income" || it.asset_class === "cash_mmf"))
        );
      }
      if (p === "high-risk") return isEtfHighRiskItem(it);
      if (p === "hide-gold") return !it.gold_locked || isEtfPhysicalGoldLeftOpen(it);
      if (p === "watchlist") return WatchlistStore.has("etf_" + it.code);
      return true;
    }

    function renderEtfActiveFilters() {
      let advCount = 0;
      if (etfState.assetClass !== "all") advCount += 1;
      if (etfState.region !== "all") advCount += 1;
      if (etfState.channel !== "all") advCount += 1;
      if (etfState.preset === "base" || etfState.preset === "cash-shield" || etfState.preset === "hide-gold") advCount += 1;
      if (etfAdvBtn) {
        const isOpen = etfAdvBtn.getAttribute("aria-expanded") === "true";
        const suffix = advCount > 0 ? " (" + advCount + ")" : "";
        etfAdvBtn.textContent = (isOpen ? "收起精细筛选" : "精细筛选") + suffix + (isOpen ? " ▴" : " ▾");
      }
      if (!etfActiveFiltersEl) return;
      const chips = [];
      if (etfState.market !== "all") {
        chips.push('<button type="button" class="active-chip" data-clear-etf="market">市场：' + escHtml(ETF_MARKET_LABELS[etfState.market] || etfState.market) + " ×</button>");
      }
      if (etfState.assetClass !== "all") {
        chips.push('<button type="button" class="active-chip" data-clear-etf="assetClass">大类：' + escHtml(ETF_ASSET_CLASS_LABELS[etfState.assetClass] || etfState.assetClass) + " ×</button>");
      }
      if (etfState.region !== "all") {
        chips.push('<button type="button" class="active-chip" data-clear-etf="region">区域：' + escHtml(ETF_REGION_LABELS[etfState.region] || etfState.region) + " ×</button>");
      }
      if (etfState.channel !== "all" && !(etfState.preset === "qdii" && etfState._qdiiPresetChannel)) {
        chips.push('<button type="button" class="active-chip" data-clear-etf="channel">通道：' + escHtml(etfState.channel) + " ×</button>");
      }
      if (etfState.preset !== "all") {
        chips.push('<button type="button" class="active-chip" data-clear-etf="preset">快捷：' + escHtml(ETF_PRESET_LABELS[etfState.preset] || etfState.preset) + " ×</button>");
      }
      if (etfState.q.trim()) {
        chips.push('<button type="button" class="active-chip" data-clear-etf="q">搜索：“' + escHtml(etfState.q.trim()) + "” ×</button>");
      }
      etfActiveFiltersEl.innerHTML = chips.join("");
    }

    function syncEtfSortHeaders() {
      etfSortThs.forEach(function (th) {
        const key = th.getAttribute("data-sort");
        const base = th.dataset.baseLabel || "";
        const target = th.querySelector("button") || th;
        if (etfState.sortKey === key) {
          const dirStr = etfState.sortDir === 1 ? "asc" : "desc";
          th.setAttribute("data-sort-dir", dirStr);
          th.setAttribute("aria-sort", etfState.sortDir === 1 ? "ascending" : "descending");
          target.textContent = base + (etfState.sortDir === 1 ? " ▲" : " ▼");
        } else {
          th.removeAttribute("data-sort-dir");
          th.removeAttribute("aria-sort");
          target.textContent = base + " ⇅";
        }
      });
    }

    function syncEtfUrlHash() {
      if (!history.replaceState) return;
      const params = [];
      if (etfState.market !== "all") params.push("market=" + encodeURIComponent(etfState.market));
      if (etfState.assetClass !== "all") params.push("asset_class=" + encodeURIComponent(etfState.assetClass));
      if (etfState.region !== "all") params.push("region=" + encodeURIComponent(etfState.region));
      if (etfState.channel !== "all") params.push("channel=" + encodeURIComponent(etfState.channel));
      if (etfState.preset !== "all") params.push("preset=" + encodeURIComponent(etfState.preset));
      if (etfState.q.trim()) params.push("q=" + encodeURIComponent(etfState.q.trim()));
      const nextUrl = params.length > 0
        ? "#" + params.join("&")
        : window.location.pathname + window.location.search;
      try {
        history.replaceState(null, "", nextUrl);
      } catch (_) {}
    }

    function resetAllEtfs() {
      window.clearTimeout(etfTimer);
      etfState.q = "";
      etfState.market = "all";
      etfState.assetClass = "all";
      etfState.region = "all";
      etfState.channel = "all";
      etfState.preset = "all";
      etfState._qdiiPresetChannel = false;
      etfState.sortKey = "default";
      etfState.sortDir = 1;
      if (etfSearch) etfSearch.value = "";
      renderEtfs(true);
    }

    function formatEtfCausalChips(it) {
      return fundCausalChips(it && it.causal_eval, it);
    }

    function renderEtfs(syncHash, keepPage) {
      if (!keepPage) etfPager.reset();
      if (syncHash !== false) syncEtfUrlHash();

      etfMktBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-etf-market") || "all") === etfState.market);
      });
      const activeCompositeAc = ETF_COMPOSITE_ASSET_CLASSES[etfState.assetClass] || null;
      const hasCompositeAcBtn = !!(
        activeCompositeAc &&
        etfAssetClassBtns.some(function (x) {
          return x.getAttribute("data-etf-asset-class") === etfState.assetClass;
        })
      );
      etfAssetClassBtns.forEach(function (b) {
        const val = b.getAttribute("data-etf-asset-class") || "all";
        const isAct =
          val === etfState.assetClass ||
          (!!activeCompositeAc && !hasCompositeAcBtn && activeCompositeAc.indexOf(val) !== -1);
        b.classList.toggle("active", isAct);
      });
      etfRegionBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-etf-region") || "all") === etfState.region);
      });
      etfStatOrthoTiles.forEach(function (t) {
        const so = t.getAttribute("data-etf-stat-ortho") || "all";
        let isAct = false;
        if (so === "all") {
          isAct =
            etfState.market === "all" &&
            etfState.assetClass === "all" &&
            etfState.region === "all" &&
            etfState.channel === "all" &&
            etfState.preset === "all";
        } else if (so === "qdii") {
          isAct = etfState.channel === "境内QDII";
        } else {
          isAct = etfState.assetClass === so;
        }
        t.classList.toggle("active", isAct);
        t.setAttribute("aria-pressed", isAct ? "true" : "false");
      });
      etfStatTiles.forEach(function (t) {
        const sm = t.getAttribute("data-etf-stat-market") || "all";
        const isAct =
          (sm === etfState.market ||
            (sm === "us-global" && (etfState.market === "us-global" || etfState.market === "us-stock" || etfState.market === "global"))) &&
          (sm !== "all" || (etfState.preset === "all" && etfState.assetClass === "all" && etfState.region === "all" && etfState.channel === "all"));
        t.classList.toggle("active", isAct);
        t.setAttribute("aria-pressed", isAct ? "true" : "false");
      });
      etfChanBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-etf-channel") || "all") === etfState.channel);
      });
      etfPresetBtns.forEach(function (b) {
        const p = b.getAttribute("data-etf-preset") || "all";
        let isAct = false;
        if (p === "qdii") {
          isAct = etfState.preset === "qdii" || (etfState.preset === "all" && etfState.channel === "境内QDII");
        } else if (p === "all") {
          isAct = etfState.preset === "all" && etfState.channel !== "境内QDII";
        } else {
          isAct = etfState.preset === p;
        }
        b.classList.toggle("active", isAct);
      });
      if (etfClear) {
        etfClear.hidden = !etfState.q;
        etfClear.style.display = etfState.q ? "" : "none";
      }

      const tokens = etfState.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
      let rows = allEtfs.filter(function (it) {
        if (etfState.market === "us-global") {
          if (it.market !== "us-stock" && it.market !== "global") return false;
        } else if (etfState.market !== "all" && it.market !== etfState.market) {
          return false;
        }
        if (etfState.assetClass !== "all") {
          if (activeCompositeAc) {
            if (activeCompositeAc.indexOf(it.asset_class) === -1) return false;
          } else if (it.asset_class !== etfState.assetClass) {
            return false;
          }
        }
        if (etfState.region !== "all") {
          if (etfState.region === "non_us") {
            if (["jp", "eu", "apac_em", "global"].indexOf(it.region) === -1) return false;
          } else if (it.region !== etfState.region) {
            return false;
          }
        }
        if (etfState.channel !== "all" && it.channel !== etfState.channel) return false;
        if (!matchesEtfPreset(it, etfState.preset)) return false;
        if (tokens.length > 0) {
          const acTxt = it.asset_class ? (ETF_ASSET_CLASS_LABELS[it.asset_class] || it.asset_class) : "";
          const rgTxt = it.region ? (ETF_REGION_LABELS[it.region] || it.region) : "";
          const dtE = visibleEtfTracks(it) || {};
          const hay = (
            (it.listing_code || "") + " " + it.code + " " + it.name + " " + it.market_label + " " + it.channel + " " +
            it.category + " " + acTxt + " " + rgTxt + " " + it.tracking_index + " " + it.top_holdings + " " +
            it.thesis_deep + " " + it.action_role + " " + (it.otc_feeder || "") + " " +
            (dtE.left_badge || "") + " " + (dtE.right_badge || "") + " " + (dtE.combined_label || "")
          ).toLowerCase();
          if (!tokens.every(function (tk) { return hay.indexOf(tk) !== -1; })) return false;
        }
        return true;
      });

      if (etfState.sortKey !== "default") {
        const key = etfState.sortKey;
        const dir = etfState.sortDir;
        rows = rows.slice().sort(function (a, b) {
          if (key === "left_score" || key === "right_score") {
            const va = a.dual_track && !a.dual_track.hard_block && isFiniteNum(a.dual_track[key]) ? a.dual_track[key] : null;
            const vb = b.dual_track && !b.dual_track.hard_block && isFiniteNum(b.dual_track[key]) ? b.dual_track[key] : null;
            if (va === null && vb === null) return 0;
            if (va === null) return 1;
            if (vb === null) return -1;
            return (va - vb) * dir;
          }
          if (key === "fee_num") {
            const ea = effectiveEtfFee(a);
            const eb = effectiveEtfFee(b);
            if (!isFiniteNum(ea)) return isFiniteNum(eb) ? 1 : 0;
            if (!isFiniteNum(eb)) return -1;
            return (ea - eb) * dir;
          }
          if (key === "causal_mp") {
            const va = a.causal_eval && isFiniteNum(a.causal_eval.mispricing_pct) ? a.causal_eval.mispricing_pct : null;
            const vb = b.causal_eval && isFiniteNum(b.causal_eval.mispricing_pct) ? b.causal_eval.mispricing_pct : null;
            if (va === null && vb === null) return 0;
            if (va === null) return 1;
            if (vb === null) return -1;
            return (va - vb) * dir;
          }
          return String(a[key] || "").localeCompare(String(b[key] || ""), "zh-Hans-CN", { numeric: true }) * dir;
        });
      }
      currentFilteredEtfs = rows;
      syncEtfSortHeaders();
      document.querySelectorAll("[data-etf-quick-sort]").forEach(function (btn) {
        const k = btn.getAttribute("data-etf-quick-sort");
        btn.classList.toggle("active", etfState.sortKey === k);
        btn.setAttribute("aria-pressed", etfState.sortKey === k ? "true" : "false");
      });
      renderEtfActiveFilters();

      const etfPgBounds = etfPager.getBounds(rows.length);
      const pageRows = rows.slice(etfPgBounds.start, etfPgBounds.end);
      if (etfCount) {
        etfCount.textContent = etfPager.formatCount(rows.length, allEtfs.length, "只重点 ETF");
      }
      const etfQdiiPanel = document.getElementById("etf-qdii-panel");
      if (etfQdiiPanel) {
        etfQdiiPanel.classList.toggle("qdii-panel-highlight", etfState.channel === "境内QDII" || etfState.preset === "qdii");
      }

      function compactEtfCellText(raw) {
        const s = String(raw || "").trim();
        const idx = s.indexOf("往期观察（见原日期）");
        if (idx > 0) {
          const t = s.slice(0, idx).trim().replace(/。+$/, "");
          if (t) return t + "。";
        }
        return s;
      }

      if (etfTbody) {
        if (rows.length === 0) {
          etfTbody.innerHTML =
            '<tr><td colspan="7"><div class="empty-state">' +
            '<div class="empty-title">未找到匹配的 ETF</div>' +
            '<div class="empty-sub">尝试清空搜索词或切换资产大类、区域与通道</div>' +
            '<button type="button" class="btn btn-sm" data-action="etf-reset-all">清空所有筛选条件</button>' +
            "</div></td></tr>";
        } else {
          etfTbody.innerHTML = pageRows.map(function (it) {
            const dispName = cleanEtfDisplayText(it.name);
            const dispCat = cleanEtfDisplayText(it.category);
            const kSym = "etf_" + it.code;
            const isStar = WatchlistStore.has(kSym);
            const orthoTag = buildEtfOrthoTag(it);
            const navTierHtml = renderNavTierBadge(it);
            const closeHtml = it.kline_close_label
              ? '<div class="etf-live-close">' + escHtml(it.kline_close_label) + "</div>"
              : "";
            const starBtn =
              '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" data-watch-kind="etf" ' +
              'data-watch-id="' + escHtml(it.code) + '" data-watch-kline="' + escHtml(kSym) + '" ' +
              'data-watch-code="' + escHtml(it.listing_code || it.code) + '" data-watch-name="' + escHtml(dispName) + '" aria-label="切换自选">' +
              (isStar ? "★" : "☆") + "</button>";
            return (
              "<tr>" +
              '<td><div>' + starBtn + ' <strong>' + escHtml(dispName) + '</strong></div><div><span class="code-tag">' + escHtml(it.listing_code || it.code) + '</span> <span class="etf-chan-tag">' + escHtml(dispCat) + "</span></div></td>" +
              '<td><div><span class="mkt-badge mkt-' + escHtml(it.market) + '">' + escHtml(it.market_label) + '</span></div><div><span class="etf-chan-tag">' + escHtml(it.listing_channel || it.channel) + "</span></div>" + (orthoTag ? "<div>" + orthoTag + "</div>" : "") + "</td>" +
              "<td><div>" + escHtml(fundBenchmark(it)) + "</div>" + formatEtfCausalChips(it) + "</td>" +
              fmtEtfFeeTd(it) +
              "<td>" + closeHtml + '<div class="sec-sub">' + escHtml(fundLiquidity(it)) + "</div></td>" +
              '<td><div><span class="prem-pill prem-' + escHtml(it.premium_status) + '">' + escHtml(it.rating_label || PREM_LABELS[it.premium_status] || "折溢价待核") + "</span>" + (navTierHtml ? " " + navTierHtml : "") + '</div><div class="sec-sub">' + escHtml(compactEtfCellText(it.premium_note)) + "</div></td>" +
              "<td>" + renderEtfRolePillBlock(it) + renderDualTrackMiniRow(visibleEtfTracks(it), false) + '<div class="etf-act-row"><button type="button" class="dossier-btn" data-etf-code="' + escHtml(it.code) + '">深度拆解</button><button type="button" class="kline-quick-btn" data-etf-code="' + escHtml(it.code) + '" data-open-tab="kline">📈 K线</button></div></td>' +
              "</tr>"
            );
          }).join("");
        }
      }

      if (etfCardsEl) {
        if (rows.length === 0) {
          etfCardsEl.innerHTML =
            '<div class="panel-card empty-state">' +
            '<div class="empty-title">未找到匹配的 ETF</div>' +
            '<div class="empty-sub">尝试清空搜索词或切换资产大类、区域与通道</div>' +
            '<button type="button" class="btn btn-sm" data-action="etf-reset-all">清空所有筛选条件</button>' +
            "</div>";
        } else {
          etfCardsEl.innerHTML = pageRows.map(function (it) {
            const dispName = cleanEtfDisplayText(it.name);
            const kSym = "etf_" + it.code;
            const isStar = WatchlistStore.has(kSym);
            const orthoTag = buildEtfOrthoTag(it);
            const navTierHtml = renderNavTierBadge(it);
            const closeHtml = it.kline_close_label
              ? '<div class="etf-live-close">' + escHtml(it.kline_close_label) + "</div>"
              : "";
            const starBtn =
              '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" data-watch-kind="etf" ' +
              'data-watch-id="' + escHtml(it.code) + '" data-watch-kline="' + escHtml(kSym) + '" ' +
              'data-watch-code="' + escHtml(it.listing_code || it.code) + '" data-watch-name="' + escHtml(dispName) + '" aria-label="切换自选">' +
              (isStar ? "★" : "☆") + "</button>";
            return (
              '<div class="etf-card etf-mcard">' +
              '<div class="etf-card-top">' +
              '<div class="etf-card-head-row">' + starBtn + ' <span class="mkt-badge mkt-' + escHtml(it.market) + '">' + escHtml(it.market_label) + "</span></div>" +
              renderEtfRolePillInline(it) +
              "</div>" +
              '<div class="etf-card-title-row"><strong>' + escHtml(dispName) + '</strong> <span class="code-tag">' + escHtml(it.listing_code || it.code) + "</span></div>" +
              closeHtml +
              '<div class="etf-card-meta"><span><strong>通道：</strong>' + escHtml(it.listing_channel || it.channel) + "</span><span><strong>费率：</strong>" + escHtml(fmtEtfFeeInline(it)) + "</span><span><strong>规模：</strong>" + escHtml(compactEtfCellText(it.aum)) + "</span>" + orthoTag + "</div>" +
              '<div><span class="prem-pill prem-' + escHtml(it.premium_status) + '">' + escHtml(it.rating_label || PREM_LABELS[it.premium_status] || "折溢价待核") + "</span>" + (navTierHtml ? " " + navTierHtml : "") + ' <span class="sec-sub">' + escHtml(fundLiquidity(it)) + "</span></div>" +
              formatEtfCausalChips(it) +
              renderDualTrackMiniRow(visibleEtfTracks(it), false) +
              '<div class="sc-summary">' + escHtml(compactEtfCellText(it.thesis_deep)) + "</div>" +
              '<div class="etf-act-row"><button type="button" class="dossier-btn" data-etf-code="' + escHtml(it.code) + '">ETF 7 维拆解</button><button type="button" class="kline-quick-btn" data-etf-code="' + escHtml(it.code) + '" data-open-tab="kline">📈 K线</button></div>' +
              "</div>"
            );
          }).join("");
        }
      }
      etfPager.renderBar(rows.length);
    }

    let etfTimer = 0;
    if (etfSearch) {
      etfSearch.addEventListener("input", function () {
        etfState.q = etfSearch.value;
        if (etfClear) {
          etfClear.hidden = !etfState.q;
          etfClear.style.display = etfState.q ? "" : "none";
        }
        window.clearTimeout(etfTimer);
        etfTimer = window.setTimeout(function () { renderEtfs(true); }, 60);
      });
    }
    if (etfClear) {
      etfClear.addEventListener("click", function () {
        window.clearTimeout(etfTimer);
        etfState.q = "";
        if (etfSearch) { etfSearch.value = ""; etfSearch.focus(); }
        renderEtfs(true);
      });
    }
    if (etfReset) {
      etfReset.addEventListener("click", resetAllEtfs);
    }
    etfStatOrthoTiles.forEach(function (tile) {
      function handleOrthoStatSelect() {
        const so = tile.getAttribute("data-etf-stat-ortho") || "all";
        etfState.market = "all";
        if (so === "all") {
          etfState.assetClass = "all";
          etfState.region = "all";
          etfState.channel = "all";
          etfState.preset = "all";
        } else if (so === "qdii") {
          const alreadyOnlyQdii =
            etfState.channel === "境内QDII" &&
            etfState.assetClass === "all" &&
            etfState.region === "all";
          etfState.channel = alreadyOnlyQdii ? "all" : "境内QDII";
          etfState.assetClass = "all";
          etfState.region = "all";
          if (etfState.preset === "qdii") etfState.preset = "all";
        } else {
          const alreadySame = etfState.assetClass === so && etfState.channel === "all";
          etfState.assetClass = alreadySame ? "all" : so;
          etfState.channel = "all";
          etfState.region = "all";
          if (etfState.preset === "qdii") etfState.preset = "all";
        }
        renderEtfs(true);
      }
      tile.addEventListener("click", handleOrthoStatSelect);
      tile.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleOrthoStatSelect();
        }
      });
    });
    etfStatTiles.forEach(function (tile) {
      function handleStatSelect() {
        const sm = tile.getAttribute("data-etf-stat-market") || "all";
        etfState.market = sm !== "all" && etfState.market === sm ? "all" : sm;
        etfState.assetClass = "all";
        etfState.region = "all";
        if (sm === "all") {
          etfState.channel = "all";
          etfState.preset = "all";
        }
        renderEtfs(true);
      }
      tile.addEventListener("click", handleStatSelect);
      tile.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleStatSelect();
        }
      });
    });
    etfMktBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        etfState.market = b.getAttribute("data-etf-market") || "all";
        etfState.assetClass = "all";
        etfState.region = "all";
        renderEtfs(true);
      });
    });
    etfAssetClassBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        const ac = b.getAttribute("data-etf-asset-class") || "all";
        etfState.assetClass = etfState.assetClass === ac && ac !== "all" ? "all" : ac;
        etfState.market = "all";
        renderEtfs(true);
      });
    });
    etfRegionBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        const rg = b.getAttribute("data-etf-region") || "all";
        etfState.region = etfState.region === rg && rg !== "all" ? "all" : rg;
        etfState.market = "all";
        renderEtfs(true);
      });
    });
    etfChanBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        etfState.channel = b.getAttribute("data-etf-channel") || "all";
        etfState._qdiiPresetChannel = false;
        if (etfState.preset === "qdii") etfState.preset = "all";
        renderEtfs(true);
      });
    });
    etfPresetBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        const p = b.getAttribute("data-etf-preset") || "all";
        if (p === "qdii") {
          const turningOff = etfState.preset === "qdii" || (etfState.preset === "all" && etfState.channel === "境内QDII");
          if (turningOff) {
            etfState.preset = "all";
            etfState.channel = "all";
            etfState._qdiiPresetChannel = false;
          } else {
            etfState.preset = "qdii";
            etfState.channel = "境内QDII";
            etfState._qdiiPresetChannel = true;
            if (etfState.sortKey === "left_score" || etfState.sortKey === "right_score") {
              etfState.sortKey = "default";
              etfState.sortDir = 1;
            }
          }
        } else if (p === "all") {
          etfState.preset = "all";
          if (etfState._qdiiPresetChannel || etfState.channel === "境内QDII") {
            etfState.channel = "all";
            etfState._qdiiPresetChannel = false;
          }
          if (etfState.sortKey === "left_score" || etfState.sortKey === "right_score") {
            etfState.sortKey = "default";
            etfState.sortDir = 1;
          }
        } else {
          if (etfState._qdiiPresetChannel || etfState.preset === "qdii") {
            etfState.channel = "all";
            etfState._qdiiPresetChannel = false;
          }
          etfState.preset = etfState.preset === p ? "all" : p;
          if (etfState.preset === "left-dip") {
            etfState.sortKey = "left_score";
            etfState.sortDir = -1;
          } else if (etfState.preset === "right-trend") {
            etfState.sortKey = "right_score";
            etfState.sortDir = -1;
          } else if (etfState.sortKey === "left_score" || etfState.sortKey === "right_score") {
            etfState.sortKey = "default";
            etfState.sortDir = 1;
          }
        }
        renderEtfs(true);
      });
    });
    document.querySelectorAll("[data-etf-quick-sort]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const k = btn.getAttribute("data-etf-quick-sort");
        if (etfState.sortKey === k) {
          etfState.sortKey = "default";
          etfState.sortDir = 1;
        } else {
          etfState.sortKey = k;
          etfState.sortDir = -1;
        }
        renderEtfs(false);
      });
    });
    etfSortThs.forEach(function (th) {
      const btn = th.querySelector("button") || th;
      btn.addEventListener("click", function () {
        const k = th.getAttribute("data-sort");
        if (etfState.sortKey === k) etfState.sortDir *= -1;
        else {
          etfState.sortKey = k;
          etfState.sortDir = k === "causal_mp" ? -1 : 1;
        }
        renderEtfs(false);
      });
    });
    if (etfAdvBtn) {
      etfAdvBtn.addEventListener("click", function () {
        window.setTimeout(renderEtfActiveFilters, 0);
      });
    }
    if (etfActiveFiltersEl) {
      etfActiveFiltersEl.addEventListener("click", function (e) {
        const btn = e.target.closest("[data-clear-etf]");
        if (!btn) return;
        const field = btn.getAttribute("data-clear-etf");
        if (field === "market") etfState.market = "all";
        else if (field === "assetClass") etfState.assetClass = "all";
        else if (field === "region") etfState.region = "all";
        else if (field === "channel") {
          etfState.channel = "all";
          etfState._qdiiPresetChannel = false;
          if (etfState.preset === "qdii") etfState.preset = "all";
        } else if (field === "preset") {
          if (etfState.preset === "qdii" && etfState._qdiiPresetChannel) {
            etfState.channel = "all";
            etfState._qdiiPresetChannel = false;
          }
          etfState.preset = "all";
        }
        else if (field === "q") {
          etfState.q = "";
          if (etfSearch) etfSearch.value = "";
        }
        renderEtfs(true);
      });
    }
    [etfTbody, etfCardsEl].forEach(function (container) {
      if (!container) return;
      container.addEventListener("click", function (e) {
        if (e.target.closest("[data-action='etf-reset-all']")) {
          resetAllEtfs();
          return;
        }
        const btn = e.target.closest("[data-etf-code]");
        if (btn) {
          openEtfModal(btn.getAttribute("data-etf-code"), btn.getAttribute("data-open-tab") || "detail");
          return;
        }
        if (container === etfTbody && !e.target.closest("button, a, input, select, label, .star-btn")) {
          if (window.getSelection && String(window.getSelection()).trim()) return;
          const tr = e.target.closest("tr");
          const rowBtn = tr ? tr.querySelector("[data-etf-code]") : null;
          if (rowBtn) {
            openEtfModal(rowBtn.getAttribute("data-etf-code"), "detail");
          }
        }
      });
    });

    function applyEtfHash() {
      etfState.q = "";
      etfState.market = "all";
      etfState.assetClass = "all";
      etfState.region = "all";
      etfState.channel = "all";
      etfState.preset = "all";
      const raw = (window.location.hash || "").replace(/^#/, "").trim();
      if (!raw) {
        if (etfSearch) etfSearch.value = "";
        return;
      }
      raw.split("&").forEach(function (pair) {
        const eq = pair.indexOf("=");
        if (eq <= 0) return;
        const k = safeDecode(pair.slice(0, eq));
        const v = safeDecode(pair.slice(eq + 1));
        if (k === "market" && ["all", "a-share", "hk-stock", "us-stock", "global", "us-global", "multi-asset"].indexOf(v) !== -1) {
          etfState.market = v;
        } else if (k === "asset_class" && VALID_ETF_ASSET_CLASSES.indexOf(v) !== -1) {
          etfState.assetClass = v;
        } else if (k === "region" && VALID_ETF_REGIONS.indexOf(v) !== -1) {
          etfState.region = v;
        } else if (k === "channel" && v) {
          etfState.channel = v;
        } else if (k === "preset" && VALID_ETF_PRESETS.indexOf(v) !== -1) {
          if (v === "qdii") {
            etfState.preset = "qdii";
            etfState.channel = "境内QDII";
            etfState._qdiiPresetChannel = true;
          } else {
            etfState.preset = v;
          }
        } else if (k === "q") {
          etfState.q = v;
        }
      });
      if (etfSearch) etfSearch.value = etfState.q;
      const etfAdvPanel = (etfSearch && etfSearch.closest(".filter-panel")) || document.querySelector(".filter-panel");
      if (etfAdvPanel) {
        const advTray = etfAdvPanel.querySelector(".filter-adv-tray");
        if (advTray) {
          const hasAdvHash =
            etfState.assetClass !== "all" ||
            etfState.region !== "all" ||
            etfState.channel !== "all" ||
            (etfState.market !== "all" && !!advTray.querySelector("[data-etf-market]"));
          if (hasAdvHash) setAdvFilterTrayOpen(etfAdvPanel, true);
        }
      }
    }

    if (allEtfs.length > 0) {
      applyEtfHash();
      renderEtfs(false);
      root.classList.add("etf-enhanced");
      window.addEventListener("gir-gold-expired", () => renderEtfs(false, true));
      window.addEventListener("gir:watchlist-change", function () {
        if (etfState.preset === "watchlist") renderEtfs(false, true);
      });
      window.addEventListener("hashchange", function () {
        applyEtfHash();
        renderEtfs(false);
      });
    }
  }

  /* ------------------------------------------------------------------------
     15. Beginner Guide Glossary Search & Category Filter (guide.html)
     ------------------------------------------------------------------------ */
  const guideTermGrid = document.getElementById("guide-term-grid");
  if (guideTermGrid) {
    const gCards = Array.from(guideTermGrid.querySelectorAll(".guide-term-card"));
    const gSearch = document.getElementById("guide-term-search");
    const gClear = document.getElementById("guide-term-clear");
    const gReset = document.getElementById("guide-term-reset");
    const gEmptyReset = document.getElementById("guide-empty-reset");
    const gCount = document.getElementById("guide-term-count");
    const gEmpty = document.getElementById("guide-term-empty");
    const gMoreBtn = document.getElementById("guide-term-more-btn");
    const gCatBtns = Array.from(document.querySelectorAll("[data-guide-cat]"));
    const gState = { cat: "all", q: "" };
    let gMoreExpanded = !gMoreBtn;
    let gTimer = 0;

    gCards.forEach(function (card) {
      if (card.classList.contains("guide-term-hidden")) {
        card.dataset.guideInitFold = "1";
      }
    });

    function revealAllGuideCards() {
      gMoreExpanded = true;
      gCards.forEach(function (card) {
        card.classList.remove("guide-term-hidden");
      });
      if (gMoreBtn) {
        gMoreBtn.hidden = true;
        gMoreBtn.style.display = "none";
      }
    }

    function ensureGuideSearchVisible() {
      if (!gSearch) return;
      const panel = gSearch.closest(".filter-panel") || gSearch;
      const rect = panel.getBoundingClientRect();
      const stickyOff = getStickyOffset();
      if (rect.top < stickyOff || rect.bottom > window.innerHeight - 140) {
        const top = window.scrollY + rect.top - stickyOff;
        window.scrollTo({ top: Math.max(0, top), behavior: "auto" });
      }
    }

    function applyGuideFilter(ensureVisible) {
      gCatBtns.forEach(function (b) {
        b.classList.toggle("active", (b.getAttribute("data-guide-cat") || "all") === gState.cat);
      });
      if (gClear) {
        gClear.hidden = !gState.q;
        gClear.style.display = gState.q ? "" : "none";
      }
      const tokens = gState.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const isFiltered = gState.cat !== "all" || tokens.length > 0;
      let shown = 0;
      let hasFolded = false;
      gCards.forEach(function (card) {
        const cat = card.getAttribute("data-guide-term-cat") || "";
        const hay = (card.getAttribute("data-guide-term-search") || card.textContent || "").toLowerCase();
        const okCat = gState.cat === "all" || cat === gState.cat;
        const okQ = tokens.length === 0 || tokens.every(function (tk) { return hay.indexOf(tk) !== -1; });
        const ok = okCat && okQ;
        const folded = !isFiltered && !gMoreExpanded && card.dataset.guideInitFold === "1";
        card.classList.toggle("guide-term-hidden", folded);
        card.style.display = ok && !folded ? "" : "none";
        if (folded) hasFolded = true;
        if (ok) shown++;
      });
      if (gMoreBtn) {
        const hideMore = gMoreExpanded || isFiltered || !hasFolded;
        gMoreBtn.hidden = hideMore;
        gMoreBtn.style.display = hideMore ? "none" : "";
        const wrap = gMoreBtn.closest(".guide-term-more-wrap");
        if (wrap) {
          wrap.hidden = hideMore;
          wrap.style.display = hideMore ? "none" : "";
        }
      }
      if (gCount) {
        gCount.textContent = "共收录 " + shown + " / " + gCards.length + " 条高频白话词条";
      }
      if (gEmpty) {
        gEmpty.hidden = shown > 0;
        gEmpty.style.display = shown === 0 ? "" : "none";
      }
      if (ensureVisible) {
        ensureGuideSearchVisible();
      }
    }

    function resetGuideFilter() {
      window.clearTimeout(gTimer);
      gState.cat = "all";
      gState.q = "";
      if (gSearch) gSearch.value = "";
      applyGuideFilter(true);
    }

    if (gMoreBtn) {
      gMoreBtn.addEventListener("click", function () {
        revealAllGuideCards();
        applyGuideFilter(false);
      });
    }
    if (gSearch) {
      gSearch.addEventListener("input", function () {
        gState.q = gSearch.value;
        if (gClear) {
          gClear.hidden = !gState.q;
          gClear.style.display = gState.q ? "" : "none";
        }
        window.clearTimeout(gTimer);
        gTimer = window.setTimeout(function () { applyGuideFilter(true); }, 50);
      });
    }
    if (gClear) {
      gClear.addEventListener("click", function () {
        window.clearTimeout(gTimer);
        gState.q = "";
        if (gSearch) { gSearch.value = ""; gSearch.focus(); }
        applyGuideFilter(true);
      });
    }
    if (gReset) gReset.addEventListener("click", resetGuideFilter);
    if (gEmptyReset) gEmptyReset.addEventListener("click", resetGuideFilter);
    gCatBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        gState.cat = b.getAttribute("data-guide-cat") || "all";
        applyGuideFilter(true);
      });
    });
    function applyGuideHash() {
      const raw = (window.location.hash || "").replace(/^#/, "").trim();
      if (/^term-/i.test(raw)) {
        revealAllGuideCards();
        return false;
      }
      if (!raw || raw.indexOf("=") === -1) return false;
      let matched = false;
      raw.split("&").forEach(function (pair) {
        const eq = pair.indexOf("=");
        if (eq <= 0) return;
        const k = safeDecode(pair.slice(0, eq));
        const v = safeDecode(pair.slice(eq + 1));
        if (k === "q") {
          gState.q = v;
          if (gSearch) gSearch.value = v;
          matched = true;
        } else if (k === "cat" && v) {
          gState.cat = v;
          matched = true;
        }
      });
      return matched;
    }

    function scrollToGuideTermHash() {
      const raw = (window.location.hash || "").replace(/^#/, "").trim();
      if (!/^term-/i.test(raw)) return;
      const target = document.getElementById(raw);
      if (target) {
        window.requestAnimationFrame(function () {
          if (typeof target.scrollIntoView === "function") {
            target.scrollIntoView({ behavior: prefersReducedMotion ? "auto" : "smooth", block: "center" });
          } else {
            const top = target.getBoundingClientRect().top + window.scrollY - getStickyOffset();
            window.scrollTo({ top: Math.max(0, top), behavior: "auto" });
          }
        });
      }
    }

    const hadGuideHash = applyGuideHash();
    applyGuideFilter(hadGuideHash);
    scrollToGuideTermHash();
    window.addEventListener("hashchange", function () {
      if (applyGuideHash()) {
        applyGuideFilter(true);
      } else if (/^#term-/i.test(window.location.hash || "")) {
        revealAllGuideCards();
        applyGuideFilter(false);
        scrollToGuideTermHash();
      }
    });
  }

  /* ------------------------------------------------------------------------
     16. Interactive Personal Wallet Calculator (`#wallet-calc-data`)
     ------------------------------------------------------------------------ */
  const walletDataEl = document.getElementById("wallet-calc-data");
  const walletBox = document.querySelector("[data-wallet-calc]");
  if (walletDataEl && walletBox) {
    let wCfg = { gold_new_buy_allowed: false, eq_cap_pct: null, gold_cap_pct: 10 };
    try {
      const parsed = JSON.parse(walletDataEl.textContent || "{}");
      if (parsed && typeof parsed === "object") wCfg = Object.assign(wCfg, parsed);
    } catch (_) {}

    const amountInput = walletBox.querySelector("[data-wcalc-amount]");
    const presetBtns = Array.from(walletBox.querySelectorAll("[data-wcalc-preset]"));
    const profileBtns = Array.from(walletBox.querySelectorAll("[data-wcalc-profile]"));
    const taxSelect = walletBox.querySelector("[data-wcalc-tax]");
    const mortgageInput = walletBox.querySelector("[data-wcalc-mortgage]");
    const hasGoldChk = walletBox.querySelector("[data-wcalc-hasgold]");
    const riskHeldInput = walletBox.querySelector("[data-wcalc-risk-held]");
    const taxableInput = walletBox.querySelector("[data-wcalc-income]");
    const heldGoldInput = walletBox.querySelector("[data-wcalc-gold-held]");
    const emergencyMonthsInput = walletBox.querySelector("[data-wcalc-emergency-months]");
    const monthlyExpenseInput = walletBox.querySelector("[data-wcalc-monthly-expense]");
    const hasOffshoreChk = walletBox.querySelector("[data-wcalc-offshore]");
    const outBucketsEl = walletBox.querySelector("[data-wcalc-buckets]");
    const outRulesEl = walletBox.querySelector("[data-wcalc-rules]");
    const copyBtn = walletBox.querySelector("[data-wcalc-copy]");

    let curWan = 10;
    let curProfile = "balanced"; // conservative | balanced | aggressive
    let curTax = 20;
    let curMortgage = 3.05;
    let curHasGold = false;
    let curHasOffshore = false;
    // Earlier versions persisted personal balances. Keep this calculator in memory only.
    try { localStorage.removeItem("gir_wallet_calc"); } catch (_) {}
    if (amountInput) amountInput.value = String(curWan);
    if (taxSelect) taxSelect.value = String(curTax);
    if (mortgageInput) mortgageInput.value = curMortgage.toFixed(2);
    if (hasGoldChk) hasGoldChk.checked = curHasGold;
    if (heldGoldInput) heldGoldInput.value = "";
    if (hasOffshoreChk) hasOffshoreChk.checked = curHasOffshore;

    const PROFILES = {
      conservative: { label: "保守稳健", liquid: 25, stable: 50, equity: 18, multi: 7, goldSlot: 5 },
      balanced: { label: "均衡成长", liquid: 20, stable: 40, equity: 30, multi: 10, goldSlot: 8 },
      aggressive: { label: "积极进取", liquid: 15, stable: 28, equity: 42, multi: 15, goldSlot: 10 },
    };

    function fmtRmb(v) {
      return "¥" + Math.round(v).toLocaleString("en-US");
    }

    function computeWalletPlan() {
      if (!isFiniteNum(curWan) || curWan < 0.1 || curWan > 10000 ||
          Math.round(curWan * 10000) / 10000 !== curWan) {
        return { error: "可投资总额须在 0.1 至 10000 万元之间，最小单位为 1 元。" };
      }
      const total = Math.round(curWan * 10000);
      const [held = 0, riskHeld = 0, emergencyMonths = 0, monthlyExpense = 0, pendingRisk = 0] = arguments;
      if (!isFiniteNum(held) || held < 0 || held > total) {
        return { error: "请填写已有黄金市值（0 至 " + fmtRmb(total) + "）。金额待核，黄金新增为 0 元。" };
      }
      if (!isFiniteNum(riskHeld) || riskHeld < 0 || !isFiniteNum(pendingRisk) || pendingRisk < 0) {
        return { error: "请核实股票、转债和挂单金额。所有已有持仓向上取整后不能超过总资产。" };
      }
      if (!isFiniteNum(emergencyMonths) || emergencyMonths < 0 || !isFiniteNum(monthlyExpense) || monthlyExpense < 0) {
        return { error: "请填写有效的应急储备月数与月刚性支出金额。" };
      }
      // Count fractional holdings conservatively once (existing + pending never double-deducted).
      const heldGoldAmt = Math.ceil(held);
      const riskHeldAmt = Math.ceil(riskHeld + pendingRisk);
      if (riskHeldAmt + heldGoldAmt > total) {
        return { error: "请核实股票、转债和挂单金额。所有已有持仓向上取整后不能超过总资产。" };
      }
      function toBasisPoints(pct) {
        // Read published decimal digits directly so 3.27% is 327 bp, never 330.
        if (pct < 0.01) return 0;
        const parts = String(pct).split(".");
        return Number(parts[0]) * 100 + Number(((parts[1] || "") + "00").slice(0, 2));
      }
      function largestRemainderSplit(poolYuan, entries) {
        const out = {};
        if (poolYuan <= 0) {
          for (let i = 0; i < entries.length; i += 1) out[entries[i][0]] = 0;
          return out;
        }
        const raw = entries.map(function (e) { return Math.max(0, Number(e[1]) || 0); });
        const sumRaw = raw.reduce(function (a, b) { return a + b; }, 0);
        if (sumRaw <= 0) {
          for (let i = 0; i < entries.length; i += 1) out[entries[i][0]] = i === 0 ? poolYuan : 0;
          return out;
        }
        const scaled = Math.abs(sumRaw - poolYuan) > 1e-12
          ? raw.map(function (v) { return v * poolYuan / sumRaw; })
          : raw.slice();
        const bases = scaled.map(function (x) { return Math.floor(x); });
        const rems = scaled.map(function (x, idx) { return Math.round((x - bases[idx]) * 1e12) / 1e12; });
        let leftover = poolYuan - bases.reduce(function (a, b) { return a + b; }, 0);
        const order = entries.map(function (_, idx) { return idx; }).sort(function (a, b) {
          if (rems[b] !== rems[a]) return rems[b] - rems[a];
          return a - b;
        });
        for (let k = 0; k < leftover && k < order.length; k += 1) {
          bases[order[k]] += 1;
        }
        for (let i = 0; i < entries.length; i += 1) out[entries[i][0]] = bases[i];
        return out;
      }
      const totalCash = total - heldGoldAmt - riskHeldAmt;
      const clampedEmMonths = (emergencyMonths > 0 && monthlyExpense > 0)
        ? Math.max(6, Math.min(12, Math.round(emergencyMonths)))
        : 0;
      const emergencyTarget = clampedEmMonths > 0 ? Math.ceil(monthlyExpense * clampedEmMonths) : 0;
      const emergencyLocked = emergencyTarget > 0 && totalCash < emergencyTarget;
      const emergencyShortfallAmt = emergencyLocked ? Math.max(0, emergencyTarget - totalCash) : 0;

      const prof = PROFILES[curProfile] || PROFILES.balanced;
      const codes = Array.isArray(wCfg.gold_codes) ? wCfg.gold_codes : [];
      const expired = !(Date.now() < Date.parse(wCfg.expires_at));
      const right = wCfg.gold_new_buy_allowed === true && isFiniteNum(wCfg.track_b_pct) &&
        wCfg.track_b_pct > 0 && wCfg.track_b_pct <= 8 ? wCfg.track_b_pct : 0;
      const left = right ? wCfg.track_a_pct : wCfg.gold_left_ok === true ? wCfg.gold_left_cap_pct : 0;
      const leftCap = codes.length && isFiniteNum(left) && left > 0 && left <= 7 ? left : 0;
      const goldAllowed = !expired && right > 0;
      const goldLeftOk = !expired && !goldAllowed && leftCap > 0;
      const eqCap = isFiniteNum(wCfg.eq_cap_pct) ? Math.max(0, Math.min(100, wCfg.eq_cap_pct)) : 0;

      // Respect live market equity cap: trim aggressive equity & scale multi-asset risk budget if red-light capped
      const budgets = [wCfg.a_left_budget_pct, wCfg.a_right_budget_pct];
      const complete = budgets.every(x => isFiniteNum(x) && x >= 0 && x <= 100);
      const eqTarget = complete ? Math.min(prof.equity, eqCap, budgets[0] + budgets[1]) : 0;
      let multiTarget = prof.multi;
      if (eqCap < prof.equity) {
        multiTarget = eqCap === 0
          ? Math.min(prof.multi, 5)
          : Math.min(prof.multi, Math.max(5, Math.round(prof.multi * (eqCap / prof.equity))));
      }
      const editionBp = Math.min(prof.goldSlot * 100, toBasisPoints(leftCap) + toBasisPoints(right));
      const editionGoldLimit = Math.floor(total * editionBp / 10000);
      const editionGoldNew = Math.max(0, Math.min(editionGoldLimit, total - riskHeldAmt) - heldGoldAmt);
      const goldBp = expired ? 0 : editionBp;
      const goldLimit = Math.floor(total * goldBp / 10000);
      const jointCap = Math.floor(total * toBasisPoints(eqCap) / 10000);

      let goldNewAmt = 0;
      let goldAmt = heldGoldAmt;
      let eqAmt = 0;
      let multiAmt = 0;
      let liqAmt = 0;
      let stabAmt = 0;
      if (emergencyLocked) {
        // Emergency reserve shortfall: strictly lock new equity, multi & gold additions to ¥0.
        liqAmt = totalCash;
        stabAmt = 0;
      } else {
        const deployableCash = totalCash - emergencyTarget;
        goldNewAmt = Math.max(0, Math.min(goldLimit - heldGoldAmt, deployableCash));
        goldAmt = heldGoldAmt + goldNewAmt;
        // Preserve the profile's relative weights if existing gold exceeds its cap.
        // Largest-remainder rounding conserves 1 yuan strictly without ever allocating remainder to gold.
        const scale = (total - goldAmt) / (total - goldLimit);
        const fromEq = goldAllowed ? Math.min(eqTarget, Math.floor(goldBp / 200)) : 0;
        // Reserve existing holdings + pending orders once. Count the entire multi bucket towards
        // the joint cap, even when its fund mix is unknown. Never round a cap up.
        const deployableAfterGold = deployableCash - goldNewAmt;
        const room = Math.max(0, Math.min(jointCap - riskHeldAmt, deployableAfterGold));
        const eqBp = Math.max(0, toBasisPoints(eqTarget) - toBasisPoints(fromEq));
        eqAmt = Math.min(room, Math.max(0, Math.floor(total * eqBp / 10000 * scale) - riskHeldAmt));
        multiAmt = Math.min(room - eqAmt, Math.round(total * multiTarget / 100 * scale));
        const free = total - riskHeldAmt - eqAmt - multiAmt - goldAmt;
        const liqExact = Math.min(free, Math.max(emergencyTarget, total * prof.liquid / 100 * scale));
        const stabExact = Math.max(0, free - liqExact);
        const split = largestRemainderSplit(free, [["stab", stabExact], ["liq", liqExact]]);
        liqAmt = split.liq;
        stabAmt = split.stab;
      }
      const trancheText = goldLeftOk && goldNewAmt > 0
        ? [30, 40, 30].map(weight => "¥" + (goldNewAmt * weight / 100).toLocaleString("en-US", {
          minimumFractionDigits: 2, maximumFractionDigits: 2,
        })).join("、") : "";
      const pct = (amount) => Number((amount * 100 / total).toFixed(2));
      const liqPct = pct(liqAmt);
      const stabPct = pct(stabAmt);
      const eqPct = pct(eqAmt);
      const multiPct = pct(multiAmt);
      const goldPct = pct(goldAmt);
      const singleStockCap = Math.min(Math.floor(total * 8 / 100), Math.floor(eqAmt / 4));
      const cashPlusStable = liqAmt + stabAmt;
      // 仅对可能配置银行定期/大额存单的稳健桶核算 50 万存款保险红线（剔除活钱桶中短融ETF/国债逆回购/货基等非存款工具）
      const depositCdAmt = stabAmt;
      // Fixed stress scenario only, never a current bank quote.
      const sampleRatePct = 1.8;
      const depositCd5yTotal = Math.ceil(depositCdAmt * (100 + sampleRatePct * 5) / 100);
      const needsBankSplit = (depositCd5yTotal > 500000) || (depositCdAmt > 450000);

      const shortBondLot = isFiniteNum(wCfg.short_bond_lot_rmb) && wCfg.short_bond_lot_rmb > 0 ? wCfg.short_bond_lot_rmb : null;
      const canCoverLot = shortBondLot != null && liqAmt >= shortBondLot;
      const liqVehicle = [
        canCoverLot ? "短融 ETF（511360）" : "",
        liqAmt >= 1000 ? "国债逆回购" : "",
        "货币基金（先核最低起购额）",
      ].filter(Boolean).join(" / ");
      const stabVehicle = needsBankSplit
        ? "若全存银行，按每家预留利息后本金不超 45 万元估算，至少 " + Math.ceil(depositCdAmt / 450000) + " 家独立法人银行。"
        : "储蓄国债 / 债券 ETF（511260/511580）/ 定存。511260 跟踪十年期国债，511580 侧重短期债券，两者净值都会波动。存款请合并同一银行已有本息再核对存保额度。";
      const eqVehicle = eqAmt === 0 ? "本次权益定投额度为 0 元。" : singleStockCap < 15000
        ? "红利或宽基 ETF。定投累计不超过本桶金额，单次先核最低交易额。"
        : "红利低波、核心宽基。定投累计不超过本桶金额，单股不超过 " + fmtRmb(singleStockCap) + "。";
      const multiVehicle = multiAmt ? "此金额已全部计入股票与转债合计上限。核实产品持仓、申赎和溢价后再判断，未核清前保留现金。" : "合计额度已用完或尚待核实，暂停新增。";
      return {
        total: total,
        totalCash: totalCash,
        emergencyMonths: clampedEmMonths,
        emergencyTarget: emergencyTarget,
        emergencyLocked: emergencyLocked,
        emergencyShortfallAmt: emergencyShortfallAmt,
        prof: prof,
        goldAllowed: goldAllowed,
        goldCodes: codes.join("/"), goldLotCode: codes[0],
        expired, editionGoldNew, editionCapPct: editionBp / 100,
        goldLeftOk: goldLeftOk,
        goldCapPct: goldBp / 100,
        goldLimit, heldGoldAmt, goldNewAmt, trancheText, riskHeldAmt, jointCap, complete,
        liqPct: liqPct, stabPct: stabPct, eqPct: eqPct, multiPct: multiPct, goldPct: goldPct,
        liqAmt: liqAmt, stabAmt: stabAmt, eqAmt: eqAmt, multiAmt: multiAmt, goldAmt: goldAmt,
        singleStockCap: singleStockCap,
        cashPlusStable: cashPlusStable,
        depositCdAmt: depositCdAmt,
        sampleRatePct,
        depositCd5yTotal: depositCd5yTotal,
        needsBankSplit: needsBankSplit,
        liqVehicle: liqVehicle,
        stabVehicle: stabVehicle,
        eqVehicle: eqVehicle,
        multiVehicle: multiVehicle,
        shortBondLot: shortBondLot,
        canCoverLot: canCoverLot,
      };
    }

    function currentWalletPlan() {
      const emMonths = emergencyMonthsInput && emergencyMonthsInput.value !== "" ? emergencyMonthsInput.valueAsNumber : 0;
      const moExp = monthlyExpenseInput && monthlyExpenseInput.value !== "" ? monthlyExpenseInput.valueAsNumber : 0;
      return computeWalletPlan(
        curHasGold ? (heldGoldInput?.valueAsNumber ?? NaN) : 0,
        riskHeldInput ? riskHeldInput.valueAsNumber : 0,
        emMonths,
        moExp
      );
    }

    function renderWallet() {
      presetBtns.forEach(function (b) {
        b.classList.toggle("active", Number(b.getAttribute("data-wcalc-preset")) === curWan);
      });
      profileBtns.forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-wcalc-profile") === curProfile);
      });
      if (heldGoldInput) heldGoldInput.parentElement.style.display = curHasGold ? "" : "none";
      const p = currentWalletPlan();
      if (copyBtn) copyBtn.disabled = !!p.error;
      if (p.error) {
        if (outBucketsEl) outBucketsEl.textContent = "";
        if (outRulesEl) outRulesEl.innerHTML = "<li>" + escHtml(p.error) + "</li>";
        return;
      }
      if (outBucketsEl) {
        const cards = [
          { icon: "💧", name: "活钱应急", pct: p.liqPct, amt: p.liqAmt, tip: p.liqVehicle, cls: "wb-liquid" },
          { icon: "🛡️", name: "稳健压舱", pct: p.stabPct, amt: p.stabAmt, tip: p.stabVehicle, cls: "wb-stable" },
          { icon: "🌱", name: "权益新增上限", pct: p.eqPct, amt: p.eqAmt, tip: p.eqVehicle, cls: "wb-equity" },
          { icon: "🌐", name: "跨境与多元", pct: p.multiPct, amt: p.multiAmt, tip: p.multiVehicle, cls: "wb-multi" },
        ];
        if (p.riskHeldAmt) cards.push({
          icon:"📋", name:"已有股票、转债及挂单", amt:p.riskHeldAmt,
          pct:Number((100 * p.riskHeldAmt / p.total).toFixed(2)),
          tip:"已占用额度，不重复分配。", cls:"wb-equity"
        });
        cards.push({
          icon: p.goldLeftOk ? "🧭" : p.goldAllowed ? "🥇" : "🛑",
          name: "黄金合计",
          pct: p.goldPct,
          amt: p.goldAmt,
          tip: "已有 " + fmtRmb(p.heldGoldAmt) + "，最多新增 " + fmtRmb(p.goldNewAmt) +
            (p.expired ? "。历史预算仅供复盘，当前新增待核。" :
              p.goldLeftOk ? "。左侧仅限低费实物金 ETF（" + p.goldCodes + "），右侧与金矿 0 元。" :
              p.goldAllowed ? "。分批配置，不加杠杆。" : "。红灯期间暂停新增。"),
          cls: p.goldLeftOk ? "wb-gold-left" : p.goldAllowed ? "wb-gold" : "wb-gold-lock",
        });
        outBucketsEl.innerHTML = cards
          .map(function (c) {
            return (
              '<div class="wcalc-bucket ' + c.cls + '">' +
              '<div class="wcalc-b-top"><span>' + c.icon + " " + escHtml(c.name) + '</span><strong>' + c.pct + "%</strong></div>" +
              '<div class="wcalc-b-amt">' + fmtRmb(c.amt) + "</div>" +
              '<div class="wcalc-b-tip">' + escHtml(c.tip) + "</div>" +
              "</div>"
            );
          })
          .join("");
      }

      if (outRulesEl) {
        const rules = [];
        rules.push("各桶按可投资总额分配，比例最多显示两位小数，以金额为准。已有黄金市值向上取整到元。");
        if (p.emergencyLocked) {
          rules.push("🛑 应急刚性支出红线触发：当前可用现金 " + fmtRmb(p.totalCash) + " 低于 " + p.emergencyMonths +
            " 个月刚性支出应急目标 " + fmtRmb(p.emergencyTarget) + "（缺口 " + fmtRmb(p.emergencyShortfallAmt) +
            "），已严格锁定新增权益、跨境与黄金额度为 ¥0，请优先补足活钱应急池。");
        } else if (p.emergencyTarget > 0) {
          rules.push("💧 已优先预留 " + p.emergencyMonths + " 个月应急储备 " + fmtRmb(p.emergencyTarget) + " 放入活钱应急桶。");
        }
        rules.push("股票与转债合计上限 " + fmtRmb(p.jointCap) + "，已有及挂单 " +
          fmtRmb(p.riskHeldAmt) + "，权益和多元合计最多再留 " + fmtRmb(p.eqAmt + p.multiAmt) +
          "。上限无需用满。已有持仓超限时保留原金额，新增为零。");
        rules.push(p.complete ? "其中股票左侧预算 " + wCfg.a_left_budget_pct + "%、右侧预算 " +
          wCfg.a_right_budget_pct + "%，均以总额为基数。已有风险仓位先占用股票预算。"
          : "股票分轨预算待核，暂停新增股票。");
        if (p.goldLeftOk || p.goldAllowed) {
          rules.push("黄金" + (p.goldLeftOk ? "左侧实物底仓" : "") + "上限 " + p.goldCapPct.toFixed(2) +
            "%（" + fmtRmb(p.goldLimit) + "），扣除已有 " + fmtRmb(p.heldGoldAmt) +
            "，最多新增 " + fmtRmb(p.goldNewAmt) + (p.heldGoldAmt > p.goldLimit ? "。现有持仓已超上限，试算保留原持仓。" : "。"));
        } else {
          rules.push(p.expired ? "黄金历史预算仅供复盘，当前新增按 0 元处理。本刊上限 " +
            p.editionCapPct.toFixed(2) + "%，当时剩余额度 " + fmtRmb(p.editionGoldNew) + "。" :
            "黄金红灯观察期暂停新增，已有持仓计入总额。");
        }
        if (p.goldLeftOk) {
          rules.push("右侧四关未过，追涨、杠杆与全部金矿股和金矿基金仍为 0 元。");
          if (p.goldNewAmt > 0) {
            const lot = wCfg.gold_lot_rmb;
            const lotNote = isFiniteNum(lot) && lot > 0 && wCfg.gold_quote_date
              ? p.goldLotCode + " 每 100 份参考金额 ¥" + lot.toFixed(2) + "（" + wCfg.gold_quote_date + "）" +
                (lot > p.goldNewAmt ? "，已超过剩余额度。" : lot > p.goldNewAmt * 0.4 ? "，每批预算均不足一手。" : "，另计佣金。")
              : p.goldLotCode + " 每 100 份参考金额待核。";
            rules.push("左侧仅限低费实物金 ETF（" + p.goldCodes + "），按剩余额度分 3 批限价，预算依次为 " + p.trancheText + "。" + lotNote +
              "每批按盘口核对一手金额和佣金，超出该批预算就保留现金。");
          }
        }
        if (!isFiniteNum(wCfg.eq_cap_pct)) {
          rules.push("权益仓位上限待核，本次权益金额暂按 0 元。");
        }
        if (p.shortBondLot == null) {
          rules.push("511360 的参考价待核，请按券商盘口确认 100 份所需金额。");
        } else {
          const refDate = wCfg.short_bond_quote_date ? "（" + wCfg.short_bond_quote_date + "）" : "";
          rules.push("511360 的 100 份参考金额 " + fmtRmb(Math.ceil(p.shortBondLot)) + refDate +
            (p.canCoverLot ? "，成交金额以实际盘口为准。" : "，当前活钱未达到这个金额。"));
        }
        if (p.needsBankSplit) {
          const banks = Math.max(2, Math.ceil(p.depositCdAmt / 450000));
          rules.push(
            "🏦 假设稳健桶全部存为 5 年期定存，按年利率 " + p.sampleRatePct +
            "% 单利举例（非银行报价），到期约 " + fmtRmb(p.depositCd5yTotal) +
            "。按单家本金 45 万元预留利息估算，至少分至 " + banks +
            " 家独立法人银行。按实际利率核算同一银行全部受保存款本息，留意 50 万元上限。"
          );
        }
        rules.push("🎯 单股集中度红线：本次单只个股最高严控 " + fmtRmb(p.singleStockCap) + "（取总资金 8% 与权益仓 25% 孰低" + (p.singleStockCap < 15000 ? "；小体量优先使用低费率 ETF 分散" : "") + "）。");
        const withIncome = !!taxableInput && taxableInput.value !== "";
        const income = withIncome ? taxableInput.valueAsNumber : null;
        if (!withIncome || (isFiniteNum(income) && income >= 0)) {
          const calc = window.GIRCalculators?.pensionEetBenefit;
          if (calc) {
            const pension = calc({marginal_tax_pct:curTax, annual_taxable_income_rmb:income});
            rules.push("个人养老金按年缴 12,000 元举例，" +
              (withIncome ? "按输入所得额逐档核算" : "假设整笔扣除均适用 " + curTax + "% 税率，跨档时请填写所得额") +
              "，缴存当年节税约 " + fmtRmb(pension.annual_tax_saved_rmb) + "。领取另按 3% 计税，需考虑锁定期限。");
          }
        } else rules.push("年度应纳税所得额无效，节税金额待核。");
        if (curMortgage > 0) {
          rules.push("房贷年利率 " + curMortgage.toFixed(2) + "%。请分开比较部分还款与结清的利息、违约金及实际抵扣月份，先留足流动资金。");
        }
        if (curHasOffshore) {
          const rate = wCfg.usd_cny;
          if (isFiniteNum(rate) && rate > 0 && wCfg.fx_observation) {
            const offshoreUsdEquiv = p.multiAmt / rate;
            rules.push(
              "🇺🇸 美国遗产税申报提示（需核实身份、全部美国所在地资产与相关赠与）：跨境与多元桶人民币 " + fmtRmb(p.multiAmt) +
              " 按 " + wCfg.fx_observation + "（1 USD = " + rate.toFixed(4) + " RMB）折合离岸美元敞口约 $" +
              Math.round(offshoreUsdEquiv).toLocaleString("en-US") + " USD，折算美元金额" +
              (offshoreUsdEquiv > 60000 ? "高于" : "未超过") +
              " $60,000 USD（仅针对离岸美股/美籍 ETF 等美国所在地资产；境内人民币 QDII 及爱尔兰 UCITS 不计入美国所在地遗产税基，具体申报以身份与死亡时实际资产为准）。"
            );
          } else {
            rules.push("汇率观察日期或报价待核，暂不将人民币跨境桶折算为美元对比 $60,000 USD 美国遗产税门槛。");
          }
        }
        outRulesEl.innerHTML = rules.map(function (r) { return "<li>" + escHtml(r) + "</li>"; }).join("");
      }
    }

    presetBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        const v = Number(b.getAttribute("data-wcalc-preset"));
        if (isFiniteNum(v) && v > 0) {
          curWan = v;
          if (amountInput) amountInput.value = String(v);
          renderWallet();
        }
      });
    });
    profileBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        curProfile = b.getAttribute("data-wcalc-profile") || "balanced";
        renderWallet();
      });
    });
    if (amountInput) {
      amountInput.addEventListener("input", function () {
        curWan = amountInput.valueAsNumber;
        renderWallet();
      });
    }
    for (const field of [riskHeldInput, taxableInput, emergencyMonthsInput, monthlyExpenseInput]) field?.addEventListener("input", renderWallet);
    if (heldGoldInput) heldGoldInput.addEventListener("input", renderWallet);
    if (taxSelect) {
      taxSelect.addEventListener("change", function () {
        const v = Number(taxSelect.value);
        if (isFiniteNum(v)) { curTax = v; renderWallet(); }
      });
    }
    if (mortgageInput) {
      mortgageInput.addEventListener("input", function () {
        const v = parseFloat(mortgageInput.value);
        if (isFiniteNum(v) && v >= 0 && v <= 10) { curMortgage = v; renderWallet(); }
      });
    }
    if (hasGoldChk) {
      hasGoldChk.addEventListener("change", function () {
        curHasGold = !!hasGoldChk.checked;
        renderWallet();
      });
    }
    if (hasOffshoreChk) {
      hasOffshoreChk.addEventListener("change", function () {
        curHasOffshore = !!hasOffshoreChk.checked;
        renderWallet();
      });
    }
    if (copyBtn) {
      const origCopyLabel = copyBtn.textContent || "复制试算方案";
      let copyResetTimer = 0;
      function showCopyFeedback(ok) {
        window.clearTimeout(copyResetTimer);
        copyBtn.textContent = ok ? "已复制 ✓" : "复制失败，请手动选中";
        copyResetTimer = window.setTimeout(function () {
          copyBtn.textContent = origCopyLabel;
        }, 1800);
      }
      function fallbackCopyText(text) {
        try {
          const ta = document.createElement("textarea");
          ta.value = text;
          ta.setAttribute("readonly", "");
          ta.style.position = "fixed";
          ta.style.top = "-9999px";
          ta.style.left = "-9999px";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          ta.setSelectionRange(0, text.length);
          const ok = !!(document.execCommand && document.execCommand("copy"));
          document.body.removeChild(ta);
          showCopyFeedback(ok);
        } catch (_) {
          showCopyFeedback(false);
        }
      }
      copyBtn.addEventListener("click", function () {
        const p = currentWalletPlan();
        if (p.error) return;
        const emergencyWarn = p.emergencyLocked
          ? "🛑 应急刚性支出红线触发：当前可用现金 " + fmtRmb(p.totalCash) + " 低于 " + p.emergencyMonths +
            " 个月刚性支出应急目标 " + fmtRmb(p.emergencyTarget) + "（缺口 " + fmtRmb(p.emergencyShortfallAmt) +
            "），已严格锁定新增权益、跨境与黄金额度为 ¥0，请优先补足活钱应急池。\n"
          : "";
        const summary =
          "【全球投研 · 本刊钱包试算（" + p.prof.label + " · 总计 " + fmtRmb(p.total) + "）】\n" +
          emergencyWarn +
          "1. 活钱应急 (" + p.liqPct + "%): " + fmtRmb(p.liqAmt) + "\n" +
          "2. 稳健压舱 (" + p.stabPct + "%): " + fmtRmb(p.stabAmt) + "\n" +
          "已有股票与转债及挂单 " + fmtRmb(p.riskHeldAmt) + "，合计上限 " + fmtRmb(p.jointCap) + "。多元金额已计入该上限。\n" +
          "3. 权益新增上限 (" + p.eqPct + "%): " + fmtRmb(p.eqAmt) + "\n" +
          "4. 跨境与多元 (" + p.multiPct + "%): " + fmtRmb(p.multiAmt) + "\n" +
          "5. 黄金合计 (" + p.goldPct + "%): " + fmtRmb(p.goldAmt) +
          "（已有 " + fmtRmb(p.heldGoldAmt) + "，最多新增 " + fmtRmb(p.goldNewAmt) + "）" +
          (p.expired ? "历史预算仅供复盘，当前黄金新增按 0 元处理。" :
            p.emergencyLocked ? "应急红线触发期间暂停新增。" :
            p.goldLeftOk ? "左侧上限 " + p.goldCapPct.toFixed(2) + "%，仅限 " + p.goldCodes + "。" +
            (p.trancheText ? "三批预算 " + p.trancheText + "，限价委托，不够一手和佣金则保留现金。" : "") + "右侧、杠杆与金矿 0 元。" :
            p.goldAllowed ? "" : "红灯期暂停新增。") + "\n" +
          "单股上限（总额 8% 与权益仓 25% 孰低）" + fmtRmb(p.singleStockCap);
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(summary).then(
            function () { showCopyFeedback(true); },
            function () { fallbackCopyText(summary); }
          );
        } else {
          fallbackCopyText(summary);
        }
      });
    }
    window.addEventListener?.("gir-gold-expired", renderWallet);
    renderWallet();
    if (typeof queueMicrotask === "function") queueMicrotask(renderWallet);
  }

  /* ------------------------------------------------------------------------
     17. QDII On-Exchange Premium vs OTC Queue Breakeven Calculator
     ------------------------------------------------------------------------ */
  function qdiiQueueBreakeven(total, dailyLimit, premiumPct) {
    const days = Math.ceil(total / dailyLimit);
    if (premiumPct <= 0) return 0;

    const targetUnits = total / (1 + premiumPct / 100);
    if (Math.min(total, dailyLimit) >= targetUnits) return null;

    const intervals = days - 1;
    const lastPayment = total - intervals * dailyLimit;
    function queueUnits(logGrowth) {
      const logDaily = logGrowth / intervals;
      const fullPayments = Math.expm1(-logGrowth) / Math.expm1(-logDaily);
      return dailyLimit * fullPayments + lastPayment * Math.exp(-logGrowth);
    }

    let low = 0;
    let high = 1;
    while (queueUnits(high) > targetUnits) high *= 2;
    for (let step = 0; step < 60; step++) {
      const middle = (low + high) / 2;
      if (queueUnits(middle) > targetUnits) low = middle;
      else high = middle;
    }
    return Math.expm1(high) * 100;
  }

  const qdiiCalc = document.querySelector("[data-qdii-calc]");
  if (qdiiCalc) {
    const premIn = qdiiCalc.querySelector("[data-qcalc-prem]");
    const amtIn = qdiiCalc.querySelector("[data-qcalc-amt]");
    const limIn = qdiiCalc.querySelector("[data-qcalc-lim]");
    const limPresets = Array.from(qdiiCalc.querySelectorAll("[data-qcalc-lim-preset]"));
    const outEl = qdiiCalc.querySelector("[data-qcalc-out]");

    function renderQdiiCalc() {
      const prem = premIn.valueAsNumber;
      const total = Math.round(amtIn.valueAsNumber * 1000000);
      const dailyLimit = Math.round(limIn.valueAsNumber * 100);
      limPresets.forEach(function (b) {
        b.classList.toggle("active", Number(b.getAttribute("data-qcalc-lim-preset")) * 100 === dailyLimit);
      });
      if (!outEl) return;
      if (!isFiniteNum(prem) || prem <= -100 || !Number.isSafeInteger(total) || total <= 0 ||
          !Number.isSafeInteger(dailyLimit) || dailyLimit < 0) {
        outEl.textContent = "请填写有效的折溢价、投入金额和场外限额。暂停申购填 0。";
        return;
      }
      const executionGap = (total - total / (1 + prem / 100)) / 100;
      const gapLabel = prem < 0 ? "场内折价节省" : "场内溢价成本";
      const gapText = "¥" + Math.abs(executionGap).toLocaleString("en-US", { maximumFractionDigits: 2 });
      let daysText = "暂停申购";
      let rallyText = "暂停申购，无法比较";
      if (dailyLimit > 0) {
        const days = Math.ceil(total / dailyLimit);
        daysText = days.toLocaleString("en-US") + " 日";
        const rally = qdiiQueueBreakeven(total, dailyLimit, prem);
        if (rally === null) rallyText = days === 1 ? "可同日买齐，无排队收益" : "无有限涨幅可打平";
        else if (!isFiniteNum(rally)) rallyText = "所需涨幅超出显示范围";
        else if (rally === 0) rallyText = "0%";
        else if (rally < 0.01) rallyText = "小于 0.01%";
        else rallyText = "约 +" + rally.toLocaleString("en-US", { maximumFractionDigits: 2 }) + "%";
      }
      outEl.innerHTML =
        '<div class="qcalc-metrics">' +
        '<div class="qcalc-m"><div class="qcalc-m-lbl">场外排队所需交易日</div><div class="qcalc-m-val">' + daysText + '</div></div>' +
        '<div class="qcalc-m"><div class="qcalc-m-lbl">' + gapLabel + '</div><div class="qcalc-m-val">' + gapText + '</div></div>' +
        '<div class="qcalc-m"><div class="qcalc-m-lbl">排队期打平需标的上涨</div><div class="qcalc-m-val">' + rallyText + '</div></div>' +
        '</div>';
    }

    [premIn, amtIn, limIn].forEach(function (inp) {
      if (inp) inp.addEventListener("input", renderQdiiCalc);
    });
    limPresets.forEach(function (b) {
      b.addEventListener("click", function () {
        const v = Number(b.getAttribute("data-qcalc-lim-preset"));
        if (limIn && isFiniteNum(v)) {
          limIn.value = String(v);
          renderQdiiCalc();
        }
      });
    });
    renderQdiiCalc();
  }

  /* ------------------------------------------------------------------------
     18. Core Policy & Upcoming 14–30d Financial Calendar (#sec-policy-calendar)
     ------------------------------------------------------------------------ */
  function initPolicyCalendar() {
    const sec = document.getElementById("sec-policy-calendar");
    if (!sec) return;
    const regionBtns = Array.from(sec.querySelectorAll(".pcal-filter-row [data-pcal-region]"));
    const tierBtn = sec.querySelector(".pcal-filter-row [data-pcal-tier]");
    const onlyMajorEl = document.getElementById("pcal-only-major");
    const isMajorCheckbox = !!(onlyMajorEl && onlyMajorEl.tagName === "INPUT" && onlyMajorEl.type === "checkbox");
    const isSameTierBtn = !!(tierBtn && onlyMajorEl && tierBtn === onlyMajorEl);
    const toggle30dBtn = document.getElementById("pcal-toggle-30d");
    const moreBtn = document.getElementById("pcal-more-btn");
    const items = Array.from(sec.querySelectorAll(".pcal-event-item"));
    const emptyEl = document.getElementById("pcal-empty");
    const countEl = document.getElementById("pcal-count-status");

    let activeRegion = "all";
    let onlyTopTier = isMajorCheckbox
      ? !!onlyMajorEl.checked
      : !!(
          (onlyMajorEl && (onlyMajorEl.classList.contains("active") || onlyMajorEl.getAttribute("aria-pressed") === "true")) ||
          (tierBtn && (tierBtn.classList.contains("active") || tierBtn.getAttribute("aria-pressed") === "true"))
        );
    let show30d = !toggle30dBtn || toggle30dBtn.getAttribute("data-expanded") === "1";
    let pcalMoreExpanded = false;

    function matchesRegion(itemReg, filterReg) {
      if (filterReg === "all") return true;
      const r = String(itemReg || "").trim().toUpperCase();
      if (filterReg === "GLOBAL_EX") {
        return r === "GLOBAL_EX" || r === "EU" || r === "JP" || r === "UK" || r === "GLOBAL" || (r !== "CN" && r !== "HK" && r !== "US");
      }
      return r === filterReg;
    }

    function applyFilter() {
      regionBtns.forEach(function (btn) {
        const isAct = (btn.getAttribute("data-pcal-region") || "all") === activeRegion;
        btn.classList.toggle("active", isAct);
        btn.setAttribute("aria-pressed", isAct ? "true" : "false");
      });
      if (tierBtn) {
        tierBtn.classList.toggle("active", onlyTopTier);
        tierBtn.setAttribute("aria-pressed", onlyTopTier ? "true" : "false");
      }
      if (onlyMajorEl && !isSameTierBtn) {
        if (isMajorCheckbox) {
          onlyMajorEl.checked = onlyTopTier;
        } else {
          onlyMajorEl.classList.toggle("active", onlyTopTier);
          onlyMajorEl.setAttribute("aria-pressed", onlyTopTier ? "true" : "false");
        }
      }

      const targetTier =
        (tierBtn && tierBtn.getAttribute("data-pcal-tier")) ||
        (onlyMajorEl && onlyMajorEl.getAttribute("data-pcal-tier")) ||
        "P0";
      const targetTierLow = String(targetTier).trim().toLowerCase();
      const isDefaultView = activeRegion === "all" && !onlyTopTier && (!toggle30dBtn || !show30d);
      let shown = 0;
      let totalVisBeforeFold = 0;
      let foldedCount = 0;
      let hidden30d = 0;

      items.forEach(function (el) {
        const reg = el.getAttribute("data-pcal-region") || "";
        const tier = el.getAttribute("data-pcal-tier") || "";
        const tierLow = tier.trim().toLowerCase();
        const horizon = el.getAttribute("data-pcal-horizon") || "14d";
        const okReg = matchesRegion(reg, activeRegion);
        const okTier =
          !onlyTopTier ||
          tier === targetTier ||
          (targetTierLow === "p0" && tierLow === "major") ||
          (targetTierLow === "major" && tierLow === "p0");
        const okBase = okReg && okTier;
        if (okBase && horizon === "30d" && !show30d) {
          hidden30d++;
        }
        const vis = okBase && (show30d || horizon !== "30d");
        let isFolded = false;
        if (vis) {
          totalVisBeforeFold++;
          if (moreBtn && isDefaultView && !pcalMoreExpanded && totalVisBeforeFold > 5) {
            isFolded = true;
            foldedCount++;
          }
        }
        el.classList.toggle("pcal-fold-hidden", isFolded);
        const finalVis = vis && !isFolded;
        el.hidden = !finalVis;
        el.style.display = finalVis ? "" : "none";
        if (finalVis) shown++;
      });

      if (moreBtn) {
        const hideMore = !isDefaultView || totalVisBeforeFold <= 5;
        const moreWrap = moreBtn.closest(".pcal-more-wrap");
        moreBtn.hidden = hideMore;
        moreBtn.style.display = hideMore ? "none" : "";
        if (moreWrap) {
          moreWrap.hidden = hideMore;
          moreWrap.style.display = hideMore ? "none" : "";
        }
        if (!hideMore) {
          moreBtn.setAttribute("aria-expanded", pcalMoreExpanded ? "true" : "false");
          moreBtn.textContent = pcalMoreExpanded
            ? "收起部分日程 ▴"
            : "展开其余 " + foldedCount + " 项近期日程 ▾";
        }
      }
      if (toggle30dBtn) {
        const hideToggle = !show30d && hidden30d === 0;
        toggle30dBtn.hidden = hideToggle;
        toggle30dBtn.style.display = hideToggle ? "none" : "";
        toggle30dBtn.setAttribute("data-expanded", show30d ? "1" : "0");
        toggle30dBtn.setAttribute("aria-expanded", show30d ? "true" : "false");
        if (show30d) {
          toggle30dBtn.textContent = "收起 15–30 天前瞻日程";
        } else if (hidden30d > 0) {
          toggle30dBtn.textContent = "展开 15–30 天前瞻日程（+" + hidden30d + " 项）";
        }
      }
      if (countEl) {
        countEl.textContent =
          "显示 " + shown + " / " + items.length + " 项日程" +
          (hidden30d > 0 ? "（另有 " + hidden30d + " 项 15–30 天）" : "");
      }
      if (emptyEl) {
        emptyEl.hidden = shown > 0;
        emptyEl.style.display = shown === 0 ? "" : "none";
        if (shown === 0) {
          emptyEl.textContent = hidden30d > 0
            ? "未来 14 天暂无匹配日程，15–30 天前瞻区有 " + hidden30d + " 项，可点击下方按钮展开。"
            : "当前筛选条件下暂无匹配日程，试试切换地区或取消「只看重磅」。";
        }
      }
    }

    if (moreBtn) {
      moreBtn.addEventListener("click", function () {
        pcalMoreExpanded = !pcalMoreExpanded;
        applyFilter();
      });
    }

    regionBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        activeRegion = btn.getAttribute("data-pcal-region") || "all";
        applyFilter();
      });
    });
    if (tierBtn) {
      tierBtn.addEventListener("click", function () {
        onlyTopTier = !onlyTopTier;
        applyFilter();
      });
    }
    if (onlyMajorEl && !isSameTierBtn) {
      if (isMajorCheckbox) {
        onlyMajorEl.addEventListener("change", function () {
          onlyTopTier = !!onlyMajorEl.checked;
          applyFilter();
        });
      } else {
        onlyMajorEl.addEventListener("click", function () {
          onlyTopTier = !onlyTopTier;
          applyFilter();
        });
      }
    }
    if (toggle30dBtn) {
      toggle30dBtn.addEventListener("click", function () {
        show30d = !show30d;
        applyFilter();
      });
    }
    applyFilter();
  }
  initPolicyCalendar();

  /* ------------------------------------------------------------------------
     19. Home Policy Briefs Region Filter & Single-Market Uncapped News Filter
     ------------------------------------------------------------------------ */
  function initPolicyBriefFilters() {
    const bar = document.getElementById("pcal-brief-filters");
    const grid = document.getElementById("pcal-briefs-row");
    if (!bar || !grid) return;
    const btns = Array.from(bar.querySelectorAll("[data-pcal-brief-filter]"));
    const cards = Array.from(grid.querySelectorAll(".pcal-brief-card"));
    let emptyHint = document.getElementById("pcal-brief-empty");
    if (!emptyHint) {
      emptyHint = document.createElement("p");
      emptyHint.id = "pcal-brief-empty";
      emptyHint.className = "pcal-empty";
      emptyHint.hidden = true;
      emptyHint.textContent = "当前地区筛选下暂无精选要闻，点击「精选全部」查看全部核心时政。";
      grid.insertAdjacentElement("afterend", emptyHint);
    }
    function apply(reg) {
      btns.forEach(function (b) {
        const act = (b.getAttribute("data-pcal-brief-filter") || "all") === reg;
        b.classList.toggle("active", act);
        b.setAttribute("aria-pressed", act ? "true" : "false");
      });
      let shown = 0;
      cards.forEach(function (c) {
        const cr = (c.getAttribute("data-pcal-brief-region") || "").toUpperCase();
        let ok = reg === "all";
        if (!ok && reg === "GLOBAL_EX") {
          ok = cr !== "CN" && cr !== "HK" && cr !== "US";
        } else if (!ok) {
          ok = cr === reg;
        }
        c.hidden = !ok;
        if (ok) shown += 1;
      });
      if (emptyHint) {
        emptyHint.hidden = shown > 0;
      }
    }
    btns.forEach(function (b) {
      b.addEventListener("click", function () {
        apply(b.getAttribute("data-pcal-brief-filter") || "all");
      });
    });
  }
  initPolicyBriefFilters();

  function initMarketNewsFilters() {
    const sec = document.getElementById("sec-market-news");
    if (!sec) return;
    const btns = Array.from(sec.querySelectorAll("[data-mnews-filter]"));
    const cards = Array.from(sec.querySelectorAll(".mnews-card"));
    const grid = sec.querySelector(".mnews-grid");
    const status = document.getElementById("mnews-count-status");
    let emptyHint = document.getElementById("mnews-empty");
    if (!emptyHint && grid) {
      emptyHint = document.createElement("p");
      emptyHint.id = "mnews-empty";
      emptyHint.className = "pcal-empty";
      emptyHint.hidden = true;
      emptyHint.textContent = "当前筛选条件下暂无匹配条目。";
      grid.insertAdjacentElement("afterend", emptyHint);
    }
    function apply(f) {
      btns.forEach(function (b) {
        const act = (b.getAttribute("data-mnews-filter") || "all") === f;
        b.classList.toggle("active", act);
        b.setAttribute("aria-pressed", act ? "true" : "false");
      });
      let shown = 0;
      cards.forEach(function (c) {
        const cat = (c.getAttribute("data-mnews-cat") || "").toLowerCase();
        const tier = (c.getAttribute("data-mnews-tier") || "").toUpperCase();
        const ok = f === "all" || (f === "major" ? tier === "P0" : cat === f);
        c.hidden = !ok;
        if (ok) shown += 1;
      });
      if (status) {
        status.textContent = f === "all"
          ? "本页收录 " + cards.length + " 条"
          : "筛选显示 " + shown + " / " + cards.length + " 条";
      }
      if (emptyHint) {
        emptyHint.hidden = shown > 0;
      }
    }
    btns.forEach(function (b) {
      b.addEventListener("click", function () {
        apply(b.getAttribute("data-mnews-filter") || "all");
      });
    });
  }
  initMarketNewsFilters();
})();

(function () {
  function initLazyAccuracyTable(table, controls) {
    const market = controls.querySelector("select");
    const query = controls.querySelector("input");
    const status = controls.querySelector('[role="status"]');
    const size = 25;
    let current = 0;
    const partPaths = table.dataset.rowParts ? table.dataset.rowParts.split(" ") : [];
    const cached = new Map();
    const totalRows = Number(table.dataset.total);
    const preview = Array.from(table.tBodies[0].rows, row => row.outerHTML);
    if (partPaths.length) cached.set(partPaths[0], Promise.resolve(preview));
    let requestVersion = 0;
    function getRows(path) {
      if (!cached.has(path)) {
        const promise = fetch(path).then(response => {
          if (!response.ok) throw Error("HTTP " + response.status);
          return response.json();
        }).catch(error => { cached.delete(path); throw error; });
        cached.set(path, promise);
      }
      return cached.get(path);
    }
    let pageCount = Math.ceil(Number(table.dataset.total) / size);
    const nav = document.createElement("div");
    nav.className = "factor-pg-bar";
    nav.innerHTML = '<span class="pg-info"></span><div class="pg-actions"><button type="button" class="pg-btn" data-page="-1">上一页</button><button type="button" class="pg-btn" data-page="1">下一页</button><button type="button" class="pg-btn" data-retry hidden>重试</button></div>';
    table.closest(".table-wrap").after(nav);
    const info = nav.querySelector(".pg-info");
    const [prev, next, retry] = nav.querySelectorAll("button");

    function pageInfo(total) {
      pageCount = Math.ceil(total / size);
      current = Math.min(Math.max(0, pageCount - 1), Math.max(0, current));
      const from = current * size;
      prev.disabled = current === 0;
      next.disabled = current + 1 >= pageCount;
      info.textContent = total ? (from + 1) + "–" + Math.min(total, from + size) + " / " + total : "无匹配记录";
      status.textContent = "共 " + total + " 项";
      return from;
    }
    async function show() {
      const version = ++requestVersion;
      const needle = query.value.trim().toLowerCase();
      const selected = market.value;
      try {
        const needIndex = !partPaths.length || needle || selected;
        const index = needIndex ? await getRows(table.dataset.detailSrc) : null;
        if (version !== requestVersion) return;
        const ids = [];
        for (let i = 0; i < totalRows; i++) {
          if ((!selected || index[i][0] === selected) && (!needle || index[i][1].includes(needle))) ids.push(i);
        }
        const page = Math.max(0, Math.min(current, Math.ceil(ids.length / size) - 1));
        const visible = ids.slice(page * size, (page + 1) * size);
        const rows = partPaths.length
          ? await Promise.all(visible.map(async i => (await getRows(partPaths[Math.floor(i / size)]))[i % size]))
          : visible.map(i => index[i][2]);
        if (version !== requestVersion) return;
        retry.hidden = true;
        pageInfo(ids.length);
        table.tBodies[0].innerHTML = rows.join("");
      } catch (_) {
        if (version !== requestVersion) return;
        retry.hidden = false;
        status.textContent = "历史明细未加载，仍显示上次可用结果。";
      }
    }
    nav.addEventListener("click", function (e) {
      const button = e.target.closest("button");
      if (!button || button.disabled) return;
      current += Number(button.dataset.page || 0);
      show();
    });
    function filter() { current = 0; show(); }
    market.addEventListener("change", filter);
    query.addEventListener("input", filter);
    pageInfo(Number(table.dataset.total));
    const requested = new URLSearchParams(location.search).get("stock");
    if (requested && ["stock-tests", "checked-prices", "forward-tests", "candidate-stock-lookup"].includes(table.id)) {
      query.value = requested;
      filter();
    }
  }

  for (const controls of document.querySelectorAll("[data-filter-target]")) {
    const table = document.getElementById(controls.dataset.filterTarget);
    if (!table || !table.tBodies || !table.tBodies[0]) continue;
    if (table.dataset.detailSrc) {
      initLazyAccuracyTable(table, controls);
      continue;
    }
    const currentAssetIndex = table.id === "asset-news-index";
    const datedAssetIndex = table.id === "dated-equity-evidence-index";
    const assetIndex = currentAssetIndex || datedAssetIndex;
    const market = controls.querySelector("[data-asset-kind], select");
    const query = controls.querySelector("input");
    const status = controls.querySelector('[role="status"]');
    const assetMarket = controls.querySelector("[data-asset-market]");
    const assetSort = controls.querySelector("[data-asset-sort]");
    const rows = Array.from(table.tBodies[0].rows);
    const originalRows = rows.slice();
    const nameCollator = new Intl.Collator("zh-CN", { numeric: true });
    function visibleRowSearchText(node) {
      if (!node) return "";
      if (node.nodeType === 3) return node.nodeValue || "";
      if (node.nodeType !== 1) return "";
      const tag = (node.tagName || "").toUpperCase();
      if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT") return "";
      if (node.hasAttribute && node.hasAttribute("hidden")) return "";
      if (tag === "DETAILS" && !node.hasAttribute("open")) {
        const sum = node.querySelector(":scope > summary") || node.querySelector("summary");
        return sum ? visibleRowSearchText(sum) : "";
      }
      let acc = "";
      for (let k = 0; k < node.childNodes.length; k++) {
        const seg = visibleRowSearchText(node.childNodes[k]);
        if (seg) acc += " " + seg;
      }
      return acc;
    }
    const initial = new URLSearchParams(window.location.search);
    const exactAsset = assetIndex ? (initial.get("asset_id") || initial.get("asset") || "").trim() : "";
    rows.forEach(function (row) {
      row._q = (assetIndex ? row.dataset.assetSearch || "" : visibleRowSearchText(row)).replace(/\s+/g, " ").trim().toLocaleLowerCase();
    });
    const usePg = rows.length > 30;
    const pageSize = 25;
    let curPage = 1;
    let showAll = false;
    let pgBar = null;
    if (usePg) {
      pgBar = document.createElement("div");
      pgBar.className = "factor-pg-bar";
      const wrap = table.closest(".table-wrap") || table;
      wrap.insertAdjacentElement("afterend", pgBar);
    }

    function update(resetPage) {
      if (resetPage) curPage = 1;
      const mktVal = market ? market.value : "";
      const keyword = query ? query.value.trim().toLocaleLowerCase() : "";
      const selectedAsset = exactAsset && query && query.value.trim().toLocaleLowerCase() === exactAsset.toLocaleLowerCase() ? exactAsset.toLocaleLowerCase() : "";
      const venue = assetMarket?.value || "";
      const matchesMarket = (row) => (!mktVal || row.dataset.market === mktVal)
        && (!venue || (row.dataset.assetMarkets || "").split(" ").includes(venue));
      const matchesExactIdOrCode = (row) =>
        (row.dataset.assetId || "").toLocaleLowerCase() === keyword ||
        (row.dataset.assetCode || "").toLocaleLowerCase() === keyword;
      const hasExactHit = !!keyword && assetIndex && rows.some((row) => matchesMarket(row) && matchesExactIdOrCode(row));
      const matched = [];
      for (let i = 0; i < rows.length; i++) {
        const row = rows[i];
        const matchesQuery = hasExactHit
          ? matchesExactIdOrCode(row)
          : (!keyword || row._q.includes(keyword));
        const ok = matchesMarket(row) && matchesQuery;
        if (ok) matched.push(row);
        else row.hidden = true;
      }
      const totalMatched = matched.length;
      if (usePg && !showAll && totalMatched > pageSize) {
        const totalPages = Math.max(1, Math.ceil(totalMatched / pageSize));
        if (curPage > totalPages) curPage = totalPages;
        const start = (curPage - 1) * pageSize;
        const end = start + pageSize;
        for (let i = 0; i < totalMatched; i++) {
          matched[i].hidden = i < start || i >= end;
        }
      } else {
        for (let i = 0; i < totalMatched; i++) {
          matched[i].hidden = false;
        }
      }
      if (status) {
        const from = usePg && !showAll ? (curPage - 1) * pageSize + 1 : 1;
        const to = usePg && !showAll ? Math.min(totalMatched, curPage * pageSize) : totalMatched;
        status.textContent = totalMatched
          ? "显示第 " + from + "–" + to + " 项，共匹配 " + totalMatched + " / " + rows.length + " 项"
          : "没有匹配的记录";
      }
      if (pgBar) {
        if (totalMatched <= pageSize) {
          pgBar.hidden = true;
          pgBar.innerHTML = "";
        } else {
          pgBar.hidden = false;
          const totalPages = Math.max(1, Math.ceil(totalMatched / pageSize));
          const start = showAll ? 1 : (curPage - 1) * pageSize + 1;
          const end = showAll ? totalMatched : Math.min(totalMatched, curPage * pageSize);
          pgBar.innerHTML =
            '<span class="pg-info">当前展示第 ' + start + "–" + end + " / 共 " + totalMatched + " 条</span>" +
            '<div class="pg-actions">' +
            (showAll
              ? ""
              : '<button type="button" class="pg-btn" data-fpg="prev"' + (curPage <= 1 ? " disabled" : "") + ">上一页</button>" +
                '<span class="pg-info">' + curPage + " / " + totalPages + "</span>" +
                '<button type="button" class="pg-btn" data-fpg="next"' + (curPage >= totalPages ? " disabled" : "") + ">下一页</button>") +
            '<button type="button" class="pg-btn pg-all-btn" data-fpg="toggle">' + (showAll ? "分页显示" : "显示全部") + "</button>" +
            "</div>";
        }
      }
    }

    if (pgBar) {
      pgBar.addEventListener("click", function (e) {
        const btn = e.target.closest("[data-fpg]");
        if (!btn || btn.disabled) return;
        const act = btn.getAttribute("data-fpg");
        if (act === "prev") curPage = Math.max(1, curPage - 1);
        else if (act === "next") curPage += 1;
        else if (act === "toggle") { showAll = !showAll; curPage = 1; }
        update(false);
        const nextFocus = pgBar.querySelector('[data-fpg="' + act + '"]:not(:disabled)')
          || pgBar.querySelector('[data-fpg]:not(:disabled)');
        if (nextFocus) nextFocus.focus({ preventScroll: true });
      });
    }

    if (query && ["stock-tests", "checked-prices", "forward-tests", "candidate-stock-lookup"].includes(table.id)) {
      const requested = new URLSearchParams(window.location.search).get("stock");
      if (requested) query.value = requested;
    }
    if (query && table.id === "fund-results") {
      const requested = new URLSearchParams(window.location.search).get("fund");
      if (requested) query.value = requested;
    }
    if (query && assetIndex) {
      query.value = exactAsset || initial.get("asset") || "";
      if (assetMarket) assetMarket.value = initial.get("market") || "";
      if (datedAssetIndex && market) market.value = initial.get("market") || "";
      const directory = document.getElementById("asset-source-directory");
      if (directory) {
        if (window.location.hash === "#" + directory.id) directory.open = true;
        table.addEventListener("click", function (event) {
          if (event.target.closest('a[href="#asset-source-directory"]')) directory.open = true;
        });
      }
    }
    let qTimer = 0;
    if (market) market.addEventListener("change", function () { update(true); });
    if (assetMarket) assetMarket.addEventListener("change", function () { update(true); });
    if (assetSort) {
      assetSort.addEventListener("change", function () {
        const by = assetSort.value;
        const sorted = originalRows.slice();
        if (by) {
          const key = by === "id" ? "assetId" : "assetSearch";
          sorted.sort((a, b) => nameCollator.compare(a.dataset[key] || "", b.dataset[key] || ""));
        }
        rows.splice(0, rows.length, ...sorted);
        table.tBodies[0].append(...rows);
        update(true);
      });
    }
    if (query) {
      query.addEventListener("input", function () {
        window.clearTimeout(qTimer);
        qTimer = window.setTimeout(function () { update(true); }, 80);
      });
    }
    update(true);
  }
})();

/* --------------------------------------------------------------------------
   Phase P3 Interactive Modules:
   1. Beginner 3-Min / Full Pro View Toggle
   2. 5d / 20d Risk Cone Horizon Switcher
   3. 3-Route Global Cross-Border Cost & Tax Comparator (QDII vs US vs UCITS)
   -------------------------------------------------------------------------- */
(function () {
  // 1. View-Mode Toggle (beginner vs pro)
  const vmBtns = Array.from(document.querySelectorAll("[data-view-mode-btn]"));
  if (vmBtns.length) {
    let curMode = "pro";
    try {
      const saved = localStorage.getItem("gir_view_mode");
      if (saved === "beginner" || saved === "pro") curMode = saved;
    } catch (_) {}
    const jumps = document.querySelector(".home-jump-bar");
    const sections = Array.from(document.querySelectorAll(".action-lights-grid, #sec-four-buckets"))
      .filter(el => !el.closest(".market-model-history"));
    const anchors = sections.map(el => {
      const mark = document.createComment("section");
      el.before(mark);
      return mark;
    });
    const radar = document.getElementById("sec-dual-track-radar");
    const fold = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "展开各市场的左右侧评分与方法";
    fold.className = "reader-methods";
    fold.append(summary);
    function applyViewMode(mode) {
      curMode = mode === "beginner" ? "beginner" : "pro";
      document.querySelectorAll("[data-requested-section]").forEach(el => delete el.dataset.requestedSection);
      if (curMode === "beginner") {
        if (jumps) jumps.after(...sections);
        if (radar && !fold.isConnected) { radar.before(fold); fold.append(radar); }
        fold.open = false;
      } else {
        anchors.forEach((mark, i) => mark.after(sections[i]));
        if (fold.isConnected) fold.replaceWith(radar);
      }
      document.documentElement.setAttribute("data-view-mode", curMode);
      vmBtns.forEach(function (b) {
        const act = b.getAttribute("data-view-mode-btn") === curMode;
        b.classList.toggle("active", act);
        b.setAttribute("aria-pressed", act ? "true" : "false");
      });
      try { localStorage.setItem("gir_view_mode", curMode); } catch (_) {}
    }
    vmBtns.forEach(function (b) {
      b.addEventListener("click", function () {
        applyViewMode(b.getAttribute("data-view-mode-btn") || "pro");
      });
    });
    applyViewMode(curMode);
  }

  function setupModelTabs(box, tabAttribute, paneAttribute, idPrefix) {
    const tabs = Array.from(box.querySelectorAll("[" + tabAttribute + "]"));
    const panes = Array.from(box.querySelectorAll("[" + paneAttribute + "]"));
    tabs.forEach(function (tab, index) {
      const key = tab.getAttribute(tabAttribute);
      const pane = panes.find(function (el) { return el.getAttribute(paneAttribute) === key; });
      const active = tab.getAttribute("aria-selected") === "true";
      tab.id = tab.id || idPrefix + "-tab-" + key;
      tab.tabIndex = active ? 0 : -1;
      if (pane) {
        pane.id = pane.id || idPrefix + "-panel-" + key;
        pane.tabIndex = 0;
        pane.setAttribute("aria-labelledby", tab.id);
        tab.setAttribute("aria-controls", pane.id);
      }
      tab.addEventListener("click", function () {
        tabs.forEach(function (el) {
          const selected = el === tab;
          el.classList.toggle("active", selected);
          el.setAttribute("aria-selected", String(selected));
          el.tabIndex = selected ? 0 : -1;
        });
        panes.forEach(function (el) {
          el.hidden = el !== pane;
        });
      });
      tab.addEventListener("keydown", function (event) {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 :
          (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        tabs[next].click();
        tabs[next].focus();
      });
    });
    return panes;
  }

  // 2. Real-Time Risk Cone 5d / 20d Horizon Tabs
  document.querySelectorAll("[data-rt-cone-tabs]").forEach(function (box, index) {
    setupModelTabs(box, "data-rt-horizon", "data-rt-pane", "risk-horizon-" + index);
  });

  // 3. 3-Route Cross-Border Cost & Tax Comparator (with China CRS 20% CGT, +10% US div top-up, Acc/Dist UCITS, 2026 0% QDII fee & round-trip FX/wire)
  document.querySelectorAll("[data-route3-calc]").forEach(function (box) {
    const amtEl = box.querySelector("[data-r3-amt]");
    const yrEl = box.querySelector("[data-r3-years]");
    const retEl = box.querySelector("[data-r3-ret]");
    const divEl = box.querySelector("[data-r3-div]");
    const premEl = box.querySelector("[data-r3-prem]");
    const qdiiFeeEl = box.querySelector("[data-r3-qdiifee]");
    const taxEl = box.querySelector("[data-r3-ustax]");
    const ucitsModeEl = box.querySelector("[data-r3-ucits-mode]");
    const fxRtEl = box.querySelector("[data-r3-fxrt]");
    const wireEl = box.querySelector("[data-r3-wire]");
    const crsEl = box.querySelector("[data-r3-crs]");
    const creditEl = box.querySelector("[data-r3-credit]");
    const outEl = box.querySelector("[data-r3-results]");
    if (!outEl) return;

    function fmtWan(v) {
      return "¥" + (v / 10000).toFixed(2) + " 万";
    }
    function parseNum(el, fallback) {
      const v = parseFloat(el && el.value);
      return Number.isFinite(v) ? v : fallback;
    }
    function isBlankInput(el) {
      return !!(el && String(el.value == null ? "" : el.value).trim() === "");
    }

    function renderRoute3() {
      const usdCny = parseFloat(box.getAttribute("data-usd-cny"));
      const rawWan = parseNum(amtEl, NaN);
      const rawYears = parseNum(yrEl, NaN);
      const rawRet = parseNum(retEl, NaN);
      const rawDiv = parseNum(divEl, NaN);
      const rawPrem = parseNum(premEl, NaN);
      if (
        isBlankInput(amtEl) || !Number.isFinite(rawWan) || rawWan <= 0 ||
        isBlankInput(yrEl) || !Number.isFinite(rawYears) || rawYears <= 0 ||
        isBlankInput(retEl) || !Number.isFinite(rawRet) ||
        (divEl && (isBlankInput(divEl) || !Number.isFinite(rawDiv) || rawDiv < 0)) ||
        (premEl && (isBlankInput(premEl) || !Number.isFinite(rawPrem) || rawPrem < 0))
      ) {
        outEl.innerHTML =
          '<div class="calc-warn">请填入有效的投资本金（&gt; 0 万元）、持有年限（1–30 年）、预期年化收益与非负分红/溢价参数后再查看对比结果。</div>';
        return;
      }
      const wan = rawWan;
      const principal = wan * 10000;
      const years = Math.max(1, Math.min(30, Math.round(rawYears)));
      const grossRet = Math.max(0, rawRet) / 100;
      const divY = Math.max(0, Number.isFinite(rawDiv) ? rawDiv : 1.4) / 100;
      const qdiiPrem = Math.max(0, Number.isFinite(rawPrem) ? rawPrem : 2.0) / 100;
      const qdiiSubFee = Math.max(0, parseNum(qdiiFeeEl, 0.0)) / 100;
      const nonTreaty = taxEl && taxEl.value === "non_treaty";
      const usDivWht = nonTreaty ? 0.30 : Math.max(0, parseNum(taxEl, 10)) / 100;
      const crsOn = crsEl ? !!crsEl.checked : true;
      const isDistUcits = ucitsModeEl ? String(ucitsModeEl.value || "acc").toLowerCase() === "dist" : false;
      const fxRoundTrip = Math.max(0, parseNum(fxRtEl, 0.60)) / 100;
      const fxOneWay = fxRoundTrip / 2;
      const wireRoundTrip = Math.max(0, parseNum(wireEl, 600));
      const wireOneWay = wireRoundTrip / 2;

      const cgtRate = crsOn ? 0.20 : 0.0;
      const credit = usDivWht === 0.10 ? 0.10 : parseNum(creditEl, NaN) / 100;
      const pending = crsOn && !(credit >= 0 && credit <= (nonTreaty ? 0.20 : 0.10));
      if (creditEl) creditEl.disabled = !crsOn || usDivWht === 0.10;
      const usCnTopUp = crsOn && !pending ? 0.20 - credit : 0;
      const usDivEff = usDivWht + usCnTopUp;
      const ucitsDivEff = crsOn && isDistUcits ? (1 - 0.85 * 0.80) : 0.15;

      const routes = [
        {
          id: "qdii_otc",
          name: "🇨🇳 境内 QDII（场外直销/支付宝零溢价）",
          entryDrag: qdiiSubFee,
          exitFx: 0,
          wireIn: 0,
          wireOut: 0,
          annualFee: 0.0065,
          divTaxRate: 0.10,
          accumulating: true,
          cgtRate: 0,
          taxSummary: "境内公募免 20% 资本利得税 · 申购费 " + (qdiiSubFee * 100).toFixed(2) + "%",
          estateRisk: "以人民币持有境内基金份额，不涉及美国遗产税；单日限额与申购费按产品及直销渠道核对。",
        },
        {
          id: "qdii_exch",
          name: "🇨🇳 境内 QDII（场内按输入溢价试算）",
          entryDrag: qdiiPrem + 0.0005,
          exitFx: 0,
          wireIn: 0,
          wireOut: 0,
          annualFee: 0.0065,
          divTaxRate: 0.10,
          accumulating: true,
          cgtRate: 0,
          taxSummary: "境内公募免 20% 资本利得税 · 假设场内溢价 " + (qdiiPrem * 100).toFixed(2) + "%",
          estateRisk: "假设净值不变、溢价回归零，按买入金额计算溢价损失 " + (100 * qdiiPrem / (1 + qdiiPrem)).toFixed(2) + "%（交易佣金另计）。",
        },
        {
          id: "us_etf",
          name: "🇺🇸 离岸美籍 ETF（如 VOO / QQQ）",
          entryDrag: fxOneWay,
          exitFx: fxOneWay,
          wireIn: wireOneWay,
          wireOut: wireOneWay,
          annualFee: 0.0003,
          divTaxRate: usDivEff,
          accumulating: false,
          cgtRate: cgtRate,
          taxSummary: crsOn
            ? "美股息 " + (usDivWht * 100).toFixed(0) + "% + 境内补税 " + (usCnTopUp * 100).toFixed(0) + "% = " + (usDivEff * 100).toFixed(0) + "% · 退出时按20%估算个税 · 往返汇兑 " + (fxRoundTrip * 100).toFixed(2) + "% + 电汇 ¥" + Math.round(wireRoundTrip)
            : "未计中国居民个税· 美股息预扣 " + (usDivWht * 100).toFixed(0) + "% · 往返汇兑 " + (fxRoundTrip * 100).toFixed(2) + "% + 电汇 ¥" + Math.round(wireRoundTrip),
          estateRisk: "",
        },
        {
          id: "ucits",
          name: isDistUcits ? "🇮🇪 爱尔兰 UCITS 派息型（Dist，如 VUSD）" : "🇮🇪 爱尔兰 UCITS 累积型（Acc，如 CSPX / IWDA）",
          entryDrag: fxOneWay,
          exitFx: fxOneWay,
          wireIn: wireOneWay,
          wireOut: wireOneWay,
          annualFee: 0.0007,
          divTaxRate: ucitsDivEff,
          accumulating: !isDistUcits,
          cgtRate: cgtRate,
          taxSummary: crsOn
            ? (isDistUcits
              ? "有效股息税 32%（1 - 0.85×0.80）· 退出时按20%估算个税 · 往返汇兑 " + (fxRoundTrip * 100).toFixed(2) + "% + 电汇 ¥" + Math.round(wireRoundTrip)
              : "基金内 15% 预扣 · 退出时按20%估算递延个税 · 往返汇兑 " + (fxRoundTrip * 100).toFixed(2) + "% + 电汇 ¥" + Math.round(wireRoundTrip))
            : "未计中国居民个税· 爱尔兰端 15% 预扣 · 往返汇兑 " + (fxRoundTrip * 100).toFixed(2) + "% + 电汇 ¥" + Math.round(wireRoundTrip),
          estateRisk: "爱尔兰注册 UCITS 非美国所在地资产，另核实际法律结构及美国遗产申报范围；请核对份额类型（Acc/Dist）及居住地所得申报义务。",
        },
      ];

      const computed = routes.map(function (r) {
        let cap = Math.max(0, (principal - r.wireIn) / (1 + r.entryDrag));
        let basis = cap;
        const priceRet = Math.max(-0.5, grossRet - divY - r.annualFee);
        for (let y = 0; y < years; y += 1) {
          const divNet = cap * divY * (1 - r.divTaxRate);
          cap = cap * (1 + priceRet) + divNet;
          if (!r.accumulating) {
            basis += divNet;
          }
        }
        const taxableGain = Math.max(0, cap - basis);
        const cgtPaid = taxableGain * r.cgtRate;
        const afterCgt = cap - cgtPaid;
        const finalVal = Math.max(0, afterCgt * (1 - r.exitFx) - r.wireOut);
        const effCagr = finalVal > 0 ? (Math.pow(finalVal / principal, 1 / years) - 1) * 100 : -100;
        let estateRisk = r.estateRisk;
        if (r.id === "us_etf") {
          if (Number.isFinite(usdCny) && usdCny > 0 && box.dataset.fxObservation) {
            const initUsd = Math.max(0, (principal - r.wireIn) / (1 + r.entryDrag)) / usdCny;
            const endUsd = cap / usdCny;
            estateRisk = "按 " + box.dataset.fxObservation + "（1 USD = " + usdCny.toFixed(4) +
              " RMB），初始约 $" + Math.round(initUsd).toLocaleString("en-US") + " USD" +
              "（" + (initUsd > 60000 ? "高于" : "未超过") + " $60,000 USD 门槛），" + years + " 年税前美籍资产市值（FMV）约 $" + Math.round(endUsd).toLocaleString("en-US") +
              " USD。模拟期末美国所在地资产市值" + (endUsd > 60000 ? "高于" : "未超过") +
              " $60,000 USD。美籍商品 PTP（如 USO/UNG/DBC）如无适用例外，一般按第1446(f)条预扣转让实现总额的10%。";
          } else {
            estateRisk = "汇率观察日期或报价待核，暂不折算美元金额。美籍商品 PTP（如 USO/UNG/DBC）如无适用例外，一般按第1446(f)条预扣转让实现总额的10%。";
          }
        }
        return { r: r, estateRisk: estateRisk, finalVal: finalVal, cgtPaid: cgtPaid, effCagr: effCagr };
      });
      const eligible = computed.filter(function (x) {
        if (pending && x.r.id === "us_etf") return false;
        if (x.r.id === "qdii_exch" && qdiiPrem >= 0.02) return false;
        return true;
      });
      const bestVal = eligible.length
        ? Math.max.apply(null, eligible.map(function (x) { return x.finalVal; }))
        : NaN;

      outEl.innerHTML = computed
        .map(function (x) {
          if (pending && x.r.id === "us_etf") {
            return '<div class="route3-item"><strong>' + x.r.name +
              '</strong><div class="calc-warn">抵免待核，暂不计算该路线的税后终值。请填写可抵免比例（0 至 ' +
              (nonTreaty ? "20" : "10") + '%），境外超扣退税另核。</div></div>';
          }
          const blockedPremium = x.r.id === "qdii_exch" && qdiiPrem >= 0.02;
          const isBest = !pending && !blockedPremium && Number.isFinite(bestVal) && Math.abs(x.finalVal - bestVal) < 1;
          const diff = Number.isFinite(bestVal) ? (x.finalVal - bestVal) : 0;
          const badge = blockedPremium ? '<span class="status-chip chip-warn">达到2%回避线，仅作情景比较</span>' :
            pending ? '<span class="sec-sub">抵免待核，暂不排序</span>' : isBest
            ? '<span class="status-chip chip-ok">' + (crsOn ? "本情景税后净终值最高" : "未计中国居民个税的终值最高") + '</span>'
            : '<span class="sec-sub">较最优差 ' + fmtWan(diff) + "</span>";
          const cgtStr = x.cgtPaid > 1 ? " · 退出个税 -" + fmtWan(x.cgtPaid) : "";
          return (
            '<div class="route3-item' + (isBest ? " route3-best" : "") + '">' +
            '<div class="route3-top"><strong>' + x.r.name + "</strong>" + badge + "</div>" +
            '<div class="route3-val">' + fmtWan(x.finalVal) + ' <span class="sec-sub">（' + (crsOn ? "扣费税后年化 " : "未计中国居民个税的年化 ") + x.effCagr.toFixed(2) + "%" + cgtStr + "）</span></div>" +
            '<div class="sec-sub">年费 ' + (x.r.annualFee * 100).toFixed(2) + "% · 股息税损 " + (divY * x.r.divTaxRate * 100).toFixed(2) + "%/年 · " + x.r.taxSummary + "</div>" +
            '<div class="route3-estate">' + x.estateRisk + "</div>" +
            "</div>"
          );
        })
        .join("");
    }

    [amtEl, yrEl, retEl, divEl, premEl, qdiiFeeEl, taxEl, ucitsModeEl, fxRtEl, wireEl, crsEl, creditEl].forEach(function (el) {
      if (!el) return;
      el.addEventListener("input", renderRoute3);
      if (el.tagName === "SELECT" || el.type === "checkbox") {
        el.addEventListener("change", renderRoute3);
      }
    });
    renderRoute3();
  });

  // 4. Phase P4: Six-Ring Global Causal Factor & 4-Layer A-Share Valuation Cockpit Tabs / Filters
  document.querySelectorAll("[data-causal-tabs]").forEach(function (box) {
    const tabs = Array.from(box.querySelectorAll("[data-causal-tab]"));
    const panes = Array.from(box.querySelectorAll("[data-causal-pane]"));
    tabs.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const key = btn.getAttribute("data-causal-tab") || "indices";
        tabs.forEach(function (b) {
          const act = b === btn;
          b.classList.toggle("active", act);
          b.setAttribute("aria-selected", act ? "true" : "false");
        });
        panes.forEach(function (p) { p.hidden = p.getAttribute("data-causal-pane") !== key; });
      });
    });

    function matchTokens(haystack, query) {
      if (!query) return true;
      const toks = query.split(/\s+/).filter(Boolean);
      for (let i = 0; i < toks.length; i++) {
        if (haystack.indexOf(toks[i]) === -1) return false;
      }
      return true;
    }

    // ETF category filter pills + multi-token search + live count & empty state
    const etfBtns = Array.from(box.querySelectorAll("[data-causal-etf-cat]"));
    const etfSearch = box.querySelector('[data-causal-search="etf"]');
    const etfRows = Array.from(box.querySelectorAll('tr[data-causal-row="etf"]'));
    const etfCountEl = box.querySelector('[data-causal-count="etf"]');
    const etfEmptyEl = box.querySelector('[data-causal-empty="etf"]');
    let activeEtfCat = "all";
    function filterEtfs() {
      const q = (etfSearch && etfSearch.value ? etfSearch.value : "").trim().toLowerCase();
      let shown = 0;
      etfRows.forEach(function (tr) {
        const catOk = activeEtfCat === "all" || tr.getAttribute("data-causal-cat") === activeEtfCat;
        const qOk = matchTokens(tr.getAttribute("data-causal-q") || "", q);
        const vis = catOk && qOk;
        tr.hidden = !vis;
        if (vis) shown += 1;
      });
      if (etfCountEl) etfCountEl.textContent = "显示 " + shown + " / " + etfRows.length + " 只";
      if (etfEmptyEl) etfEmptyEl.hidden = shown > 0;
    }
    etfBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        activeEtfCat = btn.getAttribute("data-causal-etf-cat") || "all";
        etfBtns.forEach(function (b) {
          const act = b === btn;
          b.classList.toggle("active", act);
          b.setAttribute("aria-pressed", act ? "true" : "false");
        });
        filterEtfs();
      });
    });
    let causalEtfTimer = 0;
    if (etfSearch) {
      etfSearch.addEventListener("input", function () {
        window.clearTimeout(causalEtfTimer);
        causalEtfTimer = window.setTimeout(filterEtfs, 60);
      });
    }

    // A-share core stocks multi-token search + live count & empty state
    const stkSearch = box.querySelector('[data-causal-search="stock"]');
    const stkRows = Array.from(box.querySelectorAll('tr[data-causal-row="stock"]'));
    const stkCountEl = box.querySelector('[data-causal-count="stock"]');
    const stkEmptyEl = box.querySelector('[data-causal-empty="stock"]');
    let causalStkTimer = 0;
    if (stkSearch) {
      stkSearch.addEventListener("input", function () {
        window.clearTimeout(causalStkTimer);
        causalStkTimer = window.setTimeout(function () {
          const q = (stkSearch.value || "").trim().toLowerCase();
          let shown = 0;
          stkRows.forEach(function (tr) {
            const vis = matchTokens(tr.getAttribute("data-causal-q") || "", q);
            tr.hidden = !vis;
            if (vis) shown += 1;
          });
          if (stkCountEl) stkCountEl.textContent = "显示 " + shown + " / " + stkRows.length + " 只";
          if (stkEmptyEl) stkEmptyEl.hidden = shown > 0;
        }, 60);
      });
    }
  });

  // 5. Phase P5: Global All-Asset Multi-Market Tabs, Subtabs & Live Search
  document.querySelectorAll("[data-gaa-tabs]").forEach(function (box) {
    const topPanes = setupModelTabs(box, "data-gaa-tab", "data-gaa-pane", "gaa");
    function showRequestedModel() {
      const pane = topPanes.find(function (p) { return window.location.hash === "#" + p.id; });
      if (!pane) return;
      const tab = document.getElementById(pane.getAttribute("aria-labelledby"));
      if (!tab) return;
      if (pane.hidden) tab.click();
      pane.focus({ preventScroll: true });
      pane.scrollIntoView({ block: "start" });
    }
    showRequestedModel();
    window.addEventListener("hashchange", showRequestedModel);

    box.querySelectorAll("[data-gaa-subtabs]").forEach(function (subBox, index) {
      setupModelTabs(subBox, "data-gaa-subtab", "data-gaa-subpane", "gaa-market-" + index);
    });

    function matchGaaTokens(haystack, query) {
      if (!query) return true;
      const toks = query.split(/\s+/).filter(Boolean);
      for (let i = 0; i < toks.length; i++) {
        if (haystack.indexOf(toks[i]) === -1) return false;
      }
      return true;
    }

    box.querySelectorAll("[data-gaa-search]").forEach(function (input) {
      const group = input.getAttribute("data-gaa-search") || "";
      const rows = Array.from(box.querySelectorAll('tr[data-gaa-row="' + group + '"]'));
      const countEl = box.querySelector('[data-gaa-count="' + group + '"]');
      const emptyEl = box.querySelector('[data-gaa-empty="' + group + '"]');
      let gaaTimer = 0;
      input.addEventListener("input", function () {
        window.clearTimeout(gaaTimer);
        gaaTimer = window.setTimeout(function () {
          const q = (input.value || "").trim().toLowerCase();
          let shown = 0;
          rows.forEach(function (tr) {
            const vis = matchGaaTokens(tr.getAttribute("data-gaa-q") || "", q);
            tr.hidden = !vis;
            if (vis) shown += 1;
          });
          if (countEl) countEl.textContent = "显示 " + shown + " / " + rows.length + " 只";
          if (emptyEl) emptyEl.hidden = shown > 0;
        }, 60);
      });
    });
  });

  /* Localize any raw IANA timezone tokens in visible risk-card notes (e.g., Europe/Berlin -> 欧洲中部时间) */
  if (typeof document !== "undefined" && typeof document.querySelectorAll === "function") {
    const IANA_TZ_ZH = {
      "Europe/Berlin": "欧洲中部时间",
      "Europe/Paris": "欧洲中部时间",
      "Europe/London": "伦敦时间",
      "America/New_York": "美东时间",
    };
    const tzRe = /\b(?:Europe\/(?:Berlin|Paris|London)|America\/New_York)\b/g;
    document.querySelectorAll(".cr-sub, .dvc-g-sub, .breaker-thr").forEach(function (el) {
      if (!el || !el.childNodes) return;
      el.childNodes.forEach(function (node) {
        if (node && node.nodeType === 3 && node.nodeValue && tzRe.test(node.nodeValue)) {
          tzRe.lastIndex = 0;
          node.nodeValue = node.nodeValue.replace(tzRe, function (m) {
            return IANA_TZ_ZH[m] || m;
          });
        }
      });
    });
  }
})();

/* ==========================================================================
   Phase P3-C: Household Actuarial 5-Calculator Engine + Safe PWA Registration
   Exact parity (< 0.01%) with scripts/models_v2/non_equity_v2.py
   ========================================================================== */
(function (globalScope) {
  "use strict";

  const CSRC_2026_SALES_FEE_CAPS = {
    equity: { a_front_cap_pct: 0.80, c_service_cap_pa_pct: 0.40, c_fee_exempt_after_days: 365.0 },
    mixed: { a_front_cap_pct: 0.50, c_service_cap_pa_pct: 0.40, c_fee_exempt_after_days: 365.0 },
    bond: { a_front_cap_pct: 0.30, c_service_cap_pa_pct: 0.20, c_fee_exempt_after_days: 365.0 },
    index: { a_front_cap_pct: 0.30, c_service_cap_pa_pct: 0.20, c_fee_exempt_after_days: 365.0 },
    index_bond: { a_front_cap_pct: 0.30, c_service_cap_pa_pct: 0.20, c_fee_exempt_after_days: 365.0 },
    mmf: { a_front_cap_pct: 0.00, c_service_cap_pa_pct: 0.15, c_fee_exempt_after_days: null },
    money_market: { a_front_cap_pct: 0.00, c_service_cap_pa_pct: 0.15, c_fee_exempt_after_days: null },
  };
  const FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB = 1000.0;
  const FIRST_MORTGAGE_IIT_DEDUCTION_ANNUAL_RMB = 12000.0;
  const VALID_PENSION_BRACKETS = [0, 3, 10, 20, 25, 30, 35, 45];

  function finiteOr(val, fallback) {
    if (val == null || val === "" || (typeof val === "string" && val.trim() === "")) return fallback;
    const n = Number(val);
    return Number.isFinite(n) ? n : fallback;
  }

  function roundTo(val, digits) {
    if (!Number.isFinite(val)) return null;
    const factor = Math.pow(10, digits);
    const scaled = val * factor;
    const absScaled = Math.abs(scaled);
    const eps = Math.max(1e-12, absScaled * 1e-12);
    const rounded = (scaled < 0 ? -1 : 1) * Math.floor(absScaled + 0.5 + eps) / factor;
    return rounded === 0 ? 0 : rounded;
  }

  function escCalcHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtRmbExact(v) {
    if (!Number.isFinite(v)) return "—";
    return "¥" + Math.round(v).toLocaleString("en-US");
  }

  function fmtSignedPct(v, dp) {
    if (!Number.isFinite(v)) return "—";
    const d = dp == null ? 2 : dp;
    return (v > 0 ? "+" : "") + v.toFixed(d) + "%";
  }

  function comprehensiveTax(income) {
    const boundaries = [0, 36000, 144000, 300000, 420000, 660000, 960000, Infinity];
    const rates = [0.03, 0.10, 0.20, 0.25, 0.30, 0.35, 0.45];
    let tax = 0;
    for (let i = 0; i < rates.length; i += 1) {
      const span = Math.max(0, Math.min(income, boundaries[i + 1]) - boundaries[i]);
      tax += span * rates[i];
    }
    return tax;
  }

  /**
   * Hybrid safeguarded Bisection + Newton-Raphson annualized IRR solver.
   * Matches scripts/models_v2/non_equity_v2.py:solve_irr to < 1e-8.
   */
  function solveIrr(cashflows, tol) {
    const eps = Number.isFinite(tol) && tol > 0 ? tol : 1e-9;
    if (!Array.isArray(cashflows) || cashflows.length < 2) return null;
    let hasNeg = false;
    let hasPos = false;
    for (let i = 0; i < cashflows.length; i += 1) {
      const c = Number(cashflows[i]);
      if (!Number.isFinite(c)) return null;
      if (c < 0) hasNeg = true;
      if (c > 0) hasPos = true;
    }
    if (!hasNeg || !hasPos) return null;

    function npvAndDeriv(r) {
      let val = 0;
      let deriv = 0;
      const base = 1.0 + r;
      for (let t = 0; t < cashflows.length; t += 1) {
        const cf = Number(cashflows[t]);
        if (cf === 0) continue;
        const denom = Math.pow(base, t);
        val += cf / denom;
        if (t > 0) {
          deriv -= (t * cf) / (denom * base);
        }
      }
      return { val: val, deriv: deriv };
    }

    let lo = -0.95;
    let hi = 5.0;
    let fLo = npvAndDeriv(lo).val;
    let fHi = npvAndDeriv(hi).val;
    if (!Number.isFinite(fLo) || !Number.isFinite(fHi)) return null;
    if (Math.abs(fLo) < eps) return lo;
    if (Math.abs(fHi) < eps) return hi;
    if (fLo * fHi > 0) return null;

    let x = 0.5 * (lo + hi);
    for (let iter = 0; iter < 120; iter += 1) {
      const cur = npvAndDeriv(x);
      if (!Number.isFinite(cur.val)) return null;
      if (Math.abs(cur.val) < eps || (hi - lo) < eps) {
        return x;
      }
      if (fLo * cur.val <= 0) {
        hi = x;
      } else {
        lo = x;
        fLo = cur.val;
      }
      const mid = 0.5 * (lo + hi);
      // After initial bisection narrows bracket, use safeguarded Newton-Raphson step
      let nextX = mid;
      if (iter >= 8 && Number.isFinite(cur.deriv) && Math.abs(cur.deriv) > 1e-12) {
        const newton = x - cur.val / cur.deriv;
        if (Number.isFinite(newton) && newton > lo && newton < hi) {
          nextX = newton;
        }
      }
      x = nextX;
    }
    return 0.5 * (lo + hi);
  }

  /**
   * Calculator #3: Personal Pension EET Tax-Arbitrage (exact parity w/ non_equity_v2.pension_eet_benefit).
   */
  function pensionEetBenefit(opts) {
    const cfg = opts || {};
    const rawBracket = finiteOr(cfg.marginal_tax_pct, 3);
    const marginalTaxPct = VALID_PENSION_BRACKETS.indexOf(rawBracket) !== -1
      ? rawBracket
      : Math.max(0, Math.min(45, rawBracket));
    const yearsToRetire = Math.max(0, Math.min(130, Math.round(finiteOr(cfg.years_to_retire, 20))));
    const grossReturnPct = Math.max(-99.9, Math.min(99.9, finiteOr(cfg.gross_return_pct, 4.0)));
    const yShareFeeSavingPct = Math.max(0, Math.min(99.9, finiteOr(cfg.y_share_fee_saving_pct, 0.0)));
    const annualContribRmb = Math.max(0, Math.min(12000, finiteOr(cfg.annual_contrib_rmb, 12000.0)));
    const rawIncome = finiteOr(cfg.annual_taxable_income_rmb, null);
    const hasIncome = rawIncome !== null;

    let taxSaved;
    let taxBasis;
    if (!hasIncome) {
      taxSaved = (annualContribRmb * marginalTaxPct) / 100.0;
      taxBasis = "single_bracket_scenario";
    } else {
      const income = Math.max(0, rawIncome);
      taxSaved = comprehensiveTax(income) - comprehensiveTax(Math.max(0.0, income - annualContribRmb));
      taxBasis = "annual_comprehensive_income";
    }

    const rBase = grossReturnPct / 100.0;
    const rY = (grossReturnPct + yShareFeeSavingPct) / 100.0;
    const netContrib = annualContribRmb - taxSaved;
    let baseAccFactor = 0.0;
    let yAccFactor = 0.0;
    for (let yr = 1; yr <= yearsToRetire; yr += 1) {
      baseAccFactor += Math.pow(1.0 + rBase, yr);
      yAccFactor += Math.pow(1.0 + rY, yr);
    }

    const taxableFv = netContrib * baseAccFactor;
    const pensionFvPureTax = annualContribRmb * 0.97 * baseAccFactor;
    const pensionFv = annualContribRmb * 0.97 * yAccFactor;

    const pureTaxAdvantagePct = taxableFv > 0 ? (pensionFvPureTax / taxableFv - 1.0) * 100.0 : null;
    const feeSavingAdvantagePct = taxableFv > 0 ? ((pensionFv - pensionFvPureTax) / taxableFv) * 100.0 : null;
    const advantagePct = taxableFv > 0 ? (pensionFv / taxableFv - 1.0) * 100.0 : null;
    const effBracketPct = annualContribRmb > 0 ? (taxSaved / annualContribRmb) * 100.0 : marginalTaxPct;
    const bracketOk = !hasIncome ? marginalTaxPct > 3 : true;
    const recommended = Boolean(
      bracketOk &&
      effBracketPct > 3.0 + 1e-9 &&
      pureTaxAdvantagePct !== null &&
      pureTaxAdvantagePct > 0.0 &&
      advantagePct !== null &&
      advantagePct > 0.0
    );

    let annualized = null;
    if (taxableFv > 0 && yearsToRetire > 0) {
      const cfs = new Array(yearsToRetire).fill(-netContrib);
      cfs.push(pensionFv);
      annualized = solveIrr(cfs);
    }

    return {
      marginal_tax_pct: marginalTaxPct,
      eff_bracket_pct: roundTo(effBracketPct, 2),
      tax_basis: taxBasis,
      annual_contrib_rmb: roundTo(annualContribRmb, 2),
      years_to_retire: yearsToRetire,
      annual_tax_saved_rmb: yearsToRetire ? roundTo(taxSaved, 2) : null,
      effective_after_tax_cagr_pct: annualized !== null ? roundTo(annualized * 100.0, 3) : null,
      pure_tax_arbitrage_advantage_pct: pureTaxAdvantagePct !== null ? roundTo(pureTaxAdvantagePct, 2) : null,
      optional_fee_saving_advantage_pct: feeSavingAdvantagePct !== null ? roundTo(feeSavingAdvantagePct, 2) : null,
      y_share_fee_saving_pct_assumed: roundTo(yShareFeeSavingPct, 3),
      terminal_wealth_advantage_pct: advantagePct !== null ? roundTo(advantagePct, 2) : null,
      recommended: recommended,
      taxable_fv_rmb: roundTo(taxableFv, 2),
      pension_fv_pure_tax_rmb: roundTo(pensionFvPureTax, 2),
      pension_fv_rmb: roundTo(pensionFv, 2),
      net_annual_outlay_rmb: roundTo(netContrib, 2),
    };
  }

  // CSRC notice 2025/22, ordinary off-exchange retail units.
  function redemptionFloorPct(type, days) {
    if (type === "mmf" || type === "money_market") return 0;
    if (days < 7) return 1.5;
    if (["index", "bond", "index_bond"].includes(type)) return null;
    return days < 30 ? 1 : days < 180 ? 0.5 : 0;
  }

  function fundAcBreakeven(opts) {
    const cfg = opts || {};
    const rawType = String(cfg.fund_type || "equity").trim().toLowerCase();
    const ftype = Object.prototype.hasOwnProperty.call(CSRC_2026_SALES_FEE_CAPS, rawType) ? rawType : "equity";
    const caps = CSRC_2026_SALES_FEE_CAPS[ftype];
    const aFront = cfg.direct ? 0 : Math.max(0, finiteOr(cfg.a_front_fee_pct, caps.a_front_cap_pct));
    const cService = cfg.direct ? 0 : Math.max(0, finiteOr(cfg.c_service_fee_pa_pct, caps.c_service_cap_pa_pct));
    const aRedemp = Math.max(0, finiteOr(cfg.a_redemp_fee_pct, 0.0));
    const cRedemp = Math.max(0, finiteOr(cfg.c_redemp_fee_pct, 0.0));
    const isMmf = ftype === "mmf" || ftype === "money_market";
    const capAt1Yr = isMmf ? false : (cfg.cap_c_service_at_1yr == null ? true : Boolean(cfg.cap_c_service_at_1yr));
    const holdDays = Math.max(1, Math.round(finiteOr(cfg.hold_days, 365)));
    const amountRmb = Math.max(100, finiteOr(cfg.amount_rmb, 100000));

    const minimum = redemptionFloorPct(ftype, holdDays);
    const redemptionRmb = Math.max(0, finiteOr(cfg.redemption_rmb, amountRmb));
    const pending = minimum === null && [cfg.a_redemp_fee_pct, cfg.c_redemp_fee_pct].some(v => finiteOr(v, null) === null);
    const effARedemp = Math.max(aRedemp, minimum || 0) * redemptionRmb / amountRmb;
    const effCRedemp = Math.max(cRedemp, minimum || 0) * redemptionRmb / amountRmb;
    const netAUpfront = aFront + effARedemp - effCRedemp;
    const exceedsCap = Boolean(
      aFront > caps.a_front_cap_pct + 1e-9 || cService > caps.c_service_cap_pa_pct + 1e-9
    );
    const cMax1Yr = roundTo(Math.max(0.0, cService), 4);

    const effCDays = capAt1Yr ? Math.min(holdDays, 365) : holdDays;
    const aFeePct = Math.max(0, aFront + effARedemp);
    const cFeePct = Math.max(0, cService * (effCDays / 365.0) + effCRedemp);
    const aFeeRmb = roundTo((amountRmb * aFeePct) / 100.0, 2);
    const cFeeRmb = roundTo((amountRmb * cFeePct) / 100.0, 2);
    const cheaperShare = pending ? null : aFeeRmb === cFeeRmb ? "tie" : aFeeRmb < cFeeRmb ? "A" : "C";
    const savingRmb = pending ? null : roundTo(Math.abs(aFeeRmb - cFeeRmb), 2);

    const baseOut = {
      fund_type: ftype,
      a_front_fee_pct: roundTo(aFront, 4),
      c_service_fee_pa_pct: roundTo(cService, 4),
      cap_c_service_at_1yr: capAt1Yr,
      exceeds_2026_csrc_cap: exceedsCap,
      csrc_2026_caps: Object.assign({}, caps),
      hold_days: holdDays,
      amount_rmb: roundTo(amountRmb, 2),
      a_fee_pct: roundTo(aFeePct, 4),
      c_fee_pct: roundTo(cFeePct, 4),
      a_fee_rmb: aFeeRmb,
      c_fee_rmb: cFeeRmb,
      cheaper_share: cheaperShare,
      saving_rmb: savingRmb,
      redemption_pending: pending,
      redemption_floor_pct: minimum,
      redemption_rmb: redemptionRmb,
      short_term_penalty_triggered: holdDays < 7,
      short_term_penalty_pct: minimum || 0,
      short_term_penalty_rmb: roundTo(redemptionRmb * (minimum || 0) / 100, 2),
    };

    if (netAUpfront <= 0) {
      return Object.assign(baseOut, {
        breakeven_days: 0.0,
        breakeven_years: 0.0,
        linear_uncapped_breakeven_days: 0.0,
        c_max_cumulative_fee_pct: capAt1Yr ? cMax1Yr : null,
        a_never_breaks_even_under_1yr_cap: false,
      });
    }
    if (cService <= 0) {
      return Object.assign(baseOut, {
        breakeven_days: null,
        breakeven_years: null,
        linear_uncapped_breakeven_days: null,
        c_max_cumulative_fee_pct: capAt1Yr ? 0.0 : null,
        a_never_breaks_even_under_1yr_cap: capAt1Yr,
      });
    }

    const linearYears = netAUpfront / cService;
    const linearDays = roundTo(linearYears * 365.0, 1);
    if (capAt1Yr && netAUpfront > cService + 1e-12) {
      return Object.assign(baseOut, {
        breakeven_days: null,
        breakeven_years: null,
        linear_uncapped_breakeven_days: linearDays,
        c_max_cumulative_fee_pct: cMax1Yr,
        a_never_breaks_even_under_1yr_cap: true,
      });
    }

    return Object.assign(baseOut, {
      breakeven_days: linearDays,
      breakeven_years: roundTo(linearYears, 2),
      linear_uncapped_breakeven_days: linearDays,
      c_max_cumulative_fee_pct: capAt1Yr ? cMax1Yr : null,
      a_never_breaks_even_under_1yr_cap: false,
    });
  }

  /**
   * Calculator #5: Mortgage Prepayment Hurdle & First-Home "Keep Small Tail" IIT Deduction.
   * Exact parity w/ non_equity_v2.mortgage_prepay_hurdle.
   */
  function mortgagePrepayHurdle(opts) {
    const cfg = opts || {};
    const mortgageRatePct = Math.max(0, Math.min(100, finiteOr(cfg.mortgage_rate_pct, 3.05)));
    const candidateYieldPct = Math.max(0, Math.min(100, finiteOr(cfg.candidate_after_tax_yield_pct, 1.70)));
    const claimFirstHome = Boolean(cfg.claim_first_mortgage_deduction);
    const marginalTaxPct = Math.max(0, Math.min(45, finiteOr(cfg.marginal_tax_pct, 0.0)));
    const rawPrincipal = finiteOr(cfg.remaining_principal_rmb, null);
    const remainingPrincipalRmb = rawPrincipal !== null && rawPrincipal > 0 ? rawPrincipal : null;

    const term = Math.max(1, Math.min(600, Math.round(finiteOr(cfg.remaining_months, 240))));
    const months = claimFirstHome ? Math.max(0, Math.min(term, 240, Math.round(finiteOr(cfg.deductible_months, 12)))) : 0;
    const monthly = claimFirstHome ? FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB * (cfg.deduction_share_pct === 50 ? 0.5 : 1) : 0;
    const rawIncome = finiteOr(cfg.annual_taxable_income_rmb, null);
    const income = rawIncome !== null ? Math.max(0, rawIncome) : null;
    const saving = n => income === null ? monthly * n * marginalTaxPct / 100 :
      comprehensiveTax(income) - comprehensiveTax(Math.max(0, income - n * monthly));
    const annualIitSaving = saving(Math.min(12, months));
    const rate = mortgageRatePct / 1200;
    const discount = Math.pow(1 + candidateYieldPct / 100, 1 / 12);
    const installment = rate ? rate / (1 - Math.pow(1 + rate, -term)) : 1 / term;
    let debtPv = 0, taxPv = 0;
    for (let m = 1; m <= term; m++) debtPv += installment / Math.pow(discount, m);
    for (let i = 0; i < months; i += 12) {
      taxPv += saving(Math.min(12, months - i)) / Math.pow(discount, Math.min(term, i + 12));
    }
    const penaltyPct = Math.max(0, Math.min(100, finiteOr(cfg.penalty_pct, 0)));
    const benefit = debtPv - 1 - penaltyPct / 100;
    const partial = Math.max(0, finiteOr(cfg.partial_prepayment_rmb, 100000));
    const fullPv = remainingPrincipalRmb ? roundTo(remainingPrincipalRmb * benefit - taxPv, 2) : null;
    const offset = remainingPrincipalRmb ? annualIitSaving * 100 / remainingPrincipalRmb : 0;
    const hurdle = mortgageRatePct - offset;
    return {
      mortgage_hurdle_pct: roundTo(mortgageRatePct, 3),
      effective_mortgage_hurdle_pct: roundTo(hurdle, 3),
      candidate_net_yield_pct: roundTo(candidateYieldPct, 3),
      spread_vs_mortgage_bp: roundTo((candidateYieldPct - hurdle) * 100, 1),
      prefer_prepay: fullPv !== null ? fullPv > 0 : months ? null : benefit > 0,
      claim_first_mortgage_deduction: claimFirstHome,
      first_mortgage_monthly_deduction_rmb: monthly,
      annual_iit_tax_saving_rmb: roundTo(annualIitSaving, 2),
      deduction_rate_offset_pct: roundTo(offset, 3),
      keep_small_tail_zero_cost_principal_rmb: rate ? roundTo(annualIitSaving * 100 / mortgageRatePct, 2) : 0,
      keep_small_tail_recommended: null,
      remaining_principal_rmb: remainingPrincipalRmb,
      full_saving_pv_rmb: fullPv,
      partial_saving_pv_rmb: partial > 0 && partial < remainingPrincipalRmb ? roundTo(partial * benefit, 2) : null,
      lost_tax_pv_rmb: roundTo(taxPv, 2),
      deductible_months: months,
    };
  }

  /**
   * Calculator #6: Savings Insurance True Compound IRR (with Dividend Realization % Scaling).
   * Pure-JS IRR matches non_equity_v2.solve_irr to < 0.01%.
   */
  function insuranceIrr(opts) {
    const cfg = opts || {};
    function invalidIns(msg) {
      return {
        status: "invalid_input",
        error_zh: msg,
        error: msg,
        annual_premium_rmb: null,
        pay_years: null,
        hold_years: null,
        total_paid_rmb: null,
        guaranteed_floor_rmb: null,
        illustrated_surrender_rmb: null,
        effective_surrender_rmb: null,
        net_profit_rmb: null,
        true_irr_pct: null,
        guaranteed_irr_pct: null,
        illustrated_irr_pct: null,
        simple_yield_illusion_pct: null,
        principal_loss: null,
        cashflows: [],
      };
    }
    const rawAnnual = finiteOr(cfg.annual_premium_rmb, null);
    const rawPay = finiteOr(cfg.pay_years, null);
    const rawHold = finiteOr(cfg.hold_years, null);
    const rawSurr = finiteOr(cfg.surrender_value_rmb, null);
    if (rawAnnual !== null && rawAnnual <= 0) {
      return invalidIns("年交保费须大于 0 元（请填写合同实际正数保费，避免零值或负值产生失真 IRR）。");
    }
    if (rawPay !== null && rawPay <= 0) {
      return invalidIns("缴费年期须为大于 0 的整数年。");
    }
    if (rawHold !== null && rawHold <= 0) {
      return invalidIns("持有至退保年数须为大于 0 的整数年。");
    }
    if (rawSurr !== null && rawSurr < 0) {
      return invalidIns("演示退保现金价值须为非负数（元）。");
    }
    const annualPremium = rawAnnual !== null ? rawAnnual : 50000;
    const payYears = Math.max(1, Math.min(50, Math.round(rawPay !== null ? rawPay : 5)));
    const holdYears = Math.max(1, Math.min(100, Math.round(rawHold !== null ? rawHold : 20)));
    const surrenderIllustrated = Math.max(0, rawSurr !== null ? rawSurr : 360000);
    const realizePct = Math.max(0, Math.min(200, finiteOr(cfg.realize_pct, 100)));

    const earlySurrenderDuringPay = payYears > holdYears;
    const actualPayYears = Math.min(payYears, holdYears);
    const earlySurrenderNoteZh = earlySurrenderDuringPay
      ? ("提示：第 " + holdYears + " 年处于 " + payYears + " 年缴费期内提前退保，按实际已缴 " + actualPayYears + " 期测算。")
      : "";
    const totalPaid = annualPremium * actualPayYears;
    const rawFloor = finiteOr(cfg.guaranteed_surrender_rmb, null);
    function cashflows(terminal) {
      const values = new Array(holdYears + 1).fill(0);
      values.fill(-annualPremium, 0, actualPayYears);
      values[holdYears] = terminal;
      return values;
    }
    function annualized(terminal) {
      if (terminal === null) return null;
      const value = solveIrr(cashflows(terminal), 1e-9);
      return value === null ? null : roundTo(value * 100, 3);
    }
    const invalid = rawFloor !== null && (rawFloor < 0 || rawFloor > surrenderIllustrated);
    if (invalid || (rawFloor === null && realizePct !== 100)) {
      return {status: invalid ? "invalid_guarantee" : "missing_guarantee", total_paid_rmb: totalPaid,
              early_surrender_during_payment_period: earlySurrenderDuringPay,
              early_surrender_note_zh: earlySurrenderNoteZh,
              illustrated_irr_pct: annualized(surrenderIllustrated), guaranteed_irr_pct: null,
              true_irr_pct: null, effective_surrender_rmb: null, principal_loss: null, cashflows: []};
    }
    const guaranteedFloor = rawFloor;
    const effectiveSurrender = rawFloor === null ? surrenderIllustrated :
      rawFloor + (surrenderIllustrated - rawFloor) * realizePct / 100;

    const cfs = cashflows(effectiveSurrender);
    const irrPct = annualized(effectiveSurrender);
    const simpleAvgYieldPct = totalPaid > 0
      ? roundTo(((effectiveSurrender / totalPaid - 1.0) / holdYears) * 100.0, 3)
      : null;

    return {
      annual_premium_rmb: roundTo(annualPremium, 2),
      pay_years: actualPayYears,
      hold_years: holdYears,
      early_surrender_during_payment_period: earlySurrenderDuringPay,
      early_surrender_note_zh: earlySurrenderNoteZh,
      total_paid_rmb: roundTo(totalPaid, 2),
      guaranteed_floor_rmb: roundTo(guaranteedFloor, 2),
      guaranteed_irr_pct: annualized(guaranteedFloor),
      illustrated_irr_pct: annualized(surrenderIllustrated),
      illustrated_surrender_rmb: roundTo(surrenderIllustrated, 2),
      realize_pct: roundTo(realizePct, 1),
      effective_surrender_rmb: roundTo(effectiveSurrender, 2),
      net_profit_rmb: roundTo(effectiveSurrender - totalPaid, 2),
      status: irrPct === null ? "irr_unavailable" : "ok",
      true_irr_pct: irrPct,
      simple_yield_illusion_pct: simpleAvgYieldPct,
      principal_loss: effectiveSurrender < totalPaid,
      cashflows: cfs,
    };
  }

  /**
   * Calculator #7 (Bonus): Foreign Currency Deposit vs RMB Deposit Breakeven FX Depreciation.
   */
  function fxDepositBreakeven(opts) {
    const cfg = opts || {};
    const fxRatePct = Math.max(-5, Math.min(30, finiteOr(cfg.fx_rate_pct, 4.20)));
    const rmbRatePct = Math.max(-5, Math.min(20, finiteOr(cfg.rmb_rate_pct, 1.65)));
    const spreadPct = Math.max(0, Math.min(100, finiteOr(cfg.spread_pct, 0.40)));
    const years = Math.max(0.25, Math.min(10, finiteOr(cfg.years, 1.0)));

    const rFx = fxRatePct / 100.0;
    const rRmb = rmbRatePct / 100.0;
    const spread = spreadPct / 100.0;

    const factor = r => cfg.compound === false ? 1 + r * years : Math.pow(1 + r, years);
    const rmbFactor = factor(rRmb);
    const fxFlatFactor = (1.0 - spread) * factor(rFx);
    const breakevenRatio = fxFlatFactor > 0 ? rmbFactor / fxFlatFactor : Infinity;
    const breakevenCumDepPct = Number.isFinite(breakevenRatio) ? (1.0 - breakevenRatio) * 100.0 : -100.0;
    const breakevenAnnDepPct = Number.isFinite(breakevenRatio) && breakevenRatio > 0
      ? (1.0 - Math.pow(breakevenRatio, 1.0 / years)) * 100.0
      : -100.0;
    const flatFxNetCagrPct = fxFlatFactor > 0 ? (Math.pow(fxFlatFactor, 1.0 / years) - 1.0) * 100.0 : -100.0;
    const flatAdvantagePct = flatFxNetCagrPct - (Math.pow(rmbFactor, 1 / years) - 1) * 100;

    return {
      fx_rate_pct: roundTo(fxRatePct, 3),
      rmb_rate_pct: roundTo(rmbRatePct, 3),
      spread_pct: roundTo(spreadPct, 3),
      years: roundTo(years, 2),
      breakeven_cum_depreciation_pct: roundTo(breakevenCumDepPct, 3),
      breakeven_ann_depreciation_pct: roundTo(breakevenAnnDepPct, 3),
      flat_fx_net_cagr_pct: roundTo(flatFxNetCagrPct, 3),
      flat_fx_spread_vs_rmb_pct: roundTo(flatAdvantagePct, 3),
      fx_terminal_per_10k_rmb: roundTo(10000.0 * fxFlatFactor, 2),
      rmb_terminal_per_10k_rmb: roundTo(10000.0 * rmbFactor, 2),
      fx_beats_rmb_at_flat: fxFlatFactor > rmbFactor,
    };
  }

  function parseFieldNum(el, fallback) {
    if (!el) return fallback;
    const v = parseFloat(el.value);
    return Number.isFinite(v) ? v : fallback;
  }

  function fieldUsesWanUnit(el) {
    if (!el) return false;
    if (typeof el.getAttribute === "function" && String(el.getAttribute("data-unit") || "").toLowerCase() === "wan") return true;
    const field = typeof el.closest === "function" ? el.closest(".calc-field") : null;
    if (!field || typeof field.querySelector !== "function") return false;
    const lbl = field.querySelector("label") || field;
    const txt = String(lbl.textContent || "");
    return txt.indexOf("万元") !== -1 || txt.indexOf("（万") !== -1 || txt.indexOf("(万") !== -1;
  }

  function readRmbInput(el, fallbackRmb) {
    const raw = parseFieldNum(el, null);
    if (raw === null) return fallbackRmb;
    return fieldUsesWanUnit(el) ? raw * 10000.0 : raw;
  }

  function isFieldBlank(el) {
    return !!(el && String(el.value == null ? "" : el.value).trim() === "");
  }

  function bindCalcInputs(els, handler) {
    const wrapped = function () { handler(true); };
    els.forEach(function (el) {
      if (!el) return;
      el.addEventListener("input", wrapped);
      if (el.tagName === "SELECT" || el.type === "checkbox") {
        el.addEventListener("change", wrapped);
      }
    });
  }

  function syncCalcHeaderChip(box, tone, text) {
    const chip = box && typeof box.querySelector === "function" ? box.querySelector(".wcalc-head .status-chip") : null;
    if (!chip) return;
    chip.className = "status-chip " + tone;
    chip.textContent = text;
  }

  function initHouseholdCalculators() {
    if (typeof document === "undefined") return;

    // #3 Personal Pension EET Calculator
    document.querySelectorAll('[data-calc="pension-eet"]').forEach(function (box) {
      const bracketEl = box.querySelector("[data-peet-bracket]");
      const contribEl = box.querySelector("[data-peet-contrib]");
      const incomeEl = box.querySelector("[data-peet-income]");
      const yearsEl = box.querySelector("[data-peet-years]");
      const retEl = box.querySelector("[data-peet-ret]");
      const ysaveEl = box.querySelector("[data-peet-ysave]");
      const treasuryEl = box.querySelector("[data-peet-treasury]");
      const outEl = box.querySelector("[data-peet-out]");
      if (!outEl) return;

      function render(fromUserEvent) {
        if (fromUserEvent && (isFieldBlank(contribEl) || isFieldBlank(yearsEl) || isFieldBlank(retEl))) {
          syncCalcHeaderChip(box, "chip-warn", "待补充输入参数");
          outEl.innerHTML = '<div class="calc-warn">请填入年度缴存金额、距退休年数与预期年化回报率后再测算（已暂停按默认值出数）。</div>';
          return;
        }
        const rawContrib = readRmbInput(contribEl, null);
        const rawYears = parseFieldNum(yearsEl, null);
        if ((rawContrib !== null && rawContrib < 0) || (rawYears !== null && rawYears < 0)) {
          syncCalcHeaderChip(box, "chip-warn", "输入参数须为正数");
          outEl.innerHTML = '<div class="calc-warn">年度缴存金额与距退休年数不能为负数，请核对输入。</div>';
          return;
        }
        const res = pensionEetBenefit({
          marginal_tax_pct: parseFieldNum(bracketEl, 20),
          annual_taxable_income_rmb: readRmbInput(incomeEl, null),
          annual_contrib_rmb: readRmbInput(contribEl, 12000),
          years_to_retire: parseFieldNum(yearsEl, 20),
          gross_return_pct: parseFieldNum(retEl, 4.0),
          y_share_fee_saving_pct: parseFieldNum(ysaveEl, 0.0),
        });
        const pureTxt = res.pure_tax_arbitrage_advantage_pct != null ? fmtSignedPct(res.pure_tax_arbitrage_advantage_pct, 2) : "—";
        const totalTxt = res.terminal_wealth_advantage_pct != null ? fmtSignedPct(res.terminal_wealth_advantage_pct, 2) : "—";
        const cagrTxt = res.effective_after_tax_cagr_pct != null ? res.effective_after_tax_cagr_pct.toFixed(2) + "%" : "—";
        const zeroBase = res.years_to_retire === 0 || res.annual_contrib_rmb === 0;
        const basis = res.tax_basis === "single_bracket_scenario"
          ? "假设整笔扣除均适用 " + res.marginal_tax_pct + "% 税档，跨档时请填应纳税所得额。"
          : "已按应纳税所得额分段计算，实际节税占缴费额 " + res.eff_bracket_pct + "%。";
        const showTreasury = Boolean(treasuryEl && treasuryEl.checked);
        let treasuryCompareHtml = "";
        if (showTreasury) {
          if (zeroBase) {
            treasuryCompareHtml =
              '<div class="calc-note" data-peet-treasury-compare="1"><strong>电子储蓄国债入池对比：</strong>请填入正数年度缴存额与锁定期限后测算场外直买（0% 免税）与个人养老金专户（领取 3% 计税）的净到手差额。</div>';
          } else {
            const directTreasuryFv = res.taxable_fv_rmb;
            const pensionTreasuryFv = res.pension_fv_pure_tax_rmb;
            const diffRmb = roundTo(pensionTreasuryFv - directTreasuryFv, 2);
            const diffPrefix = diffRmb > 0 ? "+" : (diffRmb < 0 ? "-" : "");
            const diffAmtStr = diffPrefix + fmtRmbExact(Math.abs(diffRmb));
            const treasuryBetterInPool = diffRmb > 0 && res.eff_bracket_pct > 3.0 + 1e-9;
            treasuryCompareHtml =
              '<div class="' + (treasuryBetterInPool ? "calc-ok" : "calc-warn") + '" data-peet-treasury-compare="1">' +
              '<strong>电子储蓄国债对比（场外直买 0% 免税 vs 个人养老金专户领取 3% 计税）：</strong>' +
              '按同等年净投入 ' + fmtRmbExact(res.net_annual_outlay_rmb) + ' 与同利率测算（国债无基金 Y 份额费差），' +
              '场外直买电子储蓄国债利息免税（0%）期末净到手 <strong>' + fmtRmbExact(directTreasuryFv) + '</strong>，' +
              '纳入个人养老金专户领取时本息按 3% 计税后净到手 <strong>' + fmtRmbExact(pensionTreasuryFv) + '</strong>，' +
              '净到手差额 <strong>' + escCalcHtml(diffAmtStr) + '（' + escCalcHtml(pureTxt) + '）</strong>。' +
              (treasuryBetterInPool
                ? '当前有效抵税率 ' + res.eff_bracket_pct + '% 高于 3% 领取税，首年抵税放大了计息本金，但仍须权衡资金锁至退休（或人社部发〔2025〕39号 6 类法定情形）的流动性成本。'
                : '当前有效抵税率 ' + res.eff_bracket_pct + '% 未高于 3% 领取税，场外直买电子储蓄国债本就 0% 免税且流动性更优，不建议将其纳入个人养老金专户。') +
              '</div>';
          }
        }
        syncCalcHeaderChip(box, zeroBase ? "chip-neutral" : res.recommended ? "chip-ok" : "chip-warn",
          zeroBase ? "待填入正数缴存额与年数" : (showTreasury ? "含储蓄国债对比 · 纯税优 " + pureTxt : "纯税优终值差 " + pureTxt));
        const verdictHtml = zeroBase
          ? '<div class="calc-note">缴存金额或距退休年数为 0，暂无比较基数。</div>'
          : '<div class="' + (res.recommended ? "calc-ok" : "calc-warn") + '">' + basis +
            (res.recommended ? "终值差未计资金锁定成本。" : "节税比例不高于领取税率，0% / 3% 税档无纯税收优势。") +
            '按各年同一收入情景估算，实际领取条件和投资回报另核。</div>';
        outEl.innerHTML =
          '<div class="calc-kpi-row">' +
          '<div class="calc-kpi"><span>年省个税</span><strong>' + fmtRmbExact(res.annual_tax_saved_rmb) + "</strong></div>" +
          '<div class="calc-kpi"><span>纯税优终值差</span><strong>' + escCalcHtml(pureTxt) + "</strong></div>" +
          '<div class="calc-kpi"><span>含 Y 份额综合增厚</span><strong>' + escCalcHtml(totalTxt) + "</strong></div>" +
          '<div class="calc-kpi"><span>税后真实年化</span><strong>' + escCalcHtml(cagrTxt) + "</strong></div>" +
          "</div>" +
          verdictHtml +
          treasuryCompareHtml +
          '<div class="calc-note">等额税后净投入对比（年净掏腰包 ' + fmtRmbExact(res.net_annual_outlay_rmb) +
          "）：普通账户期末 " + fmtRmbExact(res.taxable_fv_rmb) + " vs 养老金账户税后 " + fmtRmbExact(res.pension_fv_rmb) +
          "（纯税优不含费差 " + fmtRmbExact(res.pension_fv_pure_tax_rmb) + "；年度缴费上限 ¥12,000）。</div>";
      }

      bindCalcInputs([bracketEl, incomeEl, contribEl, yearsEl, retEl, ysaveEl, treasuryEl], render);
      render(false);
    });

    // #4 Fund A vs C Share Breakeven Calculator (2026 CSRC Caps, incl. mmf 0.15% cap)
    document.querySelectorAll('[data-calc="fund-ac"]').forEach(function (box) {
      const typeEl = box.querySelector("[data-fac-type]");
      const afrontEl = box.querySelector("[data-fac-afront]");
      const cservEl = box.querySelector("[data-fac-cserv]");
      const daysEl = box.querySelector("[data-fac-days]");
      const amtEl = box.querySelector("[data-fac-amount]");
      const cap1yEl = box.querySelector("[data-fac-cap1y]");
      const direct = box.querySelector("[data-fac-direct]");
      const redemption = box.querySelector("[data-fac-redemption]");
      const aExit = box.querySelector("[data-fac-aexit]");
      const cExit = box.querySelector("[data-fac-cexit]");
      const outEl = box.querySelector("[data-fac-out]");
      if (!outEl) return;

      if (typeEl) typeEl.addEventListener("change", function () {
        const caps = CSRC_2026_SALES_FEE_CAPS[typeEl.value];
        if (!caps) return;
        if (afrontEl) afrontEl.value = caps.a_front_cap_pct.toFixed(2);
        if (cservEl) cservEl.value = caps.c_service_cap_pa_pct.toFixed(2);
        if (aExit) aExit.value = "";
        if (cExit) cExit.value = "";
      });

      function render(fromUserEvent) {
        const isDirect = Boolean(direct && direct.checked);
        if (afrontEl) afrontEl.disabled = isDirect;
        if (cservEl) cservEl.disabled = isDirect;
        if (fromUserEvent && (isFieldBlank(amtEl) || isFieldBlank(daysEl))) {
          syncCalcHeaderChip(box, "chip-warn", "待填入金额与持有天数");
          outEl.innerHTML = '<div class="calc-warn">请填入大于 0 的投入金额与持有天数后再测算（已暂停按默认值出数）。</div>';
          return;
        }
        const rawAmt = readRmbInput(amtEl, null);
        const rawDays = parseFieldNum(daysEl, null);
        if ((rawAmt !== null && rawAmt <= 0) || (rawDays !== null && rawDays <= 0)) {
          syncCalcHeaderChip(box, "chip-warn", "金额与天数须大于 0");
          outEl.innerHTML = '<div class="calc-warn">投入金额与持有天数均须大于 0，请核对输入后再测算。</div>';
          return;
        }
        const res = fundAcBreakeven({
          fund_type: typeEl ? typeEl.value : "equity",
          direct: isDirect,
          a_front_fee_pct: parseFieldNum(afrontEl, null),
          c_service_fee_pa_pct: parseFieldNum(cservEl, null),
          hold_days: rawDays !== null ? rawDays : 365,
          amount_rmb: rawAmt !== null ? rawAmt : 100000,
          redemption_rmb: readRmbInput(redemption, null),
          a_redemp_fee_pct: parseFieldNum(aExit, null),
          c_redemp_fee_pct: parseFieldNum(cExit, null),
          cap_c_service_at_1yr: cap1yEl ? Boolean(cap1yEl.checked) : true,
        });
        const pending = res.redemption_pending;
        const invalid = res.exceeds_2026_csrc_cap;
        const winner = pending ? "请补充两类合同赎回费率" : invalid ? "费率超过新规上限，请核合同" :
          res.cheaper_share === "tie" ? "两类费用相同" : res.cheaper_share + " 类少付约 " + fmtRmbExact(res.saving_rmb);
        const caution = invalid || pending || res.redemption_floor_pct > 0;
        syncCalcHeaderChip(box, caution ? "chip-warn" : "chip-neutral", winner);
        const floor = res.redemption_floor_pct === null ? "按合同另定赎回费" :
          "赎回费下限 " + res.redemption_floor_pct + "%，约 " + fmtRmbExact(res.short_term_penalty_rmb);
        const duration = pending || invalid ? "待核" :
          res.a_never_breaks_even_under_1yr_cap ? "本情景下 A 永不反超" :
          res.breakeven_days === null ? "无交点" : res.breakeven_days.toFixed(1) + " 天";
        const scope = pending ? "已知费用" : "估算费用";
        outEl.innerHTML = '<div class="calc-kpi-row">' +
          '<div class="calc-kpi"><span>A 类' + scope + '</span><strong>' + fmtRmbExact(res.a_fee_rmb) + '</strong></div>' +
          '<div class="calc-kpi"><span>C 类' + scope + '</span><strong>' + fmtRmbExact(res.c_fee_rmb) + '</strong></div></div>' +
          '<div class="' + (caution ? "calc-warn" : "calc-ok") + '">' + winner + "。" + floor + "。" +
          (pending ? "费用只列已知项目，未计齐赎回费。" : "假设两类赎回金额相同，未填费率按适用下限估算。") + '</div>' +
          '<div class="calc-note">按当前费率不变估算打平天数，跨赎回费档应重算。' + duration +
          (res.cap_c_service_at_1yr ? "。" : "。未启用一年封顶，仅作对照。") + '</div>';
      }
      bindCalcInputs([typeEl, afrontEl, cservEl, daysEl, amtEl, cap1yEl, direct, redemption, aExit, cExit], render);
      render(false);
    });

    // #5 Mortgage Prepayment Hurdle & First-Home "Keep Small Tail" Calculator
    document.querySelectorAll('[data-calc="mortgage-tail"]').forEach(function (box) {
      const rateEl = box.querySelector("[data-mt-rate]");
      const principalEl = box.querySelector("[data-mt-principal]");
      const bracketEl = box.querySelector("[data-mt-bracket]");
      const firstHomeEl = box.querySelector("[data-mt-firsthome]");
      const yieldEl = box.querySelector("[data-mt-yield]");
      const [term, months, share, income, partial, penalty] = ["term", "months", "share", "income", "partial", "penalty"]
        .map(key => box.querySelector("[data-mt-" + key + "]"));
      const outEl = box.querySelector("[data-mt-out]");
      if (!outEl) return;

      function render(fromUserEvent) {
        if (fromUserEvent && (isFieldBlank(rateEl) || isFieldBlank(principalEl))) {
          syncCalcHeaderChip(box, "chip-warn", "待补充房贷参数");
          outEl.innerHTML = '<div class="calc-warn">请填入房贷利率与剩余本金后再测算（已暂停按默认值出数）。</div>';
          return;
        }
        const defaultYield = parseFloat(box.getAttribute("data-default-yield"));
        const rawRate = parseFieldNum(rateEl, null);
        const rawTerm = parseFieldNum(term, null);
        const principalInput = readRmbInput(principalEl, 800000);
        if (principalInput < 0 || (rawRate !== null && rawRate < 0) || (rawTerm !== null && rawTerm <= 0)) {
          syncCalcHeaderChip(box, "chip-warn", "输入参数无效");
          outEl.innerHTML = '<div class="calc-warn">剩余本金与房贷利率不能为负、剩余期数须大于 0，请核对输入。</div>';
          return;
        }
        const zeroPrincipal = principalInput === 0;
        const res = mortgagePrepayHurdle({
          mortgage_rate_pct: parseFieldNum(rateEl, 3.05),
          remaining_principal_rmb: principalInput,
          remaining_months: parseFieldNum(term, 240),
          deductible_months: parseFieldNum(months, 12),
          deduction_share_pct: parseFieldNum(share, 100),
          annual_taxable_income_rmb: readRmbInput(income, null),
          partial_prepayment_rmb: readRmbInput(partial, 100000),
          penalty_pct: parseFieldNum(penalty, 0),
          marginal_tax_pct: parseFieldNum(bracketEl, 20),
          claim_first_mortgage_deduction: firstHomeEl ? Boolean(firstHomeEl.checked) : true,
          candidate_after_tax_yield_pct: parseFieldNum(yieldEl, Number.isFinite(defaultYield) ? defaultYield : 1.70),
        });
        syncCalcHeaderChip(box, "chip-neutral", zeroPrincipal ? "剩余本金为 0" : "与维持原计划比较");
        if (zeroPrincipal) {
          outEl.innerHTML = '<div class="calc-note">当前剩余本金为 0 元，无需测算。</div>';
          return;
        }
        outEl.innerHTML = '<div class="calc-kpi-row">' +
          '<div class="calc-kpi"><span>部分偿还节省现值</span><strong>' + fmtRmbExact(res.partial_saving_pv_rmb) + '</strong></div>' +
          '<div class="calc-kpi"><span>全部结清节省现值</span><strong>' + fmtRmbExact(res.full_saving_pv_rmb) + '</strong></div>' +
          '<div class="calc-kpi"><span>结清减少的节税现值</span><strong>' + fmtRmbExact(res.lost_tax_pv_rmb) + '</strong></div></div>' +
          '<div class="calc-note">正数表示节省，负数表示成本增加。部分偿还假设扣除不变。' +
          (res.partial_saving_pv_rmb === null ? "部分还款额须大于零且小于本金。" : "") +
          "按剩余 " + res.deductible_months + " 个可扣月估算。" +
          (readRmbInput(income, null) === null ? "假设整笔扣除同档，跨档时请填年应纳税所得额。" : "按同一年收入逐档估算。") +
          '按连续12个月为一组、组末计税，未模拟跨自然年时点。</div>' +
          '<div class="calc-note">首年静态参考，名义利率 ' + res.mortgage_hurdle_pct.toFixed(2) +
          "%，扣除预计节税 " + fmtRmbExact(res.annual_iit_tax_saving_rmb) + " 后按余额不变折算 " +
          res.effective_mortgage_hurdle_pct.toFixed(2) + "%，不能据此确定尾款。</div>";
      }
      bindCalcInputs([rateEl, principalEl, bracketEl, firstHomeEl, yieldEl, term, months, share, income, partial, penalty], render);
      render(false);
    });

    // #6 Savings Insurance True Compound IRR Calculator
    document.querySelectorAll('[data-calc="insurance-irr"]').forEach(function (box) {
      const annualEl = box.querySelector("[data-ins-annual]");
      const payEl = box.querySelector("[data-ins-payyears]");
      const holdEl = box.querySelector("[data-ins-holdyears]");
      const surrEl = box.querySelector("[data-ins-surrender]");
      const realEl = box.querySelector("[data-ins-realize]");
      const guarEl = box.querySelector("[data-ins-guaranteed]");
      const outEl = box.querySelector("[data-ins-out]");
      if (!outEl) return;

      function render(fromUserEvent) {
        if (fromUserEvent && (isFieldBlank(annualEl) || isFieldBlank(payEl) || isFieldBlank(holdEl) || isFieldBlank(surrEl))) {
          syncCalcHeaderChip(box, "chip-warn", "待填入保单参数");
          outEl.innerHTML = '<div class="calc-warn">请完整填入年交保费、缴费年数、持有年数与退保现价后再测算（已暂停按默认值出数）。</div>';
          return;
        }
        const rawAnnual = readRmbInput(annualEl, null);
        const rawPay = parseFieldNum(payEl, null);
        const rawHold = parseFieldNum(holdEl, null);
        const rawSurr = readRmbInput(surrEl, null);
        if (
          (rawAnnual !== null && rawAnnual <= 0) ||
          (rawPay !== null && rawPay <= 0) ||
          (rawHold !== null && rawHold <= 0) ||
          (rawSurr !== null && rawSurr < 0)
        ) {
          syncCalcHeaderChip(box, "chip-danger", "输入参数无效");
          outEl.innerHTML = '<div class="calc-warn">年交保费、缴费年数与持有年数均须大于 0，退保现价不能为负（已拦截无效输入，避免虚高假收益）。</div>';
          return;
        }
        const res = insuranceIrr({
          annual_premium_rmb: rawAnnual !== null ? rawAnnual : 50000,
          pay_years: rawPay !== null ? rawPay : 5,
          hold_years: rawHold !== null ? rawHold : 20,
          surrender_value_rmb: rawSurr !== null ? rawSurr : 360000,
          realize_pct: parseFieldNum(realEl, 100),
          guaranteed_surrender_rmb: guarEl && guarEl.value !== "" ? readRmbInput(guarEl, null) : null,
        });
        if (res.status === "invalid_input") {
          syncCalcHeaderChip(box, "chip-danger", "输入参数无效");
          outEl.innerHTML = '<div class="calc-warn">' + escCalcHtml(res.error_zh || res.error || "请核对保费、缴费期与持有年数。") + "</div>";
          return;
        }
        const pct = value => value === null ? "待核" : value.toFixed(2) + "%";
        const earlyNoteHtml = res.early_surrender_note_zh
          ? '<div class="calc-warn" data-ins-early-note="1">⚠️ ' + escCalcHtml(res.early_surrender_note_zh) + '</div>'
          : "";
        const missing = res.status === "missing_guarantee";
        const invalid = res.status === "invalid_guarantee";
        if (missing || invalid) {
          const note = missing ? "压测须填写合同保证现价" : "保证现价须在零和演示现价之间";
          syncCalcHeaderChip(box, "chip-warn", note);
          outEl.innerHTML = '<div class="calc-kpi-row"><div class="calc-warn">' + note +
            '。演示 IRR ' + pct(res.illustrated_irr_pct) + '，不能据此推断保证收益。请查同年现金价值表。</div></div>' +
            earlyNoteHtml;
          return;
        }
        const irrTxt = pct(res.true_irr_pct);
        const note = res.guaranteed_floor_rmb === null ? "只显示演示情景，合同保证现价待核。" :
          "合同保证现价 " + fmtRmbExact(res.guaranteed_floor_rmb) + "，只对超出部分按 " + res.realize_pct + "% 折算。";
        syncCalcHeaderChip(box, res.principal_loss || res.true_irr_pct === null ? "chip-warn" : "chip-neutral",
          (res.principal_loss ? "退保亏损 · " : "情景 ") + "IRR " + irrTxt);
        outEl.innerHTML = '<div class="calc-kpi-row">' +
          '<div class="calc-kpi"><span>情景年化 IRR</span><strong>' + irrTxt + '</strong></div>' +
          '<div class="calc-kpi"><span>累计实缴</span><strong>' + fmtRmbExact(res.total_paid_rmb) + '</strong></div>' +
          '<div class="calc-kpi"><span>退保现价</span><strong>' + fmtRmbExact(res.effective_surrender_rmb) + '</strong></div>' +
          '<div class="calc-kpi"><span>净损益</span><strong>' + fmtRmbExact(res.net_profit_rmb) + '</strong></div></div>' +
          earlyNoteHtml +
          '<div class="calc-note">演示 IRR ' + pct(res.illustrated_irr_pct) + '，保证现价对应 IRR ' +
          pct(res.guaranteed_irr_pct) + '。' + note + (res.true_irr_pct === null ? "无有效收益率解。" : "") + '</div>';
      }

      bindCalcInputs([annualEl, payEl, holdEl, surrEl, realEl, guarEl], render);
      render(false);
    });

    // #7 (Bonus) Foreign Currency Deposit vs RMB Deposit Breakeven FX Depreciation
    document.querySelectorAll('[data-calc="fx-deposit"]').forEach(function (box) {
      const fxRateEl = box.querySelector("[data-fxd-fxrate]");
      const rmbRateEl = box.querySelector("[data-fxd-rmbrate]");
      const spreadEl = box.querySelector("[data-fxd-spread]");
      const yearsEl = box.querySelector("[data-fxd-years]");
      const compoundEl = box.querySelector("[data-fxd-compound]");
      const outEl = box.querySelector("[data-fxd-out]");
      if (!outEl) return;

      function render(fromUserEvent) {
        if (fromUserEvent && (isFieldBlank(fxRateEl) || isFieldBlank(rmbRateEl) || isFieldBlank(spreadEl) || isFieldBlank(yearsEl))) {
          syncCalcHeaderChip(box, "chip-warn", "待补充利率与存期");
          outEl.innerHTML = '<div class="calc-warn">请填入外币利率、人民币利率、汇兑点差与存期后再测算（已暂停按默认值出数）。</div>';
          return;
        }
        const rawYears = parseFieldNum(yearsEl, null);
        const rawSpread = parseFieldNum(spreadEl, null);
        if ((rawYears !== null && rawYears <= 0) || (rawSpread !== null && rawSpread < 0)) {
          syncCalcHeaderChip(box, "chip-warn", "存期须大于 0");
          outEl.innerHTML = '<div class="calc-warn">存期须大于 0 年且往返汇兑点差不能为负，请核对输入。</div>';
          return;
        }
        const res = fxDepositBreakeven({
          fx_rate_pct: parseFieldNum(fxRateEl, 4.20),
          rmb_rate_pct: parseFieldNum(rmbRateEl, 1.65),
          spread_pct: parseFieldNum(spreadEl, 0.40),
          years: parseFieldNum(yearsEl, 1.0),
          compound: Boolean(compoundEl && compoundEl.checked),
        });
        syncCalcHeaderChip(
          box,
          res.breakeven_cum_depreciation_pct <= 0 ? "chip-danger" : (res.breakeven_cum_depreciation_pct < 1.5 ? "chip-warn" : "chip-ok"),
          res.breakeven_cum_depreciation_pct <= 0
            ? "点差倒挂 · 需升值 " + Math.abs(res.breakeven_cum_depreciation_pct).toFixed(2) + "%"
            : "汇率安全垫 " + res.breakeven_cum_depreciation_pct.toFixed(2) + "%"
        );
        let verdictHtml;
        if (res.breakeven_cum_depreciation_pct === 0) {
          syncCalcHeaderChip(box, "chip-neutral", "汇率不变时打平");
          verdictHtml = '<div class="calc-note">按输入精度，汇率不变时两者到期金额基本相同。</div>';
        } else if (res.breakeven_cum_depreciation_pct < 0) {
          verdictHtml = '<div class="calc-warn"><strong>汇率不变时外币定存落后。</strong>即便外币汇率纹丝不动，' +
            "扣完 " + res.spread_pct.toFixed(2) + "% 往返汇兑点差后年化仅 " + res.flat_fx_net_cagr_pct.toFixed(2) +
            "%（低于人民币定存的等效年化），外币需升值 " +
            Math.abs(res.breakeven_cum_depreciation_pct).toFixed(2) + "% 才能打平！</div>";
        } else if (res.breakeven_cum_depreciation_pct < 1.5) {
          verdictHtml = '<div class="calc-warn"><strong>🟡 汇率安全垫偏薄（仅 ' +
            res.breakeven_cum_depreciation_pct.toFixed(2) + "%）：</strong>外币只需在 " + res.years +
            " 年内对人民币贬值超过 " + res.breakeven_cum_depreciation_pct.toFixed(2) +
            "% 就会跑输人民币定存，仍须核对实际换汇成本。</div>";
        } else {
          verdictHtml = '<div class="calc-ok"><strong>✅ 汇率贬值容忍安全垫 ' +
            res.breakeven_cum_depreciation_pct.toFixed(2) + "%（年均 " + res.breakeven_ann_depreciation_pct.toFixed(2) +
            "%/年）：</strong>若到期外币对人民币跌幅小于该阈值，则跑赢人民币定存；汇率走平时每 ¥10,000 多赚 " +
            fmtRmbExact(res.fx_terminal_per_10k_rmb - res.rmb_terminal_per_10k_rmb) + "。</div>";
        }
        outEl.innerHTML =
          '<div class="calc-kpi-row">' +
          '<div class="calc-kpi"><span>累计贬值盈亏线</span><strong>' + res.breakeven_cum_depreciation_pct.toFixed(2) + "%</strong></div>" +
          '<div class="calc-kpi"><span>年均贬值盈亏线</span><strong>' + res.breakeven_ann_depreciation_pct.toFixed(2) + "%/年</strong></div>" +
          '<div class="calc-kpi"><span>走平扣点差年化</span><strong>' + res.flat_fx_net_cagr_pct.toFixed(2) + "%</strong></div>" +
          '<div class="calc-kpi"><span>¥1万走平差额</span><strong>' + (res.fx_terminal_per_10k_rmb >= res.rmb_terminal_per_10k_rmb ? "+" : "-") +
            fmtRmbExact(Math.abs(res.fx_terminal_per_10k_rmb - res.rmb_terminal_per_10k_rmb)) + "</strong></div>" +
          "</div>" +
          verdictHtml +
          '<div class="calc-note">按所选计息方式与往返汇兑点差（' + res.spread_pct.toFixed(2) +
          "%）核算；境内个人年度便利化购结汇额度为等值 5 万美元，汇率波动属双向风险。</div>";
      }

      bindCalcInputs([fxRateEl, rmbRateEl, spreadEl, yearsEl, compoundEl], render);
      render(false);
    });
  }

  function showPwaUpdateToast() {
    if (typeof document === "undefined" || typeof document.getElementById !== "function") return;
    let toast = document.getElementById("pwa-update-toast");
    if (!toast && typeof document.createElement === "function") {
      toast = document.createElement("div");
      toast.id = "pwa-update-toast";
      toast.className = "pwa-update-toast no-print";
      toast.setAttribute("role", "status");
      toast.setAttribute("aria-live", "polite");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pwa-toast-action";
      btn.id = "pwa-toast-reload";
      btn.textContent = "已加载最新期研报，点击刷新查看";
      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.className = "pwa-toast-close";
      closeBtn.id = "pwa-toast-dismiss";
      closeBtn.setAttribute("aria-label", "暂不刷新");
      closeBtn.textContent = "✕";
      toast.appendChild(btn);
      toast.appendChild(closeBtn);
      if (document.body) document.body.appendChild(toast);
    }
    if (!toast) return;
    if (!toast.dataset.bound) {
      toast.dataset.bound = "1";
      const reloadBtn = toast.querySelector("#pwa-toast-reload");
      const dismissBtn = toast.querySelector("#pwa-toast-dismiss");
      if (reloadBtn) {
        reloadBtn.addEventListener("click", function () {
          if (typeof window !== "undefined" && window.location) {
            window.location.reload();
          }
        });
      }
      if (dismissBtn) {
        dismissBtn.addEventListener("click", function () {
          toast.hidden = true;
        });
      }
    }
    toast.hidden = false;
  }

  function initPwaOfflineBanner() {
    if (
      typeof window === "undefined" ||
      typeof document === "undefined" ||
      typeof navigator === "undefined" ||
      typeof document.getElementById !== "function"
    ) {
      return;
    }
    const syncBanner = function () {
      const banner = document.getElementById("pwa-offline-banner");
      if (!banner) return;
      const swOfflineAside =
        typeof document.querySelector === "function"
          ? document.querySelector('body > aside[role="status"]') || document.querySelector('aside[role="status"]')
          : null;
      const isOffline = navigator.onLine === false;
      if (isOffline) {
        if (swOfflineAside && !swOfflineAside.hidden) {
          banner.hidden = true;
          return;
        }
        const txtEl = document.getElementById("pwa-offline-text");
        const ed =
          (document.body && typeof document.body.getAttribute === "function" && document.body.getAttribute("data-edition-id")) ||
          (typeof banner.getAttribute === "function" && banner.getAttribute("data-cached-edition")) ||
          "最近缓存期";
        if (txtEl) {
          txtEl.textContent = "当前处于离线模式 · 展示缓存期号 " + ed + "，恢复联网后请刷新核对最新数据。";
        }
        banner.hidden = false;
      } else {
        banner.hidden = true;
      }
    };
    syncBanner();
    if (typeof window.addEventListener === "function") {
      window.addEventListener("online", syncBanner);
      window.addEventListener("offline", syncBanner);
    }
  }

  function registerPwaServiceWorker() {
    initPwaOfflineBanner();
    if (typeof window === "undefined" || typeof navigator === "undefined" || !("serviceWorker" in navigator)) {
      return;
    }
    const loc = window.location;
    if (!loc) return;
    const isSecure =
      loc.protocol === "https:" ||
      loc.hostname === "localhost" ||
      loc.hostname === "127.0.0.1" ||
      loc.hostname === "[::1]";
    if (!isSecure) return;
    const hadController = Boolean(navigator.serviceWorker.controller);
    if (typeof navigator.serviceWorker.addEventListener === "function") {
      navigator.serviceWorker.addEventListener("message", function (event) {
        const data = event && event.data;
        if (data && data.type === "GIR_SW_UPDATED" && hadController) {
          showPwaUpdateToast();
        }
      });
    }
    const manifestLink = document.querySelector('link[rel="manifest"]');
    let swUrl = "sw.js";
    let scopeUrl = "./";
    if (manifestLink && manifestLink.getAttribute("href")) {
      try {
        const resolvedManifest = new URL(manifestLink.getAttribute("href"), loc.href);
        swUrl = new URL("sw.js", resolvedManifest).href;
        scopeUrl = new URL("./", resolvedManifest).href;
      } catch (_) {
        const bp = (document.body && document.body.getAttribute("data-base-prefix")) || "";
        swUrl = bp + "sw.js";
        scopeUrl = bp || "./";
      }
    } else {
      const bp = (document.body && document.body.getAttribute("data-base-prefix")) || "";
      swUrl = bp + "sw.js";
      scopeUrl = bp || "./";
    }
    const doRegister = function () {
      navigator.serviceWorker.register(swUrl, { scope: scopeUrl }).catch(function () {});
    };
    if (document.readyState === "complete") {
      doRegister();
    } else {
      window.addEventListener("load", doRegister, { once: true });
    }
  }

  const GIR_WALLET_PROFILES = {
    conservative: { label: "保守稳健", liquid: 25, stable: 50, equity: 18, multi: 7, goldSlot: 5 },
    balanced: { label: "均衡成长", liquid: 20, stable: 40, equity: 30, multi: 10, goldSlot: 8 },
    aggressive: { label: "积极进取", liquid: 15, stable: 28, equity: 42, multi: 15, goldSlot: 10 },
  };

  const PERSONAL_PENSION_EARLY_TRIGGERS = [
    {
      id: "statutory_retirement",
      title_zh: "达到领取基本养老金年龄（法定退休）",
      statutory_condition_zh: "参加人达到法定领取基本养老金年龄后，可按月、分次或一次性领取个人养老金。",
      is_early_before_retirement: false,
      tax_rule_zh: "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
      id: "complete_loss_of_work_capacity",
      title_zh: "完全丧失劳动能力",
      statutory_condition_zh: "经法定劳动能力鉴定机构鉴定为完全丧失劳动能力，可申请提前领取。",
      is_early_before_retirement: true,
      tax_rule_zh: "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
      id: "emigration_abroad",
      title_zh: "出国（境）定居",
      statutory_condition_zh: "参加人取得出国（境）定居资格并按规定办理核验，可申请提前领取。",
      is_early_before_retirement: true,
      tax_rule_zh: "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
      id: "major_medical_expense",
      title_zh: "大病/大额自付医药费（人社部发〔2024〕87号新增）",
      statutory_condition_zh: "申请之日前 12 个月内，本人（或配偶、未成年子女）医保目录范围内自付医药费累计超过本省上一年度居民人均可支配收入。",
      is_early_before_retirement: true,
      tax_rule_zh: "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
      id: "long_term_unemployment",
      title_zh: "长期失业领取失业金满 12 个月（人社部发〔2024〕87号新增）",
      statutory_condition_zh: "申请之日前 2 年内领取失业保险金累计达到 12 个月，可申请提前领取。",
      is_early_before_retirement: true,
      tax_rule_zh: "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
    {
      id: "minimum_living_allowance",
      title_zh: "正在领取城乡最低生活保障金（人社部发〔2024〕87号新增）",
      statutory_condition_zh: "参加人正在领取城乡最低生活保障金，经核验可申请提前领取。",
      is_early_before_retirement: true,
      tax_rule_zh: "领取时单独按 3% 计征个人所得税，不并入综合所得。",
    },
  ];

  const REVERSE_REPO_STATUTORY_COMMISSION_PCT = { 1: 0.001, 2: 0.002, 3: 0.003, 4: 0.004, 7: 0.005, 14: 0.010, 28: 0.020 };
  const NFRA_374_DIVIDEND_SCENARIOS = [
    [0.0, "0% 极端压力（纯保证利益底线）"],
    [50.0, "50% 严峻下行（分红折半）"],
    [70.0, "70% 审慎基准（低利率常态压测）"],
    [100.0, "100% 计划书演示（上限参考，非保证）"],
  ];

  function allocateLargestRemainder(totalYuan, exactTargets) {
    const pool = Math.trunc(Number(totalYuan));
    if (!Number.isFinite(pool) || pool < 0) throw new Error("totalYuan must be >= 0");
    if (!Array.isArray(exactTargets) || exactTargets.length === 0) return {};
    const keys = exactTargets.map(function (it) { return Array.isArray(it) ? String(it[0]) : String(it.key); });
    const raw = exactTargets.map(function (it) { return Math.max(0, Number(Array.isArray(it) ? it[1] : it.exact) || 0); });
    const out = {};
    if (pool === 0) {
      keys.forEach(function (k) { out[k] = 0; });
      return out;
    }
    const sumRaw = raw.reduce(function (a, b) { return a + b; }, 0);
    if (sumRaw <= 0) {
      keys.forEach(function (k, idx) { out[k] = idx === 0 ? pool : 0; });
      return out;
    }
    const scaled = Math.abs(sumRaw - pool) > 1e-12 ? raw.map(function (v) { return v * pool / sumRaw; }) : raw.slice();
    const bases = scaled.map(function (x) { return Math.floor(x); });
    const rems = scaled.map(function (x, idx) { return Math.round((x - bases[idx]) * 1e12) / 1e12; });
    const leftover = pool - bases.reduce(function (a, b) { return a + b; }, 0);
    const order = keys.map(function (_, idx) { return idx; }).sort(function (a, b) {
      if (rems[b] !== rems[a]) return rems[b] - rems[a];
      return a - b;
    });
    for (let k = 0; k < leftover && k < order.length; k += 1) {
      bases[order[k]] += 1;
    }
    keys.forEach(function (k, idx) { out[k] = bases[idx]; });
    return out;
  }

  function toBpExact(pct) {
    if (pct < 0.01) return 0;
    const parts = String(pct).split(".");
    return Number(parts[0]) * 100 + Number(((parts[1] || "") + "00").slice(0, 2));
  }

  function walletFiveBucketPlan(opts) {
    const cfg = opts || {};
    const totalWan = Number(cfg.total_wan == null ? 10.0 : cfg.total_wan);
    const profileKey = String(cfg.profile || "balanced");
    const heldGold = Number(cfg.held_gold_rmb == null ? 0 : cfg.held_gold_rmb);
    const existingRisk = Number(cfg.existing_risk_rmb == null ? 0 : cfg.existing_risk_rmb);
    const pendingRisk = Number(cfg.pending_risk_rmb == null ? 0 : cfg.pending_risk_rmb);
    const emergencyMonths = Number(cfg.emergency_months == null ? 0 : cfg.emergency_months);
    const monthlyExpense = Number(cfg.monthly_expense_rmb == null ? 0 : cfg.monthly_expense_rmb);
    const wCfg = cfg.w_cfg || {};
    const expired = Boolean(cfg.expired);

    if (!Number.isFinite(totalWan) || totalWan < 0.1 || totalWan > 10000 ||
        Math.round(totalWan * 10000) / 10000 !== totalWan) {
      return { error: "可投资总额须在 0.1 至 10000 万元之间，最小单位为 1 元。" };
    }
    const total = Math.round(totalWan * 10000);
    if (!Number.isFinite(heldGold) || heldGold < 0 || heldGold > total) {
      return { error: "请填写已有黄金市值（0 至 " + fmtRmbExact(total) + "）。金额待核，黄金新增为 0 元。" };
    }
    if (!Number.isFinite(existingRisk) || existingRisk < 0 || !Number.isFinite(pendingRisk) || pendingRisk < 0) {
      return { error: "请核实股票、转债和挂单金额。所有已有持仓向上取整后不能超过总资产。" };
    }
    if (!Number.isFinite(emergencyMonths) || emergencyMonths < 0 || !Number.isFinite(monthlyExpense) || monthlyExpense < 0) {
      return { error: "请填写有效的应急储备月数与月刚性支出金额。" };
    }
    const heldGoldAmt = Math.ceil(heldGold);
    const riskHeldAmt = Math.ceil(existingRisk + pendingRisk);
    if (riskHeldAmt + heldGoldAmt > total) {
      return { error: "请核实股票、转债和挂单金额。所有已有持仓向上取整后不能超过总资产。" };
    }
    const totalCash = total - heldGoldAmt - riskHeldAmt;
    const clampedEmMonths = (emergencyMonths > 0 && monthlyExpense > 0)
      ? Math.max(6, Math.min(12, Math.round(emergencyMonths)))
      : 0;
    const emergencyTarget = clampedEmMonths > 0 ? Math.ceil(monthlyExpense * clampedEmMonths) : 0;
    const emergencyLocked = emergencyTarget > 0 && totalCash < emergencyTarget;
    const emergencyShortfallAmt = emergencyLocked ? Math.max(0, emergencyTarget - totalCash) : 0;

    const prof = GIR_WALLET_PROFILES[profileKey] || GIR_WALLET_PROFILES.balanced;
    const codes = Array.isArray(wCfg.gold_codes) ? wCfg.gold_codes : [];
    const right = wCfg.gold_new_buy_allowed === true && Number.isFinite(wCfg.track_b_pct) &&
      wCfg.track_b_pct > 0 && wCfg.track_b_pct <= 8 ? wCfg.track_b_pct : 0;
    const left = right ? wCfg.track_a_pct : (wCfg.gold_left_ok === true ? wCfg.gold_left_cap_pct : 0);
    const leftCap = codes.length && Number.isFinite(left) && left > 0 && left <= 7 ? left : 0;
    const goldAllowed = !expired && right > 0;
    const goldLeftOk = !expired && !goldAllowed && leftCap > 0;
    const eqCap = typeof wCfg.eq_cap_pct === "number" && Number.isFinite(wCfg.eq_cap_pct)
      ? Math.max(0, Math.min(100, wCfg.eq_cap_pct))
      : 0;
    const budgets = [wCfg.a_left_budget_pct, wCfg.a_right_budget_pct];
    const complete = budgets.every(function (x) { return typeof x === "number" && Number.isFinite(x) && x >= 0 && x <= 100; });
    const eqTarget = complete ? Math.min(prof.equity, eqCap, budgets[0] + budgets[1]) : 0;
    let multiTarget = prof.multi;
    if (eqCap < prof.equity) {
      multiTarget = eqCap === 0
        ? Math.min(prof.multi, 5)
        : Math.min(prof.multi, Math.max(5, Math.round(prof.multi * (eqCap / prof.equity))));
    }
    const editionBp = Math.min(prof.goldSlot * 100, toBpExact(leftCap) + toBpExact(right));
    const editionGoldLimit = Math.floor(total * editionBp / 10000);
    const editionGoldNew = Math.max(0, Math.min(editionGoldLimit, total - riskHeldAmt) - heldGoldAmt);
    const goldBp = expired ? 0 : editionBp;
    const goldLimit = Math.floor(total * goldBp / 10000);
    const jointCap = Math.floor(total * toBpExact(eqCap) / 10000);

    let goldNewAmt = 0, goldAmt = heldGoldAmt, eqAmt = 0, multiAmt = 0, liqAmt = 0, stabAmt = 0;
    if (emergencyLocked) {
      liqAmt = totalCash;
      stabAmt = 0;
    } else {
      const deployableCash = totalCash - emergencyTarget;
      goldNewAmt = Math.max(0, Math.min(goldLimit - heldGoldAmt, deployableCash));
      goldAmt = heldGoldAmt + goldNewAmt;
      const scale = (total - goldAmt) / (total - goldLimit);
      const fromEq = goldAllowed ? Math.min(eqTarget, Math.floor(goldBp / 200)) : 0;
      const deployableAfterGold = deployableCash - goldNewAmt;
      const room = Math.max(0, Math.min(jointCap - riskHeldAmt, deployableAfterGold));
      const eqBp = Math.max(0, toBpExact(eqTarget) - toBpExact(fromEq));
      eqAmt = Math.min(room, Math.max(0, Math.floor(total * eqBp / 10000 * scale) - riskHeldAmt));
      multiAmt = Math.min(room - eqAmt, Math.round(total * multiTarget / 100 * scale));
      const free = total - riskHeldAmt - eqAmt - multiAmt - goldAmt;
      const liqExact = Math.min(free, Math.max(emergencyTarget, total * prof.liquid / 100 * scale));
      const stabExact = Math.max(0, free - liqExact);
      const split = allocateLargestRemainder(free, [["stab", stabExact], ["liq", liqExact]]);
      liqAmt = split.liq;
      stabAmt = split.stab;
    }
    const pct = function (amt) { return Number((amt * 100 / total).toFixed(2)); };
    const singleStockCap = Math.min(Math.floor(total * 8 / 100), Math.floor(eqAmt / 4));
    const depositCd5yTotal = Math.ceil(stabAmt * (100 + 1.8 * 5) / 100);
    return {
      total: total,
      profile: profileKey,
      totalCash: totalCash,
      emergencyMonths: clampedEmMonths,
      emergencyTarget: emergencyTarget,
      emergencyLocked: emergencyLocked,
      emergencyShortfallAmt: emergencyShortfallAmt,
      goldAllowed: goldAllowed,
      goldLeftOk: goldLeftOk,
      expired: expired,
      editionGoldNew: editionGoldNew,
      goldCapPct: goldBp / 100,
      goldLimit: goldLimit,
      heldGoldAmt: heldGoldAmt,
      goldNewAmt: goldNewAmt,
      goldAmt: goldAmt,
      riskHeldAmt: riskHeldAmt,
      jointCap: jointCap,
      liqAmt: liqAmt,
      stabAmt: stabAmt,
      eqAmt: eqAmt,
      multiAmt: multiAmt,
      liqPct: pct(liqAmt),
      stabPct: pct(stabAmt),
      eqPct: pct(eqAmt),
      multiPct: pct(multiAmt),
      goldPct: pct(goldAmt),
      singleStockCap: singleStockCap,
      depositCdAmt: stabAmt,
      depositCd5yTotal: depositCd5yTotal,
      needsBankSplit: (depositCd5yTotal > 500000) || (stabAmt > 450000),
      conservedSum: liqAmt + stabAmt + eqAmt + multiAmt + riskHeldAmt + goldAmt,
    };
  }

  function simulateCrsAnnualLossAsymmetry(opts) {
    const cfg = opts || {};
    const rets = Array.isArray(cfg.annual_returns_pct) ? cfg.annual_returns_pct.map(Number) : [];
    const principal = finiteOr(cfg.principal_rmb, 500000);
    const taxR = finiteOr(cfg.cgt_rate, 0.20);
    if (!rets.length || rets.some(function (r) { return !Number.isFinite(r) || r <= -100; })) {
      throw new Error("Invalid annual_returns_pct");
    }
    const yrs = rets.length;
    let preTax = principal;
    let crsVal = principal;
    let crsTax = 0;
    let expiredLosses = 0;
    const schedule = [];
    for (let i = 0; i < yrs; i += 1) {
      const rPct = rets[i];
      const r = rPct / 100;
      preTax *= (1 + r);
      const startV = crsVal;
      const pnl = startV * r;
      const paid = pnl > 0 ? pnl * taxR : 0;
      const expL = pnl <= 0 ? Math.abs(pnl) : 0;
      const endV = Math.max(0, startV + pnl - paid);
      crsTax += paid;
      expiredLosses += expL;
      crsVal = endV;
      schedule.push({
        year: i + 1,
        return_pct: roundTo(rPct, 4),
        start_rmb: roundTo(startV, 2),
        pnl_rmb: roundTo(pnl, 2),
        tax_paid_rmb: roundTo(paid, 2),
        expired_loss_rmb: roundTo(expL, 2),
        end_rmb: roundTo(endV, 2),
      });
    }
    const preTaxGain = preTax - principal;
    const symTax = Math.max(0, preTaxGain) * taxR;
    const symTerm = preTax - symTax;
    const cagr = function (term) { return term <= 0 ? -100 : (Math.pow(term / principal, 1 / yrs) - 1) * 100; };
    const preCagr = cagr(preTax), symCagr = cagr(symTerm), crsCagr = cagr(crsVal);
    return {
      principal_rmb: roundTo(principal, 2),
      years: yrs,
      cgt_rate_pct: roundTo(taxR * 100, 2),
      pre_tax_terminal_rmb: roundTo(preTax, 2),
      pre_tax_net_gain_rmb: roundTo(preTaxGain, 2),
      pre_tax_cagr_pct: roundTo(preCagr, 3),
      symmetric_carryforward_tax_rmb: roundTo(symTax, 2),
      symmetric_carryforward_terminal_rmb: roundTo(symTerm, 2),
      symmetric_carryforward_cagr_pct: roundTo(symCagr, 3),
      crs_no_carryforward_tax_rmb: roundTo(crsTax, 2),
      crs_no_carryforward_terminal_rmb: roundTo(crsVal, 2),
      crs_no_carryforward_cagr_pct: roundTo(crsCagr, 3),
      total_expired_losses_rmb: roundTo(expiredLosses, 2),
      excess_tax_paid_rmb: roundTo(crsTax - symTax, 2),
      terminal_wealth_drag_rmb: roundTo(symTerm - crsVal, 2),
      volatility_tax_drag_cagr_bp: roundTo((symCagr - crsCagr) * 100, 1),
      effective_tax_rate_on_net_gain_pct: preTaxGain > 0 ? roundTo(crsTax / preTaxGain * 100, 2) : null,
      tax_paid_despite_net_loss: preTaxGain <= 0 && crsTax > 0,
      yearly_schedule: schedule,
      safe_annual_quota_usd: 50000,
    };
  }

  function qdiiQueueOpportunityCost(opts) {
    const cfg = opts || {};
    const principal = Math.max(0, finiteOr(cfg.principal_rmb, 500000));
    const dailyLimit = cfg.daily_limit_rmb == null ? null : finiteOr(cfg.daily_limit_rmb, null);
    const yrs = Math.max(1, Math.min(30, Math.round(finiteOr(cfg.years, 10))));
    const subFee = Math.max(0, finiteOr(cfg.sub_fee_pct, 0)) / 100;
    const grossRet = Math.max(0, finiteOr(cfg.gross_return_pct, 8)) / 100;
    const divY = Math.max(0, finiteOr(cfg.div_yield_pct, 1.4)) / 100;
    const annFee = Math.max(0, finiteOr(cfg.annual_fee_pct, 0.65)) / 100;
    const divTaxRate = Math.max(0, finiteOr(cfg.div_tax_rate, 0.10));
    const idleR = Math.max(0, finiteOr(cfg.idle_cash_yield_pct, 1.5)) / 100;
    const tdpy = Math.max(1, Math.round(finiteOr(cfg.trading_days_per_year, 252)));
    const priceRet = Math.max(-0.5, grossRet - divY - annFee);
    const qdiiGrowth1y = Math.max(1e-6, 1 + priceRet + divY * (1 - divTaxRate));
    const netStart = principal / (1 + subFee);
    const lumpSumFinal = netStart * Math.pow(qdiiGrowth1y, yrs);
    if (dailyLimit !== null && dailyLimit <= 0) {
      const idleFinal = principal * Math.pow(1 + idleR, yrs);
      const oppCost = Math.max(0, lumpSumFinal - idleFinal);
      const oppPct = lumpSumFinal > 0 ? (oppCost / lumpSumFinal) * 100 : 0;
      return {
        queue_days: null,
        avg_wait_trading_days: roundTo(yrs * tdpy, 2),
        avg_wait_years: roundTo(yrs, 4),
        lump_sum_final_rmb: roundTo(lumpSumFinal, 2),
        queued_final_rmb: roundTo(idleFinal, 2),
        opportunity_cost_rmb: roundTo(oppCost, 2),
        opportunity_cost_pct: roundTo(oppPct, 3),
        paused: true,
      };
    }
    if (dailyLimit === null || dailyLimit >= principal) {
      return {
        queue_days: 1,
        avg_wait_trading_days: 0,
        avg_wait_years: 0,
        lump_sum_final_rmb: roundTo(lumpSumFinal, 2),
        queued_final_rmb: roundTo(lumpSumFinal, 2),
        opportunity_cost_rmb: 0,
        opportunity_cost_pct: 0,
        paused: false,
      };
    }
    const fullDays = Math.floor(principal / dailyLimit);
    const rem = principal - fullDays * dailyLimit;
    const queueDays = fullDays + (rem > 1e-9 ? 1 : 0);
    const maxDeployDays = Math.round(yrs * tdpy);
    let weightedWaitDays, avgWaitYears, queuedFinal;
    if (queueDays > maxDeployDays) {
      const deployedPrincipal = Math.min(principal, maxDeployDays * dailyLimit);
      const undeployedPrincipal = Math.max(0, principal - deployedPrincipal);
      const deployedWaitYears = yrs / 2;
      const deployedHoldYears = yrs - deployedWaitYears;
      const deployedFinal = (deployedPrincipal / (1 + subFee)) * Math.pow(1 + idleR, deployedWaitYears) * Math.pow(qdiiGrowth1y, deployedHoldYears);
      const undeployedFinal = undeployedPrincipal * Math.pow(1 + idleR, yrs);
      queuedFinal = deployedFinal + undeployedFinal;
      avgWaitYears = principal > 0 ? (deployedPrincipal * deployedWaitYears + undeployedPrincipal * yrs) / principal : 0;
      weightedWaitDays = avgWaitYears * tdpy;
    } else {
      weightedWaitDays = principal > 0 ? ((fullDays * (fullDays - 1) / 2) * dailyLimit + fullDays * rem) / principal : 0;
      avgWaitYears = Math.min(yrs, weightedWaitDays / tdpy);
      const deployedYears = Math.max(0, yrs - avgWaitYears);
      queuedFinal = netStart * Math.pow(1 + idleR, avgWaitYears) * Math.pow(qdiiGrowth1y, deployedYears);
    }
    const oppCost = Math.max(0, lumpSumFinal - queuedFinal);
    const oppPct = lumpSumFinal > 0 ? (oppCost / lumpSumFinal) * 100 : 0;
    return {
      queue_days: queueDays,
      avg_wait_trading_days: roundTo(weightedWaitDays, 2),
      avg_wait_years: roundTo(avgWaitYears, 4),
      lump_sum_final_rmb: roundTo(lumpSumFinal, 2),
      queued_final_rmb: roundTo(queuedFinal, 2),
      opportunity_cost_rmb: roundTo(oppCost, 2),
      opportunity_cost_pct: roundTo(oppPct, 3),
      paused: false,
    };
  }

  function sevenRouteComparison(opts) {
    const cfg = opts || {};
    const principal = Math.max(1, finiteOr(cfg.principal_wan, 50)) * 10000;
    const yrs = Math.max(1, Math.min(30, Math.round(finiteOr(cfg.years, 10))));
    const grossRet = Math.max(0, finiteOr(cfg.gross_return_pct, 8)) / 100;
    const divY = Math.max(0, finiteOr(cfg.div_yield_pct, 1.4)) / 100;
    const qdiiPrem = Math.max(0, finiteOr(cfg.qdii_premium_pct, 2.0)) / 100;
    const qdiiSubFee = Math.max(0, finiteOr(cfg.qdii_sub_fee_pct, 0.0)) / 100;
    const scIsEtf = Boolean(cfg.stock_connect_is_etf);
    const scFxOneWay = Math.max(0, finiteOr(cfg.stock_connect_fx_rt_pct, 0.30)) / 200;
    const scStampOneWay = scIsEtf ? 0 : 0.001;
    const scAnnFee = scIsEtf ? 0.005 : 0;
    const hkDom = String(cfg.hk_tax_domicile || "H_20%").trim();
    const scDivTax = hkDom === "RED_28%" ? 0.28 : (hkDom === "CH_35%" ? 0.35 : 0.20);
    const mrfAnnFee = Math.max(0, finiteOr(cfg.mrf_annual_fee_pct, 1.20)) / 100;
    const mrfSubFee = Math.max(0, finiteOr(cfg.mrf_sub_fee_pct, 0.15)) / 100;
    const mrfCode = String(cfg.mrf_code || "").trim().toUpperCase();
    const mrfBanned = mrfCode === "968118";
    const wmcAnnFee = Math.max(0, finiteOr(cfg.wmc_annual_fee_pct, 0.85)) / 100;
    const wmcFxOneWay = Math.max(0, finiteOr(cfg.wmc_fx_rt_pct, 0.30)) / 200;
    const gbaEligible = cfg.gba_eligible == null ? true : Boolean(cfg.gba_eligible);
    const wmcExceedsQuota = principal > 3000000;
    const crsOn = cfg.crs_china_iit == null ? true : Boolean(cfg.crs_china_iit);
    const usWhtPct = cfg.us_wht_pct == null ? 10 : Number(cfg.us_wht_pct);
    if (!Number.isFinite(usWhtPct) || usWhtPct < 0 || usWhtPct > 100) {
      throw new RangeError("Invalid dividend withholding");
    }
    const usWht = usWhtPct / 100;
    const treatyElig = cfg.treaty_eligible == null ? true : Boolean(cfg.treaty_eligible);
    let credit = null;
    if (cfg.cn_creditable_pct != null) {
      const rawCreditPct = Number(cfg.cn_creditable_pct);
      const maxCredit = Math.min(usWht, 0.20, treatyElig ? 0.10 : 1.0);
      if (!Number.isFinite(rawCreditPct) || rawCreditPct < 0 || rawCreditPct / 100 > maxCredit) {
        throw new RangeError("Credit exceeds the permitted scenario limit");
      }
      credit = rawCreditPct / 100;
    } else if (treatyElig && usWht <= 0.10) {
      credit = usWht;
    }
    const usPending = crsOn && credit === null;
    const usCnTopup = crsOn && credit !== null ? Math.max(0, 0.20 - credit) : 0;
    const usDivEff = usWht + usCnTopup;
    const isDistUcits = String(cfg.ucits_mode || "acc").trim().toLowerCase() === "dist";
    const ucitsDivEff = crsOn && isDistUcits ? (1 - 0.85 * 0.80) : 0.15;
    const fxOneWay = Math.max(0, finiteOr(cfg.fx_roundtrip_pct, 0.60)) / 200;
    const wireOneWay = Math.max(0, finiteOr(cfg.wire_roundtrip_rmb, 600)) / 2;
    const cgtRate = crsOn ? 0.20 : 0.0;
    const usdCny = cfg.usd_cny == null ? 7.20 : finiteOr(cfg.usd_cny, null);
    const usTicker = String(cfg.us_ticker || "").trim().toUpperCase();
    const isPtp = ["USO", "UNG", "DBC", "DBO", "GSG"].indexOf(usTicker) !== -1;

    const queueInfo = qdiiQueueOpportunityCost({
      principal_rmb: principal,
      daily_limit_rmb: cfg.qdii_daily_limit_rmb == null ? null : cfg.qdii_daily_limit_rmb,
      years: yrs,
      gross_return_pct: grossRet * 100,
      div_yield_pct: divY * 100,
      annual_fee_pct: 0.65,
      div_tax_rate: 0.10,
      sub_fee_pct: qdiiSubFee * 100,
      idle_cash_yield_pct: finiteOr(cfg.idle_cash_yield_pct, 1.5),
    });

    function simStd(entryDrag, exitDrag, wireIn, wireOut, annFee, divTaxRate, acc, rCgt) {
      let cap = Math.max(0, (principal - wireIn) / (1 + entryDrag));
      let basis = cap;
      const priceRet = Math.max(-0.5, grossRet - divY - annFee);
      for (let y = 0; y < yrs; y += 1) {
        const divNet = cap * divY * (1 - divTaxRate);
        cap = cap * (1 + priceRet) + divNet;
        if (!acc) basis += divNet;
      }
      const cgtPaid = Math.max(0, cap - basis) * rCgt;
      const finalVal = Math.max(0, (cap - cgtPaid) * (1 - exitDrag) - wireOut);
      const effCagr = finalVal > 0 ? (Math.pow(finalVal / principal, 1 / yrs) - 1) * 100 : -100;
      return { finalVal: finalVal, cgtPaid: cgtPaid, effCagr: effCagr, cap: cap };
    }

    const otcFinal = queueInfo.queued_final_rmb;
    const otcCagr = otcFinal > 0 ? (Math.pow(otcFinal / principal, 1 / yrs) - 1) * 100 : -100;
    const etfSim = simStd(qdiiPrem + 0.0005, 0, 0, 0, 0.0065, 0.10, true, 0);
    const scSim = simStd(scFxOneWay + scStampOneWay, scFxOneWay + scStampOneWay, 0, 0, scAnnFee, scDivTax, false, 0);
    const mrfSim = simStd(mrfSubFee, 0, 0, 0, mrfAnnFee, 0.20, false, 0);
    const wmcSim = simStd(wmcFxOneWay, wmcFxOneWay, 0, 0, wmcAnnFee, 0.15, true, 0);
    const ucSim = simStd(fxOneWay, fxOneWay, wireOneWay, wireOneWay, 0.0007, ucitsDivEff, !isDistUcits, cgtRate);

    let usRoute;
    if (usPending) {
      usRoute = {
        id: "us_etf", final_val: null, cgt_paid: null, eff_cagr_pct: null, effective_div_tax_pct: null,
        annual_fee_pct: 0.03, tax_credit_pending: true, blocked_premium: false, blocked_compliance: false,
        us_estate_tax_applies: true, us_estate_tax_threshold_usd: 60000, estate_cliff_exceeded: null,
      };
    } else {
      const usSim = simStd(fxOneWay, fxOneWay, wireOneWay, wireOneWay, 0.0003, usDivEff, false, cgtRate);
      const endFmvUsd = usdCny && usdCny > 0 ? usSim.cap / usdCny : null;
      usRoute = {
        id: "us_etf", final_val: roundTo(usSim.finalVal, 2), cgt_paid: roundTo(usSim.cgtPaid, 2),
        eff_cagr_pct: roundTo(usSim.effCagr, 4), effective_div_tax_pct: roundTo(usDivEff * 100, 2),
        annual_fee_pct: 0.03, tax_credit_pending: false, blocked_premium: false, blocked_compliance: isPtp,
        us_estate_tax_applies: true, us_estate_tax_threshold_usd: 60000,
        terminal_gross_fmv_usd: endFmvUsd !== null ? roundTo(endFmvUsd, 2) : null,
        estate_cliff_exceeded: endFmvUsd !== null ? endFmvUsd > 60000 : null,
      };
    }

    const routes = [
      {
        id: "qdii_otc", final_val: roundTo(otcFinal, 2), cgt_paid: 0, eff_cagr_pct: roundTo(otcCagr, 4),
        effective_div_tax_pct: 10, annual_fee_pct: 0.65, blocked_premium: false, blocked_compliance: queueInfo.paused,
        queue_days: queueInfo.queue_days, queue_opportunity_cost_rmb: queueInfo.opportunity_cost_rmb,
        us_estate_tax_applies: false,
      },
      {
        id: "qdii_etf", final_val: roundTo(etfSim.finalVal, 2), cgt_paid: roundTo(etfSim.cgtPaid, 2),
        eff_cagr_pct: roundTo(etfSim.effCagr, 4), effective_div_tax_pct: 10, annual_fee_pct: 0.65,
        blocked_premium: qdiiPrem >= 0.02, blocked_compliance: false, us_estate_tax_applies: false,
      },
      {
        id: "stock_connect", final_val: roundTo(scSim.finalVal, 2), cgt_paid: roundTo(scSim.cgtPaid, 2),
        eff_cagr_pct: roundTo(scSim.effCagr, 4), effective_div_tax_pct: roundTo(scDivTax * 100, 2),
        annual_fee_pct: roundTo(scAnnFee * 100, 2), cgt_exempt_until: "2027-12-31",
        blocked_premium: false, blocked_compliance: false, us_estate_tax_applies: false,
      },
      {
        id: "mrf", final_val: roundTo(mrfSim.finalVal, 2), cgt_paid: roundTo(mrfSim.cgtPaid, 2),
        eff_cagr_pct: roundTo(mrfSim.effCagr, 4), effective_div_tax_pct: 20, annual_fee_pct: roundTo(mrfAnnFee * 100, 2),
        mainland_sales_cap_pct: 80, cgt_exempt_until: "2027-12-31",
        blocked_premium: false, blocked_compliance: mrfBanned, us_estate_tax_applies: false,
      },
      {
        id: "wmc_2", final_val: roundTo(wmcSim.finalVal, 2), cgt_paid: roundTo(wmcSim.cgtPaid, 2),
        eff_cagr_pct: roundTo(wmcSim.effCagr, 4), effective_div_tax_pct: 15, annual_fee_pct: roundTo(wmcAnnFee * 100, 2),
        closed_loop_quota_rmb: 3000000, exceeds_quota: wmcExceedsQuota, gba_eligible: gbaEligible,
        blocked_premium: false, blocked_compliance: (!gbaEligible) || wmcExceedsQuota, us_estate_tax_applies: false,
      },
      usRoute,
      {
        id: "ucits_ie", final_val: roundTo(ucSim.finalVal, 2), cgt_paid: roundTo(ucSim.cgtPaid, 2),
        eff_cagr_pct: roundTo(ucSim.effCagr, 4), effective_div_tax_pct: roundTo(ucitsDivEff * 100, 2),
        annual_fee_pct: 0.07, ucits_mode: isDistUcits ? "dist" : "acc",
        blocked_premium: false, blocked_compliance: false, us_estate_tax_applies: false,
      },
    ];
    const eligVals = routes
      .filter(function (r) { return r.final_val !== null && !r.tax_credit_pending && !r.blocked_premium && !r.blocked_compliance; })
      .map(function (r) { return r.final_val; });
    const bestVal = eligVals.length ? Math.max.apply(null, eligVals) : null;
    let bestRouteId = null;
    routes.forEach(function (r) {
      r.is_best = Boolean(!usPending && bestVal !== null && r.final_val !== null && !r.tax_credit_pending &&
        !r.blocked_premium && !r.blocked_compliance && Math.abs(r.final_val - bestVal) < 1.0);
      if (r.is_best && bestRouteId === null) bestRouteId = r.id;
    });
    const crsAsym = Array.isArray(cfg.annual_returns_pct) && cfg.annual_returns_pct.length
      ? simulateCrsAnnualLossAsymmetry({ annual_returns_pct: cfg.annual_returns_pct, principal_rmb: principal })
      : null;
    return {
      principal_rmb: roundTo(principal, 2),
      years: yrs,
      crs_china_iit: crsOn,
      route_count: routes.length,
      best_route_id: bestRouteId,
      routes: routes,
      qdii_queue_cost: queueInfo,
      crs_loss_asymmetry: crsAsym,
      safe_annual_quota_usd: 50000,
    };
  }

  function simulateAmortizationJs(principal, monthlyRate, months, method, discMonthly, fixedPayment, fixedPrinPmt) {
    if (principal <= 1e-9 || months <= 0) {
      return { months: 0, first_payment_rmb: 0, last_payment_rmb: 0, monthly_decrease_rmb: 0, total_interest_rmb: 0, total_payment_rmb: 0, payment_pv_rmb: 0 };
    }
    let bal = principal, totalInt = 0, totalPmt = 0, pv = 0, firstPmt = 0, lastPmt = 0, actualM = 0, monthlyDec = 0;
    if (method === "equal_installment") {
      const pmtSched = fixedPayment != null ? fixedPayment : (monthlyRate > 0 ? bal * monthlyRate / (1 - Math.pow(1 + monthlyRate, -months)) : bal / months);
      for (let m = 1; m <= months; m += 1) {
        if (bal <= 1e-9) break;
        const interest = bal * monthlyRate;
        const prinPaid = (fixedPayment == null && m === months) ? bal : Math.min(bal, Math.max(0, pmtSched - interest));
        const actualPmt = prinPaid + interest;
        bal = Math.max(0, bal - prinPaid);
        totalInt += interest;
        totalPmt += actualPmt;
        pv += actualPmt / Math.pow(discMonthly, m);
        if (m === 1) firstPmt = actualPmt;
        lastPmt = actualPmt;
        actualM = m;
        if (bal <= 1e-9) break;
      }
    } else {
      const prinSched = fixedPrinPmt != null ? fixedPrinPmt : bal / months;
      for (let m = 1; m <= months; m += 1) {
        if (bal <= 1e-9) break;
        const interest = bal * monthlyRate;
        const prinPaid = (fixedPrinPmt == null && m === months) ? bal : Math.min(bal, prinSched);
        const actualPmt = prinPaid + interest;
        bal = Math.max(0, bal - prinPaid);
        totalInt += interest;
        totalPmt += actualPmt;
        pv += actualPmt / Math.pow(discMonthly, m);
        if (m === 1) firstPmt = actualPmt;
        lastPmt = actualPmt;
        actualM = m;
        if (bal <= 1e-9) break;
      }
      monthlyDec = prinSched * monthlyRate;
    }
    return {
      months: actualM,
      first_payment_rmb: roundTo(firstPmt, 2),
      last_payment_rmb: roundTo(lastPmt, 2),
      monthly_decrease_rmb: roundTo(monthlyDec, 2),
      total_interest_rmb: roundTo(totalInt, 2),
      total_payment_rmb: roundTo(totalPmt, 2),
      payment_pv_rmb: roundTo(pv, 2),
    };
  }

  function mortgageComparison(opts) {
    const cfg = opts || {};
    const ratePct = cfg.mortgage_rate_pct == null ? 3.05 : Number(cfg.mortgage_rate_pct);
    const principal = cfg.remaining_principal_rmb == null ? 800000 : Number(cfg.remaining_principal_rmb);
    const rawMonths = cfg.remaining_months == null ? 240 : Number(cfg.remaining_months);
    const months = Number.isFinite(rawMonths) ? Math.trunc(rawMonths) : NaN;
    const prepay = cfg.partial_prepayment_rmb == null ? 200000 : Number(cfg.partial_prepayment_rmb);
    const altYield = cfg.candidate_after_tax_yield_pct == null ? 1.70 : Number(cfg.candidate_after_tax_yield_pct);
    const method = String(cfg.repayment_method == null ? "equal_installment" : cfg.repayment_method);
    const penPct = cfg.penalty_pct == null ? 0 : Number(cfg.penalty_pct);
    if (
      !Number.isFinite(ratePct) || ratePct < 0 || ratePct > 100 ||
      !Number.isFinite(principal) || principal <= 0 ||
      !Number.isFinite(months) || months < 1 || months > 600 ||
      !Number.isFinite(prepay) || prepay < 0 || prepay >= principal ||
      !Number.isFinite(altYield) || altYield < 0 || altYield > 100 ||
      !Number.isFinite(penPct) || penPct < 0 || penPct > 100 ||
      (method !== "equal_installment" && method !== "equal_principal")
    ) {
      throw new RangeError("Invalid mortgage comparison parameters");
    }
    const rM = ratePct / 1200;
    const discM = Math.pow(1 + altYield / 100, 1 / 12);
    const penaltyRmb = prepay * penPct / 100;
    const newPrincipal = principal - prepay;

    const origInst = simulateAmortizationJs(principal, rM, months, "equal_installment", discM, null, null);
    const origPrin = simulateAmortizationJs(principal, rM, months, "equal_principal", discM, null, null);
    const orig = method === "equal_installment" ? origInst : origPrin;

    const redSim = simulateAmortizationJs(newPrincipal, rM, months, method, discM, null, null);
    const redIntSaved = roundTo(orig.total_interest_rmb - redSim.total_interest_rmb, 2);
    const redPvSaved = roundTo(orig.payment_pv_rmb - redSim.payment_pv_rmb - prepay - penaltyRmb, 2);

    const shortSim = method === "equal_installment"
      ? simulateAmortizationJs(newPrincipal, rM, months, "equal_installment", discM,
          rM > 0 ? principal * rM / (1 - Math.pow(1 + rM, -months)) : principal / months, null)
      : simulateAmortizationJs(newPrincipal, rM, months, "equal_principal", discM, null, principal / months);
    const shortIntSaved = roundTo(orig.total_interest_rmb - shortSim.total_interest_rmb, 2);
    const shortPvSaved = roundTo(orig.payment_pv_rmb - shortSim.payment_pv_rmb - prepay - penaltyRmb, 2);

    return {
      repayment_method: method,
      mortgage_rate_pct: roundTo(ratePct, 3),
      remaining_principal_rmb: roundTo(principal, 2),
      partial_prepayment_rmb: roundTo(prepay, 2),
      penalty_rmb: roundTo(penaltyRmb, 2),
      original: orig,
      equal_installment_baseline: origInst,
      equal_principal_baseline: origPrin,
      equal_principal_interest_saving_vs_installment_rmb: roundTo(origInst.total_interest_rmb - origPrin.total_interest_rmb, 2),
      reduce_payment: Object.assign({}, redSim, {
        interest_saved_rmb: redIntSaved,
        pv_saving_rmb: redPvSaved,
        monthly_payment_drop_rmb: roundTo(orig.first_payment_rmb - redSim.first_payment_rmb, 2),
      }),
      shorten_term: Object.assign({}, shortSim, {
        months_saved: months - shortSim.months,
        interest_saved_rmb: shortIntSaved,
        pv_saving_rmb: shortPvSaved,
      }),
      extra_interest_saved_by_shorten_rmb: roundTo(shortIntSaved - redIntSaved, 2),
      better_nominal_interest_mode: shortIntSaved > redIntSaved + 1e-6 ? "shorten_term" : (redIntSaved > shortIntSaved + 1e-6 ? "reduce_payment" : "tie"),
      better_pv_mode: shortPvSaved > redPvSaved + 1e-6 ? "shorten_term" : (redPvSaved > shortPvSaved + 1e-6 ? "reduce_payment" : "tie"),
    };
  }

  function optimalMortgageTailPrincipal(opts) {
    const cfg = opts || {};
    const ratePct = cfg.mortgage_rate_pct == null ? 3.05 : Number(cfg.mortgage_rate_pct);
    const principal = cfg.remaining_principal_rmb == null ? 800000 : Number(cfg.remaining_principal_rmb);
    const rawMonths = cfg.remaining_months == null ? 240 : Number(cfg.remaining_months);
    const months = Number.isFinite(rawMonths) ? Math.trunc(rawMonths) : NaN;
    const altYield = cfg.candidate_after_tax_yield_pct == null ? 1.70 : Number(cfg.candidate_after_tax_yield_pct);
    const claimFirst = cfg.claim_first_mortgage_deduction == null ? true : Boolean(cfg.claim_first_mortgage_deduction);
    const margTax = cfg.marginal_tax_pct == null ? 20 : Number(cfg.marginal_tax_pct);
    const rawDedMonths = cfg.deductible_months == null ? 120 : Number(cfg.deductible_months);
    const dedMonthsIn = Number.isFinite(rawDedMonths) ? Math.trunc(rawDedMonths) : NaN;
    const sharePct = cfg.deduction_share_pct == null ? 100 : Number(cfg.deduction_share_pct);
    const rawIncome = cfg.annual_taxable_income_rmb == null ? null : Number(cfg.annual_taxable_income_rmb);
    const method = String(cfg.repayment_method == null ? "equal_installment" : cfg.repayment_method);
    const penPct = cfg.penalty_pct == null ? 0 : Number(cfg.penalty_pct);
    const rawMinTail = cfg.min_tail_principal_rmb == null ? 10000 : Number(cfg.min_tail_principal_rmb);
    if (
      !Number.isFinite(ratePct) || ratePct < 0 || ratePct > 100 ||
      !Number.isFinite(principal) || principal <= 0 ||
      !Number.isFinite(months) || months < 1 || months > 600 ||
      !Number.isFinite(altYield) || altYield < 0 || altYield > 100 ||
      !Number.isFinite(penPct) || penPct < 0 || penPct > 100 ||
      !Number.isFinite(margTax) || margTax < 0 || margTax > 45 ||
      !Number.isFinite(dedMonthsIn) ||
      (sharePct !== 50 && sharePct !== 100) ||
      (rawIncome !== null && (!Number.isFinite(rawIncome) || rawIncome < 0)) ||
      !Number.isFinite(rawMinTail) ||
      (method !== "equal_installment" && method !== "equal_principal")
    ) {
      throw new RangeError("Invalid optimal mortgage tail parameters");
    }
    const minTail = Math.max(0, rawMinTail);

    const rM = ratePct / 1200;
    const discM = Math.pow(1 + altYield / 100, 1 / 12);
    const tenKSim = simulateAmortizationJs(10000, rM, months, method, discM, null, null);
    let unitPv = 0;
    if (method === "equal_installment") {
      const pmt1 = rM > 0 ? rM / (1 - Math.pow(1 + rM, -months)) : 1 / months;
      for (let m = 1; m <= months; m += 1) unitPv += pmt1 / Math.pow(discM, m);
    } else {
      const p1 = 1 / months;
      for (let m = 1; m <= months; m += 1) unitPv += (p1 + (1 - (m - 1) / months) * rM) / Math.pow(discM, m);
    }
    const benefitPerYuan = unitPv - 1 - penPct / 100;
    const monthlyDed = claimFirst ? FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB * (sharePct / 100) : 0;
    const effDedMonths = monthlyDed > 0 ? Math.min(Math.max(0, dedMonthsIn), Math.min(months, 240)) : 0;
    const taxSave = function (nMo) {
      const ded = monthlyDed * nMo;
      if (rawIncome === null) return ded * margTax / 100;
      return comprehensiveTax(rawIncome) - comprehensiveTax(Math.max(0, rawIncome - ded));
    };
    const annualTaxSave = taxSave(Math.min(12, effDedMonths));
    let taxPv = 0;
    for (let i = 0; i < effDedMonths; i += 12) {
      taxPv += taxSave(Math.min(12, effDedMonths - i)) / Math.pow(discM, Math.min(i + 12, months));
    }
    const staticZeroCost = ratePct > 0 ? annualTaxSave * 100 / ratePct : 0;
    let strategy, optTail, pvBeTail;
    if (benefitPerYuan <= 1e-12) {
      strategy = "keep_full_loan";
      optTail = principal;
      pvBeTail = null;
    } else if (taxPv <= 0) {
      strategy = "full_payoff";
      optTail = 0;
      pvBeTail = 0;
    } else {
      pvBeTail = taxPv / benefitPerYuan;
      const effMinTail = Math.min(principal, minTail);
      if (effMinTail * benefitPerYuan < taxPv) {
        strategy = "keep_min_tail_for_deduction";
        optTail = effMinTail;
      } else {
        strategy = "full_payoff";
        optTail = 0;
      }
    }
    const recPrepay = Math.max(0, principal - optTail);
    const fullPayoffPv = principal * benefitPerYuan - taxPv;
    const optPvVsNoPrepay = strategy === "keep_full_loan" ? 0 : (strategy === "full_payoff" ? fullPayoffPv : recPrepay * benefitPerYuan);
    return {
      repayment_method: method,
      strategy: strategy,
      optimal_tail_principal_rmb: roundTo(optTail, 2),
      recommended_prepayment_rmb: roundTo(recPrepay, 2),
      pv_breakeven_tail_principal_rmb: pvBeTail !== null ? roundTo(pvBeTail, 2) : null,
      static_zero_cost_tail_rmb: roundTo(staticZeroCost, 2),
      preserved_tax_pv_rmb: roundTo(taxPv, 2),
      net_pv_vs_full_payoff_rmb: roundTo(optPvVsNoPrepay - fullPayoffPv, 2),
      net_pv_vs_no_prepay_rmb: roundTo(optPvVsNoPrepay, 2),
      unit_debt_pv: roundTo(unitPv, 6),
      first_payment_per_10k_rmb: tenKSim.first_payment_rmb,
    };
  }

  function reverseRepoHolidayArbitrage(opts) {
    const cfg = opts || {};
    const principal = finiteOr(cfg.principal_rmb, 100000);
    const hDays = Math.max(0, Math.round(finiteOr(cfg.holiday_days, 3)));
    const mmfYield = finiteOr(cfg.mmf_yield_pct, 1.50);
    const commDisc = finiteOr(cfg.commission_discount, 1.0);
    const tenors = Array.isArray(cfg.tenors) ? cfg.tenors : [
      { code: "GC001", tenor_days: 1, rate_pct: 3.50, actual_occupied_days: 1 + hDays },
      { code: "GC002", tenor_days: 2, rate_pct: 3.20, actual_occupied_days: 2 + hDays },
      { code: "GC003", tenor_days: 3, rate_pct: 2.90, actual_occupied_days: 3 + hDays },
      { code: "GC007", tenor_days: 7, rate_pct: 2.50, actual_occupied_days: Math.max(7, 1 + hDays) },
    ];
    const rows = tenors.map(function (it) {
      const tDays = Math.round(Number(it.tenor_days));
      const rPct = Number(it.rate_pct);
      const occDays = Math.round(it.actual_occupied_days == null ? tDays : Number(it.actual_occupied_days));
      const baseComm = it.commission_rate_pct != null ? Number(it.commission_rate_pct) : (REVERSE_REPO_STATUTORY_COMMISSION_PCT[tDays] || 0.005);
      const effCommPct = baseComm * commDisc;
      const grossInt = principal * (rPct / 100) * (occDays / 365);
      const commRmb = principal * (effCommPct / 100);
      const netInt = grossInt - commRmb;
      const effAnn = (netInt / principal) * (365 / occDays) * 100;
      const mmfEquiv = principal * (mmfYield / 100) * (occDays / 365);
      return {
        code: String(it.code || ("GC" + String(tDays).padStart(3, "0"))),
        tenor_days: tDays,
        actual_occupied_days: occDays,
        rate_pct: roundTo(rPct, 3),
        commission_rate_pct: roundTo(effCommPct, 5),
        gross_interest_rmb: roundTo(grossInt, 2),
        commission_rmb: roundTo(commRmb, 2),
        net_interest_rmb: roundTo(netInt, 2),
        effective_annualized_yield_pct: roundTo(effAnn, 3),
        mmf_benchmark_interest_rmb: roundTo(mmfEquiv, 2),
        net_spread_vs_mmf_rmb: roundTo(netInt - mmfEquiv, 2),
        beats_mmf: netInt > mmfEquiv,
      };
    });
    const bestYield = rows.reduce(function (a, b) {
      if (b.effective_annualized_yield_pct !== a.effective_annualized_yield_pct) return b.effective_annualized_yield_pct > a.effective_annualized_yield_pct ? b : a;
      return b.net_interest_rmb > a.net_interest_rmb ? b : a;
    });
    const bestNet = rows.reduce(function (a, b) {
      if (b.net_interest_rmb !== a.net_interest_rmb) return b.net_interest_rmb > a.net_interest_rmb ? b : a;
      return b.effective_annualized_yield_pct > a.effective_annualized_yield_pct ? b : a;
    });
    return {
      principal_rmb: roundTo(principal, 2),
      holiday_days: hDays,
      mmf_yield_pct: roundTo(mmfYield, 3),
      best_by_yield_code: bestYield.code,
      best_by_net_interest_code: bestNet.code,
      rows: rows,
    };
  }

  function fxDualTrackPnl(opts) {
    const cfg = opts || {};
    const principal = cfg.principal_rmb == null ? 100000 : Number(cfg.principal_rmb);
    const rFx = (cfg.fx_rate_pct == null ? 4.20 : Number(cfg.fx_rate_pct)) / 100;
    const rRmb = (cfg.rmb_rate_pct == null ? 1.65 : Number(cfg.rmb_rate_pct)) / 100;
    const sIn = (cfg.entry_spread_pct == null ? 0.20 : Number(cfg.entry_spread_pct)) / 100;
    const sOut = (cfg.exit_spread_pct == null ? 0.20 : Number(cfg.exit_spread_pct)) / 100;
    const yrs = cfg.years == null ? 1.0 : Number(cfg.years);
    const fxChg = (cfg.fx_change_pct == null ? 0.0 : Number(cfg.fx_change_pct)) / 100;
    const compound = Boolean(cfg.compound);
    const spotUsdCny = cfg.spot_usd_cny === undefined ? 7.20 : (cfg.spot_usd_cny === null ? null : Number(cfg.spot_usd_cny));
    if (
      !Number.isFinite(principal) || principal <= 0 ||
      !Number.isFinite(yrs) || yrs <= 0 ||
      !Number.isFinite(rFx) || rFx <= -1 ||
      !Number.isFinite(rRmb) || rRmb <= -1 ||
      !Number.isFinite(sIn) || sIn < 0 || sIn >= 1 ||
      !Number.isFinite(sOut) || sOut < 0 || sOut >= 1 ||
      !Number.isFinite(fxChg) || fxChg <= -1 ||
      (spotUsdCny !== null && !Number.isFinite(spotUsdCny))
    ) {
      throw new RangeError("Invalid fx_dual_track_pnl parameters");
    }

    const rmbMult = compound ? Math.pow(1 + rRmb, yrs) : (1 + rRmb * yrs);
    const fxMult = compound ? Math.pow(1 + rFx, yrs) : (1 + rFx * yrs);
    const rmbTerm = principal * rmbMult;

    function evalTrack(applyEntry) {
      const inF = applyEntry ? (1 - sIn) : 1;
      const outF = 1 - sOut;
      const flatMult = inF * fxMult * outF;
      const actMult = flatMult * (1 + fxChg);
      const term = principal * actMult;
      const ratio = flatMult > 0 ? rmbMult / flatMult : Infinity;
      const beCum = Number.isFinite(ratio) ? (1 - ratio) * 100 : -100;
      const cagr = actMult > 0 ? (Math.pow(actMult, 1 / yrs) - 1) * 100 : -100;
      return {
        effective_spread_pct: roundTo((1 - inF * outF) * 100, 4),
        terminal_rmb: roundTo(term, 2),
        net_pnl_rmb: roundTo(term - principal, 2),
        spread_vs_rmb_deposit_rmb: roundTo(term - rmbTerm, 2),
        net_cagr_pct: roundTo(cagr, 3),
        breakeven_cum_depreciation_pct: roundTo(beCum, 3),
        beats_rmb_deposit: term > rmbTerm,
      };
    }
    const existing = evalTrack(false);
    const newConv = evalTrack(true);
    const usdEq = spotUsdCny && spotUsdCny > 0 ? principal / spotUsdCny : null;
    return {
      principal_rmb: roundTo(principal, 2),
      years: roundTo(yrs, 3),
      fx_change_pct: roundTo(fxChg * 100, 3),
      rmb_deposit_terminal_rmb: roundTo(rmbTerm, 2),
      existing_fx_track: existing,
      new_conversion_track: newConv,
      new_conversion_entry_drag_rmb: roundTo(existing.terminal_rmb - newConv.terminal_rmb, 2),
      safe_annual_quota_usd: 50000,
      usd_equivalent: usdEq !== null ? roundTo(usdEq, 2) : null,
      exceeds_safe_annual_quota: usdEq !== null ? usdEq > 50000 : null,
    };
  }

  function csrc2026ShareClassCompare(opts) {
    const cfg = opts || {};
    const ftype = String(cfg.fund_type || "equity").trim().toLowerCase();
    const caps = CSRC_2026_SALES_FEE_CAPS[ftype] || CSRC_2026_SALES_FEE_CAPS.equity;
    const days = Math.max(1, Math.round(finiteOr(cfg.hold_days, 365)));
    const amt = finiteOr(cfg.amount_rmb, 100000);
    const aFront = cfg.a_front_fee_pct == null ? caps.a_front_cap_pct : finiteOr(cfg.a_front_fee_pct, caps.a_front_cap_pct);
    const cServ = cfg.c_service_fee_pa_pct == null ? caps.c_service_cap_pa_pct : finiteOr(cfg.c_service_fee_pa_pct, caps.c_service_cap_pa_pct);
    const tAdv = finiteOr(cfg.t_advisory_fee_pa_pct, 0);
    const cap1y = cfg.cap_c_service_at_1yr == null ? true : Boolean(cfg.cap_c_service_at_1yr);
    const floor = redemptionFloorPct(ftype, days);
    const override = cfg.redemp_fee_override_pct == null ? null : finiteOr(cfg.redemp_fee_override_pct, null);
    const pending = floor === null && override === null;
    const effRedemp = pending ? 0 : Math.max(floor || 0, override || 0);
    const cDays = cap1y ? Math.min(days, 365) : days;
    const aTotPct = aFront + effRedemp;
    const cTotPct = cServ * (cDays / 365) + effRedemp;
    const tTotPct = tAdv * (days / 365) + effRedemp;
    const aRmb = roundTo(amt * aTotPct / 100, 2);
    const cRmb = roundTo(amt * cTotPct / 100, 2);
    const tRmb = roundTo(amt * tTotPct / 100, 2);
    const feeMap = { A: aRmb, C: cRmb, T: tRmb };
    const minFee = Math.min(aRmb, cRmb, tRmb);
    const maxFee = Math.max(aRmb, cRmb, tRmb);
    const winners = pending ? [] : ["A", "C", "T"].filter(function (k) { return feeMap[k] === minFee; });
    const cheapest = pending ? null : (winners.length === 1 ? winners[0] : "tie");
    const maxSaving = pending ? null : roundTo(maxFee - minFee, 2);
    return {
      fund_type: ftype,
      hold_days: days,
      amount_rmb: roundTo(amt, 2),
      statutory_redemption_floor_pct: floor,
      effective_redemption_fee_pct: roundTo(effRedemp, 4),
      redemption_pending: pending,
      a_share: { front_fee_pct: roundTo(aFront, 4), total_fee_pct: roundTo(aTotPct, 4), total_fee_rmb: aRmb },
      c_share: { service_fee_pa_pct: roundTo(cServ, 4), capped_at_1yr: cap1y, total_fee_pct: roundTo(cTotPct, 4), total_fee_rmb: cRmb },
      t_share: { advisory_fee_pa_pct: roundTo(tAdv, 4), total_fee_pct: roundTo(tTotPct, 4), total_fee_rmb: tRmb },
      cheapest_share: cheapest,
      cheapest_shares_tied: winners,
      max_saving_rmb: maxSaving,
    };
  }

  function insuranceDividendStress4Scenarios(opts) {
    const cfg = opts || {};
    const prem = cfg.annual_premium_rmb == null ? 50000 : Number(cfg.annual_premium_rmb);
    const rawPay = cfg.pay_years == null ? 5 : Number(cfg.pay_years);
    const rawHold = cfg.hold_years == null ? 20 : Number(cfg.hold_years);
    const surr = cfg.surrender_value_rmb == null ? 360000 : Number(cfg.surrender_value_rmb);
    const guar = cfg.guaranteed_surrender_rmb == null ? 280000 : Number(cfg.guaranteed_surrender_rmb);
    if (
      !Number.isFinite(prem) || prem <= 0 ||
      !Number.isFinite(rawPay) || !Number.isFinite(rawHold) ||
      !Number.isFinite(surr) || surr < 0 ||
      !Number.isFinite(guar) || guar < 0 || guar > surr
    ) {
      throw new RangeError("Invalid insurance stress test parameters (guaranteed must be in [0, surrender])");
    }
    const holdYrs = Math.max(1, Math.trunc(rawHold));
    const payYrs = Math.min(Math.max(1, Math.trunc(rawPay)), holdYrs);
    const totalPaid = prem * payYrs;
    const makeCfs = function (termVal) {
      const arr = new Array(holdYrs + 1).fill(0);
      arr.fill(-prem, 0, payYrs);
      arr[holdYrs] = termVal;
      return arr;
    };
    const gIrrRaw = solveIrr(makeCfs(guar), 1e-9);
    const guarIrrPct = gIrrRaw === null ? null : roundTo(gIrrRaw * 100, 3);
    const scenarios = NFRA_374_DIVIDEND_SCENARIOS.map(function (pair) {
      const rPct = pair[0], labelZh = pair[1];
      const effSurr = guar + (surr - guar) * (rPct / 100);
      const irrRaw = solveIrr(makeCfs(effSurr), 1e-9);
      const irrPct = irrRaw === null ? null : roundTo(irrRaw * 100, 3);
      return {
        realize_pct: rPct,
        label_zh: labelZh,
        effective_surrender_rmb: roundTo(effSurr, 2),
        net_profit_rmb: roundTo(effSurr - totalPaid, 2),
        true_irr_pct: irrPct,
        principal_loss: effSurr < totalPaid,
        spread_vs_guaranteed_bp: (irrPct !== null && guarIrrPct !== null) ? roundTo((irrPct - guarIrrPct) * 100, 1) : null,
      };
    });
    return {
      annual_premium_rmb: roundTo(prem, 2),
      pay_years: payYrs,
      hold_years: holdYrs,
      total_paid_rmb: roundTo(totalPaid, 2),
      guaranteed_surrender_rmb: roundTo(guar, 2),
      illustrated_surrender_rmb: roundTo(surr, 2),
      guaranteed_irr_pct: guarIrrPct,
      illustrated_irr_pct: scenarios[scenarios.length - 1].true_irr_pct,
      scenarios: scenarios,
    };
  }

  function annuityMultiCashflowIrr(opts) {
    const cfg = opts || {};
    let cfs;
    if (Array.isArray(cfg.cashflows)) {
      cfs = cfg.cashflows.map(Number);
    } else {
      const prem = finiteOr(cfg.annual_premium_rmb, 50000);
      const pYrs = Math.max(1, Math.round(finiteOr(cfg.pay_years, 5)));
      const startY = Math.max(1, Math.round(finiteOr(cfg.payout_start_year, 10)));
      const endY = Math.max(startY, Math.round(finiteOr(cfg.payout_end_year, 30)));
      const payout = finiteOr(cfg.annual_payout_rmb, 20000);
      const termV = finiteOr(cfg.terminal_value_rmb, 0);
      const horizon = Math.max(pYrs, endY);
      cfs = new Array(horizon + 1).fill(0);
      for (let t = 0; t < pYrs; t += 1) cfs[t] -= prem;
      for (let t = startY; t <= endY; t += 1) cfs[t] += payout;
      cfs[horizon] += termV;
    }
    const irr = solveIrr(cfs, 1e-9);
    let totalPaid = 0, totalRec = 0, cum = 0, paybackYear = null;
    for (let t = 0; t < cfs.length; t += 1) {
      if (cfs[t] < 0) totalPaid += -cfs[t];
      if (cfs[t] > 0) totalRec += cfs[t];
      cum += cfs[t];
      if (t > 0 && cum >= 0 && paybackYear === null) paybackYear = t;
    }
    return {
      horizon_years: cfs.length - 1,
      total_premium_paid_rmb: roundTo(totalPaid, 2),
      total_payout_received_rmb: roundTo(totalRec, 2),
      net_profit_rmb: roundTo(totalRec - totalPaid, 2),
      payback_year: paybackYear,
      irr_pct: irr !== null ? roundTo(irr * 100, 3) : null,
      cashflows: cfs.map(function (c) { return roundTo(c, 2); }),
    };
  }

  function personalPensionLifecycleIrr(opts) {
    const cfg = opts || {};
    const grossRet = finiteOr(cfg.gross_return_pct, 4.0);
    const base = pensionEetBenefit(cfg);
    const horizons = Array.isArray(cfg.sensitivity_horizons) ? cfg.sensitivity_horizons : [1, 5, 10, 15, 20, 30];
    const effIrr = base.effective_after_tax_cagr_pct;
    const curve = horizons.filter(function (h) { return h >= 1 && h <= 130; }).map(function (h) {
      const sub = pensionEetBenefit(Object.assign({}, cfg, { years_to_retire: Math.round(h) }));
      const sIrr = sub.effective_after_tax_cagr_pct;
      return {
        years_to_retire: Math.round(h),
        effective_after_tax_irr_pct: sIrr,
        irr_boost_over_gross_bp: sIrr !== null ? roundTo((sIrr - grossRet) * 100, 1) : null,
        pure_tax_arbitrage_advantage_pct: sub.pure_tax_arbitrage_advantage_pct,
      };
    });
    return Object.assign({}, base, {
      tax_arbitrage_irr_boost_bp: effIrr !== null ? roundTo((effIrr - grossRet) * 100, 1) : null,
      horizon_sensitivity: curve,
      early_withdrawal_trigger_count: PERSONAL_PENSION_EARLY_TRIGGERS.length,
      early_withdrawal_triggers: PERSONAL_PENSION_EARLY_TRIGGERS.slice(),
    });
  }

  /* ------------------------------------------------------------------------
     Pure-Local Watchlist Portfolio X-Ray Engine (Zero Server Upload)
     ------------------------------------------------------------------------ */
  const LOW_FEE_GOLD_CODES = ["518660", "518850"];
  const DOC42_CRYPTO_CODES = [
    "MSTR", "COIN", "IBIT", "FBTC", "GBTC", "BITO", "ETHA", "ARKB",
    "BTC", "ETH", "USDT", "USDC", "03042.HK", "03046.HK", "03008.HK", "03439.HK",
  ];
  const LOF_DELISTING_CODES = [
    "164824", "161226", "161125", "161128", "161130",
    "162411", "162719", "160723", "160216", "160416", "501018",
  ];
  const GOLD_ALL_CODES = [
    "518660", "518850", "518880", "159934", "159937", "518800",
    "517520", "159562", "02840", "02840.HK", "03081", "03081.HK",
    "GLD", "IAU", "IAUM", "GLDM", "IGLN",
    "GDX", "GDXJ", "601899", "600547", "600489", "600988", "000975",
    "02899.HK", "06181.HK", "01929.HK", "01818.HK", "01787.HK", "02099.HK",
    "NEM", "FCX", "AEM", "WPM", "FNV", "B",
    "XAU", "GC", "AU0", "AU99.99", "AU9999", "AUTD",
  ];
  const GOLD_MINER_CODES = [
    "517520", "159562", "GDX", "GDXJ", "601899", "600547", "600489", "600988", "000975",
    "02899.HK", "06181.HK", "01929.HK", "01818.HK", "01787.HK", "02099.HK",
    "NEM", "FCX", "AEM", "WPM", "FNV", "B",
  ];
  const BONDS_CASH_CODES = [
    "511360", "511260", "511090", "511130", "511520", "511580",
    "511180", "511380", "551500", "511110", "511880", "511990",
    "TLT", "IEF", "SHY", "SGOV", "BND", "VTIP", "IB01",
  ];
  const NON_US_GLOBAL_CODES = [
    "513800", "513520", "513880", "159561", "513030", "513080",
    "520580", "520830", "164824", "VWRA", "EIMI", "VXUS", "EWJ", "VWO", "IEMG",
  ];
  const US_QDII_CN_CODES = [
    "513500", "513100", "159941", "513300", "513650", "159655", "159632", "513110",
  ];
  const HK_CN_ETF_CODES = [
    "513180", "513130", "513060", "159920", "513660", "513690", "513190", "513770",
  ];
  const JPY_ETF_CODES = ["513800", "513520", "513880", "EWJ"];
  const EUR_ETF_CODES = ["159561", "513030", "513080"];

  const REGION_META = {
    a_share: { key: "a_share", label: "A股" },
    hk_stock: { key: "hk_stock", label: "港股" },
    us_stock: { key: "us_stock", label: "美股" },
    gold: { key: "gold", label: "黄金" },
    non_us_global: { key: "non_us_global", label: "非美全球" },
    rates_cash: { key: "rates_cash", label: "债现" },
  };
  const CURRENCY_META = {
    CNY: { key: "CNY", label: "人民币 (CNY)" },
    HKD: { key: "HKD", label: "港元 (HKD)" },
    USD: { key: "USD", label: "美元 (USD)" },
    JPY: { key: "JPY", label: "日元 (JPY)" },
    EUR: { key: "EUR", label: "欧元 (EUR)" },
    GOLD: { key: "GOLD", label: "黄金现货" },
  };

  function _xrayNormKey(item) {
    const raw = String((item && (item.klineId || item.id || item.code)) || "").trim();
    if (!raw) return "";
    if (/^(?:stk|etf|idx|cmd|rate|fx|crypto)_/i.test(raw)) return raw;
    if (/^(?:a-share|hk-stock|us-stock):/i.test(raw)) return "stk_" + raw.split(":")[1];
    if (item && (item.kind === "stock" || item.kind === "etf")) {
      return (item.kind === "stock" ? "stk_" : "etf_") + (item.code || raw);
    }
    return raw;
  }

  function _xrayBareCode(item, row) {
    const raw = String((item && item.code) || (row && row.code) || (item && item.id) || "").trim();
    const cleaned = raw.replace(/^(?:stk|etf|idx|cmd|rate|fx|crypto)_/i, "").replace(/^(?:a-share|hk-stock|us-stock):/i, "");
    return cleaned.toUpperCase();
  }

  function _xrayInferRegion(key, codeUp, row) {
    const ac = String((row && row.asset_class) || "").toLowerCase();
    const rg = String((row && row.region) || "").toLowerCase();
    const mk = String((row && row.market) || "").toLowerCase();
    if (
      (row && row.gold) ||
      ac === "gold" ||
      GOLD_ALL_CODES.indexOf(codeUp) !== -1 ||
      /^cmd_(?:XAU|GC|AU0|Au9999|AuTD)$/i.test(key)
    ) {
      return "gold";
    }
    if (
      rg === "rates_cash" ||
      ac === "bond" || ac === "fixed_income" || ac === "cash" || ac === "cash_mmf" ||
      ac === "convertible_bond" || ac === "reit" || ac === "reits" ||
      BONDS_CASH_CODES.indexOf(codeUp) !== -1 ||
      /^rate_/i.test(key)
    ) {
      return "rates_cash";
    }
    if (
      rg === "non_us_global" || rg === "jp" || rg === "eu" || rg === "apac_em" || rg === "global" ||
      NON_US_GLOBAL_CODES.indexOf(codeUp) !== -1 ||
      /^idx_(?:N225|TOPIX|DAX|STOXX50E|NIFTY|KS11|TWII)/i.test(key)
    ) {
      return "non_us_global";
    }
    if (
      rg === "us" || rg === "us_stock" || mk === "us-stock" || (row && row.us_listing) ||
      US_QDII_CN_CODES.indexOf(codeUp) !== -1 ||
      /^[A-Z]{1,5}$/.test(codeUp)
    ) {
      return "us_stock";
    }
    if (
      rg === "hk" || rg === "hk_stock" || mk === "hk-stock" ||
      /\.HK$/.test(codeUp) ||
      HK_CN_ETF_CODES.indexOf(codeUp) !== -1 ||
      /^idx_hk/i.test(key)
    ) {
      return "hk_stock";
    }
    return "a_share";
  }

  function _strictNum(v) {
    if (v === null || v === undefined || typeof v === "boolean") return null;
    if (typeof v === "string" && v.trim() === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function _xrayIsNonInvestable(item, key, row) {
    if (/^(?:idx|cmd|rate|fx|crypto)_/i.test(key)) return true;
    const k = String((row && row.kind) || (item && item.kind) || "").trim().toLowerCase();
    if (k && k !== "stock" && k !== "etf") return true;
    return false;
  }

  function _xrayInferCurrency(regionKey, codeUp, row) {
    const explicit = String((row && row.currency) || "").trim().toUpperCase();
    if (explicit === "GOLD" || explicit === "XAU") return "GOLD";
    if (regionKey === "gold") return "GOLD";
    if (JPY_ETF_CODES.indexOf(codeUp) !== -1) return "JPY";
    if (EUR_ETF_CODES.indexOf(codeUp) !== -1) return "EUR";
    if (US_QDII_CN_CODES.indexOf(codeUp) !== -1) return "USD";
    if (HK_CN_ETF_CODES.indexOf(codeUp) !== -1) return "HKD";
    // Look-through foreign currency for onshore-listed QDII/HK/non-US ETFs BEFORE listing "CNY"
    if (regionKey === "us_stock") return "USD";
    if (regionKey === "hk_stock") return "HKD";
    if (regionKey === "non_us_global") {
      const rg = String((row && row.region) || "").toLowerCase();
      if (rg === "jp") return "JPY";
      if (rg === "eu") return "EUR";
      if (explicit && explicit !== "CNY" && Object.prototype.hasOwnProperty.call(CURRENCY_META, explicit)) return explicit;
      return "USD";
    }
    if (explicit && Object.prototype.hasOwnProperty.call(CURRENCY_META, explicit)) return explicit;
    return "CNY";
  }

  function _xrayInferTerPct(item, row, codeUp) {
    const itemTer = item ? _strictNum(item.ter_pct) : null;
    if (itemTer !== null && itemTer >= 0) return itemTer;
    const rowTer = row ? _strictNum(row.ter_pct) : null;
    if (rowTer !== null && rowTer >= 0) return rowTer;
    const rowFee = row ? _strictNum(row.fee_num) : null;
    if (rowFee !== null && rowFee >= 0) return rowFee;
    const kind = (row && row.kind) || (item && item.kind) || "";
    if (kind === "stock" || /^stk_/i.test(_xrayNormKey(item))) return 0.0;
    if (LOW_FEE_GOLD_CODES.indexOf(codeUp) !== -1) return 0.20;
    if (codeUp === "164824") return 1.95;
    if (codeUp === "161226") return 1.20;
    if (kind === "etf" || /^etf_/i.test(_xrayNormKey(item))) return 0.50;
    return 0.0;
  }

  function _xrayInferTaxDragPct(item, row, regionKey, codeUp) {
    const itemTax = item ? _strictNum(item.tax_drag_pa_pct) : null;
    if (itemTax !== null && itemTax >= 0) return itemTax;
    const rowTax = row ? _strictNum(row.tax_drag_pa_pct) : null;
    if (rowTax !== null && rowTax >= 0) return rowTax;
    if (regionKey === "gold" || regionKey === "rates_cash") return 0.0;
    const ch = String((row && row.channel) || "");
    if (ch === "爱尔兰UCITS" || (row && row.domicile === "IE")) return 0.21;
    if (ch === "境内QDII" || US_QDII_CN_CODES.indexOf(codeUp) !== -1) return 0.15;
    if (regionKey === "us_stock" || (row && row.domicile === "US")) return 0.28;
    if (regionKey === "hk_stock") return 0.45;
    return 0.0;
  }

  function computeWatchlistXRay(items, catalog, policyCtx) {
    const rawList = Array.isArray(items) ? items : [];
    const cat = catalog && typeof catalog === "object" ? catalog : {};
    const ctx = policyCtx && typeof policyCtx === "object" ? policyCtx : {};
    const goldPol = ctx.goldPolicy && typeof ctx.goldPolicy === "object" ? ctx.goldPolicy : {};
    const nowMsVal = _strictNum(ctx.nowMs);
    const nowMs = nowMsVal !== null ? nowMsVal : Date.now();
    const expiresMs = goldPol.expires_at ? Date.parse(String(goldPol.expires_at)) : NaN;
    const isGoldExpired = ctx.goldExpired === true || (Number.isFinite(expiresMs) && expiresMs <= nowMs);
    const goldRedLight = isGoldExpired
      ? true
      : (ctx.goldRedLight != null
        ? Boolean(ctx.goldRedLight)
        : (goldPol.right_locked === true || goldPol.hard_halted === true));
    const leftCapRaw = _strictNum(goldPol.left_cap_pct);
    const leftCapPct = isGoldExpired ? 0 : (leftCapRaw !== null ? leftCapRaw : 0);
    const leftAllowed = !isGoldExpired && !goldPol.hard_halted && leftCapPct > 0 && leftCapPct <= 7;
    const allowedGoldSet = Array.isArray(goldPol.left_codes) && goldPol.left_codes.length
      ? goldPol.left_codes.map(function (c) { return String(c).trim().toUpperCase(); })
      : LOW_FEE_GOLD_CODES.slice();

    const horizonYears = Math.max(1, Math.min(30, Math.round(finiteOr(ctx.horizonYears, 10))));
    const grossReturnPct = finiteOr(ctx.grossReturnPct, 6.0);
    const principalRmb = Math.max(1000, finiteOr(ctx.principalRmb, 100000));

    // Deduplicate watchlist items cleanly & partition investable holdings vs non-investable benchmarks
    const seen = new Set();
    const investable = [];
    const nonInvestableItems = [];
    const cryptoHits = [];
    for (let i = 0; i < rawList.length; i++) {
      const it = rawList[i];
      if (!it || typeof it !== "object") continue;
      const key = _xrayNormKey(it);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      const bare = _xrayBareCode(it, null);
      const row = cat[key] || cat["etf_" + bare] || cat["stk_" + bare] || {};
      const codeUp = _xrayBareCode(it, row);
      const dispName = String((row && row.name) || it.name || codeUp || key);
      if (_xrayIsNonInvestable(it, key, row)) {
        nonInvestableItems.push({ key: key, code: codeUp, name: dispName, kind: String((row && row.kind) || it.kind || "benchmark") });
        if (/^crypto_/i.test(key) || DOC42_CRYPTO_CODES.indexOf(codeUp) !== -1) {
          cryptoHits.push(codeUp || dispName);
        }
      } else {
        investable.push({ item: it, key: key, row: row, codeUp: codeUp, dispName: dispName });
      }
    }

    if (!investable.length) {
      const emptyFlags = [];
      if (cryptoHits.length) {
        emptyFlags.push({
          id: "pboc_doc42",
          severity: "stop",
          title: "⛔ 银发〔2026〕42号涉币禁令",
          codes: cryptoHits,
          detail: "检出涉虚拟货币标的（" + cryptoHits.join("、") + "），依据《银发〔2026〕42号》境内禁止参与，配置严格 0%。",
        });
      }
      const emptyTerm = roundTo(principalRmb * Math.pow(1 + grossReturnPct / 100, horizonYears), 2);
      return {
        itemCount: 0,
        benchmarkCount: nonInvestableItems.length,
        nonInvestableItems: nonInvestableItems,
        regionBreakdown: [],
        currencyExposure: [],
        complianceFlags: emptyFlags,
        weightedTerPct: 0,
        feeAndTaxDrag: {
          years: horizonYears,
          principalRmb: roundTo(principalRmb, 2),
          grossReturnPct: roundTo(grossReturnPct, 2),
          weightedTerPct: 0,
          weightedTaxDragPct: 0,
          totalAnnualDragPct: 0,
          grossTerminalRmb: emptyTerm,
          netTerminalRmb: emptyTerm,
          feeOnlyDragRmb: 0,
          taxOnlyDragRmb: 0,
          compoundDragRmb: 0,
          compoundDragPct: 0,
        },
      };
    }

    // Determine normalized weights (explicit weight if positive, else equal-weight) over investable holdings only
    const rawWeights = investable.map(function (entry) {
      const w = _strictNum(entry.item.weight);
      return w !== null && w > 0 ? w : 1;
    });
    const wSum = rawWeights.reduce(function (a, b) { return a + b; }, 0) || 1;
    const normWeights = rawWeights.map(function (w) { return w / wSum; });

    const regionAcc = {};
    const currAcc = {};
    const goldAllowedHits = [];
    const goldBlockedHits = [];
    const premiumHits = [];
    const lofHits = [];
    let weightedTer = 0;
    let weightedTax = 0;

    for (let i = 0; i < investable.length; i++) {
      const entry = investable[i];
      const it = entry.item;
      const key = entry.key;
      const row = entry.row;
      const codeUp = entry.codeUp;
      const dispName = entry.dispName;
      const w = normWeights[i];
      const riskFlags = Array.isArray(row.risk_flags) ? row.risk_flags : (Array.isArray(it.risk_flags) ? it.risk_flags : []);

      // 1. Region & look-through currency
      const regKey = _xrayInferRegion(key, codeUp, row);
      if (!regionAcc[regKey]) regionAcc[regKey] = { key: regKey, label: REGION_META[regKey].label, count: 0, weight: 0, codes: [] };
      regionAcc[regKey].count += 1;
      regionAcc[regKey].weight += w;
      regionAcc[regKey].codes.push(codeUp || key);

      const curKey = _xrayInferCurrency(regKey, codeUp, row);
      if (!currAcc[curKey]) currAcc[curKey] = { key: curKey, label: CURRENCY_META[curKey].label, count: 0, weight: 0, codes: [] };
      currAcc[curKey].count += 1;
      currAcc[curKey].weight += w;
      currAcc[curKey].codes.push(codeUp || key);

      // 2. Compliance audits
      if (/^crypto_/i.test(key) || DOC42_CRYPTO_CODES.indexOf(codeUp) !== -1) {
        cryptoHits.push(codeUp || dispName);
      }

      const isGold = regKey === "gold";
      if (isGold) {
        const isMiner = row.gold_sub_type === "miner" || GOLD_MINER_CODES.indexOf(codeUp) !== -1;
        const isLowFeePhysical = allowedGoldSet.indexOf(codeUp) !== -1 && !isMiner;
        if (isLowFeePhysical) goldAllowedHits.push(codeUp);
        else goldBlockedHits.push(codeUp || dispName);
      }

      const itemPrem = _strictNum(it.iopv_premium_pct);
      const rowPrem = _strictNum(row.iopv_premium_pct);
      const iopvPrem = itemPrem !== null ? itemPrem : rowPrem;
      if ((iopvPrem !== null && iopvPrem >= 2.0) || riskFlags.indexOf("high_premium") !== -1) {
        premiumHits.push(codeUp + (iopvPrem !== null ? " (+" + iopvPrem.toFixed(2) + "%)" : ""));
      }

      if (
        LOF_DELISTING_CODES.indexOf(codeUp) !== -1 ||
        riskFlags.indexOf("szse_lof_delisting_proposal_2027") !== -1
      ) {
        lofHits.push(codeUp || dispName);
      }

      // 3. Weighted TER & tax drag
      weightedTer += w * _xrayInferTerPct(it, row, codeUp);
      weightedTax += w * _xrayInferTaxDragPct(it, row, regKey, codeUp);
    }

    const regionBreakdown = Object.keys(regionAcc).map(function (k) {
      const r = regionAcc[k];
      return { key: r.key, label: r.label, count: r.count, weightPct: roundTo(r.weight * 100, 2), codes: r.codes };
    }).sort(function (a, b) { return b.weightPct - a.weightPct; });

    const currencyExposure = Object.keys(currAcc).map(function (k) {
      const c = currAcc[k];
      return { key: c.key, label: c.label, count: c.count, weightPct: roundTo(c.weight * 100, 2), codes: c.codes };
    }).sort(function (a, b) { return b.weightPct - a.weightPct; });

    const complianceFlags = [];
    if (cryptoHits.length) {
      complianceFlags.push({
        id: "pboc_doc42",
        severity: "stop",
        title: "⛔ 银发〔2026〕42号涉币禁令",
        codes: cryptoHits,
        detail: "检出涉虚拟货币标的（" + cryptoHits.join("、") + "），依据《银发〔2026〕42号》境内禁止参与，配置严格 0%。",
      });
    }
    if (goldRedLight && goldBlockedHits.length) {
      complianceFlags.push({
        id: "gold_dual_track_blocked",
        severity: "stop",
        title: "⛔ 黄金双轨红灯锁（0%禁新买）",
        codes: goldBlockedHits,
        detail: "黄金右侧红灯期，金矿股/金矿基金或非白名单金类标的（" + goldBlockedHits.join("、") + "）新仓严格 0%。",
      });
    }
    if (goldRedLight && goldAllowedHits.length) {
      complianceFlags.push({
        id: "gold_dual_track_left_cap",
        severity: leftAllowed ? "warn" : "stop",
        title: leftAllowed ? "⚠️ 黄金左侧底仓受控放行" : "⛔ 黄金全线暂停新增",
        codes: goldAllowedHits,
        detail: leftAllowed
          ? "低费实物金（" + goldAllowedHits.join("/") + "）仅限左侧底仓上限 " + leftCapPct.toFixed(2) + "% 内分 3 批限价，右侧追涨锁 0%。"
          : "当前处于黄金全线暂停期（" + goldAllowedHits.join("/") + "），新增预算 0%。",
      });
    }
    if (premiumHits.length) {
      complianceFlags.push({
        id: "iopv_premium",
        severity: "stop",
        title: "⛔ 场内溢价 ≥ 2% 禁追预警",
        codes: premiumHits,
        detail: "检出高溢价场内基金（" + premiumHits.join("、") + "），严禁在溢价率达到或超过 2% 时场内追买。",
      });
    }
    if (lofHits.length) {
      complianceFlags.push({
        id: "lof_delisting",
        severity: "warn",
        title: "⚠️ 拟议退市 LOF 警示",
        codes: lofHits,
        detail: "检出深交所 2026-08-07 征求意见稿涉及的拟议 2027-12-31 退出清单 LOF（" + lofHits.join("、") + "），严防高溢价回落与流动性退潮风险。",
      });
    }
    if (regionBreakdown.length && regionBreakdown[0].weightPct >= 60 && investable.length >= 2) {
      complianceFlags.push({
        id: "region_concentration",
        severity: "warn",
        title: "⚠️ 单一区域集中度偏高",
        codes: regionBreakdown[0].codes,
        detail: regionBreakdown[0].label + "占比达 " + regionBreakdown[0].weightPct.toFixed(1) + "%（≥ 60%），建议结合多元渠道分散单一市场波动。",
      });
    }

    const rGross = grossReturnPct / 100;
    const totalDragRate = (weightedTer + weightedTax) / 100;
    const grossTerminal = principalRmb * Math.pow(1 + rGross, horizonYears);
    const netTerminal = principalRmb * Math.pow(Math.max(0.01, 1 + rGross - totalDragRate), horizonYears);
    const feeOnlyTerminal = principalRmb * Math.pow(Math.max(0.01, 1 + rGross - weightedTer / 100), horizonYears);
    const compoundDragRmb = Math.max(0, grossTerminal - netTerminal);
    const compoundDragPct = grossTerminal > 0 ? (compoundDragRmb / grossTerminal) * 100 : 0;

    return {
      itemCount: investable.length,
      benchmarkCount: nonInvestableItems.length,
      nonInvestableItems: nonInvestableItems,
      regionBreakdown: regionBreakdown,
      currencyExposure: currencyExposure,
      complianceFlags: complianceFlags,
      weightedTerPct: roundTo(weightedTer, 3),
      feeAndTaxDrag: {
        years: horizonYears,
        principalRmb: roundTo(principalRmb, 2),
        grossReturnPct: roundTo(grossReturnPct, 2),
        weightedTerPct: roundTo(weightedTer, 3),
        weightedTaxDragPct: roundTo(weightedTax, 3),
        totalAnnualDragPct: roundTo(weightedTer + weightedTax, 3),
        grossTerminalRmb: roundTo(grossTerminal, 2),
        netTerminalRmb: roundTo(netTerminal, 2),
        feeOnlyDragRmb: roundTo(Math.max(0, grossTerminal - feeOnlyTerminal), 2),
        taxOnlyDragRmb: roundTo(Math.max(0, feeOnlyTerminal - netTerminal), 2),
        compoundDragRmb: roundTo(compoundDragRmb, 2),
        compoundDragPct: roundTo(compoundDragPct, 3),
      },
    };
  }

  function computePortfolioCorrelationAndDrawdown(seriesList, opts) {
    const cfg = opts || {};
    const lookback = Math.max(20, Math.round(finiteOr(cfg.lookbackDays, 150)));
    const corrThreshold = finiteOr(cfg.corrThreshold, 0.75);
    const minOverlap = Math.max(5, Math.round(finiteOr(cfg.minOverlapDays, 20)));
    const valid = (Array.isArray(seriesList) ? seriesList : []).filter(function (s) {
      return s && Array.isArray(s.bars) && s.bars.length >= 2;
    });
    if (!valid.length) {
      return { status: "unavailable", message: "暂无可用历史 K 线分片用于测算组合相关性与回撤。" };
    }

    const retMaps = [];
    const allDatesSet = new Set();
    for (let i = 0; i < valid.length; i++) {
      const bars = valid[i].bars
        .filter(function (b) { return b && b.t && Number.isFinite(Number(b.c)) && Number(b.c) > 0; })
        .slice()
        .sort(function (a, b) { return String(a.t).localeCompare(String(b.t)); });
      const recent = bars.slice(-Math.max(lookback + 1, 2));
      const rMap = new Map();
      for (let j = 1; j < recent.length; j++) {
        const prevC = Number(recent[j - 1].c);
        const curC = Number(recent[j].c);
        if (prevC > 0 && Number.isFinite(curC)) {
          const r = (curC - prevC) / prevC;
          if (Number.isFinite(r)) {
            rMap.set(String(recent[j].t), r);
            allDatesSet.add(String(recent[j].t));
          }
        }
      }
      if (rMap.size > 0) {
        retMaps.push({
          id: String(valid[i].id || i),
          name: String(valid[i].name || valid[i].code || valid[i].id || ("标的" + (i + 1))),
          returns: rMap,
        });
      }
    }
    if (!retMaps.length) {
      return { status: "unavailable", message: "历史收盘数据不足，暂无法测算相关性与回撤。" };
    }

    // 1. Pairwise Pearson correlation over overlapping trading days
    const highCorrPairs = [];
    for (let i = 0; i < retMaps.length; i++) {
      for (let j = i + 1; j < retMaps.length; j++) {
        const a = retMaps[i].returns;
        const b = retMaps[j].returns;
        const xs = [];
        const ys = [];
        a.forEach(function (va, dt) {
          if (b.has(dt)) {
            xs.push(va);
            ys.push(b.get(dt));
          }
        });
        if (xs.length < minOverlap) continue;
        const n = xs.length;
        let sx = 0, sy = 0;
        for (let k = 0; k < n; k++) { sx += xs[k]; sy += ys[k]; }
        const mx = sx / n;
        const my = sy / n;
        let num = 0, dx2 = 0, dy2 = 0;
        for (let k = 0; k < n; k++) {
          const dx = xs[k] - mx;
          const dy = ys[k] - my;
          num += dx * dy;
          dx2 += dx * dx;
          dy2 += dy * dy;
        }
        const denom = Math.sqrt(dx2 * dy2);
        if (!(denom > 1e-12)) continue;
        const corr = num / denom;
        if (Number.isFinite(corr) && corr >= corrThreshold) {
          highCorrPairs.push({
            idA: retMaps[i].id,
            idB: retMaps[j].id,
            nameA: retMaps[i].name,
            nameB: retMaps[j].name,
            corr: roundTo(corr, 3),
            overlapDays: n,
          });
        }
      }
    }
    highCorrPairs.sort(function (a, b) { return b.corr - a.corr; });

    // 2. Equal-weight portfolio equity curve & max drawdown over recent lookback trading days
    const dates = Array.from(allDatesSet).sort().slice(-lookback);
    const portRets = [];
    let equity = 1.0;
    let peak = 1.0;
    let peakDate = dates[0] || "";
    let maxDd = 0.0;
    let maxDdPeakDate = peakDate;
    let maxDdTroughDate = peakDate;
    let curDd = 0.0;

    for (let d = 0; d < dates.length; d++) {
      const dt = dates[d];
      let sumR = 0;
      let cnt = 0;
      for (let i = 0; i < retMaps.length; i++) {
        if (retMaps[i].returns.has(dt)) {
          sumR += retMaps[i].returns.get(dt);
          cnt += 1;
        }
      }
      if (cnt === 0) continue;
      const rPort = sumR / cnt;
      portRets.push(rPort);
      equity *= (1 + rPort);
      if (equity > peak) {
        peak = equity;
        peakDate = dt;
      }
      curDd = peak > 0 ? ((equity / peak) - 1) * 100 : 0;
      if (curDd < maxDd) {
        maxDd = curDd;
        maxDdPeakDate = peakDate;
        maxDdTroughDate = dt;
      }
    }

    let annVolPct = null;
    if (portRets.length >= 10) {
      const meanR = portRets.reduce(function (a, b) { return a + b; }, 0) / portRets.length;
      const variance = portRets.reduce(function (acc, v) { return acc + (v - meanR) * (v - meanR); }, 0) / (portRets.length - 1);
      annVolPct = roundTo(Math.sqrt(Math.max(0, variance) * 252) * 100, 2);
    }

    return {
      status: "ok",
      coveredCount: retMaps.length,
      sampleDays: portRets.length,
      maxDrawdownPct: roundTo(maxDd, 2),
      currentDrawdownPct: roundTo(curDd, 2),
      peakDate: maxDdPeakDate,
      troughDate: maxDdTroughDate,
      annualizedVolPct: annVolPct,
      highCorrPairs: highCorrPairs,
    };
  }

  const GIRWatchlistXRay = {
    LOW_FEE_GOLD_CODES: LOW_FEE_GOLD_CODES,
    DOC42_CRYPTO_CODES: DOC42_CRYPTO_CODES,
    LOF_DELISTING_CODES: LOF_DELISTING_CODES,
    computeWatchlistXRay: computeWatchlistXRay,
    computePortfolioCorrelationAndDrawdown: computePortfolioCorrelationAndDrawdown,
  };

  const GIRCalculators = {
    CSRC_2026_SALES_FEE_CAPS: CSRC_2026_SALES_FEE_CAPS,
    FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB: FIRST_MORTGAGE_IIT_DEDUCTION_MONTHLY_RMB,
    FIRST_MORTGAGE_IIT_DEDUCTION_ANNUAL_RMB: FIRST_MORTGAGE_IIT_DEDUCTION_ANNUAL_RMB,
    PERSONAL_PENSION_EARLY_TRIGGERS: PERSONAL_PENSION_EARLY_TRIGGERS,
    LOW_FEE_GOLD_CODES: LOW_FEE_GOLD_CODES,
    DOC42_CRYPTO_CODES: DOC42_CRYPTO_CODES,
    LOF_DELISTING_CODES: LOF_DELISTING_CODES,
    computeWatchlistXRay: computeWatchlistXRay,
    computePortfolioCorrelationAndDrawdown: computePortfolioCorrelationAndDrawdown,
    solveIrr: solveIrr,
    allocateLargestRemainder: allocateLargestRemainder,
    walletFiveBucketPlan: walletFiveBucketPlan,
    simulateCrsAnnualLossAsymmetry: simulateCrsAnnualLossAsymmetry,
    qdiiQueueOpportunityCost: qdiiQueueOpportunityCost,
    sevenRouteComparison: sevenRouteComparison,
    pensionEetBenefit: pensionEetBenefit,
    personalPensionLifecycleIrr: personalPensionLifecycleIrr,
    fundAcBreakeven: fundAcBreakeven,
    csrc2026ShareClassCompare: csrc2026ShareClassCompare,
    mortgagePrepayHurdle: mortgagePrepayHurdle,
    mortgageComparison: mortgageComparison,
    optimalMortgageTailPrincipal: optimalMortgageTailPrincipal,
    insuranceIrr: insuranceIrr,
    insuranceDividendStress4Scenarios: insuranceDividendStress4Scenarios,
    annuityMultiCashflowIrr: annuityMultiCashflowIrr,
    fxDepositBreakeven: fxDepositBreakeven,
    fxDualTrackPnl: fxDualTrackPnl,
    reverseRepoHolidayArbitrage: reverseRepoHolidayArbitrage,
    initHouseholdCalculators: initHouseholdCalculators,
    registerPwaServiceWorker: registerPwaServiceWorker,
  };

  if (globalScope) {
    globalScope.GIRCalculators = GIRCalculators;
    globalScope.GIRWatchlistXRay = GIRWatchlistXRay;
  }
  if (typeof module === "object" && module && module.exports) {
    module.exports = GIRCalculators;
  }
  if (typeof document !== "undefined") {
    initHouseholdCalculators();
    registerPwaServiceWorker();
  }
})(typeof window !== "undefined" ? window : globalThis);
