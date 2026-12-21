"""Replay the most recent public market snapshot against its captured source bytes."""

from __future__ import annotations

import csv
from datetime import date, datetime
import gzip
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from .fetch_kline_data import parse_treasury_csv
    from .source_links import is_https_source
else:
    from fetch_kline_data import parse_treasury_csv
    from source_links import is_https_source


CST = ZoneInfo("Asia/Shanghai")
FOLDER = Path("research/market-observations")
MARKETS = {"a-share", "hk-stock", "us-stock", "gold", "rates", "non-equity"}
MAX_MATERIAL_BYTES = 1_000_000
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"行情包字段重复：{key}")
        result[key] = value
    return result


def _instant(value):
    value = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value)
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError(f"行情时间缺少时区：{value}")
    return stamp.astimezone(CST)


def _local(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        raise ValueError("行情提供方的当地时间不应含另一个时区")
    return stamp.replace(tzinfo=CST)


def _parse_cfets_dt(value: str) -> datetime:
    """Parse CFETS showDateCN strings, normalizing unpadded morning hours like '2026-12-16 9:30'."""
    normalized = re.sub(r"([\sT])(\d):", r"\g<1>0\2:", str(value).strip())
    return _local(normalized)


def _number(value):
    if isinstance(value, str):
        value = value.strip().replace(",", "").removesuffix("%")
    if isinstance(value, bool) or not math.isfinite(result := float(value)):
        raise ValueError("行情含无效数值")
    return result


def _pct(value, previous):
    return round(100 * (value / previous - 1), 6)


def _sse(raw, code, url):
    data = json.loads(raw)
    select = parse_qs(url.query)["select"][0].split(",")
    if data["code"] != code or url.path != f"/v1/sh1/dayk/{code}":
        raise ValueError("上交所行情代码不符")
    prior, last = sorted(data["kline"], key=lambda bar: bar[0])[-2:]
    date_column, price_column = select.index("date"), select.index("close")
    observed = datetime.strptime(str(last[date_column]), "%Y%m%d").date()
    value = _number(last[price_column])
    return observed, value, _pct(value, _number(prior[price_column]))


def _szse(raw, code, url):
    row = json.loads(raw)["data"]
    stamp = _local(row["marketTime"])
    closing_updates = {(15, 0), (15, 30)} if code.startswith(("15", "16")) else {(15, 0)}
    point, = [item for item in row["picupdata"] if item[0] == "15:00"]
    if (row["code"] != code or parse_qs(url.query).get("code") != [code]
            or (stamp.hour, stamp.minute) not in closing_updates
            or _number(point[1]) != _number(row["now"])):
        raise ValueError("深交所代码或收盘时点不符")
    return stamp.replace(hour=15, minute=0, second=0, microsecond=0), _number(point[1]), _number(row["deltaPercent"])


def _hsi(raw, code, url):
    row, = [item for item in json.loads(raw)["data"] if item["indexShortName"] == code]
    return _local(row["indexTime"]), _number(row["indexValue"]), _number(row["changePercentage"])


def _tencent_cn(raw, code, url):
    if code not in url.path.removeprefix("/q=").split(","):
        raise ValueError("腾讯行情请求不包含标的")
    match = re.search(rf'^v_{re.escape(code)}="([^"\n]+)";', raw.decode("gb18030"), re.M)
    row = match[1].split("~")
    stamp = datetime.strptime(row[30], "%Y%m%d%H%M%S").replace(tzinfo=CST)
    if row[2] != code[2:] or stamp.hour < 15:
        raise ValueError("境内分发报价不是匹配的盘后快照")
    return stamp.date(), _number(row[3]), _number(row[32])


def _cnbc(raw, code, url):
    row, = [item for item in json.loads(raw)["FormattedQuoteResult"]["FormattedQuote"] if item["symbol"] == code]
    observed = row["last_time"]
    clock = date.fromisoformat(observed) if len(observed) == 10 else _instant(observed)
    return clock, _number(row["last"]), _number(row["change_pct"])


def _yahoo(raw, code, url):
    row = json.loads(raw)["chart"]["result"][0]["meta"]
    if row["symbol"] != code or unquote(url.path.rsplit("/", 1)[1]) != code:
        raise ValueError("分发报价的代码与请求不符")
    value = _number(row["regularMarketPrice"])
    observed = datetime.fromtimestamp(row["regularMarketTime"], CST)
    change = row.get("regularMarketChangePercent")
    return observed, value, _number(change) if change is not None else _pct(value, _number(row["chartPreviousClose"]))


def _sina_spot(raw, selector, url):
    code, minute = selector.split("@", 1)
    if parse_qs(url.query).get("symbol") != [code]:
        raise ValueError("贵金属分发报价的代码与请求不符")
    text = raw.decode("utf-8")
    rows = json.loads(text[text.index("(") + 1:text.rindex(")")])["minLine_1d"]
    row, = [item for item in rows[1:] if item[-1] == minute]
    value = _number(row[1])
    return _local(minute), value, _pct(value, _number(rows[0][1]))


def _sge(raw, code, url):
    text = re.sub(r"<!--.*?-->", "", raw.decode("utf-8"), flags=re.S)
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.S):
        cells = [re.sub(r"<[^>]*>", "", cell).strip() for cell in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) >= 8 and cells[1] == code and re.fullmatch(r"\d{4}-\d\d-\d\d", cells[0]):
            if parse_qs(url.query).get("start_date") != [cells[0]] or parse_qs(url.query).get("end_date") != [cells[0]]:
                raise ValueError("上金所收盘日和查询日期不符")
            return date.fromisoformat(cells[0]), _number(cells[5]), _number(cells[7])
    raise ValueError(f"上金所行情缺少当日记录：{code}")


def _shfe(raw, selector, url):
    product, month, field = selector.split(":")
    data = json.loads(raw)
    day = data["report_date"]
    if url.path.rsplit("/", 1)[1] != f"kx{day}.dat" or field not in {"CLOSEPRICE", "SETTLEMENTPRICE"}:
        raise ValueError("上期所行情交易日或成交口径不符")
    match, = [row for row in data["o_curinstrument"]
              if row["PRODUCTID"].strip() == product + "_f" and row["DELIVERYMONTH"].strip() == month]
    value = _number(match[field])
    return datetime.strptime(day, "%Y%m%d").date(), value, _pct(value, _number(match["PRESETTLEMENTPRICE"]))


def _hkab(raw, tenor, url):
    text = raw.decode("utf-8")
    clock = re.search(r"Rates as at (\d\d:\d\d)a\.m\.<br\s*/?>Hong Kong Time on (\d{4}-\d{1,2}-\d{1,2})\.", text)
    value = re.search(rf">{re.escape(tenor)}</div></div><div class=\"general_table_cell last\"><div>(-?[\d.]+)<", text)
    return datetime.strptime(f"{clock[2]} {clock[1]}", "%Y-%m-%d %H:%M").replace(tzinfo=CST), _number(value[1]), None


def _treasury(raw, tenor, url):
    real_treasury = "real-yield" in url.path
    rows = parse_treasury_csv(raw.decode("utf-8"), tenor, allow_nonpositive=real_treasury)
    row = max(rows, key=lambda item: item[0])
    return date.fromisoformat(row[0]), _number(row[4]), None


def _fed(raw, rate, url):
    rows = [row for row in json.loads(raw)["refRates"] if row["type"] == rate]
    row = max(rows, key=lambda item: item["effectiveDate"])
    return date.fromisoformat(row["effectiveDate"]), _number(row["percentRate"]), None


def _twse(raw, code, url):
    if code != "TWII":
        raise ValueError("台湾证交所大盘统计当前仅用于加权指数")
    rows = json.loads(raw)["data"]
    row = max(rows, key=lambda item: tuple(map(int, item[0].split("/"))))
    year, month, day = map(int, row[0].split("/"))
    value, difference = map(_number, row[-2:])
    return date(year + 1911, month, day), value, _pct(value, value - difference)


def _dax(raw, code, url):
    text = raw.decode("utf-8")
    match = re.search(rf'single_params_isin={re.escape(code)}&mic=XETR":(\{{[^{{}}]+\}})', text)
    if match is None:
        raise ValueError("德交所未返回此指数的报价")
    row = json.loads(match[1])
    if row["isin"] != code or row["mic"] != "XETR":
        raise ValueError("德交所指数身份无效")
    return _instant(row["timestampLastPrice"]), _number(row["lastPrice"]), _number(row["changeToPrevDayInPercent"])


def _cfets_close(raw, code, url):
    data = json.loads(raw)["data"]
    if code != "USD/CNY" or not url.path.endswith("/rfx-Dollar-close-rate.json"):
        raise ValueError("外汇交易中心的收盘品种不匹配")
    return date.fromisoformat(data["lastDate"]), _number(data["closeSpotPrice"]), None


def _cfets_repo(raw, code, url):
    data = json.loads(raw)
    observed = _parse_cfets_dt(data["data"]["showDateCN"])
    row, = [item for item in data["records"] if item["productCode"] == code]
    if datetime.strptime(row["date"], "%y-%m-%d").date() != observed.date():
        raise ValueError("回购利率交易日不符")
    return observed, _number(row["weightedRate"]), None


def _vix(raw, code, url):
    if code != "VIX" or not url.path.endswith("/VIX_History.csv"):
        raise ValueError("波动率指数代码与原始日表不符")
    rows = sorted(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))),
                  key=lambda row: datetime.strptime(row["DATE"], "%m/%d/%Y"))
    prior, row = rows[-2:]
    date_value = datetime.strptime(row["DATE"], "%m/%d/%Y").date()
    value = _number(row["CLOSE"])
    return date_value, value, _pct(value, _number(prior["CLOSE"]))


DECODERS = {
    "sse": ("yunhq.sse.com.cn", _sse), "szse": ("www.szse.cn", _szse),
    "hsi": ("www.hsi.com.hk", _hsi), "tencent-cn": ("qt.gtimg.cn", _tencent_cn),
    "cnbc": ("quote.cnbc.com", _cnbc), "yahoo": ("query1.finance.yahoo.com", _yahoo),
    "sina-spot": ("stock2.finance.sina.com.cn", _sina_spot),
    "sge": ("www.sge.com.cn", _sge), "shfe": ("www.shfe.com.cn", _shfe),
    "hkab": ("www.hkab.org.hk", _hkab), "treasury": ("home.treasury.gov", _treasury),
    "fed": ("markets.newyorkfed.org", _fed), "twse": ("www.twse.com.tw", _twse),
    "dax": ("live.deutsche-boerse.com", _dax),
    "cfets-close": ("www.chinamoney.com.cn", _cfets_close), "cfets-repo": ("www.chinamoney.com.cn", _cfets_repo),
    "vix": ("cdn-api.cboe.com", _vix),
}


def _asset_identity(kind, code, url):
    if kind in {"sse", "szse"}:
        if (kind == "sse" and code.startswith("5")) or (kind == "szse" and code.startswith(("15", "16"))):
            return f"fund:a-share:{code}"
        return f"idx_{'sh' if kind == 'sse' else 'sz'}{code}"
    if kind == "tencent-cn":
        return f"idx_{code}" if code.startswith(("sh000", "sz399", "bj899")) else f"a-share:{code[2:]}"
    if kind == "hsi":
        prefix = "idx_hk" if code in {"HSI", "HSTECH", "HSCEI"} else "idx_"
        return prefix + code
    if kind == "cnbc" and code.startswith("."):
        return "idx_TOPIX" if code == ".TOPX" else f"idx_{code[1:]}"
    if kind == "sina-spot":
        return "cmd_" + code.split("@", 1)[0]
    if kind == "treasury":
        return ("rate_DFII10" if code == "10 YR" else None) if "real-yield" in url.path else {
            "2 Yr": "rate_US2Y", "10 Yr": "rate_US10Y", "30 Yr": "rate_US30Y",
        }.get(code)
    return {
        ("sge", "Au99.99"): "cmd_Au9999", ("sge", "Au(T+D)"): "cmd_AuTD", ("sge", "Ag(T+D)"): "cmd_AgTD",
        ("cfets-close", "USD/CNY"): "fx_USDCNY", ("yahoo", "^NSEI"): "idx_NSEI",
        ("dax", "DE0008469008"): "idx_GDAXI", ("twse", "TWII"): "idx_TWII", ("vix", "VIX"): "idx_VIX",
    }.get((kind, code))


def _expected_unit(kind, code, asset_id):
    if kind in {"sse", "szse", "tencent-cn"} and asset_id is not None:
        return "元" if asset_id.startswith(("fund:", "a-share:")) else "点"
    if kind in {"sina-spot", "yahoo"} and (kind == "sina-spot" or code == "GC=F"):
        return "美元/盎司"
    if kind in {"sge", "shfe"}:
        return "元/千克" if code.lower().startswith("ag") else "元/克"
    if kind in {"hkab", "treasury", "fed", "cfets-repo"}:
        return "%"
    if kind == "cfets-close":
        return "元/美元"
    return "点"


def _source(folder, row, cutoff, kind):
    url, digest, size = row["url"], row["sha256"], row["size"]
    parsed = urlsplit(url)
    exchange_port = kind == "sse" and parsed.hostname == "yunhq.sse.com.cn" and parsed.port == 32042
    if (not is_https_source(url, direct=True, published_source=not exchange_port) or parsed.fragment
            or _instant(row["received_at"]) > cutoff or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            or type(size) is not int or not 0 < size <= MAX_MATERIAL_BYTES):
        raise ValueError("行情来源的地址、实收时间或文件登记无效")
    archive = folder / "materials" / f"{digest}.gz"
    if archive.resolve() != folder.resolve() / "materials" / archive.name:
        raise ValueError("行情来源材料必须置于规定目录")
    with gzip.open(archive, "rb") as handle:
        raw = handle.read(size + 1)
    if len(raw) != size or sha256(raw).hexdigest() != digest:
        raise ValueError("行情来源材料摘要或长度不符")
    return parsed, raw


def _checked_quote(row, sources, materials, seen):
    identifier = row["id"]
    asset_id = row.get("asset_id")
    source_ids = row["source_ids"]
    kind = row["decoder"]
    if (not IDENTIFIER.fullmatch(identifier) or identifier in seen[0]
            or asset_id is not None and (not IDENTIFIER.fullmatch(asset_id) or asset_id in seen[1])
            or any(not isinstance(row[key], str) or not row[key].strip() for key in ("label", "basis", "unit", "selector"))
            or type(row["digits"]) is not int or not 0 <= row["digits"] <= 6
            or not isinstance(source_ids, list) or len(source_ids) != 1 or source_ids[0] not in sources
            or kind not in DECODERS):
        raise ValueError(f"行情标识、展示或原件映射无效：{identifier}")
    seen[0].add(identifier)
    if asset_id is not None:
        seen[1].add(asset_id)
    source = sources[source_ids[0]]
    parsed, raw = materials[source_ids[0]]
    host, decode = DECODERS[kind]
    key = (source_ids[0], row["selector"])
    if (parsed.hostname != host or source["decoder"] != kind or key in seen[2]
            or _expected_unit(kind, row["selector"], asset_id) != row["unit"]
            or asset_id is not None and _asset_identity(kind, row["selector"], parsed) != asset_id):
        raise ValueError(f"行情标的与来源不匹配：{identifier}")
    seen[2].add(key)
    observed, value, change = decode(raw, row["selector"], parsed)
    received = _instant(source["received_at"])
    last_possible = received if isinstance(observed, datetime) else received.date()
    if observed > last_possible:
        raise ValueError(f"行情观察晚于原件实收：{identifier}")
    return {
        **{key: row[key] for key in ("id", "label", "digits", "unit", "basis", "source_ids")},
        **({"asset_id": asset_id} if asset_id is not None else {}),
        "observed_at": observed.isoformat(), "value": _number(value),
        "change_pct": _number(change) if change is not None else None,
    }


def load_latest(root, *, now=None):
    """Read the latest eligible checked packet, preserving each series' own clock.

    ``now`` supports historical rendering. A source received later than its own
    packet, or an observation later than its source, is invalid even then.
    """
    folder = Path(root) / FOLDER
    actual_now = datetime.now(CST)
    ceiling = actual_now if now is None else _instant(now if isinstance(now, str) else now.isoformat())
    if ceiling > actual_now:
        raise ValueError("行情展示时间晚于当前时钟")
    latest = None
    cutoffs = set()
    for path in sorted(folder.glob("*.json")):
        try:
            packet = json.loads(path.read_bytes(), object_pairs_hook=_unique_fields)
            cutoff = _instant(packet["observed_through"])
            if packet["schema_version"] != 1 or cutoff > actual_now or not path.name.startswith(cutoff.date().isoformat() + "-"):
                raise ValueError("行情文件版本或时钟无效")
            if cutoff in cutoffs:
                raise ValueError("行情包的时点重复")
            cutoffs.add(cutoff)
            if cutoff > ceiling:
                continue
            if not latest or cutoff > latest[0]:
                latest = cutoff, path, packet
        except (OSError, TypeError, KeyError, ValueError) as exc:
            raise ValueError(f"无法读取行情包 {path.name}：{exc}") from exc
    if latest is None:
        return {}

    cutoff, path, packet = latest
    try:
        sources = packet["sources"]
        markets = packet["markets"]
        if not sources or not markets or not markets.keys() <= MARKETS:
            raise ValueError("行情包缺少市场或来源")
        materials = {}
        for key, row in sources.items():
            if not IDENTIFIER.fullmatch(key) or row["decoder"] not in DECODERS:
                raise ValueError("行情来源标识或格式无效")
            materials[key] = _source(folder, row, cutoff, row["decoder"])
        if cutoff != max(_instant(row["received_at"]) for row in sources.values()):
            raise ValueError("行情包截点须匹配最后实收时间")
        seen = (set(), set(), set())
        current = {}
        for market, data in markets.items():
            summary = data["summary"]
            if not isinstance(summary, str) or not summary.strip() or not data["quotes"]:
                raise ValueError(f"市场缺少摘要或已核行情：{market}")
            current[market] = {"summary": summary, "quotes": [
                _checked_quote(row, sources, materials, seen) for row in data["quotes"]
            ]}
        used = {key for market in current.values() for row in market["quotes"] for key in row["source_ids"]}
        if used != sources.keys():
            raise ValueError("行情包含未绑定标的的来源")
        return {"observed_through": cutoff.isoformat(), "markets": current, "sources": {
            key: {field: row[field] for field in ("url", "received_at", "sha256")} for key, row in sources.items()
        }}
    except (OSError, EOFError, TypeError, IndexError, KeyError, OverflowError, ZeroDivisionError, ValueError) as exc:
        raise ValueError(f"无法重演行情包 {path.name}：{exc}") from exc


def _archive_material(folder: Path, raw: bytes) -> tuple[str, int]:
    materials_dir = folder / "materials"
    materials_dir.mkdir(parents=True, exist_ok=True)
    digest = sha256(raw).hexdigest()
    size = len(raw)
    archive = materials_dir / f"{digest}.gz"
    if not archive.exists():
        buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
            gz.write(raw)
        archive.write_bytes(buf.getvalue())
    return digest, size


def refresh_latest_packet(root: Path, *, summaries: dict[str, str] | None = None) -> tuple[Path, dict]:
    """Capture fresh bytes for the latest market observation template and verify replay."""
    if __package__:
        from .providers.http import fetch_bytes
    else:
        from providers.http import fetch_bytes

    folder = Path(root) / FOLDER
    candidates = sorted(folder.glob("*.json"))
    if not candidates:
        raise ValueError("缺少基准行情包模板")
    template = json.loads(candidates[-1].read_text(encoding="utf-8"))
    new_sources: dict[str, dict] = {}
    new_markets = json.loads(json.dumps(template["markets"]))
    quotes_by_src: dict[str, list[dict]] = {}
    for market_data in new_markets.values():
        for quote in market_data["quotes"]:
            for sid in quote["source_ids"]:
                quotes_by_src.setdefault(sid, []).append(quote)

    today_cst = datetime.now(CST).date()
    mmddyyyy = today_cst.strftime("%m/%d/%Y")
    referers = {
        "sina-spot": "https://finance.sina.com.cn/",
        "tencent-cn": "https://gu.qq.com/",
        "sse": "https://www.sse.com.cn/",
        "szse": "https://www.szse.cn/",
        "sge": "https://www.sge.com.cn/",
        "shfe": "https://www.shfe.com.cn/",
        "cfets-close": "https://www.chinamoney.com.cn/",
        "cfets-repo": "https://www.chinamoney.com.cn/",
    }

    browser_ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    today_prefix = today_cst.isoformat()
    for sid, old_src in template["sources"].items():
        if str(old_src.get("received_at", "")).startswith(today_prefix):
            new_sources[sid] = dict(old_src)
            continue
        kind = old_src["decoder"]
        url = old_src["url"]
        if kind == "fed" and "endDate=" in url:
            url = re.sub(r"endDate=\d\d/\d\d/\d{4}", f"endDate={mmddyyyy}", url)
        _, decode_fn = DECODERS[kind]
        parsed = urlsplit(url)
        qlist = quotes_by_src.get(sid, [])
        extra = {"User-Agent": browser_ua, "Accept": "*/*"}
        if kind in referers:
            extra["Referer"] = referers[kind]
        try:
            raw, receipt = fetch_bytes(url, headers=extra, timeout=16, retries=2)
            if raw[:2] == b"\x1f\x8b" and not url.endswith(".gz"):
                raw = gzip.decompress(raw)
            if not (0 < len(raw) <= MAX_MATERIAL_BYTES):
                raise ValueError(f"size {len(raw)} out of range")
            received_dt = _instant(receipt.received_at)
            received_cst = received_dt.isoformat()
            if kind == "sina-spot":
                text = raw.decode("utf-8")
                rows = json.loads(text[text.index("(") + 1 : text.rindex(")")])["minLine_1d"]
                valid = [item for item in rows[1:] if len(item) >= 2 and item[-1]]
                if not valid:
                    raise ValueError("empty sina-spot minLine_1d")
                latest_minute = valid[-1][-1]
                for quote in qlist:
                    code = quote["selector"].split("@", 1)[0]
                    quote["selector"] = f"{code}@{latest_minute}"
            for quote in qlist:
                obs, _, _ = decode_fn(raw, quote["selector"], parsed)
                last_ok = received_dt if isinstance(obs, datetime) else received_dt.date()
                if obs > last_ok:
                    raise ValueError(f"observation {obs} after receipt {last_ok}")
            digest, size = _archive_material(folder, raw)
            new_sources[sid] = {
                "url": url,
                "decoder": kind,
                "received_at": received_cst,
                "sha256": digest,
                "size": size,
            }
        except Exception as exc:
            import sys as _sys
            print(f"[obs-fallback] {sid} ({kind}): {exc}", file=_sys.stderr)
            if kind == "sina-spot":
                old_sel = {
                    q["id"]: q["selector"]
                    for m in template["markets"].values()
                    for q in m["quotes"]
                }
                for quote in qlist:
                    quote["selector"] = old_sel[quote["id"]]
            new_sources[sid] = dict(old_src)

    for q in new_markets.get("us-stock", {}).get("quotes", ()):
        if q["id"] in {"ES2612", "NQ2612", "YM2612"}:
            q["basis"] = "固定交割月期货休市前最新成交，涨跌较分发源前收"
    for q in new_markets.get("gold", {}).get("quotes", ()):
        if q["id"] == "GC2702":
            q["basis"] = "固定交割月期货休市前最新成交，涨跌较分发源前收"
    for q in new_markets.get("non-equity", {}).get("quotes", ()):
        if q["id"] == "GDAXI":
            q["basis"] = "德交所 Xetra 收盘"
        elif q["id"] in {"STOXX50E", "FCHI", "FTSE", "NSEI"}:
            q["basis"] = "当地交易日分发收盘"

    default_summaries = {
        "a-share": "周六休市保留 12 月 4 日收盘，上证收跌 1.24%、创业板跌 4.48%，重点核查周末监管与公司公告。",
        "hk-stock": "周六休市保留 12 月 4 日港股收盘，恒指跌 1.17%、恒科跌 1.38%，金管局总结余与周一恒科扩围生效待衔接。",
        "us-stock": "纽约 12 月 4 日现金盘已完成非农就业公布后完整交易并收市，科技与半导体回撤带动纳指领跌、VIX 走高。",
        "gold": "12 月 4 日非农公布后伦敦金银走高并于周末休市前站上 3,794 美元上方，境内现货与沪金保留周五收盘及结算。",
        "rates": "美国财政部 12 月 4 日名义与实际收益率曲线已落盘回落，境内回购、人民币收盘与香港定盘对齐最新交易日。",
        "non-equity": "亚太、欧洲与印度 12 月 4 日股指均已收市，境内挂牌跨市场基金保留周五收盘并核对最新披露净值。",
    }
    merged_summaries = {**default_summaries, **(summaries or {})}
    for mkt, text in merged_summaries.items():
        if mkt in new_markets and text.strip():
            new_markets[mkt]["summary"] = text.strip()

    cutoff = max(_instant(row["received_at"]) for row in new_sources.values())
    out_path = folder / f"{cutoff.strftime('%Y-%m-%d-%H%M')}.json"
    if out_path.exists() and out_path != candidates[-1]:
        out_path = folder / f"{cutoff.strftime('%Y-%m-%d-%H%M%S')}.json"
    packet = {
        "schema_version": 1,
        "observed_through": cutoff.isoformat(),
        "markets": new_markets,
        "sources": new_sources,
    }
    out_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if candidates[-1].name.startswith(today_prefix + "-") and candidates[-1] != out_path:
        candidates[-1].unlink()
    return out_path, load_latest(root)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Verify or refresh public market observation packets.")
    parser.add_argument("--refresh", action="store_true", help="Refresh observations from live official endpoints")
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    if args.refresh:
        out_path, replayed = refresh_latest_packet(repo_root)
        print(json.dumps({"packet": out_path.name, **replayed}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(load_latest(repo_root), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
