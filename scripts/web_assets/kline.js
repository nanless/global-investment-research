/* ==========================================================================
   Global Investment Research Portal — Interactive K-Line & Indicators Engine
   Zero External Dependencies | Dual-Layer HiDPI Canvas2D | Light + Dark Sync
   ========================================================================== */
(function () {
  "use strict";

  const COLOR_STORAGE_KEY = "gir_kline_color";
  const CRYPTO_ASSET_RE = /^(?:crypto_|stk_(?:MSTR|COIN)$)/i;
  const GOLD_ASSET_RE =
    /(?:^cmd_(?:XAU|GC|AU0|Au9999|AuTD)$|^(?:etf|stk)_(?:518660|518880|518850|159934|159937|518800|517520|159562|02840(?:\.HK)?|03081(?:\.HK)?|09840(?:\.HK)?|01929(?:\.HK)?|06181(?:\.HK)?|02899(?:\.HK)?|601899|600547|600489|GLD|IAU|IAUM|GLDM|IGLN|GDX|GDXJ|SGOL|BAR|SGLN|NEM|FCX)$|黄金|金矿|沪金|现货金|期金|Au99|Au\(T\+D\))/i;

  const goldBenchmark = /^cmd_(?:XAU|GC|AU0|Au9999)$/i;
  const goldPolicy = (function () {
    try {
      if (typeof document === "undefined") return {};
      const el = document.getElementById("gold-policy");
      return el ? JSON.parse(el.textContent || "{}") : {};
    } catch (_) { return {}; }
  })();

  function eligiblePhysicalGold(symbolId, dt) {
    return !!(dt && dt.gold_sub_type === "physical" && !dt.hard_block &&
      (dt.left_tier === "strong_dip" || dt.left_tier === "staged_value") &&
      Date.now() < Date.parse(goldPolicy.expires_at) && goldPolicy.right_locked === true && !goldPolicy.hard_halted &&
      isFiniteNum(goldPolicy.left_cap_pct) && goldPolicy.left_cap_pct > 0 && goldPolicy.left_cap_pct <= 7 &&
      Array.isArray(goldPolicy.left_codes) && goldPolicy.left_codes.some(code => symbolId === "etf_" + code));
  }

  const manifestCache = new Map();
  const shardCache = new Map();
  const SHARD_CACHE_LIMIT = 3;
  const activeInstances = new Set();

  function escHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isFiniteNum(v) {
    return typeof v === "number" && Number.isFinite(v);
  }

  const PROVIDER_LABELS = {
    tencent_newfqkline: "公开复权日线",
    tencent_fqkline: "公开复权日线",
    tencent_usfqkline: "公开复权日线",
    tencent_hkfqkline: "公开复权日线",
    sina_fut: "公开期货/外汇日线",
    sina_fx: "公开期货/外汇日线",
    sina_bj: "公开期货/外汇日线",
    sina_us: "公开期货/外汇日线",
    sina_hq: "公开期货/外汇日线",
    sina_forex: "公开期货/外汇日线",
    sina_global_futures: "公开期货/外汇日线",
    sina_inner_futures: "公开期货/外汇日线",
    sina_cn_kline: "公开行情日线",
    sina_us_kline: "公开行情日线",
    sge_daily: "上金所日线",
    sge_dailyhq: "上金所日线",
    sge: "上金所日线",
    cboe_csv: "Cboe官方日线",
    cboe_vix_csv: "Cboe官方日线",
    cboe: "Cboe官方日线",
    us_treasury_csv: "美国财政部官曲",
    us_treasury: "美国财政部官曲",
    treasury: "美国财政部官曲",
    chinabond: "中债/中证官曲",
    csindex: "中债/中证官曲",
    csindex_perf: "中债/中证官曲",
    eastmoney_cgb: "中债/中证官曲",
    ft_batch: "离岸ETF日线",
    ft_chartapi: "离岸ETF日线",
    ft: "离岸ETF日线",
    yahoo_lse_usd: "雅虎财经（伦交所美元）",
    coinbase: "离岸现货参考(只读)",
    coinbase_candles: "离岸现货参考(只读)",
    cnbc_harmony: "国际公开日线",
  };

  function fmtProviderLabel(raw) {
    const s = String(raw || "").trim();
    if (!s) return "";
    const key = s.toLowerCase();
    if (Object.prototype.hasOwnProperty.call(PROVIDER_LABELS, key)) {
      return PROVIDER_LABELS[key];
    }
    if (key.startsWith("tencent_")) return "公开复权日线";
    if (key.startsWith("sina_")) return "公开期货/外汇日线";
    if (key.startsWith("sge")) return "上金所日线";
    if (key.startsWith("cboe")) return "Cboe官方日线";
    if (key.startsWith("us_treasury") || key.startsWith("treasury")) return "美国财政部官曲";
    if (key.startsWith("chinabond") || key.startsWith("csindex") || key.startsWith("eastmoney_cgb")) {
      return "中债/中证官曲";
    }
    if (key.startsWith("ft_") || key === "ft") return "离岸ETF日线";
    if (key.startsWith("coinbase")) return "离岸现货参考(只读)";
    if (key.startsWith("cnbc")) return "国际公开日线";
    if (key === "unknown" || key === "cached") return "公开行情日线";
    if (/^[a-z0-9_.-]+$/i.test(s) && s.indexOf("_") !== -1) return "公开行情日线";
    return s;
  }

  function isCryptoReadOnly(id) {
    return CRYPTO_ASSET_RE.test(String(id || "").trim());
  }

  function isGoldAsset(idOrCode, name) {
    const a = String(idOrCode || "").trim();
    const b = String(name || "").trim();
    return GOLD_ASSET_RE.test(a) || GOLD_ASSET_RE.test(b);
  }

  function isGlobalGoldRedLight() {
    return document.body && document.body.getAttribute("data-gold-red-light") === "1";
  }

  function getColorConvention() {
    try {
      const v = localStorage.getItem(COLOR_STORAGE_KEY);
      if (v === "us" || v === "cn" || v === "cvd") return v;
    } catch (_) {}
    return "cn";
  }

  function setColorConvention(mode) {
    const raw = String(mode || "").trim().toLowerCase();
    const next =
      raw === "us" || raw === "intl"
        ? "us"
        : raw === "cvd" || raw === "cb"
        ? "cvd"
        : "cn";
    try {
      localStorage.setItem(COLOR_STORAGE_KEY, next);
    } catch (_) {}
    if (typeof document !== "undefined" && document.documentElement && document.documentElement.dataset) {
      document.documentElement.dataset.colorMode = next;
    }
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent("gir:kline-color", { detail: { mode: next } }));
    }
  }

  if (typeof document !== "undefined" && document.documentElement && document.documentElement.dataset) {
    document.documentElement.dataset.colorMode = getColorConvention();
  }

  function getBasePrefix(explicitBase) {
    if (typeof explicitBase === "string") return explicitBase;
    return (typeof document !== "undefined" && document.body && document.body.getAttribute("data-base-prefix")) || "";
  }

  function getThemePalette(colorConv) {
    const isDark =
      typeof document !== "undefined" &&
      document.documentElement &&
      typeof document.documentElement.getAttribute === "function" &&
      document.documentElement.getAttribute("data-theme") === "dark";
    const red = isDark ? "#f87171" : "#c81e1e";
    const green = isDark ? "#34d399" : "#0d7a5f";
    const redFade = isDark ? "rgba(248,113,113,0.42)" : "rgba(200,30,30,0.38)";
    const greenFade = isDark ? "rgba(52,211,153,0.42)" : "rgba(13,122,95,0.38)";
    const cvdUp = isDark ? "#56B4E9" : "#0072B2";
    const cvdDown = isDark ? "#F08C4B" : "#D55E00";
    const cvdUpFade = isDark ? "rgba(86,180,233,0.42)" : "rgba(0,114,178,0.36)";
    const cvdDownFade = isDark ? "rgba(240,140,75,0.42)" : "rgba(213,94,0,0.36)";
    const up = colorConv === "cvd" ? cvdUp : colorConv === "us" ? green : red;
    const down = colorConv === "cvd" ? cvdDown : colorConv === "us" ? red : green;
    const upFade = colorConv === "cvd" ? cvdUpFade : colorConv === "us" ? greenFade : redFade;
    const downFade = colorConv === "cvd" ? cvdDownFade : colorConv === "us" ? redFade : greenFade;

    return {
      isDark: isDark,
      bg: isDark ? "#151a23" : "#ffffff",
      subLegendBg: isDark ? "rgba(18,24,36,0.75)" : "rgba(255,255,255,0.72)",
      grid: isDark ? "#253042" : "#ebe5d9",
      axisLine: isDark ? "#334155" : "#d9d1c2",
      axisText: isDark ? "#9aa5b4" : "#645f57",
      crosshair: isDark ? "#64748b" : "#8c857a",
      pillBg: isDark ? "#e2e8f0" : "#171716",
      pillText: isDark ? "#0f131a" : "#fffefb",
      up: up,
      down: down,
      upFade: upFade,
      downFade: downFade,
      ma5: isDark ? "#fbbf24" : "#b45309",
      ma10: isDark ? "#60a5fa" : "#1d4ed8",
      ma20: isDark ? "#c084fc" : "#7c3aed",
      ma60: isDark ? "#2dd4bf" : "#0d6963",
      ma120: isDark ? "#f472b6" : "#be185d",
      ema12: isDark ? "#fb923c" : "#ea580c",
      ema26: isDark ? "#a3e635" : "#4d7c0f",
      areaTop: isDark ? "rgba(96,165,250,0.24)" : "rgba(29,78,216,0.18)",
      areaBot: isDark ? "rgba(96,165,250,0.0)" : "rgba(29,78,216,0.0)",
      eventDot: isDark ? "#fbbf24" : "#d97706",
      eventLine: isDark ? "rgba(251,191,36,0.34)" : "rgba(217,119,6,0.28)",
      eventBadgeBg: isDark ? "rgba(21,26,35,0.94)" : "rgba(255,251,235,0.96)",
      eventBadgeBorder: isDark ? "rgba(251,191,36,0.68)" : "rgba(217,119,6,0.58)",
      eventBadgeText: isDark ? "#fde68a" : "#92400e",
      bollStroke: isDark ? "#60a5fa" : "#2563eb",
      bollFill: isDark ? "rgba(96,165,250,0.10)" : "rgba(37,99,235,0.07)",
      anchorFill: isDark ? "rgba(45,212,191,0.14)" : "rgba(4,120,87,0.11)",
      anchorStroke: isDark ? "#2dd4bf" : "#047857",
      anchorLockFill: isDark ? "rgba(251,191,36,0.13)" : "rgba(168,93,4,0.10)",
      anchorLockStroke: isDark ? "#fbbf24" : "#a85d04",
      zoneOver: isDark ? "rgba(248,113,113,0.08)" : "rgba(200,30,30,0.05)",
      zoneUnder: isDark ? "rgba(45,212,191,0.08)" : "rgba(13,122,95,0.05)",
    };
  }

  /* ------------------------------------------------------------------------
     1. Manifest & Sharded Static JSON Loader (Allowlist + Memory Cache)
     ------------------------------------------------------------------------ */
  function fetchJson(url, cache) {
    return fetch(url, { cache: cache }).then(function (response) {
      return response.ok ? response.json() : null;
    }).catch(function () {
      return null;
    });
  }

  function loadManifest(basePath) {
    const bp = getBasePrefix(basePath);
    const url = bp + "assets/klines/manifest.json";
    if (manifestCache.has(url)) return manifestCache.get(url);
    // Pin the initial publication for this page view after HTTP revalidation.
    const p = fetchJson(url, "no-cache")
      .then(function (data) {
        if (!data || typeof data !== "object" || !Array.isArray(data.catalog)) return null;
        const versioned = data.catalog.length >= 100 || "edition_id" in data || "generated_at_cst" in data;
        if (versioned && (
          typeof data.edition_id !== "string" || !data.edition_id.trim() ||
          typeof data.generated_at_cst !== "string" || !data.generated_at_cst.trim()
        )) return null;
        const byId = new Map();
        const byIdLower = new Map();
        const byCode = new Map();
        const byDossier = new Map();
        const byDossierLower = new Map();
        data.catalog.forEach(function (item) {
          if (!item || typeof item !== "object" || !item.id) return;
          const idStr = String(item.id);
          if (idStr.startsWith("etf_") && item.name) {
            item.name = item.name.replace(/（红灯锁[^）]*）$/, "");
          }
          const ticker = window.GIRWatchCatalog?.[idStr]?.listing_code;
          if (ticker && item.currency === "USD") {
            item.listing_code = ticker;
            byCode.set(ticker, item);
          }
          byId.set(idStr, item);
          byIdLower.set(idStr.toLowerCase(), item);
          if (item.code) byCode.set(String(item.code).toUpperCase(), item);
          if (item.dossier_key) {
            const dk = String(item.dossier_key);
            byDossier.set(dk, item);
            byDossierLower.set(dk.toLowerCase(), item);
          }
        });
        data._byId = byId;
        data._byIdLower = byIdLower;
        data._byCode = byCode;
        data._byDossier = byDossier;
        data._byDossierLower = byDossierLower;
        if (data.schema_version !== "1.0" || !data.generated_at_cst) return data;
        const clockUrl = bp + "assets/kline-quote-clock.json?v=" +
          encodeURIComponent(data.edition_id + "@" + data.generated_at_cst);
        return fetchJson(clockUrl, "no-cache").then(function (clock) {
          if (clock && clock.edition_id === data.edition_id &&
              clock.generated_at_cst === data.generated_at_cst && clock.rows) {
            data.catalog.forEach(function (item) {
              const note = item && clock.rows[item.id];
              if (note && note.day === item.latest_date) {
                item.quoteClock = note;
                item.snapshotTime = data.generated_at_cst.slice(0, 16).replace("T", " ");
              }
            });
          }
          return data;
        });
      })
      .then(function (data) {
        if (!data) manifestCache.delete(url);
        return data;
      });
    manifestCache.set(url, p);
    return p;
  }

  function resolveCatalogItem(manifest, symbolId) {
    if (!manifest || !symbolId) return null;
    const raw = String(symbolId).trim();
    if (!raw) return null;
    if (manifest._byId && manifest._byId.has(raw)) return manifest._byId.get(raw);
    const low = raw.toLowerCase();
    if (manifest._byIdLower && manifest._byIdLower.has(low)) return manifest._byIdLower.get(low);
    if (manifest._byDossier && manifest._byDossier.has(raw)) return manifest._byDossier.get(raw);
    if (manifest._byDossierLower && manifest._byDossierLower.has(low)) return manifest._byDossierLower.get(low);
    const up = raw.toUpperCase();
    if (manifest._byCode && manifest._byCode.has(up)) return manifest._byCode.get(up);
    if (manifest._byId && manifest._byId.has("stk_" + raw)) return manifest._byId.get("stk_" + raw);
    if (manifest._byId && manifest._byId.has("stk_" + up)) return manifest._byId.get("stk_" + up);
    if (manifest._byIdLower && manifest._byIdLower.has("stk_" + low)) return manifest._byIdLower.get("stk_" + low);
    if (manifest._byId && manifest._byId.has("etf_" + raw)) return manifest._byId.get("etf_" + raw);
    if (manifest._byId && manifest._byId.has("etf_" + up)) return manifest._byId.get("etf_" + up);
    if (manifest._byIdLower && manifest._byIdLower.has("etf_" + low)) return manifest._byIdLower.get("etf_" + low);
    // Strip prefix like "a-share:600036" -> "600036"
    const colonIdx = raw.indexOf(":");
    if (colonIdx > 0) {
      const bare = raw.slice(colonIdx + 1).trim();
      const bareLow = bare.toLowerCase();
      if (manifest._byId && manifest._byId.has("stk_" + bare)) return manifest._byId.get("stk_" + bare);
      if (manifest._byIdLower && manifest._byIdLower.has("stk_" + bareLow)) return manifest._byIdLower.get("stk_" + bareLow);
      if (manifest._byCode && manifest._byCode.has(bare.toUpperCase())) return manifest._byCode.get(bare.toUpperCase());
    }
    return null;
  }

  function loadShardFile(shardFile, shardKey, basePath, manifest) {
    if (typeof shardFile !== "string" || !/^[A-Za-z0-9_.-]+\.json$/.test(shardFile)) {
      return Promise.resolve(null);
    }
    const bp = getBasePrefix(basePath);
    const versioned = !!manifest.edition_id;
    const version = versioned
      ? "?v=" + encodeURIComponent(manifest.edition_id + "@" + manifest.generated_at_cst) : "";
    const url = bp + "assets/klines/" + shardFile + version;
    if (shardCache.has(url)) {
      const hit = shardCache.get(url);
      shardCache.delete(url);
      shardCache.set(url, hit);
      return hit;
    }

    function matchesPublication(data) {
      return !versioned || (data.shard === shardKey &&
        data.edition_id === manifest.edition_id && data.generated_at_cst === manifest.generated_at_cst);
    }

    const p = fetchJson(url, "default").then(function (data) {
      if (!data || matchesPublication(data)) return data;
      // A deployment or intermediate cache can briefly serve a different shard.
      return fetchJson(url, "reload").then(function (reloaded) {
        if (reloaded && matchesPublication(reloaded)) return reloaded;
        if (reloaded) {
          const manifestUrl = bp + "assets/klines/manifest.json";
          const held = manifestCache.get(manifestUrl);
          if (held) held.then(function (current) {
            if (current === manifest && manifestCache.get(manifestUrl) === held) manifestCache.delete(manifestUrl);
          });
        }
        return null;
      });
    }).then(function (data) {
      if (data && data.series && typeof data.series === "object" && !Array.isArray(data.series)) return data;
      shardCache.delete(url);
      return null;
    });
    shardCache.set(url, p);
    while (shardCache.size > SHARD_CACHE_LIMIT) {
      const oldestKey = shardCache.keys().next().value;
      shardCache.delete(oldestKey);
    }
    return p;
  }

  function readInlineKlineEvents() {
    if (typeof document === "undefined" || typeof document.getElementById !== "function") {
      return [];
    }
    try {
      const el = document.getElementById("kline-events-data");
      if (el) {
        const raw = JSON.parse(el.textContent || "[]");
        if (Array.isArray(raw)) return raw;
        if (raw && typeof raw === "object") {
          if (
            Array.isArray(raw.events) ||
            Array.isArray(raw.global) ||
            (raw.by_symbol && typeof raw.by_symbol === "object")
          ) {
            return raw;
          }
        }
        return [];
      }
      const bridgeEl = document.getElementById("kline-meta-bridge");
      if (bridgeEl) {
        const bridgeObj = JSON.parse(bridgeEl.textContent || "{}");
        if (bridgeObj && Array.isArray(bridgeObj._events) && bridgeObj._events.length) {
          return bridgeObj._events;
        }
      }
    } catch (_) {}
    return [];
  }

  function loadKlineEvents() {
    return Promise.resolve(readInlineKlineEvents());
  }

  function matchEventsForSymbol(payload, symbolId) {
    const byDate = new Map();
    if (!payload || !symbolId) return byDate;
    const sym = String(symbolId).trim();
    const symLow = sym.toLowerCase();
    const rawList = [];
    if (Array.isArray(payload)) {
      rawList.push.apply(rawList, payload);
    } else {
      if (Array.isArray(payload.events)) rawList.push.apply(rawList, payload.events);
      if (Array.isArray(payload.global)) rawList.push.apply(rawList, payload.global);
      if (payload.by_symbol && typeof payload.by_symbol === "object") {
        const direct = payload.by_symbol[sym] || payload.by_symbol[symLow];
        if (Array.isArray(direct)) rawList.push.apply(rawList, direct);
      }
    }
    rawList.forEach(function (ev) {
      if (!ev || typeof ev !== "object") return;
      const dt = String(ev.date || ev.t || "").trim().slice(0, 10);
      const title = String(ev.title || ev.label || "").trim();
      if (!dt || !title) return;
      const syms = Array.isArray(ev.symbols) ? ev.symbols : Array.isArray(ev.symbol_ids) ? ev.symbol_ids : null;
      if (syms && syms.length > 0) {
        const matched = syms.some(function (s) {
          const sl = String(s || "").trim().toLowerCase();
          return sl === "*" || sl === "all" || sl === symLow;
        });
        if (!matched) return;
      }
      const rawUrl = typeof ev.url === "string" ? ev.url : (typeof ev.source_url === "string" ? ev.source_url : "");
      const safeUrl = /^https:\/\//i.test(rawUrl.trim()) ? rawUrl.trim() : "";
      const norm = {
        date: dt,
        title: title,
        summary: String(ev.summary || ev.note || "").trim(),
        category: String(ev.category || "").trim(),
        kind: String(ev.kind || "event").trim(),
        url: safeUrl,
      };
      if (!byDate.has(dt)) byDate.set(dt, []);
      byDate.get(dt).push(norm);
    });
    return byDate;
  }

  function sanitizeBars(rawBars, symbolId) {
    if (!Array.isArray(rawBars)) return [];
    const allowSignedClose = /^(rate_|spread_)/.test(symbolId);
    const out = [];
    for (let i = 0; i < rawBars.length; i++) {
      const b = rawBars[i];
      if (!Array.isArray(b) || b.length < 5) continue;
      if (b.slice(1, 5).some(function (value) {
        return typeof value !== "number" && !(typeof value === "string" && value.trim());
      })) continue;
      const dt = String(b[0] || "").trim();
      const o = Number(b[1]);
      const h = Number(b[2]);
      const l = Number(b[3]);
      const c = Number(b[4]);
      const vRaw = b.length >= 6 && b[5] != null ? Number(b[5]) : null;
      const v = vRaw != null && Number.isFinite(vRaw) && vRaw >= 0 ? vRaw : null;
      if (!dt || !Number.isFinite(o) || !Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(c)) continue;
      if ((!allowSignedClose && c <= 0) || h < l) continue;
      out.push({ t: dt, o: o, h: h, l: l, c: c, v: v });
    }
    return out;
  }

  function loadSeries(symbolId, basePath) {
    return loadManifest(basePath).then(function (manifest) {
      if (!manifest) return { status: "no_manifest", meta: null, series: null, bars: [] };
      const item = resolveCatalogItem(manifest, symbolId);
      if (!item) return { status: "not_found", meta: null, series: null, bars: [] };
      const shardMap = manifest.shards || {};
      const shardKey = item.shard || "core";
      const shardEntry = shardMap[shardKey];
      const shardFile =
        typeof shardEntry === "string"
          ? shardEntry
          : shardEntry && typeof shardEntry === "object" && typeof shardEntry.file === "string"
          ? shardEntry.file
          : shardKey.endsWith(".json")
          ? shardKey
          : shardKey + ".json";
      return loadShardFile(shardFile, shardKey, basePath, manifest).then(function (shardData) {
        if (!shardData || !shardData.series || !shardData.series[item.id]) {
          return { status: "missing_series", meta: item, series: null, bars: [] };
        }
        const ser = shardData.series[item.id];
        const bars = sanitizeBars(ser.bars, item.id);
        return {
          status: bars.length > 0 ? "ok" : "empty_bars",
          meta: item,
          series: ser,
          bars: bars,
          manifest: manifest,
        };
      });
    });
  }

  /* ------------------------------------------------------------------------
     2. Technical Indicators Engine (Computed Over Full bars[0..N-1])
     ------------------------------------------------------------------------ */
  function calcSMA(values, period) {
    const n = values.length;
    const out = new Array(n).fill(null);
    if (period <= 0 || n < period) return out;
    let sum = 0;
    let validCount = 0;
    for (let i = 0; i < n; i++) {
      const v = values[i];
      if (isFiniteNum(v)) {
        sum += v;
        validCount++;
      }
      if (i >= period) {
        const old = values[i - period];
        if (isFiniteNum(old)) {
          sum -= old;
          validCount--;
        }
      }
      if (i >= period - 1 && validCount === period) {
        const avg = sum / period;
        out[i] = Number.isFinite(avg) ? avg : null;
      }
    }
    return out;
  }

  function calcEMA(values, period) {
    const n = values.length;
    const out = new Array(n).fill(null);
    if (period <= 0 || n === 0) return out;
    const k = 2 / (period + 1);
    let ema = null;
    for (let i = 0; i < n; i++) {
      const v = values[i];
      if (!isFiniteNum(v)) continue;
      ema = ema === null ? v : v * k + ema * (1 - k);
      out[i] = Number.isFinite(ema) ? ema : null;
    }
    return out;
  }

  function calcBOLL(closes, period, mult) {
    const n = closes.length;
    const mid = calcSMA(closes, period);
    const upper = new Array(n).fill(null);
    const lower = new Array(n).fill(null);
    for (let i = period - 1; i < n; i++) {
      const m = mid[i];
      if (!isFiniteNum(m)) continue;
      let sq = 0;
      for (let j = i - period + 1; j <= i; j++) {
        const d = closes[j] - m;
        sq += d * d;
      }
      const sd = Math.sqrt(sq / period);
      if (Number.isFinite(sd)) {
        upper[i] = m + mult * sd;
        lower[i] = m - mult * sd;
      }
    }
    return { mid: mid, upper: upper, lower: lower };
  }

  function calcMACD(closes) {
    const n = closes.length;
    const ema12 = calcEMA(closes, 12);
    const ema26 = calcEMA(closes, 26);
    const dif = new Array(n).fill(null);
    for (let i = 0; i < n; i++) {
      if (isFiniteNum(ema12[i]) && isFiniteNum(ema26[i])) {
        dif[i] = ema12[i] - ema26[i];
      }
    }
    const dea = calcEMA(dif, 9);
    const hist = new Array(n).fill(null);
    for (let i = 0; i < n; i++) {
      if (isFiniteNum(dif[i]) && isFiniteNum(dea[i])) {
        hist[i] = 2 * (dif[i] - dea[i]);
      }
    }
    return { dif: dif, dea: dea, hist: hist, ema12: ema12, ema26: ema26 };
  }

  function calcRSI(closes, period) {
    const n = closes.length;
    const out = new Array(n).fill(null);
    if (n <= period) return out;
    let avgG = 0;
    let avgL = 0;
    for (let i = 1; i <= period; i++) {
      const diff = closes[i] - closes[i - 1];
      if (diff > 0) avgG += diff;
      else avgL += -diff;
    }
    avgG /= period;
    avgL /= period;
    out[period] = avgL === 0 ? (avgG === 0 ? 50 : 100) : 100 - 100 / (1 + avgG / avgL);
    for (let i = period + 1; i < n; i++) {
      const diff = closes[i] - closes[i - 1];
      const g = diff > 0 ? diff : 0;
      const l = diff < 0 ? -diff : 0;
      avgG = (avgG * (period - 1) + g) / period;
      avgL = (avgL * (period - 1) + l) / period;
      const rsi = avgL === 0 ? (avgG === 0 ? 50 : 100) : 100 - 100 / (1 + avgG / avgL);
      out[i] = Number.isFinite(rsi) ? rsi : null;
    }
    return out;
  }

  function calcKDJ(bars) {
    const n = bars.length;
    const kArr = new Array(n).fill(null);
    const dArr = new Array(n).fill(null);
    const jArr = new Array(n).fill(null);
    let kVal = 50;
    let dVal = 50;
    for (let i = 0; i < n; i++) {
      let hi = -Infinity;
      let lo = Infinity;
      const s = Math.max(0, i - 8);
      for (let j = s; j <= i; j++) {
        if (bars[j].h > hi) hi = bars[j].h;
        if (bars[j].l < lo) lo = bars[j].l;
      }
      const rsv = hi === lo ? 50 : ((bars[i].c - lo) / (hi - lo)) * 100;
      kVal = (2 / 3) * kVal + (1 / 3) * rsv;
      dVal = (2 / 3) * dVal + (1 / 3) * kVal;
      const jVal = 3 * kVal - 2 * dVal;
      kArr[i] = Number.isFinite(kVal) ? kVal : null;
      dArr[i] = Number.isFinite(dVal) ? dVal : null;
      jArr[i] = Number.isFinite(jVal) ? jVal : null;
    }
    return { k: kArr, d: dArr, j: jArr };
  }

  function calcATR(bars, period) {
    const n = bars.length;
    const tr = new Array(n).fill(null);
    const atr = new Array(n).fill(null);
    for (let i = 0; i < n; i++) {
      if (i === 0) {
        tr[i] = bars[i].h - bars[i].l;
      } else {
        const pc = bars[i - 1].c;
        tr[i] = Math.max(bars[i].h - bars[i].l, Math.abs(bars[i].h - pc), Math.abs(bars[i].l - pc));
      }
    }
    if (n >= period) {
      let sum = 0;
      for (let i = 0; i < period; i++) sum += tr[i];
      let prev = sum / period;
      atr[period - 1] = prev;
      for (let i = period; i < n; i++) {
        prev = (prev * (period - 1) + tr[i]) / period;
        atr[i] = Number.isFinite(prev) ? prev : null;
      }
    }
    return atr;
  }

  function calcBIAS(closes, ma20) {
    const n = closes.length;
    const out = new Array(n).fill(null);
    for (let i = 0; i < n; i++) {
      if (isFiniteNum(ma20[i]) && ma20[i] !== 0) {
        const b = ((closes[i] - ma20[i]) / ma20[i]) * 100;
        out[i] = Number.isFinite(b) ? b : null;
      }
    }
    return out;
  }

  /* ------------------------------------------------------------------------
     2B. Institutional Overlays: Ratio, 27-Pair A/H Premium, Viewport 0% Rebase & Drawdown
     ------------------------------------------------------------------------ */
  const RATIO_PRESETS = [
    { id: "GDX/GLD", label: "GDX/GLD（金矿/实物金）", numId: "etf_GDX", denId: "etf_GLD" },
    { id: "XAU/XAG", label: "XAU/XAG（金银比）", numId: "cmd_XAU", denId: "cmd_XAG" },
    { id: "HG/XAU", label: "HG/XAU（铜金比）", numId: "cmd_HG", denId: "cmd_XAU" },
    { id: "RSP/SPX", label: "RSP/SPX（标普等权/标普）", numId: "etf_RSP", denId: "idx_SPX" },
    { id: "HSI/CSI300", label: "HSI/CSI300（恒指/沪深300）", numId: "idx_hkHSI", denId: "idx_sh000300" },
  ];

  const REBASE_BENCHMARKS = [
    { id: "idx_sh000001", label: "上证指数" },
    { id: "idx_sh000300", label: "沪深300" },
    { id: "idx_hkHSI", label: "恒生指数" },
    { id: "idx_SPX", label: "标普500" },
    { id: "idx_NDX", label: "纳指100" },
    { id: "cmd_XAU", label: "伦敦现货黄金" },
  ];

  function _barDateAndClose(b) {
    if (!b) return null;
    if (Array.isArray(b)) {
      const dt = String(b[0] || "").trim();
      const c = Number(b[4]);
      return dt && Number.isFinite(c) ? { t: dt, c: c } : null;
    }
    if (typeof b === "object") {
      const dt = String(b.t || b.date || "").trim();
      const c = Number(b.c != null ? b.c : b.close);
      return dt && Number.isFinite(c) ? { t: dt, c: c } : null;
    }
    return null;
  }

  function computeRatioSeries(numBars, denBars, alignBars) {
    const numList = Array.isArray(numBars) ? numBars : [];
    const denList = Array.isArray(denBars) ? denBars : [];
    const denMap = new Map();
    for (let i = 0; i < denList.length; i++) {
      const row = _barDateAndClose(denList[i]);
      if (row && row.c > 0) denMap.set(row.t, row.c);
    }
    const pointByDate = new Map();
    for (let i = 0; i < numList.length; i++) {
      const row = _barDateAndClose(numList[i]);
      if (!row || !(row.c > 0)) continue;
      const denC = denMap.get(row.t);
      if (!isFiniteNum(denC) || !(denC > 0)) continue;
      const ratio = row.c / denC;
      if (!Number.isFinite(ratio)) continue;
      pointByDate.set(row.t, { t: row.t, num: row.c, den: denC, ratio: ratio });
    }
    const points = Array.from(pointByDate.values()).sort(function (a, b) {
      return a.t < b.t ? -1 : (a.t > b.t ? 1 : 0);
    });
    const byDate = new Map();
    let minVal = Infinity;
    let maxVal = -Infinity;
    for (let i = 0; i < points.length; i++) {
      const pt = points[i];
      byDate.set(pt.t, pt.ratio);
      if (pt.ratio < minVal) minVal = pt.ratio;
      if (pt.ratio > maxVal) maxVal = pt.ratio;
    }
    const refList = Array.isArray(alignBars) ? alignBars : numList;
    const aligned = new Array(refList.length).fill(null);
    for (let i = 0; i < refList.length; i++) {
      const row = _barDateAndClose(refList[i]);
      if (row && byDate.has(row.t)) aligned[i] = byDate.get(row.t);
    }
    const first = points.length ? points[0].ratio : null;
    const latest = points.length ? points[points.length - 1].ratio : null;
    const pctChange =
      isFiniteNum(first) && first > 0 && isFiniteNum(latest)
        ? ((latest / first) - 1) * 100
        : null;
    return {
      points: points,
      dates: points.map(function (p) { return p.t; }),
      values: points.map(function (p) { return p.ratio; }),
      aligned: aligned,
      latest: latest,
      latestDate: points.length ? points[points.length - 1].t : null,
      min: points.length ? minVal : null,
      max: points.length ? maxVal : null,
      pctChange: pctChange,
    };
  }

  function computeAHPremiumSeries(aBars, hBars, hkdCnyInput, alignBars) {
    const aList = Array.isArray(aBars) ? aBars : [];
    const hList = Array.isArray(hBars) ? hBars : [];
    const hMap = new Map();
    for (let i = 0; i < hList.length; i++) {
      const row = _barDateAndClose(hList[i]);
      if (row && row.c > 0) hMap.set(row.t, row.c);
    }
    let fxConst = null;
    const fxMap = new Map();
    const fxDates = [];
    if (isFiniteNum(hkdCnyInput) && hkdCnyInput > 0) {
      fxConst = hkdCnyInput;
    } else if (Array.isArray(hkdCnyInput)) {
      for (let i = 0; i < hkdCnyInput.length; i++) {
        const row = _barDateAndClose(hkdCnyInput[i]);
        if (row && row.c > 0) {
          fxMap.set(row.t, row.c);
          fxDates.push(row.t);
        }
      }
      fxDates.sort();
    } else if (hkdCnyInput && typeof hkdCnyInput === "object" && !(hkdCnyInput instanceof Map)) {
      Object.keys(hkdCnyInput).sort().forEach(function (k) {
        const v = Number(hkdCnyInput[k]);
        if (Number.isFinite(v) && v > 0) {
          fxMap.set(k, v);
          fxDates.push(k);
        }
      });
    } else if (hkdCnyInput instanceof Map) {
      Array.from(hkdCnyInput.keys()).sort().forEach(function (k) {
        const v = Number(hkdCnyInput.get(k));
        if (Number.isFinite(v) && v > 0) {
          fxMap.set(k, v);
          fxDates.push(k);
        }
      });
    }

    function resolveFx(dt) {
      if (isFiniteNum(fxConst)) return fxConst;
      if (typeof hkdCnyInput === "function") {
        const v = Number(hkdCnyInput(dt));
        return Number.isFinite(v) && v > 0 ? v : null;
      }
      if (fxMap.has(dt)) return fxMap.get(dt);
      // Latest prior FX date <= dt
      for (let k = fxDates.length - 1; k >= 0; k--) {
        if (fxDates[k] <= dt) return fxMap.get(fxDates[k]);
      }
      return fxDates.length ? fxMap.get(fxDates[0]) : null;
    }

    const pointByDate = new Map();
    for (let i = 0; i < aList.length; i++) {
      const row = _barDateAndClose(aList[i]);
      if (!row || !(row.c > 0)) continue;
      const hC = hMap.get(row.t);
      if (!isFiniteNum(hC) || !(hC > 0)) continue;
      const fx = resolveFx(row.t);
      if (!isFiniteNum(fx) || !(fx > 0)) continue;
      const premiumPct = ((row.c / (hC * fx)) - 1) * 100;
      if (!Number.isFinite(premiumPct)) continue;
      pointByDate.set(row.t, { t: row.t, aClose: row.c, hClose: hC, hkdCny: fx, premiumPct: premiumPct });
    }
    const points = Array.from(pointByDate.values()).sort(function (a, b) {
      return a.t < b.t ? -1 : (a.t > b.t ? 1 : 0);
    });
    const byDate = new Map();
    let minVal = Infinity;
    let maxVal = -Infinity;
    let sumVal = 0;
    for (let i = 0; i < points.length; i++) {
      const pt = points[i];
      byDate.set(pt.t, pt.premiumPct);
      if (pt.premiumPct < minVal) minVal = pt.premiumPct;
      if (pt.premiumPct > maxVal) maxVal = pt.premiumPct;
      sumVal += pt.premiumPct;
    }
    const refList = Array.isArray(alignBars) ? alignBars : aList;
    const aligned = new Array(refList.length).fill(null);
    for (let i = 0; i < refList.length; i++) {
      const row = _barDateAndClose(refList[i]);
      if (row && byDate.has(row.t)) aligned[i] = byDate.get(row.t);
    }
    return {
      points: points,
      dates: points.map(function (p) { return p.t; }),
      values: points.map(function (p) { return p.premiumPct; }),
      aligned: aligned,
      latest: points.length ? points[points.length - 1].premiumPct : null,
      latestDate: points.length ? points[points.length - 1].t : null,
      min: points.length ? minVal : null,
      max: points.length ? maxVal : null,
      avg: points.length ? sumVal / points.length : null,
    };
  }

  function computeViewportRebasedComparison(targetBars, benchBars, startIdx, endIdx) {
    const tList = Array.isArray(targetBars) ? targetBars : [];
    const bList = Array.isArray(benchBars) ? benchBars : [];
    const n = tList.length;
    if (n === 0) {
      return {
        startIdx: 0,
        endIdx: -1,
        baseDate: null,
        targetBase: null,
        benchBase: null,
        targetPct: [],
        benchPct: [],
        spreadPct: [],
        alignedTarget: [],
        alignedBench: [],
        latestTargetPct: null,
        latestBenchPct: null,
        latestSpreadPct: null,
      };
    }
    const s = Math.max(0, Math.min(n - 1, Math.floor(isFiniteNum(startIdx) ? startIdx : 0)));
    const e = Math.max(s, Math.min(n - 1, Math.floor(isFiniteNum(endIdx) ? endIdx : n - 1)));
    const bMap = new Map();
    for (let i = 0; i < bList.length; i++) {
      const row = _barDateAndClose(bList[i]);
      if (row && row.c > 0) bMap.set(row.t, row.c);
    }
    let targetBase = null;
    let baseDate = null;
    let benchBase = null;
    // Anchor BOTH targetBase and benchBase on the first COMMON valid date in [s, e]
    for (let i = s; i <= e; i++) {
      const row = _barDateAndClose(tList[i]);
      if (row && row.c > 0 && bMap.has(row.t)) {
        targetBase = row.c;
        benchBase = bMap.get(row.t);
        baseDate = row.t;
        break;
      }
    }
    // Fallback if zero overlapping dates exist in [s, e]: anchor target only, leave benchBase null
    if (targetBase === null) {
      for (let i = s; i <= e; i++) {
        const row = _barDateAndClose(tList[i]);
        if (row && row.c > 0) {
          targetBase = row.c;
          baseDate = row.t;
          break;
        }
      }
    }
    const alignedTarget = new Array(n).fill(null);
    const alignedBench = new Array(n).fill(null);
    const targetPct = [];
    const benchPct = [];
    const spreadPct = [];
    let latestTargetPct = null;
    let latestBenchPct = null;
    let latestSpreadPct = null;
    for (let i = s; i <= e; i++) {
      const row = _barDateAndClose(tList[i]);
      let tp = null;
      let bp = null;
      if (row && row.c > 0 && isFiniteNum(targetBase) && targetBase > 0) {
        tp = ((row.c / targetBase) - 1) * 100;
        alignedTarget[i] = tp;
        latestTargetPct = tp;
      }
      if (row && bMap.has(row.t) && isFiniteNum(benchBase) && benchBase > 0) {
        bp = ((bMap.get(row.t) / benchBase) - 1) * 100;
        alignedBench[i] = bp;
        latestBenchPct = bp;
      }
      const sp = isFiniteNum(tp) && isFiniteNum(bp) ? tp - bp : null;
      if (isFiniteNum(sp)) latestSpreadPct = sp;
      targetPct.push(tp);
      benchPct.push(bp);
      spreadPct.push(sp);
    }
    return {
      startIdx: s,
      endIdx: e,
      baseDate: baseDate,
      targetBase: targetBase,
      benchBase: benchBase,
      targetPct: targetPct,
      benchPct: benchPct,
      spreadPct: spreadPct,
      alignedTarget: alignedTarget,
      alignedBench: alignedBench,
      latestTargetPct: latestTargetPct,
      latestBenchPct: latestBenchPct,
      latestSpreadPct: latestSpreadPct,
    };
  }

  function computeUnderwaterDrawdown(bars) {
    const list = Array.isArray(bars) ? bars : [];
    const n = list.length;
    const drawdownPct = new Array(n).fill(null);
    const daysUnderwater = new Array(n).fill(0);
    const runningPeak = new Array(n).fill(null);
    let validCount = 0;
    let peak = -Infinity;
    let peakIdx = -1;
    let curUnderwater = 0;
    let maxUnderwaterDays = 0;
    let maxDrawdownPct = 0;
    let maxDrawdownIdx = -1;
    let maxDrawdownDate = null;
    let peakBeforeMaxDdIdx = -1;
    let peakBeforeMaxDdDate = null;
    let recoveryDays = null;
    let recovered = true;

    for (let i = 0; i < n; i++) {
      const row = _barDateAndClose(list[i]);
      if (!row || !(row.c > 0)) continue;
      validCount += 1;
      if (row.c >= peak) {
        peak = row.c;
        peakIdx = i;
        curUnderwater = 0;
      } else {
        curUnderwater += 1;
        if (curUnderwater > maxUnderwaterDays) maxUnderwaterDays = curUnderwater;
      }
      runningPeak[i] = peak;
      const dd = peak > 0 ? ((row.c / peak) - 1) * 100 : 0;
      drawdownPct[i] = dd;
      daysUnderwater[i] = curUnderwater;
      if (dd < maxDrawdownPct) {
        maxDrawdownPct = dd;
        maxDrawdownIdx = i;
        maxDrawdownDate = row.t;
        peakBeforeMaxDdIdx = peakIdx;
        const pkRow = peakIdx >= 0 ? _barDateAndClose(list[peakIdx]) : null;
        peakBeforeMaxDdDate = pkRow ? pkRow.t : null;
      }
    }

    if (maxDrawdownIdx >= 0 && peakBeforeMaxDdIdx >= 0) {
      const peakVal = runningPeak[peakBeforeMaxDdIdx];
      recovered = false;
      for (let j = maxDrawdownIdx + 1; j < n; j++) {
        const row = _barDateAndClose(list[j]);
        if (row && row.c >= peakVal) {
          recoveryDays = j - maxDrawdownIdx;
          recovered = true;
          break;
        }
      }
    }

    const lastIdx = n - 1;
    return {
      drawdownPct: drawdownPct,
      daysUnderwater: daysUnderwater,
      runningPeak: runningPeak,
      maxDrawdownPct: validCount > 0 ? maxDrawdownPct : null,
      maxDrawdownIdx: maxDrawdownIdx,
      maxDrawdownDate: maxDrawdownDate,
      peakBeforeMaxDdDate: peakBeforeMaxDdDate,
      currentDrawdownPct: lastIdx >= 0 ? drawdownPct[lastIdx] : null,
      currentUnderwaterDays: lastIdx >= 0 ? daysUnderwater[lastIdx] : 0,
      maxUnderwaterDays: maxUnderwaterDays,
      recoveryDays: recoveryDays,
      recovered: recovered,
    };
  }

  function computeIndicators(bars) {
    const closes = bars.map(function (b) { return b.c; });
    const vols = bars.map(function (b) { return b.v; });
    const ma5 = calcSMA(closes, 5);
    const ma10 = calcSMA(closes, 10);
    const ma20 = calcSMA(closes, 20);
    const ma60 = calcSMA(closes, 60);
    const ma120 = calcSMA(closes, 120);
    const boll = calcBOLL(closes, 20, 2);
    const macd = calcMACD(closes);
    const rsi6 = calcRSI(closes, 6);
    const rsi12 = calcRSI(closes, 12);
    const rsi24 = calcRSI(closes, 24);
    const kdj = calcKDJ(bars);
    const atr14 = calcATR(bars, 14);
    const bias20 = calcBIAS(closes, ma20);
    const mavol5 = calcSMA(vols, 5);
    const mavol10 = calcSMA(vols, 10);
    const drawdown = computeUnderwaterDrawdown(bars);
    const volNonZero = vols.filter(function (v) { return isFiniteNum(v) && v > 0; }).length;
    const hasVol = bars.length > 0 && volNonZero / bars.length >= 0.2;
    return {
      ma5: ma5,
      ma10: ma10,
      ma20: ma20,
      ma60: ma60,
      ma120: ma120,
      ema12: macd.ema12,
      ema26: macd.ema26,
      boll: boll,
      macd: macd,
      rsi6: rsi6,
      rsi12: rsi12,
      rsi24: rsi24,
      kdj: kdj,
      atr14: atr14,
      bias20: bias20,
      mavol5: mavol5,
      mavol10: mavol10,
      drawdown: drawdown,
      hasVol: hasVol,
    };
  }

  /* ------------------------------------------------------------------------
     3. Formatting & 10-Second Beginner Technical Diagnosis
     ------------------------------------------------------------------------ */
  function fmtPrice(v, unit) {
    if (!isFiniteNum(v)) return "—";
    const abs = Math.abs(v);
    let dp = 2;
    if (unit === "%" || unit === "pct") dp = abs < 3 ? 4 : 3;
    else if (abs < 2) dp = 4;
    else if (abs < 20) dp = 3;
    else if (abs > 100000) dp = 1;
    return v.toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp });
  }

  function isSingleValueSeries(bars) {
    if (!Array.isArray(bars) || !bars.length) return false;
    for (let i = 0; i < bars.length; i++) {
      const b = bars[i];
      if (!(b.o === b.h && b.h === b.l && b.l === b.c)) return false;
    }
    return true;
  }

  function isYieldRateSeries(symbolId, unit) {
    if (unit === "bp") return false;
    return unit === "%" || unit === "pct" || /^rate_/i.test(String(symbolId || ""));
  }

  function fmtSeriesValue(v, symbolId, unit) {
    if (!isFiniteNum(v)) return "—";
    if (isYieldRateSeries(symbolId, unit)) {
      return fmtPrice(v, "%") + "%";
    }
    return fmtPrice(v, unit);
  }

  function quoteChange(symbolId, close, previousClose, unit) {
    const isRate = /^(rate_|spread_)/.test(symbolId);
    const value = isFiniteNum(close) && isFiniteNum(previousClose)
      ? (isRate ? (close - previousClose) * (unit === "bp" ? 1 : 100)
        : previousClose > 0 ? (close - previousClose) / previousClose * 100 : null)
      : null;
    if (!isFiniteNum(value)) return { value: null, text: "涨跌待核" };
    const rounded = Number(value.toFixed(2));
    return {
      value: rounded,
      text: (rounded > 0 ? "+" : "") + rounded.toFixed(2) + (isRate ? " bp" : "%"),
    };
  }

  function catalogQuoteChange(item) {
    const previousClose = item.bars_count === 1 ? null : item.prev_close;
    return quoteChange(item.id, item.latest_close, previousClose, item.unit);
  }

  function sourceBarLabel(item) {
    return item && /^(rate_|spread_)/.test(item.id) ? "当日观测值" : "来源日线末值";
  }

  function barPriceLabel(item, barDay) {
    const note = item && item.quoteClock;
    if (!note || !note.market) return sourceBarLabel(item);
    if (barDay !== note.day) return "收";
    if (note.status === "provisional") return "盘中最后价";
    return note.status === "closed" ? "收" : sourceBarLabel(item);
  }

  function catalogQuoteAttribution(item) {
    const note = item.quoteClock;
    let status = sourceBarLabel(item);
    if (item.stale || (note && note.status === "cached")) {
      status = "沿用旧缓存 · 原采集时刻未留存";
    } else if (note && note.status === "provisional") {
      status = "盘中暂值，收盘待核 · 快照生成于北京时间 " + item.snapshotTime +
        "（当地 " + note.local_time + "，行情源未附逐笔时刻）";
    } else if (note && note.status === "closed") {
      status = "来源日线收盘参考";
    } else if (note && note.status === "unconfirmed") {
      status += " · 交易日期或收盘时点待核";
    } else if (note && item.snapshotTime) {
      status += " · 快照生成于北京时间 " + item.snapshotTime + "，数据源仅提供行情日";
    }
    return [item.latest_date ? "行情日 " + item.latest_date : "行情日待核",
      status, fmtProviderLabel(item.provider) || "来源待核"].join(" · ");
  }

  function fmtNum(v, dp) {
    if (!isFiniteNum(v)) return "—";
    return v.toFixed(dp == null ? 2 : dp);
  }

  function fmtVol(v, market) {
    if (!isFiniteNum(v)) return "—";
    const isCN = market === "a-share" || market === "hk-stock" || market === "a_index" || market === "hk_index";
    if (isCN) {
      if (v >= 1e8) return (v / 1e8).toFixed(2) + "亿";
      if (v >= 1e4) return (v / 1e4).toFixed(1) + "万";
      return String(Math.round(v));
    }
    if (v >= 1e9) return (v / 1e9).toFixed(2) + "B";
    if (v >= 1e6) return (v / 1e6).toFixed(2) + "M";
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return String(Math.round(v));
  }

  function buildDiagnosis(bars, ind, opts) {
    const n = bars.length;
    if (n === 0) return null;
    const i = n - 1;
    const c = bars[i].c;
    const m5 = ind.ma5[i];
    const m20 = ind.ma20[i];
    const m60 = ind.ma60[i];

    // 1. Trend status
    let trendVal = "均线粘合震荡";
    let trendSub = "方向待进一步明朗";
    let trendTone = "neutral";
    if (isFiniteNum(m5) && isFiniteNum(m20) && isFiniteNum(m60)) {
      if (c > m5 && m5 > m20 && m20 > m60) {
        trendVal = "多头排列";
        trendSub = "站稳 5 / 20 / 60 日均线";
        trendTone = "up";
      } else if (c < m5 && m5 < m20 && m20 < m60) {
        trendVal = "空头承压";
        trendSub = "受压于 5 / 20 / 60 日均线";
        trendTone = "down";
      } else if (c > m60 && c <= m20) {
        trendVal = "季线上方休整";
        trendSub = "回踩 20 日线观察承接";
        trendTone = "warn";
      } else if (c <= m60 && c > m20) {
        trendVal = "弱势反抽";
        trendSub = "站上 20 日线仍受压季线";
        trendTone = "warn";
      } else {
        trendVal = "均线粘合震荡";
        trendSub = "均线交织等待区间突破";
        trendTone = "neutral";
      }
    } else if (isFiniteNum(m20)) {
      trendVal = c >= m20 ? "短期站上 20 日线" : "短期位于 20 日线下";
      trendSub = "样本少于 60 日，参考短期均线";
      trendTone = c >= m20 ? "up" : "down";
    }

    // 2. Strength & Position (RSI12 + BOLL %B + BIAS20)
    const r12 = ind.rsi12[i];
    const bu = ind.boll.upper[i];
    const bl = ind.boll.lower[i];
    const bias = ind.bias20[i];
    let strVal = "中性观察";
    let strTone = "neutral";
    if (isFiniteNum(r12)) {
      if (r12 > 70) {
        strVal = "RSI(12) " + r12.toFixed(1) + " · 超买偏热";
        strTone = "warn";
      } else if (r12 >= 55) {
        strVal = "RSI(12) " + r12.toFixed(1) + " · 中性偏强";
        strTone = "up";
      } else if (r12 >= 45) {
        strVal = "RSI(12) " + r12.toFixed(1) + " · 多空平衡";
        strTone = "neutral";
      } else if (r12 >= 30) {
        strVal = "RSI(12) " + r12.toFixed(1) + " · 中性偏弱";
        strTone = "down";
      } else {
        strVal = "RSI(12) " + r12.toFixed(1) + " · 超卖偏冷";
        strTone = "warn";
      }
    }
    let bollPos = "布林带待成形";
    if (isFiniteNum(bu) && isFiniteNum(bl) && bu > bl) {
      const pb = (c - bl) / (bu - bl);
      if (pb > 0.9) bollPos = "逼近布林上轨";
      else if (pb >= 0.5) bollPos = "布林中轨上方";
      else if (pb >= 0.1) bollPos = "布林中轨下方";
      else bollPos = "贴近布林下轨";
    }
    const biasTxt = isFiniteNum(bias) ? "20日乖离 " + (bias >= 0 ? "+" : "") + bias.toFixed(1) + "%" : "";
    const strSub = [bollPos, biasTxt].filter(Boolean).join(" · ");

    // 3. Momentum & Volume (MACD + Vol ratio)
    const dif = ind.macd.dif;
    const dea = ind.macd.dea;
    const hist = ind.macd.hist;
    let momVal = "动能平稳";
    let momTone = "neutral";
    let crossFound = "";
    for (let k = Math.max(1, i - 2); k <= i; k++) {
      if (isFiniteNum(dif[k]) && isFiniteNum(dea[k]) && isFiniteNum(dif[k - 1]) && isFiniteNum(dea[k - 1])) {
        if (dif[k - 1] <= dea[k - 1] && dif[k] > dea[k]) crossFound = "gold";
        else if (dif[k - 1] >= dea[k - 1] && dif[k] < dea[k]) crossFound = "death";
      }
    }
    if (crossFound === "gold") {
      momVal = "MACD 刚现金叉";
      momTone = "up";
    } else if (crossFound === "death") {
      momVal = "MACD 刚现死叉";
      momTone = "down";
    } else if (isFiniteNum(hist[i]) && i > 0 && isFiniteNum(hist[i - 1])) {
      const expanding = Math.abs(hist[i]) >= Math.abs(hist[i - 1]);
      if (hist[i] >= 0) {
        momVal = expanding ? "MACD 正柱放大" : "MACD 正柱收窄";
        momTone = expanding ? "up" : "neutral";
      } else {
        momVal = expanding ? "MACD 负柱放大" : "MACD 负柱收窄";
        momTone = expanding ? "down" : "warn";
      }
    }
    let volSub = "无量能序列（利率/汇率/现货类）";
    if (ind.hasVol) {
      if (!isFiniteNum(bars[i].v) || bars[i].v <= 0) {
        volSub = "最新交易日量能待官收同步";
      } else if (isFiniteNum(ind.mavol5[i]) && ind.mavol5[i] > 0) {
        const vr = bars[i].v / ind.mavol5[i];
        const vrLbl = vr >= 1.35 ? "明显放量" : vr <= 0.72 ? "缩量观望" : "量能平稳";
        volSub = "较 5 日均量 " + vr.toFixed(2) + "x（" + vrLbl + "）";
      }
    }

    // 4. Risk / Safe Anchor Hint (STRICTLY objective — zero active buy verbs!)
    let riskLabel = "风控与位置提示";
    let riskVal = "节奏温和 · 严守纪律";
    let riskSub = "结合大盘红绿灯与仓位红线";
    let riskTone = "neutral";
    const cryptoReadOnly = isCryptoReadOnly(opts && opts.symbolId);
    const goldLocked = !!(opts && opts.isGoldLockedEffective);
    const anchor = opts && opts.safeAnchor;
    const dt = opts && opts.dualTrack && typeof opts.dualTrack === "object" ? opts.dualTrack : null;
    const benchmark = goldBenchmark.test(opts && opts.symbolId);
    const isGoldLeftPhysical = goldLocked && eligiblePhysicalGold(opts.symbolId, dt);
    if (cryptoReadOnly) {
      riskLabel = "合规与定位";
      riskVal = "仅作流动风向（只读）";
      riskSub = "依据银发〔2026〕42号，境内禁止虚拟货币及涉币业务，配置严格 0%";
      riskTone = "warn";
    } else if (dt && dt.hard_block) {
      riskLabel = "Layer-0 硬排雷";
      riskVal = "⛔ 硬排雷禁买（0%）";
      riskSub = dt.hard_block_reason || "触发合规/渠道/溢价/财报硬红线，严禁左侧抄底或右侧追高";
      riskTone = "warn";
    } else if (benchmark) {
      riskLabel = "价格基准";
      riskVal = "仅观察金价，不分配仓位";
      riskSub = "期货和现货报价仅供参考。实物金基金另核本期授权。";
    } else if (isGoldLeftPhysical) {
      riskLabel = "左右双轨定位";
      riskVal = "左侧实物底仓合计上限 " + goldPolicy.left_cap_pct.toFixed(2) + "%，右侧 0%";
      const lSc = isFiniteNum(dt.left_score) ? Math.round(dt.left_score) + "分" : "待核";
      const rSc = isFiniteNum(dt.right_score) ? Math.round(dt.right_score) + "分" : "待核";
      riskSub = "左 " + lSc + " / 右 " + rSc + " · 仅实物金低费分批底仓，右侧追涨与金矿锁 0%";
      riskTone = "warn";
    } else if (goldLocked) {
      riskLabel = "左右双轨定位";
      const lScG = dt && isFiniteNum(dt.left_score) ? Math.round(dt.left_score) + "分" : "";
      const rScG = dt && isFiniteNum(dt.right_score) ? Math.round(dt.right_score) + "分" : "";
      riskVal = "仅观察，暂不新增黄金仓位";
      riskSub = (lScG && rScG ? "左 " + lScG + " / 右 " + rScG + " · " : "") + "右侧与高弹性金矿仍锁 0% · 仅供趋势跟踪与旧仓参考";
      riskTone = "warn";
    } else if (dt && (dt.combined_label || isFiniteNum(dt.left_score))) {
      riskLabel = "左右双轨定位";
      riskVal = dt.combined_label || (dt.left_badge || "左右均衡");
      const lSc = isFiniteNum(dt.left_score) ? Math.round(dt.left_score) + "分" : "待核";
      const rSc = isFiniteNum(dt.right_score) ? Math.round(dt.right_score) + "分" : "待核";
      const trig0 = Array.isArray(dt.left_triggers) && dt.left_triggers.length ? " · " + dt.left_triggers[0] : "";
      const vRisk = dt.vehicle_risk ? " · ⚠️ " + dt.vehicle_risk : "";
      riskSub = "左 " + lSc + " / 右 " + rSc + trig0 + vRisk;
      riskTone = dt.left_tier === "strong_dip" || dt.right_tier === "right_go" ? "up" : (dt.left_tier === "no_dip_knife" ? "warn" : "neutral");
    } else if (anchor && isFiniteNum(anchor.low) && isFiniteNum(anchor.high)) {
      const midA = (anchor.low + anchor.high) / 2;
      const gap = midA > 0 ? ((c - midA) / midA) * 100 : null;
      if (isFiniteNum(gap)) {
        if (gap <= 0) {
          riskVal = "现价低于基本面参考锚";
          riskSub = "距锚中值 " + gap.toFixed(1) + "% · 结合基本面与左右双轨分批评估";
          riskTone = "up";
        } else if (gap <= 12) {
          riskVal = "接近参考锚 +" + gap.toFixed(1) + "%";
          riskSub = "估值带附近保持耐心观察";
          riskTone = "neutral";
        } else {
          riskVal = "高于参考锚 +" + gap.toFixed(1) + "%";
          riskSub = "远离安全锚，防范追高回撤";
          riskTone = "warn";
        }
      }
    } else if (isFiniteNum(r12) && r12 > 70) {
      riskVal = "超买偏热 · 注意回撤";
      riskSub = "短线波动风险升温，控制节奏";
      riskTone = "warn";
    } else if (isFiniteNum(r12) && r12 < 30) {
      riskVal = "超卖偏冷 · 左右分别核对";
      riskSub = "左侧核对估值锚与反接飞刀护栏，右侧待量价企稳";
      riskTone = "down";
    } else if (isFiniteNum(ind.atr14[i]) && c > 0) {
      const atrPct = (ind.atr14[i] / c) * 100;
      if (atrPct >= 3.0) {
        riskVal = "波动放大 · 严控仓位";
        riskSub = "14日均幅约 ±" + atrPct.toFixed(1) + "%";
        riskTone = "warn";
      } else {
        riskVal = "波动温和 · 趋势观察";
        riskSub = "14日均幅约 ±" + atrPct.toFixed(1) + "%";
        riskTone = "neutral";
      }
    }

    const disclaimer = cryptoReadOnly
      ? "⛔ 依据银发〔2026〕42号，境内禁止开展虚拟货币相关业务。本项目配置为 0%，图表仅供观察全球流动性。"
      : benchmark
      ? "本图仅供价格观察，基准不计入可执行筛选。"
      : isGoldLeftPhysical
      ? "⚖️ 黄金左右双轨解耦：实物金左侧 Track A 分批底仓窗口已开（严守上限与限价纪律），右侧追涨与高弹性金矿仍锁 0%。"
      : goldLocked
      ? "⚠️ 当前黄金处于风控红灯观察期，本图仅供趋势跟踪与旧仓参考，不构成右侧追涨建议。"
      : "💡 技术指标反映历史价量与超买超卖，请结合左右双轨评分、估值参考锚与反接飞刀护栏综合决策。";

    return {
      pills: [
        { label: "趋势状态", val: trendVal, sub: trendSub, tone: trendTone },
        { label: "强弱与位置", val: strVal, sub: strSub, tone: strTone },
        { label: "量价与动能", val: momVal, sub: volSub, tone: momTone },
        { label: riskLabel, val: riskVal, sub: riskSub, tone: riskTone },
      ],
      disclaimer: disclaimer,
      benchmark: benchmark,
      goldLocked: goldLocked,
      isGoldLeftPhysical: isGoldLeftPhysical,
      hardBlock: !!(dt && dt.hard_block),
      cryptoReadOnly: cryptoReadOnly,
    };
  }

  /* ------------------------------------------------------------------------
     4. Dual-Layer HiDPI Canvas Chart Widget (`GIRKline.mount`)
     ------------------------------------------------------------------------ */
  function normalizeAnchor(opts) {
    if (!opts) return null;
    if (opts.safeAnchor && isFiniteNum(opts.safeAnchor.low)) {
      const lo = Number(opts.safeAnchor.low);
      const hi = isFiniteNum(opts.safeAnchor.high) ? Number(opts.safeAnchor.high) : lo;
      if (!(lo > 0 && hi > 0)) return null;
      return { low: Math.min(lo, hi), high: Math.max(lo, hi) };
    }
    if (isFiniteNum(opts.anchorLow)) {
      const lo = Number(opts.anchorLow);
      const hi = isFiniteNum(opts.anchorHigh) ? Number(opts.anchorHigh) : lo;
      if (!(lo > 0 && hi > 0)) return null;
      return { low: Math.min(lo, hi), high: Math.max(lo, hi) };
    }
    return null;
  }

  function mount(containerEl, options) {
    if (!containerEl) return null;
    const opts = Object.assign(
      {
        symbolId: "idx_sh000001",
        basePath: undefined,
        height: 385,
        defaultSub: "VOL",
        mode: "compact", // "full" | "compact" | "modal"
        safeAnchor: null,
        anchorLow: null,
        anchorHigh: null,
        goldRedLight: undefined,
        goldLocked: false,
        dualTrack: null,
        diagCollapsible: undefined,
        onSymbolChange: null,
      },
      options || {}
    );

    const state = {
      symbolId: opts.symbolId,
      meta: null,
      series: null,
      bars: [],
      ind: null,
      safeAnchor: normalizeAnchor(opts),
      goldLocked: !!opts.goldLocked,
      dualTrack: opts.dualTrack || null,
      diagOpen: false,
      colorConv: getColorConvention(),
      overlays: { MA: true, BOLL: false, EMA: false, ANCHOR: true },
      sub: String(opts.defaultSub || "VOL").toUpperCase(),
      timeframe: 66, // 22 | 66 | 130 | 0 (all)
      viewStart: 0,
      viewCount: 66,
      hoverIdx: -1,
      hoverY: -1,
      hoverLocked: false,
      viewMode: "chart", // "chart" | "table"
      ratioPresetId: "",
      ratioData: null,
      ratioRawPair: null,
      ratioError: "",
      ratioReq: 0,
      benchSymId: "",
      benchLabel: "",
      benchBars: null,
      benchReq: 0,
      ahPairKey: "",
      ahPairLabel: "",
      ahData: null,
      ahRawPair: null,
      ahError: "",
      ahReq: 0,
      loading: false,
      loadRequest: 0,
      errorMsg: "",
      destroyed: false,
      layout: null,
      eventsByDate: new Map(),
      singleValue: false,
    };

    const metaBridgeForInst = readMetaBridge();
    const ahPairs = Array.isArray(metaBridgeForInst._ah_pairs) && metaBridgeForInst._ah_pairs.length
      ? metaBridgeForInst._ah_pairs
      : [
          { name: "中芯国际", a: "688981", h: "00981.HK" },
          { name: "中国神华", a: "601088", h: "01088.HK" },
          { name: "紫金矿业", a: "601899", h: "02899.HK" },
          { name: "宁德时代", a: "300750", h: "03750.HK" },
          { name: "招商银行", a: "600036", h: "03968.HK" },
        ];
    const hkdCnyFallback = isFiniteNum(metaBridgeForInst._hkd_cny_mid) && metaBridgeForInst._hkd_cny_mid > 0
      ? metaBridgeForInst._hkd_cny_mid
      : null;

    const ratioOptHtml =
      '<option value="">比率副图：关闭</option>' +
      RATIO_PRESETS.map(function (p) {
        return '<option value="' + escHtml(p.id) + '">' + escHtml(p.label) + "</option>";
      }).join("");
    const benchOptHtml =
      '<option value="">0%基准对比：关闭</option>' +
      REBASE_BENCHMARKS.map(function (b) {
        return '<option value="' + escHtml(b.id) + '">对比 ' + escHtml(b.label) + "（视口左端归0%）</option>";
      }).join("");
    const ahOptHtml =
      '<option value="">27对A/H溢价历史：关闭</option>' +
      ahPairs.map(function (p) {
        const key = p.a + "|" + p.h;
        return '<option value="' + escHtml(key) + '">' + escHtml(p.name + "（" + p.a + "/" + p.h + "）") + "</option>";
      }).join("");

    const heightPx = Math.max(290, Number(opts.height) || 385);
    containerEl.innerHTML =
      '<div class="kline-widget">' +
      '<div class="kline-diag-wrap" data-kl="diag"></div>' +
      '<div class="kline-toolbar">' +
      '<div class="kline-tb-group" data-kl="tf-group" role="group" aria-label="时间区间">' +
      '<button type="button" class="kline-chip" data-kl-tf="22">1M</button>' +
      '<button type="button" class="kline-chip active" data-kl-tf="66">3M</button>' +
      '<button type="button" class="kline-chip" data-kl-tf="130">6M</button>' +
      '<button type="button" class="kline-chip" data-kl-tf="0">全部</button>' +
      '<button type="button" class="kline-chip kline-chip-icon" data-kl-zoom="in" title="放大" aria-label="放大">＋</button>' +
      '<button type="button" class="kline-chip kline-chip-icon" data-kl-zoom="out" title="缩小" aria-label="缩小">−</button>' +
      '<button type="button" class="kline-chip kline-chip-icon" data-kl-zoom="reset" title="重置视角" aria-label="重置视角">↺</button>' +
      "</div>" +
      '<div class="kline-tb-group" data-kl="ov-group" role="group" aria-label="主图叠加">' +
      '<button type="button" class="kline-chip active" data-kl-ov="MA">MA均线</button>' +
      '<button type="button" class="kline-chip" data-kl-ov="BOLL">BOLL</button>' +
      '<button type="button" class="kline-chip" data-kl-ov="EMA">EMA</button>' +
      '<button type="button" class="kline-chip active" data-kl-ov="ANCHOR" hidden>安全锚</button>' +
      "</div>" +
      '<div class="kline-tb-group" data-kl="sub-group" role="group" aria-label="副图指标">' +
      '<button type="button" class="kline-chip active" data-kl-sub="VOL">VOL</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="MACD">MACD</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="RSI">RSI</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="KDJ">KDJ</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="ATR">ATR</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="BIAS">BIAS</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="DD" title="水下回撤与修复天数">回撤</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="RATIO" hidden>比率</button>' +
      '<button type="button" class="kline-chip" data-kl-sub="AH" hidden>A/H溢价</button>' +
      '<button type="button" class="kline-chip kline-color-toggle" data-kl-color="1" title="切换涨跌配色习惯：红涨绿跌 / 绿涨红跌 / 色盲蓝橙">红涨绿跌</button>' +
      '<button type="button" class="kline-chip kline-export-btn" data-kl-export="png" title="导出高清 K 线 PNG 图片" aria-label="导出高清 K 线 PNG 图片">导出PNG</button>' +
      '<button type="button" class="kline-chip kline-view-btn" data-kl-view="toggle" aria-pressed="false" title="在K线图与可访问数据表之间切换">图表 / 数据表</button>' +
      "</div>" +
      "</div>" +
      (opts.mode === "full"
        ? '<div class="kline-inst-bar" role="group" aria-label="机构叠加分析工具">' +
          '<label class="kline-inst-label"><span class="sr-only">选择比率叠加副图</span><select class="kline-inst-select" data-kl-ratio="1" aria-label="比率叠加副图">' + ratioOptHtml + "</select></label>" +
          '<label class="kline-inst-label"><span class="sr-only">选择视口左端归0%对比基准</span><select class="kline-inst-select" data-kl-bench="1" aria-label="视口归0%对比基准">' + benchOptHtml + "</select></label>" +
          '<label class="kline-inst-label"><span class="sr-only">选择A/H溢价历史配对</span><select class="kline-inst-select" data-kl-ah="1" aria-label="27对A/H溢价历史">' + ahOptHtml + "</select></label>" +
          "</div>"
        : "") +
      '<div class="kline-readout" data-kl="readout" aria-live="off" aria-atomic="true">加载 K 线行情中…</div>' +
      '<div class="sr-only" data-kl="live-status" role="status" aria-live="polite" aria-atomic="true"></div>' +
      '<div class="kline-stage" data-kl="stage" style="height:' + heightPx + 'px;">' +
      '<canvas class="kline-canvas-base" data-kl="base" tabindex="0" role="img" aria-label="交互式 K 线，使用左右方向键逐日读数，加减键缩放"></canvas>' +
      '<canvas class="kline-canvas-overlay" data-kl="overlay" aria-hidden="true"></canvas>' +
      '<div class="kline-empty-overlay" data-kl="empty" hidden></div>' +
      "</div>" +
      '<div class="table-wrap kline-data-table-wrap" data-kl="table-wrap" hidden>' +
      '<table class="data-table kline-data-table">' +
      '<caption class="sr-only" data-kl="table-caption">当前视口 K 线逐日数据表</caption>' +
      '<thead><tr><th scope="col">日期</th><th scope="col">开盘</th><th scope="col">最高</th><th scope="col">最低</th><th scope="col">收盘</th><th scope="col">涨跌幅</th><th scope="col">成交量</th><th scope="col">水下回撤</th></tr></thead>' +
      '<tbody data-kl="table-body" data-dynamic-tbody="1"></tbody>' +
      "</table>" +
      "</div>" +
      '<div class="kline-foot-note" data-kl="foot"></div>' +
      "</div>";

    const widgetEl = containerEl.querySelector(".kline-widget");
    const diagEl = containerEl.querySelector('[data-kl="diag"]');
    const readoutEl = containerEl.querySelector('[data-kl="readout"]');
    const liveStatusEl = containerEl.querySelector('[data-kl="live-status"]');
    const stageEl = containerEl.querySelector('[data-kl="stage"]');
    const baseCanvas = containerEl.querySelector('[data-kl="base"]');
    const overlayCanvas = containerEl.querySelector('[data-kl="overlay"]');
    const emptyEl = containerEl.querySelector('[data-kl="empty"]');
    const tableWrapEl = containerEl.querySelector('[data-kl="table-wrap"]');
    const tableCaptionEl = containerEl.querySelector('[data-kl="table-caption"]');
    const tableBodyEl = containerEl.querySelector('[data-kl="table-body"]');
    const footEl = containerEl.querySelector('[data-kl="foot"]');
    const anchorBtn = containerEl.querySelector('[data-kl-ov="ANCHOR"]');
    const volBtn = containerEl.querySelector('[data-kl-sub="VOL"]');
    const ratioSubBtn = containerEl.querySelector('[data-kl-sub="RATIO"]');
    const ahSubBtn = containerEl.querySelector('[data-kl-sub="AH"]');
    const colorBtn = containerEl.querySelector('[data-kl-color="1"]');
    const viewToggleBtn = containerEl.querySelector('[data-kl-view="toggle"]');
    const ratioSelect = containerEl.querySelector('[data-kl-ratio="1"]');
    const benchSelect = containerEl.querySelector('[data-kl-bench="1"]');
    const ahSelect = containerEl.querySelector('[data-kl-ah="1"]');

    function isGoldLockedEffective() {
      const globalRed = opts.goldRedLight != null ? !!opts.goldRedLight : isGlobalGoldRedLight();
      if (!globalRed && Date.now() < Date.parse(goldPolicy.expires_at)) return false;
      const metaName = state.meta ? state.meta.name : "";
      const serName = state.series ? state.series.name : "";
      return (
        state.goldLocked ||
        !!(state.meta && state.meta.gold_locked) ||
        isGoldAsset(state.symbolId, metaName || serName)
      );
    }

    function syncControlsUI() {
      const isRebaseActive = !!(state.benchSymId && Array.isArray(state.benchBars) && state.benchBars.length > 0);
      containerEl.querySelectorAll("[data-kl-tf]").forEach(function (b) {
        const tf = Number(b.getAttribute("data-kl-tf"));
        const isAct = state.timeframe === tf;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-pressed", String(isAct));
      });
      containerEl.querySelectorAll("[data-kl-ov]").forEach(function (b) {
        const key = b.getAttribute("data-kl-ov");
        const isAct = !isRebaseActive && !!state.overlays[key];
        b.disabled = isRebaseActive;
        b.classList.toggle("kline-chip-disabled", isRebaseActive);
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-pressed", String(isAct));
        b.title = isRebaseActive ? "0% 基准对比模式下已暂停绝对价叠层" : "";
      });
      if (anchorBtn) {
        const hasAnchor = !!(state.safeAnchor && isFiniteNum(state.safeAnchor.low));
        anchorBtn.hidden = !hasAnchor;
        anchorBtn.textContent = isGoldLockedEffective() ? "参考估值带" : "安全锚";
      }
      if (volBtn) {
        const canVol = !!(state.ind && state.ind.hasVol);
        volBtn.disabled = !canVol;
        volBtn.classList.toggle("kline-chip-disabled", !canVol);
      }
      if (ratioSubBtn) {
        ratioSubBtn.hidden = !state.ratioPresetId;
        if (state.ratioPresetId) ratioSubBtn.textContent = "比率 " + state.ratioPresetId;
      }
      if (ahSubBtn) {
        ahSubBtn.hidden = !state.ahPairKey;
      }
      containerEl.querySelectorAll("[data-kl-sub]").forEach(function (b) {
        const isAct = b.getAttribute("data-kl-sub") === state.sub;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-pressed", String(isAct));
      });
      if (colorBtn) {
        colorBtn.textContent = state.colorConv === "cvd" ? "色盲蓝橙" : state.colorConv === "us" ? "绿涨红跌" : "红涨绿跌";
        colorBtn.setAttribute("aria-pressed", String(state.colorConv !== "cn"));
        colorBtn.setAttribute("data-kl-color-state", state.colorConv);
      }
      if (viewToggleBtn) {
        const isTable = state.viewMode === "table";
        viewToggleBtn.classList.toggle("active", isTable);
        viewToggleBtn.setAttribute("aria-pressed", String(isTable));
        viewToggleBtn.textContent = isTable ? "切回图表" : "图表 / 数据表";
      }
      if (stageEl && tableWrapEl) {
        stageEl.hidden = state.viewMode === "table";
        tableWrapEl.hidden = state.viewMode !== "table";
      }
      if (widgetEl && widgetEl.dataset) {
        widgetEl.dataset.klColorMode = state.colorConv;
      }
      if (typeof document !== "undefined" && document.documentElement && document.documentElement.dataset) {
        document.documentElement.dataset.colorMode = state.colorConv;
      }
    }

    function renderDataTable() {
      if (!tableBodyEl) return;
      if (!state.bars.length) {
        tableBodyEl.innerHTML = '<tr><td colspan="8" class="sec-sub">暂无可展示的 K 线数据</td></tr>';
        return;
      }
      const n = state.bars.length;
      const startIdx = Math.max(0, Math.min(n - 1, state.viewStart));
      const endIdx = Math.min(n - 1, startIdx + state.viewCount - 1);
      const unit = (state.series && state.series.unit) || (state.meta && state.meta.unit) || "";
      const mkt = (state.series && state.series.market) || (state.meta && state.meta.market) || "";
      const symIdForFmt = (state.meta && state.meta.id) || state.symbolId;
      const symbolId = (state.meta && state.meta.id) || state.symbolId;
      const nameStr = (state.meta && state.meta.name) || (state.series && state.series.name) || state.symbolId;
      if (tableCaptionEl) {
        tableCaptionEl.textContent =
          nameStr + " 可见区间 K 线数据（" + state.bars[startIdx].t + " 至 " + state.bars[endIdx].t + "，共 " + (endIdx - startIdx + 1) + " 个交易日）";
      }
      const ddArr = state.ind && state.ind.drawdown ? state.ind.drawdown.drawdownPct : null;
      const rows = [];
      for (let i = endIdx; i >= startIdx; i--) {
        const b = state.bars[i];
        const prevC = i > 0 ? state.bars[i - 1].c : null;
        const chg = quoteChange(symbolId, b.c, prevC, unit);
        const ddVal = ddArr && isFiniteNum(ddArr[i]) ? ddArr[i].toFixed(2) + "%" : "—";
        rows.push(
          "<tr>" +
          "<td>" + escHtml(b.t) + "</td>" +
          "<td>" + escHtml(fmtPrice(b.o, unit)) + "</td>" +
          "<td>" + escHtml(fmtPrice(b.h, unit)) + "</td>" +
          "<td>" + escHtml(fmtPrice(b.l, unit)) + "</td>" +
          "<td>" + escHtml(fmtPrice(b.c, unit)) + "</td>" +
          "<td>" + escHtml(chg.text) + "</td>" +
          "<td>" + escHtml(state.ind && state.ind.hasVol ? fmtVol(b.v, mkt) : "—") + "</td>" +
          "<td>" + escHtml(ddVal) + "</td>" +
          "</tr>"
        );
      }
      tableBodyEl.innerHTML = rows.join("");
    }

    function announceKeyboardBar(idx, extraMsg) {
      if (!liveStatusEl) return;
      if (!state.bars.length || idx < 0 || idx >= state.bars.length) {
        if (extraMsg) liveStatusEl.textContent = extraMsg;
        return;
      }
      const b = state.bars[idx];
      const symbolId = (state.meta && state.meta.id) || state.symbolId;
      const prevC = idx > 0 ? state.bars[idx - 1].c : null;
      const unit = (state.series && state.series.unit) || (state.meta && state.meta.unit) || "";
      const chg = quoteChange(symbolId, b.c, prevC, unit);
      const nameStr = (state.meta && state.meta.name) || (state.series && state.series.name) || state.symbolId;
      const ddArr = state.ind && state.ind.drawdown ? state.ind.drawdown.drawdownPct : null;
      const ddPart = ddArr && isFiniteNum(ddArr[idx]) ? "，水下回撤 " + ddArr[idx].toFixed(2) + "%" : "";
      liveStatusEl.textContent =
        nameStr + " " + b.t +
        "，开 " + fmtPrice(b.o, unit) +
        "，高 " + fmtPrice(b.h, unit) +
        "，低 " + fmtPrice(b.l, unit) +
        "，收 " + fmtPrice(b.c, unit) +
        "（" + chg.text + "）" + ddPart +
        (extraMsg ? "，" + extraMsg : "");
    }

    function applyTimeframe(tf) {
      state.timeframe = tf;
      const n = state.bars.length;
      if (n === 0) return;
      const count = tf > 0 ? Math.min(n, tf) : n;
      state.viewCount = Math.max(Math.min(15, n), count);
      state.viewStart = Math.max(0, n - state.viewCount);
      state.hoverIdx = -1;
      state.hoverLocked = false;
      syncControlsUI();
      drawAll();
    }

    function zoomBy(factor, anchorRatio) {
      const n = state.bars.length;
      if (n <= 10) return;
      const ratio = isFiniteNum(anchorRatio) ? anchorRatio : 0.85;
      const oldCount = state.viewCount;
      const nextCount = Math.max(Math.min(15, n), Math.min(n, Math.round(oldCount * factor)));
      if (nextCount === oldCount) return;
      const anchorIdx = state.viewStart + oldCount * ratio;
      let nextStart = Math.round(anchorIdx - nextCount * ratio);
      nextStart = Math.max(0, Math.min(n - nextCount, nextStart));
      state.viewStart = nextStart;
      state.viewCount = nextCount;
      state.timeframe = -1;
      syncControlsUI();
      drawAll();
    }

    function isDiagCollapsible() {
      if (opts.diagCollapsible != null) return !!opts.diagCollapsible;
      if (!containerEl) return false;
      if (typeof containerEl.getAttribute === "function" && containerEl.getAttribute("data-diag-collapsible") === "1") {
        return true;
      }
      if (typeof containerEl.closest === "function" && containerEl.closest('[data-diag-collapsible="1"]')) {
        return true;
      }
      return false;
    }

    function renderDiagnosisBlock() {
      if (!diagEl) return;
      if (!state.bars.length || !state.ind) {
        diagEl.innerHTML = "";
        return;
      }
      const diag = buildDiagnosis(state.bars, state.ind, {
        symbolId: (state.meta && state.meta.id) || state.symbolId,
        safeAnchor: state.safeAnchor,
        isGoldLockedEffective: isGoldLockedEffective(),
        dualTrack: state.dualTrack,
      });
      if (!diag) {
        diagEl.innerHTML = "";
        return;
      }
      const pillsHtml = diag.pills
        .map(function (p) {
          return (
            '<div class="kline-diag-pill kline-tone-' + escHtml(p.tone) + '">' +
            '<div class="kline-diag-lbl">' + escHtml(p.label) + "</div>" +
            '<div class="kline-diag-val">' + escHtml(p.val) + "</div>" +
            '<div class="kline-diag-sub">' + escHtml(p.sub) + "</div>" +
            "</div>"
          );
        })
        .join("");
      const diagTagTxt = diag.cryptoReadOnly
        ? "合规只读 · 境内禁交易"
        : diag.hardBlock
        ? "Layer-0 硬排雷 · 禁抄底"
        : diag.benchmark
        ? "价格观察"
        : diag.isGoldLeftPhysical
        ? "左右双轨 · 实物左轨/右侧锁0%"
        : diag.goldLocked
        ? "风控红灯观察"
        : "客观价量 + 左右双轨";
      const isWarnNote = !!(diag.goldLocked || diag.cryptoReadOnly || diag.hardBlock);
      const noteText =
        (state.meta && state.meta.quoteClock && state.meta.quoteClock.status === "provisional"
          ? "本页技术指标含当日盘中暂值，收盘后仍会变化。"
          : "") + diag.disclaimer;
      const gridAndNoteHtml =
        '<div class="kline-diag-grid">' + pillsHtml + "</div>" +
        '<div class="kline-diag-note' + (isWarnNote ? " kline-diag-note-warn" : "") + '">' +
        escHtml(noteText) + "</div>";

      if (isDiagCollapsible()) {
        if (diagEl.dataset) diagEl.dataset.foldedInit = "1";
        const trendPill = diag.pills[0];
        const strPill = diag.pills[1];
        const briefParts = [];
        if (trendPill && trendPill.val) briefParts.push(trendPill.val);
        if (strPill && strPill.val) briefParts.push(strPill.val);
        const briefTxt = briefParts.length ? " · " + briefParts.join(" · ") : "";
        diagEl.innerHTML =
          '<details class="kline-diag-fold"' + (state.diagOpen ? " open" : "") + ">" +
          '<summary class="kline-diag-summary">' +
          '<span class="kline-diag-head"><span>小白 10 秒看懂技术面' + escHtml(briefTxt) + "</span>" +
          '<span class="kline-diag-tag">' + escHtml(diagTagTxt) + "</span></span>" +
          "</summary>" +
          gridAndNoteHtml +
          "</details>";
        const foldEl = typeof diagEl.querySelector === "function"
          ? diagEl.querySelector("details.kline-diag-fold")
          : null;
        if (foldEl && typeof foldEl.addEventListener === "function") {
          foldEl.addEventListener("toggle", function () {
            state.diagOpen = !!foldEl.open;
          });
        }
        return;
      }

      diagEl.innerHTML =
        '<div class="kline-diag-head"><span>小白 10 秒看懂技术面</span>' +
        '<span class="kline-diag-tag">' + escHtml(diagTagTxt) + "</span></div>" +
        gridAndNoteHtml;
    }

    function updateReadout(barIdx) {
      if (!readoutEl) return;
      if (!state.bars.length) {
        readoutEl.textContent = state.loading ? "加载 K 线行情中…" : (state.errorMsg || "暂无 K 线数据");
        return;
      }
      const idx = barIdx >= 0 && barIdx < state.bars.length ? barIdx : state.bars.length - 1;
      const b = state.bars[idx];
      const symbolId = (state.meta && state.meta.id) || state.symbolId;
      const prevC = idx > 0 ? state.bars[idx - 1].c : null;
      const unit = (state.series && state.series.unit) || (state.meta && state.meta.unit) || "";
      const mkt = (state.series && state.series.market) || (state.meta && state.meta.market) || "";
      const symIdForFmt = (state.meta && state.meta.id) || state.symbolId;
      const change = quoteChange(symbolId, b.c, prevC, unit);
      const isUp = change.value >= 0;
      const pal = getThemePalette(state.colorConv);
      const chgCls = change.value == null ? "" : state.colorConv === "cvd"
        ? "" : state.colorConv === "us"
        ? (isUp ? "kl-green" : "kl-red") : (isUp ? "kl-red" : "kl-green");
      const chgStyle = change.value != null && state.colorConv === "cvd"
        ? ' style="color:' + (isUp ? pal.up : pal.down) + ';"'
        : "";
      const nameStr = (state.meta && state.meta.name) || (state.series && state.series.name) || state.symbolId;
      const codeStr = state.meta?.listing_code || (state.series && state.series.code) || (state.meta && state.meta.code) || "";

      const isRebaseActive = !!(state.benchSymId && Array.isArray(state.benchBars) && state.benchBars.length > 0);
      let parts;
      const ovParts = [];
      if (isRebaseActive) {
        const L = state.layout;
        const rb = computeViewportRebasedComparison(
          state.bars,
          state.benchBars,
          L ? L.startIdx : state.viewStart,
          L ? L.endIdx : Math.min(state.bars.length - 1, state.viewStart + state.viewCount - 1)
        );
        const tPct = rb && rb.alignedTarget ? rb.alignedTarget[idx] : null;
        const bPct = rb && rb.alignedBench ? rb.alignedBench[idx] : null;
        const spPct = isFiniteNum(tPct) && isFiniteNum(bPct) ? tPct - bPct : null;
        const fmtRel = function (v) { return isFiniteNum(v) ? (v >= 0 ? "+" : "") + v.toFixed(2) + "%" : "—"; };
        const bLbl = state.benchLabel || state.benchSymId;
        parts = [
          '<span class="kl-rd-title"><strong>' + escHtml(nameStr) + "</strong>" + (codeStr ? " " + escHtml(codeStr) : "") + "</span>",
          '<span class="kl-rd-date">' + escHtml(b.t) + "</span>",
          '<span>区间涨跌 <strong style="color:' + pal.ma10 + ';">' + escHtml(fmtRel(tPct)) + "</strong></span>",
          '<span>' + escHtml(bLbl) + ' <strong style="color:' + pal.ma5 + ';">' + escHtml(fmtRel(bPct)) + "</strong></span>",
          '<span>超额收益 <strong>' + escHtml(fmtRel(spPct)) + "</strong></span>",
        ];
      } else if (state.singleValue) {
        parts = [
          '<span class="kl-rd-title"><strong>' + escHtml(nameStr) + "</strong>" + (codeStr ? " " + escHtml(codeStr) : "") + "</span>",
          '<span class="kl-rd-date">' + escHtml(b.t) + "</span>",
          '<span>' + barPriceLabel(state.meta, b.t) + ' <strong class="' + chgCls + '"' + chgStyle + ">" + fmtSeriesValue(b.c, symbolId, unit) + " (" + change.text + ")</strong></span>",
        ];
      } else {
        parts = [
          '<span class="kl-rd-title"><strong>' + escHtml(nameStr) + "</strong>" + (codeStr ? " " + escHtml(codeStr) : "") + "</span>",
          '<span class="kl-rd-date">' + escHtml(b.t) + "</span>",
          "<span>开 <strong>" + fmtSeriesValue(b.o, symbolId, unit) + "</strong></span>",
          "<span>高 <strong>" + fmtSeriesValue(b.h, symbolId, unit) + "</strong></span>",
          "<span>低 <strong>" + fmtSeriesValue(b.l, symbolId, unit) + "</strong></span>",
          '<span>' + barPriceLabel(state.meta, b.t) + ' <strong class="' + chgCls + '"' + chgStyle + ">" + fmtSeriesValue(b.c, symbolId, unit) + " (" + change.text + ")</strong></span>",
        ];
        if (state.ind && state.ind.hasVol && isFiniteNum(b.v) && b.v > 0) {
          parts.push("<span>量 <strong>" + fmtVol(b.v, mkt) + "</strong></span>");
        }
      }

      if (!isRebaseActive && state.ind) {
        if (state.overlays.MA) {
          if (isFiniteNum(state.ind.ma5[idx])) ovParts.push('<span class="kl-leg-ma5">MA5:' + fmtSeriesValue(state.ind.ma5[idx], symbolId, unit) + "</span>");
          if (isFiniteNum(state.ind.ma10[idx])) ovParts.push('<span class="kl-leg-ma10">MA10:' + fmtSeriesValue(state.ind.ma10[idx], symbolId, unit) + "</span>");
          if (isFiniteNum(state.ind.ma20[idx])) ovParts.push('<span class="kl-leg-ma20">MA20:' + fmtSeriesValue(state.ind.ma20[idx], symbolId, unit) + "</span>");
          if (isFiniteNum(state.ind.ma60[idx])) ovParts.push('<span class="kl-leg-ma60">MA60:' + fmtSeriesValue(state.ind.ma60[idx], symbolId, unit) + "</span>");
          if (isFiniteNum(state.ind.ma120[idx])) ovParts.push('<span class="kl-leg-ma120">MA120:' + fmtSeriesValue(state.ind.ma120[idx], symbolId, unit) + "</span>");
        }
        if (state.overlays.BOLL && isFiniteNum(state.ind.boll.mid[idx])) {
          ovParts.push(
            '<span class="kl-leg-boll">BOLL:' +
              fmtSeriesValue(state.ind.boll.upper[idx], symbolId, unit) + "/" +
              fmtSeriesValue(state.ind.boll.mid[idx], symbolId, unit) + "/" +
              fmtSeriesValue(state.ind.boll.lower[idx], symbolId, unit) + "</span>"
          );
        }
        if (state.overlays.EMA) {
          if (isFiniteNum(state.ind.ema12[idx])) ovParts.push('<span class="kl-leg-ema12" style="color:' + pal.ema12 + ';">EMA12:' + fmtSeriesValue(state.ind.ema12[idx], symbolId, unit) + "</span>");
          if (isFiniteNum(state.ind.ema26[idx])) ovParts.push('<span class="kl-leg-ema26" style="color:' + pal.ema26 + ';">EMA26:' + fmtSeriesValue(state.ind.ema26[idx], symbolId, unit) + "</span>");
        }
      }

      const dayEvents = state.eventsByDate && state.eventsByDate.get(b.t);
      const evHtml = Array.isArray(dayEvents) && dayEvents.length
        ? '<div class="kl-rd-ov kl-rd-event">' + dayEvents.slice(0, 2).map(function (ev) {
            return '<span>📌 <strong>' + escHtml(ev.title) + "</strong>" +
              (ev.summary ? "：" + escHtml(ev.summary) : "") +
              (ev.url ? ' <a href="' + escHtml(ev.url) + '" target="_blank" rel="noopener noreferrer">官方出处 ↗</a>' : "") +
              "</span>";
          }).join(" ") +
          (dayEvents.length > 2 ? ' <span class="kl-rd-event-more">（当日共 ' + dayEvents.length + " 项事件）</span>" : "") +
          "</div>"
        : "";

      readoutEl.innerHTML =
        '<div class="kl-rd-row">' + parts.join(" ") + "</div>" +
        (ovParts.length ? '<div class="kl-rd-ov">' + ovParts.join(" ") + "</div>" : "") +
        evHtml;
    }

    function sizeCanvases() {
      const rect = stageEl.getBoundingClientRect();
      if (!rect || rect.width <= 0 || rect.height <= 0) {
        return null;
      }
      const w = Math.max(240, Math.floor(rect.width));
      const h = Math.max(240, Math.floor(rect.height));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      [baseCanvas, overlayCanvas].forEach(function (cv) {
        if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
          cv.width = Math.round(w * dpr);
          cv.height = Math.round(h * dpr);
          cv.style.width = w + "px";
          cv.style.height = h + "px";
        }
      });
      return { w: w, h: h, dpr: dpr };
    }

    function drawLineSeries(ctx, arr, startIdx, endIdx, xFor, yFor, color, lineWidth, dashed) {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth || 1.25;
      if (dashed) ctx.setLineDash(dashed);
      ctx.beginPath();
      let started = false;
      for (let i = startIdx; i <= endIdx; i++) {
        const v = arr[i];
        if (!isFiniteNum(v)) {
          started = false;
          continue;
        }
        const x = xFor(i);
        const y = yFor(v);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      ctx.stroke();
      ctx.restore();
    }

    function drawBase() {
      if (state.destroyed) return;
      const dims = sizeCanvases();
      if (!dims) return;
      const w = dims.w;
      const h = dims.h;
      const dpr = dims.dpr;
      const ctx = baseCanvas.getContext("2d");
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const pal = getThemePalette(state.colorConv);
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, w, h);

      if (!state.bars.length || !state.ind) {
        state.layout = null;
        return;
      }

      const n = state.bars.length;
      const startIdx = Math.max(0, Math.min(n - 1, state.viewStart));
      const endIdx = Math.min(n - 1, startIdx + state.viewCount - 1);
      const visCount = Math.max(1, endIdx - startIdx + 1);
      const unit = (state.series && state.series.unit) || (state.meta && state.meta.unit) || "";
      const mkt = (state.series && state.series.market) || (state.meta && state.meta.market) || "";
      const symIdForFmt = (state.meta && state.meta.id) || state.symbolId;

      const padL = 10;
      const padR = w < 440 ? 68 : 76;
      const padT = 14;
      const xAxisH = 22;
      const subGap = 14;
      const plotW = Math.max(80, w - padL - padR);
      const availH = h - padT - xAxisH - subGap;
      const mainH = Math.round(availH * 0.68);
      const subH = Math.max(54, availH - mainH);
      const mainTop = padT;
      const mainBot = mainTop + mainH;
      const subTop = mainBot + subGap;
      const subBot = subTop + subH;

      // Main Pane: Either Viewport-Rebased 0% Benchmark Comparison OR Candlesticks + Overlays
      const useRebaseBench = !!(state.benchSymId && Array.isArray(state.benchBars) && state.benchBars.length > 0);
      const rebaseData = useRebaseBench
        ? computeViewportRebasedComparison(state.bars, state.benchBars, startIdx, endIdx)
        : null;

      let pMin = Infinity;
      let pMax = -Infinity;
      let anchorOffscreenHint = "";
      const hasAnchor = !useRebaseBench && !!(state.overlays.ANCHOR && state.safeAnchor && isFiniteNum(state.safeAnchor.low));

      if (useRebaseBench && rebaseData) {
        for (let i = startIdx; i <= endIdx; i++) {
          const tv = rebaseData.alignedTarget[i];
          const bv = rebaseData.alignedBench[i];
          if (isFiniteNum(tv)) {
            if (tv < pMin) pMin = tv;
            if (tv > pMax) pMax = tv;
          }
          if (isFiniteNum(bv)) {
            if (bv < pMin) pMin = bv;
            if (bv > pMax) pMax = bv;
          }
        }
        if (Number.isFinite(pMin) && Number.isFinite(pMax)) {
          pMin = Math.min(pMin, 0);
          pMax = Math.max(pMax, 0);
        }
      } else {
        for (let i = startIdx; i <= endIdx; i++) {
          const b = state.bars[i];
          if (b.l < pMin) pMin = b.l;
          if (b.h > pMax) pMax = b.h;
          if (state.overlays.MA) {
            [state.ind.ma5[i], state.ind.ma10[i], state.ind.ma20[i], state.ind.ma60[i], state.ind.ma120[i]].forEach(function (v) {
              if (isFiniteNum(v)) {
                if (v < pMin) pMin = v;
                if (v > pMax) pMax = v;
              }
            });
          }
          if (state.overlays.BOLL) {
            if (isFiniteNum(state.ind.boll.upper[i]) && state.ind.boll.upper[i] > pMax) pMax = state.ind.boll.upper[i];
            if (isFiniteNum(state.ind.boll.lower[i]) && state.ind.boll.lower[i] < pMin) pMin = state.ind.boll.lower[i];
          }
          if (state.overlays.EMA) {
            [state.ind.ema12[i], state.ind.ema26[i]].forEach(function (v) {
              if (isFiniteNum(v)) {
                if (v < pMin) pMin = v;
                if (v > pMax) pMax = v;
              }
            });
          }
        }
      }

      // Smart Y-axis clamping for Safe Anchor (include only if within ±35% of visible range)
      if (hasAnchor && isFiniteNum(pMin) && isFiniteNum(pMax)) {
        const loA = state.safeAnchor.low;
        const hiA = state.safeAnchor.high;
        const midP = (pMin + pMax) / 2;
        if (hiA >= pMin * 0.65 && loA <= pMax * 1.35) {
          pMin = Math.min(pMin, loA);
          pMax = Math.max(pMax, hiA);
        } else if (midP > 0) {
          const dirArrow = hiA < pMin ? "↓" : "↑";
          const aMid = (loA + hiA) / 2;
          const diffPct = ((state.bars[endIdx].c - aMid) / aMid) * 100;
          const rngTxt = loA === hiA ? fmtPrice(loA, unit) : fmtPrice(loA, unit) + "–" + fmtPrice(hiA, unit);
          const isGoldPhysLeftBand = isGoldLockedEffective() && eligiblePhysicalGold(state.symbolId, state.dualTrack);
          const lblPref = isGoldPhysLeftBand
            ? "左侧实物参考带（Track A分批 · 右侧锁0%）"
            : isGoldLockedEffective()
            ? "参考估值带（黄金红灯锁·暂不新买）"
            : "基本面安全锚";
          anchorOffscreenHint = dirArrow + " " + lblPref + " " + rngTxt + "（现价 " + (diffPct >= 0 ? "+" : "") + diffPct.toFixed(1) + "%）";
        }
      }

      if (!Number.isFinite(pMin) || !Number.isFinite(pMax)) return;
      if (pMax === pMin) {
        if (pMax === 0) {
          pMax = 1;
          pMin = -1;
        } else {
          const padFlat = Math.abs(pMax) * 0.02;
          pMax += padFlat;
          pMin -= padFlat;
        }
      }
      const pPad = (pMax - pMin) * 0.08;
      pMin -= pPad;
      pMax += pPad;

      const step = plotW / visCount;
      const barW = Math.max(1.5, Math.min(14, step * 0.68));
      const xFor = function (idx) {
        return padL + (idx - startIdx + 0.5) * step;
      };
      const yMain = function (val) {
        return mainTop + ((pMax - val) / (pMax - pMin)) * mainH;
      };

      // Pre-compute Last Price Reference Y so overlapping Y-axis tick labels are culled cleanly
      const lastC = state.bars[endIdx].c;
      const lastPrev = endIdx > 0 ? state.bars[endIdx - 1].c : state.bars[endIdx].o;
      const lastCol = lastC >= lastPrev ? pal.up : pal.down;
      const lastPlotVal = useRebaseBench && rebaseData && isFiniteNum(rebaseData.latestTargetPct)
        ? rebaseData.latestTargetPct
        : lastC;
      const yLast = Math.floor(yMain(lastPlotVal)) + 0.5;

      // Gridlines & Y-Axis Labels (Main Pane)
      ctx.font = '10.5px -apple-system, BlinkMacSystemFont, "SF Pro Display", "PingFang SC", sans-serif';
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      const mainTicks = 4;
      const mainTickYs = [];
      for (let t = 0; t <= mainTicks; t++) {
        const ratio = t / mainTicks;
        const y = Math.floor(mainTop + ratio * mainH) + 0.5;
        const v = pMax - ratio * (pMax - pMin);
        ctx.strokeStyle = pal.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + plotW, y);
        ctx.stroke();
        if (Math.abs(y - yLast) >= 16) {
          mainTickYs.push(y);
          ctx.fillStyle = pal.axisText;
          const lblAxis = useRebaseBench
            ? ((v >= 0 ? "+" : "") + v.toFixed(1) + "%")
            : fmtSeriesValue(v, symIdForFmt, unit);
          ctx.fillText(lblAxis, padL + plotW + 6, y, padR - 8);
        }
      }

      // Vertical Gridlines & X-Axis Dates
      const maxXLabels = w < 440 ? 4 : 6;
      const xEvery = Math.max(1, Math.ceil(visCount / maxXLabels));
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      for (let i = startIdx; i <= endIdx; i += xEvery) {
        const x = Math.floor(xFor(i)) + 0.5;
        ctx.strokeStyle = pal.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, mainTop);
        ctx.lineTo(x, mainBot);
        ctx.moveTo(x, subTop);
        ctx.lineTo(x, subBot);
        ctx.stroke();
        ctx.fillStyle = pal.axisText;
        const dtLbl = state.bars[i].t.slice(5);
        ctx.fillText(dtLbl, Math.max(padL + 18, Math.min(padL + plotW - 18, x)), subBot + 5);
      }

      // Safe Anchor Band Overlay
      if (hasAnchor && !anchorOffscreenHint) {
        const loA = state.safeAnchor.low;
        const hiA = state.safeAnchor.high;
        const goldLocked = isGoldLockedEffective();
        const yHi = Math.max(mainTop, Math.min(mainBot, yMain(hiA)));
        const yLo = Math.max(mainTop, Math.min(mainBot, yMain(loA)));
        const bandH = Math.max(4, Math.abs(yLo - yHi));
        const bandTop = loA === hiA ? yHi - 2 : Math.min(yHi, yLo);

        ctx.save();
        ctx.fillStyle = goldLocked ? pal.anchorLockFill : pal.anchorFill;
        ctx.fillRect(padL, bandTop, plotW, bandH);
        ctx.strokeStyle = goldLocked ? pal.anchorLockStroke : pal.anchorStroke;
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, Math.floor(yHi) + 0.5);
        ctx.lineTo(padL + plotW, Math.floor(yHi) + 0.5);
        if (loA !== hiA) {
          ctx.moveTo(padL, Math.floor(yLo) + 0.5);
          ctx.lineTo(padL + plotW, Math.floor(yLo) + 0.5);
        }
        ctx.stroke();
        ctx.setLineDash([]);
        const rngTxt = loA === hiA ? fmtPrice(loA, unit) : fmtPrice(loA, unit) + "–" + fmtPrice(hiA, unit);
        const isGoldPhysLeftBand = goldLocked && eligiblePhysicalGold(state.symbolId, state.dualTrack);
        const pillText = isGoldPhysLeftBand
          ? "左侧实物参考带（Track A分批 · 右侧锁0%） " + rngTxt
          : goldLocked
          ? "参考估值带（黄金红灯锁·暂不新买） " + rngTxt
          : "安全锚 " + rngTxt;
        ctx.font = '600 10px -apple-system, "PingFang SC", sans-serif';
        ctx.fillStyle = goldLocked ? pal.anchorLockStroke : pal.anchorStroke;
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText(pillText, padL + 6, Math.max(mainTop + 13, bandTop - 2), plotW - 10);
        ctx.restore();
      } else if (anchorOffscreenHint) {
        const hasVisibleEvents = !!(state.eventsByDate && state.eventsByDate.size > 0);
        ctx.save();
        ctx.font = '600 10px -apple-system, "PingFang SC", sans-serif';
        ctx.fillStyle = isGoldLockedEffective() ? pal.anchorLockStroke : pal.anchorStroke;
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText(anchorOffscreenHint, padL + 6, mainBot - (hasVisibleEvents ? 18 : 4), plotW - 10);
        ctx.restore();
      }

      if (useRebaseBench && rebaseData) {
        // 0.0% baseline
        const yZeroR = Math.floor(yMain(0)) + 0.5;
        ctx.save();
        ctx.strokeStyle = pal.axisLine;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, yZeroR);
        ctx.lineTo(padL + plotW, yZeroR);
        ctx.stroke();
        ctx.restore();
        drawLineSeries(ctx, rebaseData.alignedTarget, startIdx, endIdx, xFor, yMain, pal.ma10, 2.0, null);
        drawLineSeries(ctx, rebaseData.alignedBench, startIdx, endIdx, xFor, yMain, pal.ma5, 1.8, [5, 3]);
        const tLast = rebaseData.latestTargetPct;
        const bLast = rebaseData.latestBenchPct;
        const spLast = rebaseData.latestSpreadPct;
        const symLbl = (state.meta && state.meta.name) || state.symbolId;
        const bLbl = state.benchLabel || state.benchSymId;
        const legendTxt =
          "视口左端归0%（" + (rebaseData.baseDate || "") + "） · " +
          symLbl + " " + (isFiniteNum(tLast) ? (tLast >= 0 ? "+" : "") + tLast.toFixed(2) + "%" : "—") +
          " vs " + bLbl + " " + (isFiniteNum(bLast) ? (bLast >= 0 ? "+" : "") + bLast.toFixed(2) + "%" : "—") +
          (isFiniteNum(spLast) ? "（超额 " + (spLast >= 0 ? "+" : "") + spLast.toFixed(2) + "%）" : "");
        ctx.save();
        ctx.fillStyle = pal.axisText;
        ctx.font = '600 10.5px -apple-system, "PingFang SC", sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(legendTxt, padL + 4, mainTop + 2, plotW - 8);
        ctx.restore();
      } else {
        // BOLL Ribbon Fill & Lines
        if (state.overlays.BOLL) {
          const bu = state.ind.boll.upper;
          const bm = state.ind.boll.mid;
          const bl = state.ind.boll.lower;
          ctx.save();
          ctx.fillStyle = pal.bollFill;
          ctx.beginPath();
          let firstB = -1;
          let lastB = -1;
          for (let i = startIdx; i <= endIdx; i++) {
            if (isFiniteNum(bu[i]) && isFiniteNum(bl[i])) {
              if (firstB === -1) {
                firstB = i;
                ctx.moveTo(xFor(i), yMain(bu[i]));
              } else {
                ctx.lineTo(xFor(i), yMain(bu[i]));
              }
              lastB = i;
            }
          }
          if (firstB !== -1) {
            for (let i = lastB; i >= firstB; i--) {
              if (isFiniteNum(bl[i])) ctx.lineTo(xFor(i), yMain(bl[i]));
            }
            ctx.closePath();
            ctx.fill();
          }
          ctx.restore();
          drawLineSeries(ctx, bu, startIdx, endIdx, xFor, yMain, pal.bollStroke, 1, null);
          drawLineSeries(ctx, bm, startIdx, endIdx, xFor, yMain, pal.bollStroke, 1, [3, 3]);
          drawLineSeries(ctx, bl, startIdx, endIdx, xFor, yMain, pal.bollStroke, 1, null);
        }

        // Candlesticks OR Single-Value Smooth Area Line Chart
        if (state.singleValue) {
          const lineCol = pal.ma10;
          ctx.save();
          const grad = ctx.createLinearGradient(0, mainTop, 0, mainBot);
          grad.addColorStop(0, pal.areaTop);
          grad.addColorStop(1, pal.areaBot);
          ctx.fillStyle = grad;
          ctx.beginPath();
          let firstX = null;
          let lastXPt = null;
          for (let i = startIdx; i <= endIdx; i++) {
            const cx = xFor(i);
            const cyPt = yMain(state.bars[i].c);
            if (firstX === null) {
              firstX = cx;
              ctx.moveTo(cx, mainBot);
              ctx.lineTo(cx, cyPt);
            } else {
              ctx.lineTo(cx, cyPt);
            }
            lastXPt = cx;
          }
          if (firstX !== null && lastXPt !== null) {
            ctx.lineTo(lastXPt, mainBot);
            ctx.closePath();
            ctx.fill();
          }
          ctx.strokeStyle = lineCol;
          ctx.lineWidth = 2.0;
          ctx.beginPath();
          for (let i = startIdx; i <= endIdx; i++) {
            const cx = xFor(i);
            const cyPt = yMain(state.bars[i].c);
            if (i === startIdx) ctx.moveTo(cx, cyPt);
            else ctx.lineTo(cx, cyPt);
          }
          ctx.stroke();
          if (visCount <= 45) {
            ctx.fillStyle = lineCol;
            for (let i = startIdx; i <= endIdx; i++) {
              ctx.beginPath();
              ctx.arc(xFor(i), yMain(state.bars[i].c), 2.2, 0, Math.PI * 2);
              ctx.fill();
            }
          }
          ctx.restore();
        } else {
          for (let i = startIdx; i <= endIdx; i++) {
            const b = state.bars[i];
            const cx = Math.floor(xFor(i)) + 0.5;
            const isFlat = b.o === b.h && b.h === b.l && b.l === b.c;
            const isUp = isFlat ? (i > 0 ? b.c >= state.bars[i - 1].c : true) : b.c >= b.o;
            const col = isUp ? pal.up : pal.down;
            const yH = yMain(b.h);
            const yL = yMain(b.l);
            const yO = yMain(b.o);
            const yC = yMain(b.c);

            ctx.strokeStyle = col;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(cx, yH);
            ctx.lineTo(cx, yL);
            ctx.stroke();

            const topY = Math.min(yO, yC);
            const bodyH = Math.max(1.2, Math.abs(yC - yO));
            ctx.fillStyle = col;
            ctx.fillRect(cx - barW / 2, topY, barW, bodyH);
          }
        }

        // Moving Averages & EMA (Dedicated non-colliding EMA12/EMA26 palette)
        if (state.overlays.MA) {
          drawLineSeries(ctx, state.ind.ma5, startIdx, endIdx, xFor, yMain, pal.ma5, 1.2);
          drawLineSeries(ctx, state.ind.ma10, startIdx, endIdx, xFor, yMain, pal.ma10, 1.2);
          drawLineSeries(ctx, state.ind.ma20, startIdx, endIdx, xFor, yMain, pal.ma20, 1.3);
          drawLineSeries(ctx, state.ind.ma60, startIdx, endIdx, xFor, yMain, pal.ma60, 1.3);
          drawLineSeries(ctx, state.ind.ma120, startIdx, endIdx, xFor, yMain, pal.ma120, 1.2);
        }
        if (state.overlays.EMA) {
          drawLineSeries(ctx, state.ind.ema12, startIdx, endIdx, xFor, yMain, pal.ema12, 1.3, [4, 2]);
          drawLineSeries(ctx, state.ind.ema26, startIdx, endIdx, xFor, yMain, pal.ema26, 1.3, [4, 2]);
        }
      }

      // Event Timeline Markers along bottom of Main Pane (subtle tick + diamond, never obscuring candles)
      if (state.eventsByDate && state.eventsByDate.size > 0) {
        ctx.save();
        for (let i = startIdx; i <= endIdx; i++) {
          const evs = state.eventsByDate.get(state.bars[i].t);
          if (!evs || !evs.length) continue;
          const ex = Math.floor(xFor(i)) + 0.5;
          const ey = mainBot - 6.5;
          const r = 4.2;
          ctx.strokeStyle = pal.eventLine;
          ctx.lineWidth = 1;
          ctx.setLineDash([2, 2]);
          ctx.beginPath();
          ctx.moveTo(ex, Math.max(mainTop + 4, mainBot - 24));
          ctx.lineTo(ex, ey - r - 1);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = pal.eventDot;
          ctx.beginPath();
          ctx.moveTo(ex, ey - r);
          ctx.lineTo(ex + r, ey);
          ctx.lineTo(ex, ey + r);
          ctx.lineTo(ex - r, ey);
          ctx.closePath();
          ctx.fill();
          ctx.strokeStyle = pal.bg;
          ctx.lineWidth = 1.2;
          ctx.stroke();
        }
        ctx.restore();
      }

      // Last Price Dashed Reference Line + Right Pill
      ctx.save();
      ctx.strokeStyle = useRebaseBench || state.singleValue ? pal.ma10 : lastCol;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(padL, yLast);
      ctx.lineTo(padL + plotW, yLast);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = useRebaseBench || state.singleValue ? pal.ma10 : lastCol;
      ctx.fillRect(padL + plotW + 2, yLast - 8, padR - 4, 16);
      ctx.fillStyle = pal.isDark ? "#0f131a" : "#ffffff";
      ctx.font = '600 10px -apple-system, "SF Pro Display", sans-serif';
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      const lastPillTxt = useRebaseBench
        ? ((lastPlotVal >= 0 ? "+" : "") + lastPlotVal.toFixed(1) + "%")
        : fmtSeriesValue(lastC, symIdForFmt, unit);
      ctx.fillText(lastPillTxt, padL + plotW + 5, yLast, padR - 8);
      ctx.restore();

      // Sub-Panel Frame & Divider
      ctx.strokeStyle = pal.axisLine;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, Math.floor(mainBot) + 0.5);
      ctx.lineTo(padL + plotW, Math.floor(mainBot) + 0.5);
      ctx.moveTo(padL, Math.floor(subTop) + 0.5);
      ctx.lineTo(padL + plotW, Math.floor(subTop) + 0.5);
      ctx.moveTo(padL, Math.floor(subBot) + 0.5);
      ctx.lineTo(padL + plotW, Math.floor(subBot) + 0.5);
      ctx.stroke();

      // Sub-Panel Drawing
      const sub = state.sub;
      let subLabel = sub;
      if (sub === "VOL" && state.ind.hasVol) {
        let vMax = 0;
        for (let i = startIdx; i <= endIdx; i++) {
          const v = state.bars[i].v;
          if (isFiniteNum(v) && v > vMax) vMax = v;
        }
        vMax = vMax > 0 ? vMax * 1.12 : 1;
        const yVol = function (v) {
          return subBot - (v / vMax) * subH;
        };
        for (let i = startIdx; i <= endIdx; i++) {
          const b = state.bars[i];
          if (!isFiniteNum(b.v) || b.v <= 0) continue;
          const cx = xFor(i);
          const vy = yVol(b.v);
          const isFlat = b.o === b.h && b.h === b.l && b.l === b.c;
          const isUp = isFlat ? (i > 0 ? b.c >= state.bars[i - 1].c : true) : b.c >= b.o;
          ctx.fillStyle = isUp ? pal.upFade : pal.downFade;
          ctx.fillRect(cx - barW / 2, vy, barW, Math.max(1, subBot - vy));
        }
        drawLineSeries(ctx, state.ind.mavol5, startIdx, endIdx, xFor, yVol, pal.ma5, 1.1);
        drawLineSeries(ctx, state.ind.mavol10, startIdx, endIdx, xFor, yVol, pal.ma10, 1.1);
        ctx.fillStyle = pal.axisText;
        ctx.font = '10px -apple-system, "PingFang SC", sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(fmtVol(vMax, mkt), padL + plotW + 6, subTop + 2, padR - 8);
        const lastVol = state.bars[endIdx].v;
        subLabel = isFiniteNum(lastVol) && lastVol > 0 ? "VOL(5,10) " + fmtVol(lastVol, mkt) : "VOL(5,10) 待官收同步";
      } else if (sub === "MACD") {
        let mAbs = 0.001;
        for (let i = startIdx; i <= endIdx; i++) {
          [state.ind.macd.dif[i], state.ind.macd.dea[i], state.ind.macd.hist[i]].forEach(function (v) {
            if (isFiniteNum(v) && Math.abs(v) > mAbs) mAbs = Math.abs(v);
          });
        }
        mAbs *= 1.15;
        const yM = function (v) {
          return subTop + ((mAbs - v) / (2 * mAbs)) * subH;
        };
        const yZero = Math.floor(yM(0)) + 0.5;
        ctx.strokeStyle = pal.grid;
        ctx.beginPath();
        ctx.moveTo(padL, yZero);
        ctx.lineTo(padL + plotW, yZero);
        ctx.stroke();

        for (let i = startIdx; i <= endIdx; i++) {
          const hv = state.ind.macd.hist[i];
          if (!isFiniteNum(hv)) continue;
          const prevHv = i > 0 ? state.ind.macd.hist[i - 1] : 0;
          const exp = !isFiniteNum(prevHv) || Math.abs(hv) >= Math.abs(prevHv);
          const col = hv >= 0 ? (exp ? pal.up : pal.upFade) : (exp ? pal.down : pal.downFade);
          const cx = xFor(i);
          const yh = yM(hv);
          ctx.fillStyle = col;
          ctx.fillRect(cx - barW * 0.38, Math.min(yZero, yh), Math.max(1.2, barW * 0.76), Math.max(1, Math.abs(yh - yZero)));
        }
        drawLineSeries(ctx, state.ind.macd.dif, startIdx, endIdx, xFor, yM, pal.ma10, 1.2);
        drawLineSeries(ctx, state.ind.macd.dea, startIdx, endIdx, xFor, yM, pal.ma20, 1.2);
        const mAxisDp = mAbs < 0.05 ? 4 : mAbs < 0.5 ? 3 : 2;
        ctx.fillStyle = pal.axisText;
        ctx.font = '10px -apple-system, "PingFang SC", sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(fmtNum(mAbs, mAxisDp), padL + plotW + 6, subTop + 2, padR - 8);
        ctx.textBaseline = "bottom";
        ctx.fillText(fmtNum(-mAbs, mAxisDp), padL + plotW + 6, subBot - 2, padR - 8);
        const mDifEnd = state.ind.macd.dif[endIdx];
        const mDeaEnd = state.ind.macd.dea[endIdx];
        const mBarEnd = state.ind.macd.hist[endIdx];
        const mReadAbs = Math.max(
          isFiniteNum(mDifEnd) ? Math.abs(mDifEnd) : 0,
          isFiniteNum(mDeaEnd) ? Math.abs(mDeaEnd) : 0,
          isFiniteNum(mBarEnd) ? Math.abs(mBarEnd) : 0
        );
        const mdp = mReadAbs < 0.05 ? 4 : mReadAbs < 0.5 ? 3 : 2;
        subLabel =
          "MACD(12,26,9) DIF:" + fmtNum(mDifEnd, mdp) +
          " DEA:" + fmtNum(mDeaEnd, mdp) +
          " BAR:" + fmtNum(mBarEnd, mdp);
      } else if (sub === "RSI") {
        const yR = function (v) {
          return subTop + ((100 - v) / 100) * subH;
        };
        ctx.fillStyle = pal.zoneOver;
        ctx.fillRect(padL, yR(100), plotW, yR(70) - yR(100));
        ctx.fillStyle = pal.zoneUnder;
        ctx.fillRect(padL, yR(30), plotW, yR(0) - yR(30));
        [70, 50, 30].forEach(function (lv) {
          const y = Math.floor(yR(lv)) + 0.5;
          ctx.save();
          ctx.strokeStyle = pal.grid;
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(padL, y);
          ctx.lineTo(padL + plotW, y);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = pal.axisText;
          ctx.font = '10px -apple-system, sans-serif';
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(String(lv), padL + plotW + 6, y);
        });
        drawLineSeries(ctx, state.ind.rsi6, startIdx, endIdx, xFor, yR, pal.ma5, 1.15);
        drawLineSeries(ctx, state.ind.rsi12, startIdx, endIdx, xFor, yR, pal.ma10, 1.25);
        drawLineSeries(ctx, state.ind.rsi24, startIdx, endIdx, xFor, yR, pal.ma20, 1.15);
        subLabel =
          "RSI(6,12,24) " + fmtNum(state.ind.rsi6[endIdx], 1) +
          " / " + fmtNum(state.ind.rsi12[endIdx], 1) +
          " / " + fmtNum(state.ind.rsi24[endIdx], 1);
      } else if (sub === "KDJ") {
        let kMin = 0;
        let kMax = 100;
        for (let i = startIdx; i <= endIdx; i++) {
          const jv = state.ind.kdj.j[i];
          if (isFiniteNum(jv)) {
            if (jv < kMin) kMin = jv;
            if (jv > kMax) kMax = jv;
          }
        }
        kMin = Math.floor(kMin - 5);
        kMax = Math.ceil(kMax + 5);
        const yK = function (v) {
          return subTop + ((kMax - v) / Math.max(1, kMax - kMin)) * subH;
        };
        [80, 20].forEach(function (lv) {
          const y = Math.floor(yK(lv)) + 0.5;
          ctx.save();
          ctx.strokeStyle = pal.grid;
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(padL, y);
          ctx.lineTo(padL + plotW, y);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = pal.axisText;
          ctx.font = '10px -apple-system, sans-serif';
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(String(lv), padL + plotW + 6, y);
        });
        drawLineSeries(ctx, state.ind.kdj.k, startIdx, endIdx, xFor, yK, pal.ma5, 1.2);
        drawLineSeries(ctx, state.ind.kdj.d, startIdx, endIdx, xFor, yK, pal.ma10, 1.2);
        drawLineSeries(ctx, state.ind.kdj.j, startIdx, endIdx, xFor, yK, pal.ma20, 1.2);
        subLabel =
          "KDJ(9,3,3) K:" + fmtNum(state.ind.kdj.k[endIdx], 1) +
          " D:" + fmtNum(state.ind.kdj.d[endIdx], 1) +
          " J:" + fmtNum(state.ind.kdj.j[endIdx], 1);
      } else if (sub === "ATR") {
        let aMax = 0;
        let aMin = Infinity;
        for (let i = startIdx; i <= endIdx; i++) {
          const v = state.ind.atr14[i];
          if (isFiniteNum(v)) {
            if (v > aMax) aMax = v;
            if (v < aMin) aMin = v;
          }
        }
        if (!Number.isFinite(aMin) || aMax <= 0) {
          aMin = 0;
          aMax = 1;
        } else if (aMax === aMin) {
          aMax *= 1.1;
          aMin *= 0.9;
        }
        const yA = function (v) {
          return subTop + ((aMax - v) / (aMax - aMin)) * subH;
        };
        drawLineSeries(ctx, state.ind.atr14, startIdx, endIdx, xFor, yA, pal.ma60, 1.4);
        ctx.fillStyle = pal.axisText;
        ctx.font = '10px -apple-system, sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText(fmtPrice(aMax, unit), padL + plotW + 6, subTop + 2, padR - 8);
        const curA = state.ind.atr14[endIdx];
        const atrPct = isFiniteNum(curA) && lastC > 0 ? "（日均振幅 ±" + ((curA / lastC) * 100).toFixed(2) + "%）" : "";
        subLabel = "ATR(14) " + fmtPrice(curA, unit) + atrPct;
      } else if (sub === "BIAS") {
        let bAbs = 5;
        for (let i = startIdx; i <= endIdx; i++) {
          const v = state.ind.bias20[i];
          if (isFiniteNum(v) && Math.abs(v) > bAbs) bAbs = Math.abs(v);
        }
        bAbs = Math.ceil(bAbs * 1.15);
        const yB = function (v) {
          return subTop + ((bAbs - v) / (2 * bAbs)) * subH;
        };
        const yZ = Math.floor(yB(0)) + 0.5;
        ctx.strokeStyle = pal.grid;
        ctx.beginPath();
        ctx.moveTo(padL, yZ);
        ctx.lineTo(padL + plotW, yZ);
        ctx.stroke();
        drawLineSeries(ctx, state.ind.bias20, startIdx, endIdx, xFor, yB, pal.ma20, 1.35);
        ctx.fillStyle = pal.axisText;
        ctx.font = '10px -apple-system, sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText("+" + bAbs + "%", padL + plotW + 6, subTop + 2, padR - 8);
        ctx.textBaseline = "bottom";
        ctx.fillText("-" + bAbs + "%", padL + plotW + 6, subBot - 2, padR - 8);
        const curB = state.ind.bias20[endIdx];
        subLabel = "BIAS(20) " + (isFiniteNum(curB) ? (curB >= 0 ? "+" : "") + curB.toFixed(2) + "%" : "—");
      } else if (sub === "DD" && state.ind.drawdown) {
        const ddObj = state.ind.drawdown;
        const ddArr = ddObj.drawdownPct;
        let ddMin = -5;
        for (let i = startIdx; i <= endIdx; i++) {
          if (isFiniteNum(ddArr[i]) && ddArr[i] < ddMin) ddMin = ddArr[i];
        }
        ddMin = Math.floor(ddMin * 1.15);
        const yDD = function (v) {
          return subTop + ((0 - v) / Math.max(1, -ddMin)) * subH;
        };
        const yZeroD = Math.floor(yDD(0)) + 0.5;
        ctx.save();
        ctx.fillStyle = pal.downFade;
        ctx.beginPath();
        let startedD = false;
        let lastX = padL;
        for (let i = startIdx; i <= endIdx; i++) {
          const v = ddArr[i];
          if (!isFiniteNum(v)) continue;
          const x = xFor(i);
          if (!startedD) {
            ctx.moveTo(x, yZeroD);
            ctx.lineTo(x, yDD(v));
            startedD = true;
          } else {
            ctx.lineTo(x, yDD(v));
          }
          lastX = x;
        }
        if (startedD) {
          ctx.lineTo(lastX, yZeroD);
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
        drawLineSeries(ctx, ddArr, startIdx, endIdx, xFor, yDD, pal.down, 1.35, null);
        ctx.fillStyle = pal.axisText;
        ctx.font = '10px -apple-system, sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText("0%", padL + plotW + 6, subTop + 2, padR - 8);
        ctx.textBaseline = "bottom";
        ctx.fillText(ddMin.toFixed(0) + "%", padL + plotW + 6, subBot - 2, padR - 8);
        const curDD = ddArr[endIdx];
        const uwDays = ddObj.daysUnderwater[endIdx] || 0;
        const recTxt = uwDays > 0
          ? "已水下 " + uwDays + " 日"
          : (ddObj.recovered && isFiniteNum(ddObj.recoveryDays)
            ? "最大回撤修复 " + ddObj.recoveryDays + " 日"
            : "已创新高");
        subLabel =
          "水下回撤 " + (isFiniteNum(curDD) ? curDD.toFixed(2) + "%" : "—") +
          " · 最大 " + (isFiniteNum(ddObj.maxDrawdownPct) ? ddObj.maxDrawdownPct.toFixed(2) + "%" : "—") +
          " · " + recTxt;
      } else if (sub === "RATIO") {
        const rArr = state.ratioData && state.ratioData.aligned ? state.ratioData.aligned : null;
        let rMin = Infinity;
        let rMax = -Infinity;
        if (rArr) {
          for (let i = startIdx; i <= endIdx; i++) {
            if (isFiniteNum(rArr[i])) {
              if (rArr[i] < rMin) rMin = rArr[i];
              if (rArr[i] > rMax) rMax = rArr[i];
            }
          }
        }
        if (state.ratioError || !rArr || !Number.isFinite(rMin) || !Number.isFinite(rMax)) {
          const reasonR = state.ratioError || "重叠日期不足或分片暂缺";
          subLabel = "比率 " + (state.ratioPresetId || "") + " · " + reasonR;
          ctx.save();
          ctx.fillStyle = pal.axisText;
          ctx.font = '12px -apple-system, "PingFang SC", sans-serif';
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(reasonR, padL + plotW / 2, subTop + subH / 2, plotW - 16);
          ctx.restore();
        } else {
          if (rMax === rMin) { rMax *= 1.05; rMin *= 0.95; }
          const rPad = (rMax - rMin) * 0.1;
          rMin -= rPad; rMax += rPad;
          const yRat = function (v) { return subTop + ((rMax - v) / (rMax - rMin)) * subH; };
          drawLineSeries(ctx, rArr, startIdx, endIdx, xFor, yRat, pal.ma10, 1.5, null);
          ctx.fillStyle = pal.axisText;
          ctx.font = '10px -apple-system, sans-serif';
          ctx.textAlign = "left";
          ctx.textBaseline = "top";
          ctx.fillText(fmtPrice(rMax, ""), padL + plotW + 6, subTop + 2, padR - 8);
          ctx.textBaseline = "bottom";
          ctx.fillText(fmtPrice(rMin, ""), padL + plotW + 6, subBot - 2, padR - 8);
          subLabel =
            "比率 " + state.ratioPresetId + " · 最新 " + fmtPrice(state.ratioData.latest, "") +
            "（重叠 " + state.ratioData.points.length + " 日）";
        }
      } else if (sub === "AH") {
        const aArr = state.ahData && state.ahData.aligned ? state.ahData.aligned : null;
        let aMin = Infinity;
        let aMax = -Infinity;
        if (aArr) {
          for (let i = startIdx; i <= endIdx; i++) {
            if (isFiniteNum(aArr[i])) {
              if (aArr[i] < aMin) aMin = aArr[i];
              if (aArr[i] > aMax) aMax = aArr[i];
            }
          }
        }
        if (state.ahError || !aArr || !Number.isFinite(aMin) || !Number.isFinite(aMax)) {
          const reasonA = state.ahError || "重叠日期不足或分片暂缺";
          subLabel = "A/H溢价 " + (state.ahPairLabel || "") + " · " + reasonA;
          ctx.save();
          ctx.fillStyle = pal.axisText;
          ctx.font = '12px -apple-system, "PingFang SC", sans-serif';
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(reasonA, padL + plotW / 2, subTop + subH / 2, plotW - 16);
          ctx.restore();
        } else {
          aMin = Math.min(aMin, 0);
          aMax = Math.max(aMax, 0);
          if (aMax === aMin) { aMax += 5; aMin -= 5; }
          const aPad = (aMax - aMin) * 0.12;
          aMin -= aPad; aMax += aPad;
          const yAH = function (v) { return subTop + ((aMax - v) / (aMax - aMin)) * subH; };
          const yZeroA = Math.floor(yAH(0)) + 0.5;
          ctx.strokeStyle = pal.grid;
          ctx.beginPath();
          ctx.moveTo(padL, yZeroA);
          ctx.lineTo(padL + plotW, yZeroA);
          ctx.stroke();
          drawLineSeries(ctx, aArr, startIdx, endIdx, xFor, yAH, pal.ma20, 1.5, null);
          ctx.fillStyle = pal.axisText;
          ctx.font = '10px -apple-system, sans-serif';
          ctx.textAlign = "left";
          ctx.textBaseline = "top";
          ctx.fillText((aMax >= 0 ? "+" : "") + aMax.toFixed(1) + "%", padL + plotW + 6, subTop + 2, padR - 8);
          ctx.textBaseline = "bottom";
          ctx.fillText((aMin >= 0 ? "+" : "") + aMin.toFixed(1) + "%", padL + plotW + 6, subBot - 2, padR - 8);
          subLabel =
            "A/H溢价 " + state.ahPairLabel + " · 最新 " +
            (isFiniteNum(state.ahData.latest) ? (state.ahData.latest >= 0 ? "+" : "") + state.ahData.latest.toFixed(2) + "%" : "—") +
            (isFiniteNum(state.ahData.avg) ? " · 均值 " + (state.ahData.avg >= 0 ? "+" : "") + state.ahData.avg.toFixed(1) + "%" : "");
        }
      }

      state.layout = {
        w: w,
        h: h,
        dpr: dpr,
        padL: padL,
        padR: padR,
        plotW: plotW,
        mainTop: mainTop,
        mainBot: mainBot,
        mainH: mainH,
        subTop: subTop,
        subBot: subBot,
        startIdx: startIdx,
        endIdx: endIdx,
        visCount: visCount,
        step: step,
        pMin: pMin,
        pMax: pMax,
        unit: unit,
        symbolId: symIdForFmt,
        mainTickYs: mainTickYs,
        yLast: yLast,
        subLabel: subLabel,
        useRebaseBench: useRebaseBench,
        rebaseAlignedTarget: useRebaseBench && rebaseData ? rebaseData.alignedTarget : null,
      };
    }

    function drawCompactSubLegend(ctx, L, pal, text) {
      if (!text) return;
      ctx.save();
      ctx.font = '600 10px -apple-system, "PingFang SC", sans-serif';
      const maxW = Math.max(40, L.plotW - 10);
      const measured = Math.ceil(ctx.measureText(text).width);
      const boxW = Math.min(maxW, measured + 10);
      ctx.fillStyle = pal.subLegendBg;
      ctx.fillRect(L.padL + 2, L.subTop + 2, boxW, 14);
      ctx.fillStyle = pal.axisText;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(text, L.padL + 6, L.subTop + 9, maxW - 8);
      ctx.restore();
    }

    function drawOverlay() {
      if (state.destroyed) return;
      const ctx = overlayCanvas.getContext("2d");
      if (!ctx) return;
      const L = state.layout;
      if (!L) {
        ctx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);
        return;
      }
      ctx.setTransform(L.dpr, 0, 0, L.dpr, 0, 0);
      ctx.clearRect(0, 0, L.w, L.h);

      const pal = getThemePalette(state.colorConv);
      if (state.hoverIdx < L.startIdx || state.hoverIdx > L.endIdx) {
        drawCompactSubLegend(ctx, L, pal, L.subLabel);
        return;
      }
      const b = state.bars[state.hoverIdx];
      if (!b) {
        drawCompactSubLegend(ctx, L, pal, L.subLabel);
        return;
      }
      const cx = Math.floor(L.padL + (state.hoverIdx - L.startIdx + 0.5) * L.step) + 0.5;
      const defaultYVal = L.useRebaseBench && L.rebaseAlignedTarget && isFiniteNum(L.rebaseAlignedTarget[state.hoverIdx])
        ? L.rebaseAlignedTarget[state.hoverIdx]
        : (L.useRebaseBench ? null : b.c);
      const cy = state.hoverY >= L.mainTop && state.hoverY <= L.mainBot
        ? Math.floor(state.hoverY) + 0.5
        : (isFiniteNum(defaultYVal)
          ? Math.floor(L.mainTop + ((L.pMax - defaultYVal) / (L.pMax - L.pMin)) * L.mainH) + 0.5
          : -1);

      // Live sub-panel indicator readout at hovered bar
      let hSubTxt = "";
      const hi = state.hoverIdx;
      const hoverMkt = (state.series && state.series.market) || (state.meta && state.meta.market) || "";
      if (state.ind) {
        if (state.sub === "VOL") {
          hSubTxt = "VOL " + fmtVol(b.v, hoverMkt);
        } else if (state.sub === "MACD") {
          const { dif, dea, hist } = state.ind.macd;
          const d = dif[hi], e = dea[hi], m = hist[hi];
          hSubTxt = "MACD  DIF:" + (isFiniteNum(d) ? d.toFixed(2) : "—") + "  DEA:" + (isFiniteNum(e) ? e.toFixed(2) : "—") + "  HIST:" + (isFiniteNum(m) ? m.toFixed(2) : "—");
        } else if (state.sub === "RSI") {
          const r6 = state.ind.rsi6[hi], r12 = state.ind.rsi12[hi], r24 = state.ind.rsi24[hi];
          hSubTxt = "RSI6:" + (isFiniteNum(r6) ? r6.toFixed(1) : "—") + "  RSI12:" + (isFiniteNum(r12) ? r12.toFixed(1) : "—") + "  RSI24:" + (isFiniteNum(r24) ? r24.toFixed(1) : "—");
        } else if (state.sub === "KDJ") {
          const { k: kValues, d: dValues, j: jValues } = state.ind.kdj;
          const k = kValues[hi], d = dValues[hi], j = jValues[hi];
          hSubTxt = "K:" + (isFiniteNum(k) ? k.toFixed(1) : "—") + "  D:" + (isFiniteNum(d) ? d.toFixed(1) : "—") + "  J:" + (isFiniteNum(j) ? j.toFixed(1) : "—");
        } else if (state.sub === "ATR") {
          const a = state.ind.atr14[hi];
          hSubTxt = "ATR(14) " + (isFiniteNum(a) ? a.toFixed(2) : "—");
        } else if (state.sub === "BIAS") {
          const bs = state.ind.bias20[hi];
          hSubTxt = "BIAS(20) " + (isFiniteNum(bs) ? (bs >= 0 ? "+" : "") + bs.toFixed(2) + "%" : "—");
        } else if (state.sub === "DD" && state.ind.drawdown) {
          const ddv = state.ind.drawdown.drawdownPct[hi];
          const uwd = state.ind.drawdown.daysUnderwater[hi];
          hSubTxt = "水下回撤 " + (isFiniteNum(ddv) ? ddv.toFixed(2) + "%" : "—") + " · 水下第 " + uwd + " 日";
        } else if (state.sub === "RATIO" && state.ratioData && state.ratioData.aligned) {
          const rv = state.ratioData.aligned[hi];
          hSubTxt = "比率 " + state.ratioPresetId + " " + (isFiniteNum(rv) ? fmtPrice(rv, "") : "—");
        } else if (state.sub === "AH" && state.ahData && state.ahData.aligned) {
          const ahv = state.ahData.aligned[hi];
          hSubTxt = "A/H溢价 " + state.ahPairLabel + " " + (isFiniteNum(ahv) ? (ahv >= 0 ? "+" : "") + ahv.toFixed(2) + "%" : "—");
        }
      }
      drawCompactSubLegend(ctx, L, pal, hSubTxt || L.subLabel);

      ctx.save();
      ctx.strokeStyle = pal.crosshair;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, L.mainTop);
      ctx.lineTo(cx, L.subBot);
      if (cy >= L.mainTop && cy <= L.mainBot) {
        ctx.moveTo(L.padL, cy);
        ctx.lineTo(L.padL + L.plotW, cy);
      }
      ctx.stroke();
      ctx.setLineDash([]);

      // Price / Rebased-% Axis Pill (cull static Y-axis ticks within < 16px)
      if (cy >= L.mainTop && cy <= L.mainBot) {
        if (Array.isArray(L.mainTickYs)) {
          ctx.fillStyle = pal.bg;
          for (let ti = 0; ti < L.mainTickYs.length; ti++) {
            const ty = L.mainTickYs[ti];
            if (Math.abs(ty - cy) < 16) {
              ctx.fillRect(L.padL + L.plotW + 1, ty - 8, L.padR - 2, 16);
            }
          }
        }
        const hoverPrice = L.pMax - ((cy - L.mainTop) / L.mainH) * (L.pMax - L.pMin);
        const pillValTxt = L.useRebaseBench
          ? ((hoverPrice >= 0 ? "+" : "") + hoverPrice.toFixed(2) + "%")
          : fmtSeriesValue(hoverPrice, L.symbolId, L.unit);
        ctx.fillStyle = pal.pillBg;
        ctx.fillRect(L.padL + L.plotW + 2, cy - 8, L.padR - 4, 16);
        ctx.fillStyle = pal.pillText;
        ctx.font = '600 10px -apple-system, "SF Pro Display", sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(pillValTxt, L.padL + L.plotW + 5, cy, L.padR - 8);
      }

      // Date Axis Pill
      const pillW = 74;
      const pillX = Math.max(L.padL, Math.min(L.padL + L.plotW - pillW, cx - pillW / 2));
      ctx.fillStyle = pal.pillBg;
      ctx.fillRect(pillX, L.subBot + 2, pillW, 17);
      ctx.fillStyle = pal.pillText;
      ctx.font = '600 10px -apple-system, "SF Pro Display", sans-serif';
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(b.t, pillX + pillW / 2, L.subBot + 10.5);

      // Active Event Highlight & Non-Obscuring Top Badge when hovering an event day
      const hoverEvs = state.eventsByDate && state.eventsByDate.get(b.t);
      if (Array.isArray(hoverEvs) && hoverEvs.length > 0) {
        const ey = L.mainBot - 6.5;
        const r = 5.2;
        ctx.fillStyle = pal.eventDot;
        ctx.beginPath();
        ctx.moveTo(cx, ey - r);
        ctx.lineTo(cx + r, ey);
        ctx.lineTo(cx, ey + r);
        ctx.lineTo(cx - r, ey);
        ctx.closePath();
        ctx.fill();
        ctx.strokeStyle = pal.bg;
        ctx.lineWidth = 1.4;
        ctx.stroke();

        const rawTitle = String(hoverEvs[0].title || "");
        const shortTitle = rawTitle.length > 26 ? rawTitle.slice(0, 25) + "…" : rawTitle;
        const evBadgeTxt = "◆ " + shortTitle + (hoverEvs.length > 1 ? " (+" + (hoverEvs.length - 1) + ")" : "");
        ctx.font = '600 10.5px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
        const maxBadgeW = Math.max(80, L.plotW - 12);
        const badgeW = Math.min(maxBadgeW, Math.ceil(ctx.measureText(evBadgeTxt).width) + 14);
        const badgeH = 18;
        const badgeX = Math.max(L.padL + 4, Math.min(L.padL + L.plotW - badgeW - 4, cx - badgeW / 2));
        const badgeY = L.mainTop + (L.useRebaseBench ? 18 : 4);
        ctx.fillStyle = pal.eventBadgeBg;
        ctx.fillRect(badgeX, badgeY, badgeW, badgeH);
        ctx.strokeStyle = pal.eventBadgeBorder;
        ctx.lineWidth = 1;
        ctx.strokeRect(badgeX + 0.5, badgeY + 0.5, badgeW - 1, badgeH - 1);
        ctx.fillStyle = pal.eventBadgeText;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(evBadgeTxt, badgeX + 7, badgeY + badgeH / 2, badgeW - 14);
      }
      ctx.restore();
    }

    function drawAll() {
      drawBase();
      drawOverlay();
      updateReadout(state.hoverIdx >= 0 ? state.hoverIdx : state.bars.length - 1);
      if (state.viewMode === "table") {
        renderDataTable();
      }
    }

    function showEmpty(msg) {
      baseCanvas.setAttribute("aria-label", "K线图：" + msg);
      state.errorMsg = msg;
      if (emptyEl) {
        emptyEl.hidden = false;
        emptyEl.innerHTML =
          '<div class="kline-empty-title">暂未加载到该标的 K 线分片</div>' +
          '<div class="kline-empty-sub">' + escHtml(msg) + "</div>";
      }
      if (tableBodyEl) {
        tableBodyEl.innerHTML = '<tr><td colspan="8" class="sec-sub">' + escHtml(msg || "暂无可展示的 K 线数据") + "</td></tr>";
      }
      if (footEl) footEl.textContent = "";
      if (diagEl) diagEl.innerHTML = "";
      updateReadout(-1);
      drawBase();
    }

    function hideEmpty() {
      state.errorMsg = "";
      if (emptyEl) emptyEl.hidden = true;
    }

    function updateFootNote() {
      if (!footEl || !state.bars.length) return;
      const lastDt = state.bars[state.bars.length - 1].t;
      const attribution = catalogQuoteAttribution(Object.assign({}, state.meta, state.series, { latest_date: lastDt }));
      const hint = window.innerWidth <= 640
        ? "滑动平移 · 双指缩放 · 点按或长按查价"
        : opts.mode === "compact"
        ? "拖拽平移 · Ctrl/⌘+滚轮或点击＋/−缩放 · 手机端长按查价"
        : "拖拽平移 · 滚轮/双指缩放 · 点击或长按查看逐日价量";
      footEl.textContent = attribution + " · 共 " + state.bars.length + " 根日线｜" + hint + " · 键盘左右键逐日，Home/End 至首末日";
    }

    function load(symbolId, extraMeta) {
      state.symbolId = String(symbolId || "").trim();
      if (extraMeta) {
        const nextAnchor = normalizeAnchor(extraMeta);
        state.safeAnchor = nextAnchor;
        if (typeof extraMeta.goldLocked === "boolean") state.goldLocked = extraMeta.goldLocked;
        else state.goldLocked = false;
        state.dualTrack = extraMeta.dualTrack || null;
      }
      state.loading = true;
      state.bars = [];
      state.ind = null;
      state.hoverIdx = -1;
      state.hoverLocked = false;
      hideEmpty();
      if (footEl) footEl.textContent = "";
      renderDiagnosisBlock();
      updateReadout(-1);

      baseCanvas.setAttribute("aria-label", "正在加载 K 线");
      const reqSym = state.symbolId;
      const requestNumber = ++state.loadRequest;
      return loadSeries(reqSym, opts.basePath).then(function (res) {
        if (state.destroyed || state.loadRequest !== requestNumber) return;
        state.loading = false;
        if (res.status !== "ok" || !res.bars.length) {
          const reason =
            res.status === "no_manifest"
              ? "当前静态站点尚未包含 K 线行情分片文件，下个班次自动刷新后将即时展示交互 K 线。"
              : "该标的暂缺可用历史 K 线数据（可能受休市或跨源接口波动影响），文字档案与基本面数据不受影响。";
          showEmpty(reason);
          return;
        }
        state.meta = res.meta;
        state.series = res.series;
        state.bars = res.bars;
        state.singleValue = isSingleValueSeries(res.bars);
        state.eventsByDate = matchEventsForSymbol(readInlineKlineEvents(), (res.meta && res.meta.id) || reqSym);
        state.ind = computeIndicators(res.bars);
        // Re-align any active ratio or A/H premium overlay to the newly loaded symbol's bar dates
        if (state.ratioPresetId && state.ratioRawPair) {
          state.ratioData = computeRatioSeries(state.ratioRawPair.numBars, state.ratioRawPair.denBars, state.bars);
        }
        if (state.ahPairKey && state.ahRawPair) {
          state.ahData = computeAHPremiumSeries(state.ahRawPair.aBars, state.ahRawPair.hBars, state.ahRawPair.fxInput, state.bars);
        }
        if (!state.ind.hasVol && state.sub === "VOL") {
          state.sub = "MACD";
        }
        hideEmpty();
        updateFootNote();
        renderDiagnosisBlock();
        if (baseCanvas && res.meta) {
          const lastB = res.bars[res.bars.length - 1];
          const lbl = (res.meta.name || res.meta.code || "") + (lastB ? (" 最新 " + fmtPrice(lastB.c, res.meta.unit) + " (" + lastB.t + ")") : "");
          baseCanvas.setAttribute("aria-label", "K线图：" + lbl + "。使用左右方向键逐个读数。");
        }
        applyTimeframe(state.timeframe >= 0 ? state.timeframe : 66);
        if (typeof opts.onSymbolChange === "function") {
          opts.onSymbolChange(res.meta, res.series, res.manifest);
        }
      });
    }

    function exportChartPng() {
      if (!state.bars.length) return;
      if (!state.layout) drawAll();
      const L = state.layout;
      if (!L) return;
      const pal = getThemePalette(state.colorConv);
      const dpr = L.dpr || 2;
      const headH = 36;
      const outCanvas = document.createElement("canvas");
      const outW = Math.round(L.w * dpr);
      const outH = Math.round((L.h + headH) * dpr);
      outCanvas.width = outW;
      outCanvas.height = outH;
      const octx = outCanvas.getContext("2d");
      if (!octx) return;
      octx.setTransform(dpr, 0, 0, dpr, 0, 0);
      octx.fillStyle = pal.bg;
      octx.fillRect(0, 0, L.w, L.h + headH);

      const nameStr = (state.meta && state.meta.name) || (state.series && state.series.name) || state.symbolId;
      const codeStr = state.meta?.listing_code || (state.series && state.series.code) || (state.meta && state.meta.code) || "";
      const lastDt = state.bars[state.bars.length - 1].t || "";
      const snapTime = (state.meta && state.meta.snapshotTime) ? (" · 截点 " + state.meta.snapshotTime) : "";
      const headerTxt = nameStr + (codeStr ? " (" + codeStr + ")" : "") + " · 行情日 " + lastDt + snapTime;

      octx.fillStyle = pal.isDark ? "#e2e8f0" : "#171716";
      octx.font = '700 13px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
      octx.textAlign = "left";
      octx.textBaseline = "middle";
      octx.fillText(headerTxt, 12, headH / 2, L.w - 24);
      octx.strokeStyle = pal.axisLine;
      octx.lineWidth = 1;
      octx.beginPath();
      octx.moveTo(10, headH - 0.5);
      octx.lineTo(L.w - 10, headH - 0.5);
      octx.stroke();

      const bodyY = Math.round(headH * dpr);
      const bodyH = Math.round(L.h * dpr);
      octx.setTransform(1, 0, 0, 1, 0, 0);
      octx.drawImage(baseCanvas, 0, bodyY, outW, bodyH);
      octx.drawImage(overlayCanvas, 0, bodyY, outW, bodyH);

      const safeCode = String(codeStr || state.symbolId || "chart").replace(/[^A-Za-z0-9_.-]+/g, "_");
      const filename = "kline-" + safeCode + "-" + (lastDt || "snapshot") + ".png";

      function triggerDownload(href, revokeAfter) {
        const a = document.createElement("a");
        a.href = href;
        a.download = filename;
        if (typeof document !== "undefined" && document.body && typeof document.body.appendChild === "function") {
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
        } else {
          a.click();
        }
        if (revokeAfter && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
          window.setTimeout(function () { URL.revokeObjectURL(href); }, 1500);
        }
      }

      if (typeof outCanvas.toBlob === "function") {
        outCanvas.toBlob(function (blob) {
          if (blob && typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
            triggerDownload(URL.createObjectURL(blob), true);
          } else if (typeof outCanvas.toDataURL === "function") {
            triggerDownload(outCanvas.toDataURL("image/png"), false);
          }
        }, "image/png");
      } else if (typeof outCanvas.toDataURL === "function") {
        triggerDownload(outCanvas.toDataURL("image/png"), false);
      }
    }

    // Toolbar Event Listeners
    containerEl.addEventListener("click", function (e) {
      const tfBtn = e.target.closest("[data-kl-tf]");
      if (tfBtn) {
        applyTimeframe(Number(tfBtn.getAttribute("data-kl-tf")));
        return;
      }
      const zBtn = e.target.closest("[data-kl-zoom]");
      if (zBtn) {
        const act = zBtn.getAttribute("data-kl-zoom");
        if (act === "in") zoomBy(0.75, 0.85);
        else if (act === "out") zoomBy(1.33, 0.85);
        else applyTimeframe(66);
        return;
      }
      const ovBtn = e.target.closest("[data-kl-ov]");
      if (ovBtn) {
        if (ovBtn.disabled) return;
        const key = ovBtn.getAttribute("data-kl-ov");
        state.overlays[key] = !state.overlays[key];
        syncControlsUI();
        drawAll();
        return;
      }
      const subBtn = e.target.closest("[data-kl-sub]");
      if (subBtn && !subBtn.disabled) {
        state.sub = subBtn.getAttribute("data-kl-sub");
        syncControlsUI();
        drawAll();
        return;
      }
      if (e.target.closest("[data-kl-color]")) {
        const nextMode = state.colorConv === "cn" ? "us" : state.colorConv === "us" ? "cvd" : "cn";
        setColorConvention(nextMode);
        if (state.colorConv !== nextMode) {
          state.colorConv = nextMode;
          syncControlsUI();
          drawAll();
        }
        return;
      }
      if (e.target.closest('[data-kl-export="png"]')) {
        exportChartPng();
        return;
      }
      if (e.target.closest('[data-kl-view="toggle"]')) {
        state.viewMode = state.viewMode === "table" ? "chart" : "table";
        syncControlsUI();
        if (state.viewMode === "table") {
          renderDataTable();
          if (liveStatusEl) liveStatusEl.textContent = "已切换至 K 线数据表视图";
        } else {
          drawAll();
          if (liveStatusEl) liveStatusEl.textContent = "已切回 K 线图表视图";
        }
      }
    });

    if (ratioSelect) {
      ratioSelect.addEventListener("change", function () {
        const pid = ratioSelect.value;
        state.ratioPresetId = pid;
        state.ratioData = null;
        state.ratioRawPair = null;
        state.ratioError = "";
        if (!pid) {
          if (state.sub === "RATIO") state.sub = state.ind && state.ind.hasVol ? "VOL" : "MACD";
          syncControlsUI();
          drawAll();
          return;
        }
        const preset = RATIO_PRESETS.find(function (p) { return p.id === pid; });
        if (!preset) return;
        const reqNo = ++state.ratioReq;
        Promise.all([loadSeries(preset.numId, opts.basePath), loadSeries(preset.denId, opts.basePath)]).then(function (pair) {
          if (state.destroyed || state.ratioReq !== reqNo) return;
          if (pair[0].status === "ok" && pair[1].status === "ok" && pair[0].bars.length && pair[1].bars.length) {
            state.ratioRawPair = { numBars: pair[0].bars, denBars: pair[1].bars };
            state.ratioData = computeRatioSeries(pair[0].bars, pair[1].bars, state.bars);
            state.ratioError = "";
          } else {
            state.ratioRawPair = null;
            state.ratioData = null;
            state.ratioError = "比率分片暂不可用，请稍后重试";
          }
          state.sub = "RATIO";
          syncControlsUI();
          drawAll();
        });
      });
    }

    if (benchSelect) {
      benchSelect.addEventListener("change", function () {
        const bid = benchSelect.value;
        state.benchSymId = bid;
        state.benchBars = null;
        const found = REBASE_BENCHMARKS.find(function (b) { return b.id === bid; });
        state.benchLabel = found ? found.label : bid;
        if (!bid) {
          syncControlsUI();
          drawAll();
          return;
        }
        const reqNo = ++state.benchReq;
        loadSeries(bid, opts.basePath).then(function (res) {
          if (state.destroyed || state.benchReq !== reqNo) return;
          if (res.status === "ok" && res.bars.length) {
            state.benchBars = res.bars;
            syncControlsUI();
            drawAll();
          }
        });
      });
    }

    if (ahSelect) {
      ahSelect.addEventListener("change", function () {
        const key = ahSelect.value;
        state.ahPairKey = key;
        state.ahData = null;
        state.ahRawPair = null;
        state.ahError = "";
        if (!key) {
          if (state.sub === "AH") state.sub = state.ind && state.ind.hasVol ? "VOL" : "MACD";
          syncControlsUI();
          drawAll();
          return;
        }
        const parts = key.split("|");
        const aCode = parts[0];
        const hCode = parts[1];
        const found = ahPairs.find(function (p) { return p.a === aCode && p.h === hCode; });
        state.ahPairLabel = found ? found.name : (aCode + "/" + hCode);
        const reqNo = ++state.ahReq;
        Promise.all([
          loadSeries("stk_" + aCode, opts.basePath),
          loadSeries("stk_" + hCode, opts.basePath),
          loadSeries("fx_USDCNY", opts.basePath),
          loadSeries("fx_USDHKD", opts.basePath),
        ]).then(function (resArr) {
          if (state.destroyed || state.ahReq !== reqNo) return;
          if (resArr[0].status !== "ok" || resArr[1].status !== "ok" || !resArr[0].bars.length || !resArr[1].bars.length) {
            state.ahRawPair = null;
            state.ahData = null;
            state.ahError = "A/H 配对 K 线分片暂不可用";
            state.sub = "AH";
            syncControlsUI();
            drawAll();
            return;
          }
          let fxInput = hkdCnyFallback;
          if (resArr[2].status === "ok" && resArr[3].status === "ok") {
            const fxRat = computeRatioSeries(resArr[2].bars, resArr[3].bars);
            if (fxRat.points.length) {
              fxInput = fxRat.points.map(function (pt) { return { t: pt.t, c: pt.ratio }; });
            }
          }
          if (!fxInput) {
            state.ahRawPair = null;
            state.ahData = null;
            state.ahError = "汇率待核（暂缺港元/人民币汇率基准）";
            state.sub = "AH";
            syncControlsUI();
            drawAll();
            return;
          }
          state.ahRawPair = { aBars: resArr[0].bars, hBars: resArr[1].bars, fxInput: fxInput };
          state.ahData = computeAHPremiumSeries(resArr[0].bars, resArr[1].bars, fxInput, state.bars);
          state.ahError = "";
          state.sub = "AH";
          syncControlsUI();
          drawAll();
        });
      });
    }

    // Pointer / Mouse Crosshair, Drag Pan & Wheel Zoom (rAF coalesced)
    let dragging = false;
    let dragStartX = 0;
    let dragOrigStart = 0;
    let overlayRaf = 0;
    let allRaf = 0;
    let pendingWheelFactor = 1;
    let pendingWheelRatio = 0.85;
    let wheelRaf = 0;

    function scheduleOverlayDraw() {
      if (overlayRaf) return;
      overlayRaf = window.requestAnimationFrame(function () {
        overlayRaf = 0;
        if (state.destroyed) return;
        drawOverlay();
        updateReadout(state.hoverIdx >= 0 ? state.hoverIdx : state.bars.length - 1);
      });
    }

    function scheduleAllDraw() {
      if (allRaf) return;
      allRaf = window.requestAnimationFrame(function () {
        allRaf = 0;
        if (state.destroyed) return;
        drawAll();
      });
    }

    function idxFromClientX(clientX) {
      const L = state.layout;
      if (!L) return -1;
      const rect = baseCanvas.getBoundingClientRect();
      const x = clientX - rect.left;
      const raw = Math.floor((x - L.padL) / L.step) + L.startIdx;
      return Math.max(L.startIdx, Math.min(L.endIdx, raw));
    }

    baseCanvas.addEventListener("focus", function () {
      if (state.bars.length) {
        const idx = state.hoverIdx >= 0 ? state.hoverIdx : state.bars.length - 1;
        announceKeyboardBar(idx, "可用左右键逐日查价，Home/End 跳首末日，加减键缩放");
      }
    });
    baseCanvas.addEventListener("keydown", function (e) {
      if (!state.bars.length) return;
      if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        if (state.bars.length > 10) {
          zoomBy(0.75, 0.85);
          announceKeyboardBar(state.hoverIdx >= 0 ? state.hoverIdx : state.bars.length - 1, "已放大，当前显示 " + state.viewCount + " 根K线");
        }
        return;
      }
      if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        if (state.bars.length > 10) {
          zoomBy(1.33, 0.85);
          announceKeyboardBar(state.hoverIdx >= 0 ? state.hoverIdx : state.bars.length - 1, "已缩小，当前显示 " + state.viewCount + " 根K线");
        }
        return;
      }
      if (!["Home", "End", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      const last = state.bars.length - 1;
      const current = state.hoverIdx < 0 ? last : state.hoverIdx;
      const next = e.key === "Home" ? 0 : e.key === "End" ? last :
        Math.max(0, Math.min(last, current + (e.key === "ArrowLeft" ? -1 : 1)));
      state.hoverIdx = next;
      state.hoverY = -1;
      state.viewStart = Math.max(0, Math.min(next, Math.max(state.viewStart, next - state.viewCount + 1)));
      drawAll();
      announceKeyboardBar(next);
    });

    baseCanvas.addEventListener("mousedown", function (e) {
      if (!state.layout) return;
      dragging = true;
      dragStartX = e.clientX;
      dragOrigStart = state.viewStart;
    });
    function onWinMouseMove(e) {
      if (state.destroyed || !dragging || !state.layout) return;
      const dx = e.clientX - dragStartX;
      const shift = Math.round(-dx / state.layout.step);
      const next = Math.max(0, Math.min(state.bars.length - state.viewCount, dragOrigStart + shift));
      if (next !== state.viewStart) {
        state.viewStart = next;
        scheduleAllDraw();
      }
    }
    function onWinMouseUp() {
      dragging = false;
    }
    window.addEventListener("mousemove", onWinMouseMove);
    window.addEventListener("mouseup", onWinMouseUp);

    baseCanvas.addEventListener("mousemove", function (e) {
      if (dragging || !state.layout) return;
      const rect = baseCanvas.getBoundingClientRect();
      state.hoverIdx = idxFromClientX(e.clientX);
      state.hoverY = e.clientY - rect.top;
      scheduleOverlayDraw();
    });
    baseCanvas.addEventListener("mouseleave", function () {
      if (state.hoverLocked) return;
      state.hoverIdx = -1;
      state.hoverY = -1;
      scheduleOverlayDraw();
    });

    baseCanvas.addEventListener(
      "wheel",
      function (e) {
        if (!state.layout) return;
        const allowDirect = opts.mode === "full" || opts.mode === "modal";
        if (!allowDirect && !e.ctrlKey && !e.metaKey) return;
        e.preventDefault();
        const rect = baseCanvas.getBoundingClientRect();
        pendingWheelRatio = Math.max(0, Math.min(1, (e.clientX - rect.left - state.layout.padL) / state.layout.plotW));
        pendingWheelFactor *= e.deltaY > 0 ? 1.18 : 0.84;
        if (!wheelRaf) {
          wheelRaf = window.requestAnimationFrame(function () {
            wheelRaf = 0;
            const factor = pendingWheelFactor;
            const ratio = pendingWheelRatio;
            pendingWheelFactor = 1;
            if (!state.destroyed && factor !== 1) {
              zoomBy(factor, ratio);
            }
          });
        }
      },
      { passive: false }
    );

    // Mobile Touch: vertical scroll preserved; horizontal drag pans; pinch zooms; tap/hold scrubs & unlocks cleanly
    let touchMode = "none"; // "none" | "pan" | "scroll" | "scrub" | "pinch"
    let touchStartX = 0;
    let touchStartY = 0;
    let touchOrigStart = 0;
    let pinchStartDist = 0;
    let holdTimer = 0;

    function unlockHover() {
      if (!state.hoverLocked) return;
      state.hoverLocked = false;
      state.hoverIdx = -1;
      state.hoverY = -1;
      drawOverlay();
      updateReadout(state.bars.length - 1);
    }

    function onDocOutsideTap(e) {
      if (state.destroyed || !state.hoverLocked) return;
      if (baseCanvas.contains(e.target)) return;
      unlockHover();
    }
    document.addEventListener("touchstart", onDocOutsideTap, { passive: true });
    document.addEventListener("mousedown", onDocOutsideTap);

    baseCanvas.addEventListener(
      "touchstart",
      function (e) {
        if (!state.layout) return;
        window.clearTimeout(holdTimer);
        if (e.touches.length === 2) {
          touchMode = "pinch";
          const dx = e.touches[0].clientX - e.touches[1].clientX;
          const dy = e.touches[0].clientY - e.touches[1].clientY;
          pinchStartDist = Math.hypot(dx, dy) || 1;
          return;
        }
        if (e.touches.length === 1) {
          touchMode = "none";
          const t = e.touches[0];
          touchStartX = t.clientX;
          touchStartY = t.clientY;
          touchOrigStart = state.viewStart;
          holdTimer = window.setTimeout(function () {
            if (state.destroyed || !state.layout) return;
            touchMode = "scrub";
            state.hoverLocked = true;
            const rect = baseCanvas.getBoundingClientRect();
            state.hoverIdx = idxFromClientX(t.clientX);
            state.hoverY = t.clientY - rect.top;
            drawOverlay();
            updateReadout(state.hoverIdx);
          }, 210);
        }
      },
      { passive: true }
    );

    baseCanvas.addEventListener(
      "touchmove",
      function (e) {
        if (!state.layout) return;
        if (touchMode === "pinch" && e.touches.length === 2) {
          if (e.cancelable) e.preventDefault();
          const dx = e.touches[0].clientX - e.touches[1].clientX;
          const dy = e.touches[0].clientY - e.touches[1].clientY;
          const dist = Math.hypot(dx, dy) || 1;
          if (Math.abs(dist - pinchStartDist) > 12) {
            zoomBy(pinchStartDist / dist, 0.5);
            pinchStartDist = dist;
          }
          return;
        }
        if (touchMode === "pinch-end") {
          return;
        }
        if (e.touches.length === 1) {
          const t = e.touches[0];
          const dx = t.clientX - touchStartX;
          const dy = t.clientY - touchStartY;
          if (touchMode === "none" && (Math.abs(dx) > 8 || Math.abs(dy) > 8)) {
            window.clearTimeout(holdTimer);
            touchMode = Math.abs(dx) > Math.abs(dy) ? "pan" : "scroll";
          }
          if (touchMode === "scrub") {
            if (e.cancelable) e.preventDefault();
            const rect = baseCanvas.getBoundingClientRect();
            state.hoverIdx = idxFromClientX(t.clientX);
            state.hoverY = t.clientY - rect.top;
            scheduleOverlayDraw();
          } else if (touchMode === "pan") {
            if (e.cancelable) e.preventDefault();
            const shift = Math.round(-dx / state.layout.step);
            const next = Math.max(0, Math.min(state.bars.length - state.viewCount, touchOrigStart + shift));
            if (next !== state.viewStart) {
              state.viewStart = next;
              scheduleAllDraw();
            }
          }
        }
      },
      { passive: false }
    );

    baseCanvas.addEventListener("touchend", function (e) {
      window.clearTimeout(holdTimer);
      if (e.touches && e.touches.length > 0) {
        if (touchMode === "pinch") {
          touchMode = "pinch-end";
        }
        return;
      }
      if (touchMode === "none" && e.changedTouches && e.changedTouches.length === 1 && state.layout) {
        const t = e.changedTouches[0];
        const rect = baseCanvas.getBoundingClientRect();
        const tappedIdx = idxFromClientX(t.clientX);
        if (state.hoverLocked && tappedIdx === state.hoverIdx) {
          unlockHover();
        } else {
          state.hoverLocked = true;
          state.hoverIdx = tappedIdx;
          state.hoverY = t.clientY - rect.top;
          drawOverlay();
          updateReadout(state.hoverIdx);
        }
      }
      touchMode = "none";
    });

    baseCanvas.addEventListener("touchcancel", function () {
      window.clearTimeout(holdTimer);
      touchMode = "none";
      if (!state.hoverLocked) {
        state.hoverIdx = -1;
        state.hoverY = -1;
      }
      drawOverlay();
      updateReadout(state.hoverIdx >= 0 ? state.hoverIdx : state.bars.length - 1);
    });

    // ResizeObserver for instant reflow (including inside modals)
    let resizeRaf = 0;
    let ro = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(function () {
        if (state.destroyed) return;
        window.cancelAnimationFrame(resizeRaf);
        resizeRaf = window.requestAnimationFrame(function () {
          if (!state.destroyed && stageEl.offsetWidth > 0) {
            updateFootNote();
            drawAll();
          }
        });
      });
      ro.observe(stageEl);
    }

    function onColorChange(e) {
      state.colorConv = (e.detail && e.detail.mode) || getColorConvention();
      syncControlsUI();
      drawAll();
    }
    function refreshGoldChart() {
      if (state.destroyed || !isGoldLockedEffective()) return;
      renderDiagnosisBlock();
      if (stageEl.offsetWidth > 0) drawAll();
    }
    window.addEventListener("gir-gold-expired", refreshGoldChart);
    window.addEventListener("gir:kline-color", onColorChange);

    const instance = {
      load: load,
      exportPng: exportChartPng,
      resize: function () {
        if (!state.destroyed && stageEl.offsetWidth > 0) drawAll();
      },
      repaint: function () {
        if (!state.destroyed && stageEl.offsetWidth > 0) drawAll();
      },
      getState: function () {
        return {
          symbolId: state.symbolId,
          barsCount: state.bars.length,
          sub: state.sub,
          colorConv: state.colorConv,
          diagOpen: state.diagOpen,
        };
      },
      destroy: function () {
        state.destroyed = true;
        activeInstances.delete(instance);
        if (ro) ro.disconnect();
        window.cancelAnimationFrame(resizeRaf);
        window.cancelAnimationFrame(overlayRaf);
        window.cancelAnimationFrame(allRaf);
        window.cancelAnimationFrame(wheelRaf);
        window.clearTimeout(holdTimer);
        window.removeEventListener("mousemove", onWinMouseMove);
        window.removeEventListener("mouseup", onWinMouseUp);
        document.removeEventListener("touchstart", onDocOutsideTap);
        document.removeEventListener("mousedown", onDocOutsideTap);
        window.removeEventListener("gir-gold-expired", refreshGoldChart);
        window.removeEventListener("gir:kline-color", onColorChange);
        if (containerEl._girKlineInst === instance) {
          delete containerEl._girKlineInst;
        }
        containerEl.innerHTML = "";
      },
    };
    containerEl._girKlineInst = instance;
    activeInstances.add(instance);
    syncControlsUI();
    if (opts.symbolId) {
      load(opts.symbolId, opts);
    }
    return instance;
  }

  // Global Theme MutationObserver -> instant repaint across all mounted charts
  if (typeof MutationObserver !== "undefined" && typeof document !== "undefined" && document.documentElement) {
    const themeObserver = new MutationObserver(function () {
      activeInstances.forEach(function (inst) {
        inst.repaint();
      });
    });
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  /* ------------------------------------------------------------------------
     5. Full-Screen Charts Terminal (`charts.html`) & Deck Auto-Mount
     ------------------------------------------------------------------------ */
  function readMetaBridge() {
    const el = document.getElementById("kline-meta-bridge");
    if (!el) return {};
    try {
      const obj = JSON.parse(el.textContent || "{}");
      return obj && typeof obj === "object" ? obj : {};
    } catch (_) {
      return {};
    }
  }

  function initChartsTerminal(rootEl) {
    if (!rootEl) return;
    const searchInput = document.getElementById("kline-search");
    const clearBtn = document.getElementById("kline-search-clear");
    const listEl = document.getElementById("kline-symbol-list");
    const countEl = document.getElementById("kline-list-count");
    const mountEl = document.getElementById("kline-terminal-mount");
    const headTitle = document.getElementById("kline-term-title");
    const headSub = document.getElementById("kline-term-sub");
    const headStar = document.getElementById("kline-term-star");
    const dossierLink = document.getElementById("kline-term-dossier");
    const symbolNotice = document.getElementById("kline-symbol-notice");
    const groupBtns = Array.from(rootEl.querySelectorAll("[data-chart-group]"));
    const metaBridge = readMetaBridge();
    const bridgeGroups =
      metaBridge && metaBridge._groups && typeof metaBridge._groups === "object"
        ? metaBridge._groups
        : {};
    const FALLBACK_NON_US_IDS = [
      "idx_N225", "idx_TOPIX", "idx_TPX", "idx_DAX", "idx_GDAXI", "idx_CAC40", "idx_FCHI",
      "idx_FTSE", "idx_STOXX50E", "idx_SX5E", "idx_NIFTY50", "idx_NIFTY", "idx_NSEI", "idx_KS11", "idx_TWII",
      "idx_AXJO", "idx_STI", "etf_513800", "etf_513520", "etf_513880", "etf_513030", "etf_513080",
      "etf_520580", "etf_520830", "etf_164824", "etf_VWRA", "etf_EIMI", "etf_VXUS", "etf_EWJ",
    ];
    const FALLBACK_BONDS_REITS_IDS = [
      "rate_CN10Y", "rate_CN30Y", "rate_CN2Y", "rate_US10Y", "rate_US2Y", "rate_US30Y", "rate_DFII10",
      "rate_JP10Y", "rate_DE10Y", "idx_CREIT", "idx_932047", "idx_932006", "idx_sh000832",
      "etf_511360", "etf_511260", "etf_511090", "etf_511130", "etf_511520", "etf_511580",
      "etf_511180", "etf_511380", "etf_551500", "etf_511110", "etf_511880", "etf_511990",
      "etf_TLT", "etf_IEF", "etf_SHY", "etf_SGOV", "etf_BND", "etf_VTIP", "etf_IB01", "etf_VNQ",
    ];
    const nonUsSet = new Set(
      Array.isArray(bridgeGroups.non_us_global) && bridgeGroups.non_us_global.length > 0
        ? bridgeGroups.non_us_global
        : FALLBACK_NON_US_IDS
    );
    const bondsReitsSet = new Set(
      Array.isArray(bridgeGroups.bonds_reits) && bridgeGroups.bonds_reits.length > 0
        ? bridgeGroups.bonds_reits
        : FALLBACK_BONDS_REITS_IDS
    );
    const availGroups = new Set(
      groupBtns.map(function (b) { return b.getAttribute("data-chart-group") || ""; }).filter(Boolean)
    );

    const stagePanel = document.getElementById("kline-terminal-stage");
    const sidebarPanel = document.getElementById("kline-terminal-sidebar");
    const mobileSwitchBtn = document.getElementById("kline-mobile-switch");
    const quickChips = Array.from(document.querySelectorAll(".kline-quick-chip"));
    const prefersReducedMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let loadedManifest = null;
    let catalog = [];
    let activeGroup = "a_index";
    let searchQ = "";
    let activeSym = "idx_sh000001";
    let chartInst = null;
    let listExpanded = false;

    function adoptManifest(manifest) {
      if (!manifest || manifest === loadedManifest) return false;
      loadedManifest = manifest;
      catalog = manifest.catalog.map(function (item, order) {
        return Object.assign({ _order: order }, item);
      });
      if (catalog.some(function (item) { return isFiniteNum(item.priority); })) {
        catalog.sort(function (a, b) {
          const pa = isFiniteNum(a.priority) ? a.priority : 9999;
          const pb = isFiniteNum(b.priority) ? b.priority : 9999;
          return pa - pb || a._order - b._order;
        });
      }
      return true;
    }

    function showSelectedQuote(item, symId) {
      const isCrypto = isCryptoReadOnly((item && item.id) || symId);
      if (headTitle) {
        const baseTitle = item ? item.name + " (" + (item.listing_code || item.code) + ")" : symId;
        headTitle.textContent = isCrypto ? baseTitle + "（只读·禁交易）" : baseTitle;
      }
      if (headSub) {
        const price = item && isFiniteNum(item.latest_close) ? fmtPrice(item.latest_close, item.unit) : "";
        headSub.textContent = item
          ? [price, catalogQuoteChange(item).text, catalogQuoteAttribution(item)].filter(Boolean).join(" · ")
          : "交互 K 线与技术指标";
      }
    }

    function getChipSymId(chip) {
      if (!chip) return "";
      return (
        chip.getAttribute("data-sym-id") ||
        chip.getAttribute("data-quick-sym") ||
        chip.getAttribute("data-sym") ||
        chip.getAttribute("data-kline-sym") ||
        chip.getAttribute("data-symbol") ||
        ""
      );
    }

    function scrollStageOnMobile() {
      if (window.innerWidth <= 960 && stagePanel && stagePanel.scrollIntoView) {
        stagePanel.scrollIntoView({ behavior: prefersReducedMotion ? "auto" : "smooth", block: "start" });
      }
    }

    function getWatchSet() {
      if (window.GIRWatchlist && typeof window.GIRWatchlist.getAll === "function") {
        return new Set(window.GIRWatchlist.getAll().map(function (w) { return w.klineId; }));
      }
      return new Set();
    }

    function groupMatches(item, grp, watchSet) {
      if (grp === "all") return true;
      if (grp === "watchlist") {
        return watchSet.has(item.id);
      }
      if (grp === "non_us_global") {
        return item.group === "global_index" || item.group === "non_us_global" || nonUsSet.has(item.id);
      }
      if (grp === "bonds_reits") {
        return (
          item.group === "rates_reits" ||
          item.group === "bonds_reits" ||
          bondsReitsSet.has(item.id) ||
          String(item.id || "").startsWith("rate_")
        );
      }
      if (grp === "gold_macro") return item.group === "gold_metal" || item.group === "macro_cmd";
      if (grp === "etfs") return String(item.id || "").startsWith("etf_") || String(item.group || "").indexOf("etf") !== -1;
      if (grp === "stocks") return String(item.id || "").startsWith("stk_") || String(item.group || "").indexOf("stock") !== -1;
      return item.group === grp;
    }

    function lookupBridgeMeta(symId, item) {
      if (symId && !String(symId).startsWith("_") && metaBridge[symId] && typeof metaBridge[symId] === "object") {
        return metaBridge[symId];
      }
      if (
        item &&
        item.dossier_key &&
        !String(item.dossier_key).startsWith("_") &&
        metaBridge[item.dossier_key] &&
        typeof metaBridge[item.dossier_key] === "object"
      ) {
        return metaBridge[item.dossier_key];
      }
      return {};
    }

    function syncDossierLink(symId, item, bridge) {
      const bMeta = bridge && typeof bridge === "object" ? bridge : lookupBridgeMeta(symId, item);
      const dKey =
        (bMeta && typeof bMeta.dossier_key === "string" && bMeta.dossier_key.trim()) ||
        (item && typeof item.dossier_key === "string" && item.dossier_key.trim()) ||
        "";
      const linkEl =
        dossierLink ||
        (typeof document !== "undefined" && typeof document.getElementById === "function"
          ? document.getElementById("kline-term-dossier")
          : null);
      if (linkEl) {
        if (dKey) {
          const href = getBasePrefix() + "screener.html#stock=" + encodeURIComponent(dKey);
          if (linkEl.getAttribute("href") !== href) linkEl.setAttribute("href", href);
          linkEl.hidden = false;
        } else {
          linkEl.hidden = true;
        }
      }
      return dKey;
    }

    function selectSymbol(symId, updateHash) {
      activeSym = symId;
      const item = catalog.find(function (c) { return c.id === symId; }) || null;
      const isCrypto = isCryptoReadOnly((item && item.id) || symId);
      const bridge = lookupBridgeMeta(symId, item);
      showSelectedQuote(item, symId);
      const dossierKey = syncDossierLink(symId, item, bridge);
      if (headStar) {
        headStar.hidden = isCrypto;
        headStar.disabled = isCrypto;
        if (!isCrypto && window.GIRWatchlist) {
          const isStarred = getWatchSet().has(symId);
          headStar.textContent = isStarred ? "★ 已自选" : "☆ 加自选";
          headStar.classList.toggle("active", isStarred);
          headStar.setAttribute("data-star-kline", symId);
        }
      }
      if (!chartInst) {
        const desktopH = window.innerHeight && window.innerHeight <= 900 ? 385 : 395;
        chartInst = mount(mountEl, {
          symbolId: symId,
          height: window.innerWidth >= 960 ? desktopH : 340,
          mode: "full",
          anchorLow: bridge.anchor_low,
          anchorHigh: bridge.anchor_high,
          goldLocked: !!bridge.gold_locked,
          dualTrack: bridge.dual_track || null,
          onSymbolChange: function (quote, _series, manifest) {
            if (adoptManifest(manifest)) renderSidebar();
            showSelectedQuote(quote, activeSym);
            syncDossierLink(activeSym, quote, lookupBridgeMeta(activeSym, quote));
          },
        });
      } else {
        chartInst.load(symId, {
          anchorLow: bridge.anchor_low,
          anchorHigh: bridge.anchor_high,
          goldLocked: !!bridge.gold_locked,
          dualTrack: bridge.dual_track || null,
        });
      }
      if (listEl) {
        listEl.querySelectorAll(".kline-sym-row").forEach(function (r) {
          const selected = r.getAttribute("data-sym-id") === symId;
          r.classList.toggle("active", selected);
          const button = r.querySelector(".kline-sym-select");
          if (button) button.setAttribute("aria-pressed", String(selected));
        });
      }
      if (quickChips.length > 0) {
        quickChips.forEach(function (c) {
          c.classList.toggle("active", getChipSymId(c) === symId);
        });
      }
      if (updateHash && history.pushState) {
        if (symbolNotice) symbolNotice.textContent = "";
        const hash = "#sym=" + encodeURIComponent(symId) + (searchQ ? "&q=" + encodeURIComponent(searchQ) : "");
        try {
          if (window.location.hash !== hash) history.pushState(null, "", hash);
        } catch (_) {}
      }
      const sym = item || { id: symId };
      try {
        if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
          window.dispatchEvent(new CustomEvent("kline:symbolchange", { detail: { symId: sym.id, symbol: sym, dossierKey: dossierKey } }));
        }
      } catch (_) {}
    }

    function matchingSymbols(query) {
      const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
      return catalog.filter(function (item) {
        const hay = [item.name, item.listing_code, item.code, item.id, item.group, item.market].join(" ").toLowerCase();
        return tokens.every(function (token) { return hay.includes(token); });
      });
    }

    let activeDtFilter = "all";
    const dtFilterBtns = Array.from(document.querySelectorAll("[data-kline-dt-filter]"));
    function getItemDualTrack(item) {
      if (!item) return null;
      if (goldBenchmark.test(item.id)) return { observation_only: true };
      const b =
        (item.id && item.id !== "_groups" && metaBridge[item.id]) ||
        (item.dossier_key && item.dossier_key !== "_groups" ? metaBridge[item.dossier_key] : null) ||
        null;
      const dt = b && b.dual_track && typeof b.dual_track === "object" ? b.dual_track : null;
      if (dt && !dt.hard_block && (isGlobalGoldRedLight() || !(Date.now() < Date.parse(goldPolicy.expires_at))) && (b.gold_locked || isGoldAsset(item.id, item.name)) &&
          !eligiblePhysicalGold(item.id, dt)) return { observation_only: true };
      return dt;
    }
    function matchesDtFilter(item) {
      if (activeDtFilter === "all") return true;
      const dt = getItemDualTrack(item);
      if (!dt || dt.observation_only) return false;
      if (activeDtFilter === "hard_block") return !!dt.hard_block;
      if (dt.hard_block) return false;
      if (activeDtFilter === "strong_dip") return dt.left_tier === "strong_dip";
      if (activeDtFilter === "left_value") return dt.left_tier === "strong_dip" || dt.left_tier === "staged_value";
      if (activeDtFilter === "right_strong") return dt.right_tier === "right_go" || dt.right_tier === "right_probe";
      return true;
    }
    dtFilterBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const nextF = btn.getAttribute("data-kline-dt-filter") || "all";
        activeDtFilter = activeDtFilter === nextF && nextF !== "all" ? "all" : nextF;
        listExpanded = false;
        renderSidebar();
      });
    });

    function renderSidebar() {
      if (!listEl) return;
      const watchSet = getWatchSet();
      const searching = !!searchQ.trim();
      const useGlobalDt = activeDtFilter !== "all" && !searching;
      const baseFiltered = searching
        ? matchingSymbols(searchQ)
        : useGlobalDt
        ? catalog.filter(function (item) { return matchesDtFilter(item); })
        : catalog.filter(function (item) { return groupMatches(item, activeGroup, watchSet); });
      const filtered = searching && activeDtFilter !== "all"
        ? baseFiltered.filter(function (item) { return matchesDtFilter(item); })
        : baseFiltered;
      dtFilterBtns.forEach(function (b) {
        const isActDt = (b.getAttribute("data-kline-dt-filter") || "all") === activeDtFilter;
        b.classList.toggle("active", isActDt);
        b.setAttribute("aria-pressed", String(isActDt));
      });
      groupBtns.forEach(function (b) {
        const isActiveGroup = b.dataset.chartGroup === activeGroup;
        b.classList.toggle("active", isActiveGroup && !searching && !useGlobalDt);
        b.setAttribute("aria-pressed", String(isActiveGroup && !searching && !useGlobalDt));
        b.tabIndex = isActiveGroup ? 0 : -1;
      });
      const group = groupBtns.find(function (b) { return b.dataset.chartGroup === activeGroup; });
      listEl.setAttribute("aria-label", searching ? "全市场标的搜索结果" : (group ? group.textContent + "标的" : "标的列表"));
      if (countEl) {
        countEl.textContent = (searching ? "搜索结果 " : (useGlobalDt ? "双轨筛选 " : "共 ")) + filtered.length + " 项标的";
      }
      const focused = document.activeElement;
      const focusedRow = focused && listEl.contains(focused) && focused.closest(".kline-sym-row");
      if (filtered.length === 0) {
        listEl.innerHTML = '<div class="kline-list-empty">' +
          (activeGroup === "watchlist" && !searching && !useGlobalDt
            ? "自选清单为空：点击任意标的旁的 ☆ 即可加入自选"
            : "未找到匹配标的，试试切换信号筛选或输入「上证」「标普」「黄金」「510300」「NVDA」") +
          "</div>";
        if (focusedRow && searchInput) searchInput.focus({ preventScroll: true });
        return;
      }
      const activeIdx = filtered.findIndex(function (it) { return it.id === activeSym; });
      if (activeIdx >= 120) listExpanded = true;
      const showAllRows = listExpanded || filtered.length <= 120;
      const cap = showAllRows ? filtered : filtered.slice(0, 120);
      let rowsHtml = cap
        .map(function (item) {
          const isAct = item.id === activeSym;
          const isCrypto = isCryptoReadOnly(item.id);
          const isStar = !isCrypto && (watchSet.has(item.id) || (item.dossier_key && watchSet.has(item.dossier_key)));
          const change = catalogQuoteChange(item);
          const chg = change.value;
          const chgCls = chg == null ? "" : chg >= 0 ? "chg-up" : "chg-dn";
          const pTxt = isFiniteNum(item.latest_close) ? fmtPrice(item.latest_close, item.unit) : "待核";
          const fullAttr = catalogQuoteAttribution(item);
          const shortMeta = (item.listing_code || item.code) + (item.latest_date ? " · " + item.latest_date : "");
          const dtItem = getItemDualTrack(item);
          let dtTagHtml = "";
          if (dtItem) {
            if (dtItem.observation_only) {
              dtTagHtml = ' <span class="kline-sym-dt dt-pill-neutral">仅观察</span>';
            } else if (dtItem.hard_block) {
              dtTagHtml = ' <span class="kline-sym-dt dt-pill-danger">⛔排雷</span>';
            } else if (dtItem.left_tier === "strong_dip") {
              dtTagHtml = ' <span class="kline-sym-dt dt-pill-left">左侧高分</span>';
            } else if (dtItem.right_tier === "right_go") {
              dtTagHtml = ' <span class="kline-sym-dt dt-pill-right">右侧高分</span>';
            } else if (dtItem.left_tier === "staged_value") {
              dtTagHtml = ' <span class="kline-sym-dt dt-pill-ok">左侧观察</span>';
            }
          }
          const starBtnHtml = isCrypto
            ? ""
            : '<button type="button" class="star-btn' + (isStar ? " active" : "") + '" data-watch-toggle="1" ' +
              'data-watch-kind="' + (String(item.id).startsWith("etf_") ? "etf" : String(item.id).startsWith("stk_") ? "stock" : "index") + '" ' +
              'data-watch-id="' + escHtml(item.dossier_key || item.code || item.id) + '" ' +
              'data-watch-kline="' + escHtml(item.id) + '" ' +
              'data-watch-name="' + escHtml(item.name) + '" ' +
              'data-watch-code="' + escHtml(item.listing_code || item.code) + '" ' +
              'aria-label="自选：' + escHtml(item.name) + '" aria-pressed="' + String(isStar) + '">' + (isStar ? "★" : "☆") + "</button>";
          return (
            '<div class="kline-sym-row' + (isAct ? " active" : "") + '" data-sym-id="' + escHtml(item.id) + '">' +
            '<button type="button" class="kline-sym-select" aria-pressed="' + String(isAct) + '">' +
            '<span class="kline-sym-main kline-sym-left">' +
            '<span class="kline-sym-name">' + escHtml(item.name) + dtTagHtml + "</span>" +
            '<span class="kline-sym-code" title="' + escHtml((item.listing_code || item.code) + " · " + fullAttr) + '">' + escHtml(shortMeta) + "</span>" +
            "</span>" +
            '<span class="kline-sym-right">' +
            '<span class="kline-sym-price">' + escHtml(pTxt) + "</span>" +
            '<span class="kline-sym-chg ' + chgCls + '">' + escHtml(change.text) + "</span>" +
            "</span></button>" +
            starBtnHtml +
            "</div>"
          );
        })
        .join("");
      if (!showAllRows) {
        rowsHtml +=
          '<button type="button" id="kline-list-more" class="kline-list-more">展开其余 ' +
          (filtered.length - 120) +
          " 项标的 ▾</button>";
      }
      listEl.innerHTML = rowsHtml;
      if (focusedRow) {
        const row = Array.from(listEl.children).find(function (el) { return el.dataset.symId === focusedRow.dataset.symId; });
        const restore = row && row.querySelector(focused.matches("[data-watch-toggle]") ? "[data-watch-toggle]" : ".kline-sym-select");
        const target = restore || listEl.querySelector(".kline-sym-select") || searchInput;
        if (target) target.focus({ preventScroll: true });
      } else if (listExpanded && focused && focused.id === "kline-list-more") {
        const firstNew = listEl.querySelectorAll(".kline-sym-select")[120];
        if (firstNew) firstNew.focus();
      }
    }

    function applyTerminalHash() {
      const params = new URLSearchParams(window.location.hash.slice(1));
      const symbol = params.get("sym") || "";
      const group = params.get("group") || "";
      searchQ = params.get("q") || "";
      listExpanded = false;
      const exact = resolveCatalogItem(loadedManifest, symbol);
      const matches = searchQ.trim() ? matchingSymbols(searchQ) : [];
      const found = exact || matches.find(function (item) {
        const query = searchQ.trim().toLowerCase();
        return [item.listing_code || item.code, item.code, item.id, item.name].some(function (value) { return String(value).toLowerCase() === query; });
      }) || matches[0];
      const watchSet = getWatchSet();
      if (found) {
        activeSym = found.id;
        activeGroup = Array.from(availGroups).find(function (name) {
          return name !== "watchlist" && groupMatches(found, name, watchSet);
        }) || "a_index";
      } else {
        activeGroup = availGroups.has(group) ? group : "a_index";
        const firstInGroup = catalog.find(function (item) { return groupMatches(item, activeGroup, watchSet); });
        activeSym = firstInGroup ? firstInGroup.id : "idx_sh000001";
      }
      if (searchInput) searchInput.value = searchQ;
      if (clearBtn) clearBtn.hidden = !searchQ;
      if (symbolNotice) {
        symbolNotice.textContent = symbol && !exact ? "指定代码未找到。下方显示当前图表。" :
          (searchQ.trim() && matches.length === 0 ? "搜索无匹配结果。下方显示默认图表。" : "");
      }
    }

    if (mobileSwitchBtn) {
      mobileSwitchBtn.addEventListener("click", function () {
        const targetEl = sidebarPanel || searchInput;
        if (targetEl && targetEl.scrollIntoView) {
          targetEl.scrollIntoView({ behavior: prefersReducedMotion ? "auto" : "smooth", block: "start" });
        }
        if (searchInput) {
          try {
            searchInput.focus({ preventScroll: true });
          } catch (_) {
            searchInput.focus();
          }
        }
      });
    }

    quickChips.forEach(function (chip) {
      chip.addEventListener("click", function () {
        const rawSym = getChipSymId(chip);
        if (!rawSym) return;
        const resolved = resolveCatalogItem(loadedManifest, rawSym);
        const targetId = resolved ? resolved.id : rawSym;
        if (resolved) {
          const allGroups = Array.from(groupBtns).map(function (b) { return b.getAttribute("data-chart-group") || ""; });
          const watchSet = getWatchSet();
          const matchedGrp = allGroups.find(function (g) { return g && g !== "watchlist" && groupMatches(resolved, g, watchSet); });
          if (matchedGrp) activeGroup = matchedGrp;
          searchQ = "";
          if (searchInput) searchInput.value = "";
          if (clearBtn) clearBtn.hidden = true;
        }
        selectSymbol(targetId, true);
        renderSidebar();
      });
    });

    groupBtns.forEach(function (btn, index) {
      btn.addEventListener("keydown", function (e) {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
        e.preventDefault();
        const target = e.key === "Home" ? 0 : e.key === "End" ? groupBtns.length - 1 :
          (index + (e.key === "ArrowRight" ? 1 : -1) + groupBtns.length) % groupBtns.length;
        groupBtns[target].focus();
        groupBtns[target].click();
      });
      btn.addEventListener("click", function () {
        activeGroup = btn.getAttribute("data-chart-group") || "a_index";
        activeDtFilter = "all";
        searchQ = "";
        listExpanded = false;
        if (searchInput) searchInput.value = "";
        if (clearBtn) clearBtn.hidden = true;
        renderSidebar();
      });
    });

    if (searchInput) {
      let searchTimer = null;
      searchInput.addEventListener("input", function () {
        searchQ = searchInput.value;
        listExpanded = false;
        if (clearBtn) clearBtn.hidden = !searchQ;
        clearTimeout(searchTimer);
        searchTimer = setTimeout(renderSidebar, 60);
      });
    }
    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        searchQ = "";
        listExpanded = false;
        if (searchInput) {
          searchInput.value = "";
          searchInput.focus();
        }
        clearBtn.hidden = true;
        renderSidebar();
      });
    }

    if (listEl) {
      listEl.addEventListener("click", function (e) {
        if (e.target.closest("[data-watch-toggle]")) return;
        if (e.target.closest("#kline-list-more")) {
          listExpanded = true;
          renderSidebar();
          return;
        }
        const row = e.target.closest(".kline-sym-row[data-sym-id]");
        if (row) {
          selectSymbol(row.getAttribute("data-sym-id"), true);
          scrollStageOnMobile();
        }
      });

    }

    if (headStar) {
      headStar.addEventListener("click", function () {
        if (!window.GIRWatchlist || isCryptoReadOnly(activeSym)) return;
        const item = catalog.find(function (c) { return c.id === activeSym; });
        if (!item) return;
        const kind = String(item.id).startsWith("etf_") ? "etf" : String(item.id).startsWith("stk_") ? "stock" : "index";
        window.GIRWatchlist.toggle({
          kind: kind,
          id: item.dossier_key || item.code || item.id,
          klineId: item.id,
          code: item.listing_code || item.code,
          name: item.name,
        });
      });
    }

    window.addEventListener("gir-gold-expired", renderSidebar);
    window.addEventListener("gir:watchlist-change", function () {
      renderSidebar();
      if (headStar) {
        const isCrypto = isCryptoReadOnly(activeSym);
        headStar.hidden = isCrypto;
        headStar.disabled = isCrypto;
        if (!isCrypto) {
          const isStarred = getWatchSet().has(activeSym);
          headStar.textContent = isStarred ? "★ 已自选" : "☆ 加自选";
          headStar.classList.toggle("active", isStarred);
        }
      }
    });

    loadManifest().then(function (manifest) {
      adoptManifest(manifest);
      applyTerminalHash();
      renderSidebar();
      selectSymbol(activeSym, false);
      function onLocationChange() {
        const prevSym = activeSym;
        const prevQ = searchQ;
        applyTerminalHash();
        renderSidebar();
        if (activeSym !== prevSym || searchQ !== prevQ) {
          selectSymbol(activeSym, false);
        } else {
          const curItem = catalog.find(function (c) { return c.id === activeSym; }) || null;
          syncDossierLink(activeSym, curItem, lookupBridgeMeta(activeSym, curItem));
        }
      }
      window.addEventListener("hashchange", onLocationChange);
      window.addEventListener("popstate", onLocationChange);
    });
  }

  function initDeclarativeDecks() {
    // 1. Homepage 4-Tab K-Line Deck & Daily Report K-Line Strips (incl. collapsible <details.kline-daily-collapse>)
    document.querySelectorAll("[data-kline-deck]").forEach(function (deck) {
      const mountTarget = deck.querySelector("[data-kline-deck-mount]");
      if (!mountTarget) return;
      const tabBtns = Array.from(deck.querySelectorAll("[data-deck-tab]"));
      const panels = Array.from(deck.querySelectorAll("[data-deck-panel]"));
      const fullLink = deck.querySelector("[data-deck-full-link]");
      const basePrefix = getBasePrefix();
      const firstSymBtn = deck.querySelector("[data-deck-sym]");
      let activeSym =
        (firstSymBtn && firstSymBtn.getAttribute("data-deck-sym")) ||
        mountTarget.getAttribute("data-init-sym") ||
        "idx_sh000001";
      const h = Number(mountTarget.getAttribute("data-kline-height")) || 370;
      const collapseParent = deck.closest("details.kline-daily-collapse");
      let inst = null;

      function ensureMounted(symOverride) {
        const targetSym = symOverride || activeSym;
        activeSym = targetSym;
        if (!inst) {
          inst = mount(mountTarget, {
            symbolId: targetSym,
            height: h,
            mode: "compact",
          });
          deck._girKlineInst = inst;
        } else if (symOverride) {
          inst.load(targetSym);
        } else {
          inst.resize();
        }
      }

      if (deck.dataset.klineDeck === "home" && "IntersectionObserver" in window) {
        const observer = new IntersectionObserver(function (entries) {
          if (!entries.some(entry => entry.isIntersecting) || !deck.getClientRects().length) return;
          observer.disconnect();
          if (!inst) ensureMounted(activeSym);
        }, {rootMargin: "500px"});
        observer.observe(deck);
      } else if (!collapseParent || collapseParent.open) {
        ensureMounted(activeSym);
      }

      if (collapseParent && !collapseParent.dataset.klineDeckBound) {
        collapseParent.dataset.klineDeckBound = "1";
        collapseParent.addEventListener("toggle", function () {
          if (!collapseParent.open) return;
          window.requestAnimationFrame(function () {
            if (!inst) {
              ensureMounted(activeSym);
            } else {
              inst.resize();
            }
          });
        });
      }

      function activateSymbol(symId, targetTab) {
        if (targetTab) {
          tabBtns.forEach(function (b) {
            const isAct = b.getAttribute("data-deck-tab") === targetTab;
            b.classList.toggle("active", isAct);
            b.setAttribute("aria-selected", isAct ? "true" : "false");
          });
          panels.forEach(function (p) {
            p.hidden = p.getAttribute("data-deck-panel") !== targetTab;
          });
        }
        deck.querySelectorAll("[data-deck-sym]").forEach(function (b) {
          b.classList.toggle("active", b.getAttribute("data-deck-sym") === symId);
        });
        if (fullLink) {
          fullLink.setAttribute("href", basePrefix + "charts.html#sym=" + encodeURIComponent(symId));
        }
        activeSym = symId;
        if (collapseParent && !collapseParent.open) {
          collapseParent.open = true;
          window.requestAnimationFrame(function () {
            ensureMounted(symId);
          });
          return;
        }
        ensureMounted(symId);
      }

      tabBtns.forEach(function (btn) {
        btn.addEventListener("click", function () {
          const tabKey = btn.getAttribute("data-deck-tab");
          const panel = deck.querySelector('[data-deck-panel="' + tabKey + '"]');
          const firstBtn = panel ? panel.querySelector("[data-deck-sym]") : null;
          activateSymbol(firstBtn ? firstBtn.getAttribute("data-deck-sym") : activeSym, tabKey);
        });
      });

      deck.addEventListener("click", function (e) {
        const sBtn = e.target.closest("[data-deck-sym]");
        if (sBtn) {
          activateSymbol(sBtn.getAttribute("data-deck-sym"));
        }
      });

      deck._girActivateSym = activateSymbol;
    });

    // 1B. Any other collapsible daily K-line <details class="kline-daily-collapse"> blocks
    document.querySelectorAll("details.kline-daily-collapse").forEach(function (det) {
      if (det.dataset.klineToggleBound) return;
      det.dataset.klineToggleBound = "1";
      det.addEventListener("toggle", function () {
        if (!det.open) return;
        window.requestAnimationFrame(function () {
          det.querySelectorAll("[data-kline-deck-mount], .kline-mount").forEach(function (el) {
            if (el._girKlineInst && typeof el._girKlineInst.resize === "function") {
              el._girKlineInst.resize();
            }
          });
          activeInstances.forEach(function (inst) {
            if (inst && typeof inst.resize === "function") {
              inst.resize();
            }
          });
        });
      });
    });

    // 2. Delegated [data-kline-jump] buttons (on homepage market cards & commodity chips)
    document.addEventListener("click", function (e) {
      const btn = e.target.closest("[data-kline-jump]");
      if (!btn) return;
      const symId = btn.getAttribute("data-kline-jump");
      const tabKey = btn.getAttribute("data-kline-tab") || "";
      const homeDeck = document.querySelector('[data-kline-deck="home"]');
      const deckVisible = !!(homeDeck && homeDeck.offsetParent !== null);
      if (deckVisible && typeof homeDeck._girActivateSym === "function" && symId) {
        e.preventDefault();
        homeDeck._girActivateSym(symId, tabKey || undefined);
        const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        homeDeck.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
      } else if (symId && btn.tagName === "BUTTON") {
        const bp = document.body ? document.body.getAttribute("data-base-prefix") || "" : "";
        window.location.href = bp + "charts.html#sym=" + encodeURIComponent(symId);
      }
    });

    // 3. Full-screen Charts Terminal (charts.html)
    const termRoot = document.querySelector("[data-kline-terminal]");
    if (termRoot) {
      initChartsTerminal(termRoot);
    }
  }

  const GIRKlineApi = {
    RATIO_PRESETS: RATIO_PRESETS,
    REBASE_BENCHMARKS: REBASE_BENCHMARKS,
    computeRatioSeries: computeRatioSeries,
    computeAHPremiumSeries: computeAHPremiumSeries,
    computeViewportRebasedComparison: computeViewportRebasedComparison,
    computeUnderwaterDrawdown: computeUnderwaterDrawdown,
    computeIndicators: computeIndicators,
    mount: mount,
    loadManifest: loadManifest,
    loadSeries: loadSeries,
    resolveCatalogItem: resolveCatalogItem,
    fmtPrice: fmtPrice,
    fmtSeriesValue: fmtSeriesValue,
    isSingleValueSeries: isSingleValueSeries,
    isYieldRateSeries: isYieldRateSeries,
    matchEventsForSymbol: matchEventsForSymbol,
    readInlineKlineEvents: readInlineKlineEvents,
    loadKlineEvents: loadKlineEvents,
    catalogQuoteChange: catalogQuoteChange,
    catalogQuoteAttribution: catalogQuoteAttribution,
    barPriceLabel: barPriceLabel,
    isGoldAsset: isGoldAsset,
    isCryptoReadOnly: isCryptoReadOnly,
    fmtProviderLabel: fmtProviderLabel,
    getColorConvention: getColorConvention,
    setColorConvention: setColorConvention,
    initChartsTerminal: initChartsTerminal,
  };

  if (typeof window !== "undefined") {
    window.GIRKline = GIRKlineApi;
  }
  if (typeof module === "object" && module && module.exports) {
    module.exports = GIRKlineApi;
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", initDeclarativeDecks, { once: true });
    } else {
      initDeclarativeDecks();
    }
  }
})();
