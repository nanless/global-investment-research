"""用产品合同、分派公告及管理人历史净值复算个人投资渠道的收益。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
from html.parser import HTMLParser
import json
import math
from pathlib import Path
import re
from statistics import mean, median
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.observations import _timestamp
    from .quote_sessions import closing_quote_available
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from gir_core.observations import _timestamp
    from quote_sessions import closing_quote_available
    from state_transaction import install_locked, state_read_lock, state_write_lock


ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_products")
CST = ZoneInfo("Asia/Shanghai")
FUNDS = {"000009": "易方达天天理财货币A", "006662": "易方达安悦超短债A",
         "000205": "易方达投资级信用债债券A", "161125": "易方达标普500指数LOF A人民币",
         "161129": "易方达原油证券投资基金LOF A人民币"}
CODES = ("sh204001", "sh688300", "sh118064", "sz180901", "sz161226", "sz161129", "sz161125")
BARS = ("sz161125", "sz161129")
FX_URL = "https://www.boc.cn/sourcedb/whpj/"
XLRE_INCOME_URL = "https://www.ssga.com/us/en/individual/etfs/state-street-real-estate-select-sector-spdr-etf-xlre"
CB_SSE_FEEDS = {
    f"sse_{code}": f"https://yunhq.sse.com.cn:32042/v1/sh1/dayk/{code}?select=date,open,high,low,close,volume&begin=-6&end=-1"
    for code in ("688300", "118064")
}
WINDOW = 20


def packed(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("输入必须是有限数")
    return value


def fund_history(code, body):
    match = re.fullmatch(r'mk_' + re.escape(code) + r'_1y="([^"]+)";\s*', body)
    if not match:
        raise ValueError(f"{code} 净值接口格式变化")
    header, *data = match[1].strip(";").split(";")
    money = code == "000009"
    if header != ("0_1_5_6_7" if money else "0_1_2_3_4"):
        raise ValueError(f"{code} 净值字段不匹配")
    result = []
    for row in data:
        fields = row.split("_")
        day = datetime.strptime(fields[0], "%Y%m%d").date().isoformat()
        cumulative, latest, other = map(finite, fields[1:4])
        if (result and day <= result[-1]["day"]) or cumulative <= -1 or (not money and latest <= 0):
            raise ValueError(f"{code} 估值日或数值无效")
        result.append({"day": day, "cumulative": cumulative, "level": latest, "other": other})
    if len(result) < WINDOW + 6:
        raise ValueError(f"{code} 管理人历史样本过短")
    return result


def read_quote(symbol, raw):
    match = re.fullmatch(r'v_' + re.escape(symbol) + r'="([^"]+)";\s*', raw)
    if not match:
        raise ValueError(f"{symbol} 报价格式错误")
    fields = match[1].split("~")
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=CST)
    if fields[2] != symbol[2:] or finite(fields[3]) <= 0:
        raise ValueError(f"{symbol} 报价标的或价格不符")
    return fields[1], finite(fields[3]), stamp


def quote_label(symbol, stamp):
    threshold = (15, 30) if symbol == "sh204001" else (15, 0)
    return "收盘" if (stamp.hour, stamp.minute) >= threshold else "盘中"


def verified_sse_close(key, receipt, cutoff, *, packet_at=None, target_day=None, calendar_overrides=None):
    """Select an exchange day close from the authenticated bytes of the named SSE listing."""
    url = CB_SSE_FEEDS.get(key)
    if url is None or not isinstance(receipt, dict) or receipt.get("url") != url:
        return None
    raw = receipt.get("text")
    received = _timestamp(receipt.get("received_at"))
    if (not isinstance(raw, str) or received is None or cutoff is None or received > cutoff
            or (packet_at is not None and received > packet_at)):
        return None
    digest = sha256(raw.encode("utf-8")).hexdigest()
    if receipt.get("raw_sha256") != digest:
        return None
    code = key.removeprefix("sse_")
    try:
        data = json.loads(raw)
        if (data["code"] != code or data.get("currency", "CNY") != "CNY"
                or not isinstance(data["kline"], list)):
            return None
        closes = {}
        for row in data["kline"]:
            if not isinstance(row, list) or len(row) != 6 or type(row[0]) is not int:
                return None
            day = datetime.strptime(str(row[0]), "%Y%m%d").date().isoformat()
            if day in closes or any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0 for x in row[1:]):
                return None
            opening, high, low, close = row[1:5]
            if not low <= min(opening, close) <= max(opening, close) <= high:
                return None
            closes[day] = close
    except (KeyError, TypeError, ValueError):
        return None
    visible = {day: price for day, price in closes.items()
               if closing_quote_available(day, "a-share", received.isoformat(), calendar_overrides)}
    day = target_day if target_day is not None else max(visible, default=None)
    if day not in visible:
        return None
    return {"value": visible[day], "basis": "official_exchange_close", "observed_at": day,
            "received_at": received.isoformat(), "source": url, "original_sha256": digest,
            "price_state": "收盘", "currency": "CNY", "security_code": code}


class ExchangeTable(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in ("th", "td"):
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("th", "td") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row:
            self.rows.append(self.row)


def _parse_boc_timestamp(raw_stamp):
    text = re.sub(r"\s+", " ", str(raw_stamp or "").strip())
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=CST)
        except ValueError:
            continue
    raise ValueError(f"美元现汇发布时间格式无效: {text}")


def bank_quote(body):
    table = ExchangeTable()
    table.feed(body)
    header = next(
        r for r in table.rows
        if "现汇买入价" in r and "现汇卖出价" in r and ("发布日期" in r or "发布时间" in r)
    )
    row = next(r for r in table.rows if r and r[0].strip() == "美元")
    bid = finite(row[header.index("现汇买入价")]) / 100
    ask = finite(row[header.index("现汇卖出价")]) / 100
    if "发布日期" in header and "发布时间" in header:
        d_part = row[header.index("发布日期")].strip()
        t_part = row[header.index("发布时间")].strip()
        raw_stamp = d_part if " " in d_part else f"{d_part} {t_part}"
    elif "发布日期" in header:
        raw_stamp = row[header.index("发布日期")]
    else:
        raw_stamp = row[header.index("发布时间")]
    stamp = _parse_boc_timestamp(raw_stamp)
    if not 0 < bid <= ask:
        raise ValueError("美元现汇买卖价无效")
    return {"bid": bid, "ask": ask, "stamp": stamp.isoformat()}


def build_bank_fx_receipt(raw, *, received_at, name="中国银行人民币外汇牌价 · 美元现汇", url=FX_URL):
    """Build a canonical BOC FX receipt that ALWAYS preserves raw HTML `text` alongside parsed `data`."""
    if isinstance(raw, str):
        body = raw
        raw_bytes = raw.encode("utf-8")
    else:
        raw_bytes = bytes(raw)
        body = raw_bytes.decode("utf-8")
    quote = bank_quote(body)
    stamp_str = received_at.isoformat(timespec="microseconds") if isinstance(received_at, datetime) else str(received_at)
    return {
        "name": name,
        "url": url,
        "raw_sha256": sha256(raw_bytes).hexdigest(),
        "received_at": stamp_str,
        "data": quote,
        "text": body,
    }


def verified_bank_quote(receipt, cutoff):
    """Replay the same published USD remittance bid and ask from the bank's original HTML."""
    if not isinstance(receipt, dict) or receipt.get("url") != FX_URL:
        return None
    raw = receipt.get("text")
    if not isinstance(raw, str):
        return None
    try:
        if sha256(raw.encode("utf-8")).hexdigest() != receipt.get("raw_sha256"):
            return None
        quote = bank_quote(raw)
        observed = datetime.fromisoformat(quote["stamp"])
        received = datetime.fromisoformat(receipt["received_at"])
        if received.utcoffset() is None or not observed <= received <= cutoff:
            return None
        if "data" in receipt and receipt["data"] is not None and quote != receipt["data"]:
            return None
    except (KeyError, IndexError, StopIteration, TypeError, ValueError):
        return None
    return quote


def xlre_sec_yield(body):
    """Read the first standardized yield in the issuer's dated XLRE yield table."""
    if __package__:
        from .gir_core.news_materials import _source_text
    else:
        from gir_core.news_materials import _source_text
    plain = _source_text(body.encode(), "html")
    if not re.search(r"\bXLRE\s+81369Y860\s+US81369Y8600\b", plain):
        raise ValueError("道富基金代码、CUSIP或ISIN不符")
    match = re.search(
        r"Yields as of ([A-Za-z]{3} \d{1,2} \d{4})\s+30 Day SEC Yield\b(?!\s*\(Unsubsidized\))"
        r"(?:(?!30 Day SEC Yield \(Unsubsidized\)).){0,450}?(-?\d+(?:\.\d+)?)\s*%", plain,
    )
    if not match:
        raise ValueError("道富未列观察日和30日标准化收益率")
    return {"observation_date": datetime.strptime(match[1], "%b %d %Y").date().isoformat(),
            "sec_yield_30d_pct": finite(match[2])}


def verified_xlre_sec_yield(receipt, cutoff):
    if cutoff is None or not isinstance(receipt, dict) or receipt.get("url") != XLRE_INCOME_URL:
        return None
    raw = receipt.get("text")
    if not isinstance(raw, str):
        return None
    try:
        received = datetime.fromisoformat(receipt["received_at"])
        if received.utcoffset() is None or received > cutoff or sha256(raw.encode()).hexdigest() != receipt.get("raw_sha256"):
            return None
        yield_quote = xlre_sec_yield(raw)
        if date.fromisoformat(yield_quote["observation_date"]) > received.astimezone(ZoneInfo("America/New_York")).date():
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return {**yield_quote, "source_url": XLRE_INCOME_URL, "received_at": receipt["received_at"],
            "source_sha256": receipt["raw_sha256"], "basis": "issuer_standardized_fund_yield"}


def closes(symbol, raw):
    data = json.loads(raw)
    # “day”是未复权交易价格。除息时复权价格不能用来实算当日溢价。
    series = data["data"][symbol]["day"]
    result = {}
    for fields in series:
        day = date.fromisoformat(fields[0]).isoformat()
        price = finite(fields[2])
        if price <= 0 or (result and day <= next(reversed(result))):
            raise ValueError("复算收盘样本日期或价格无效")
        result[day] = price
    return result


def download(url):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    with urlopen(req, timeout=22) as response:
        if url in {FX_URL, XLRE_INCOME_URL, *CB_SSE_FEEDS.values()} and response.geturl() != url:
            raise ValueError("银行、基金或上交所原始资料的返回地址不符")
        return response.read()


def outcomes(code, history):
    if code == "000009":
        return [r["other"] for r in history]
    return [None] + [100 * ((1 + b["cumulative"]) / (1 + a["cumulative"]) - 1)
                     for a, b in zip(history, history[1:])]


def forecast(code, window):
    return median(window), window[-1] if code == "000009" else 0.0


def gain_interval(gains, lags=5):
    """Newey-West interval for the mean paired improvement in absolute error."""
    n = len(gains)
    average = mean(gains)
    centered = [value - average for value in gains]
    lags = min(lags, n - 1)
    variance = sum(x * x for x in centered)
    for lag in range(1, lags + 1):
        cross = sum(a * b for a, b in zip(centered[lag:], centered))
        variance += 2 * (1 - lag / (lags + 1)) * cross
    margin = 1.96 * math.sqrt(max(variance, 0)) / n
    return [average - margin, average + margin]


def fund_test(code, history):
    """Predict one valuation ahead, with a full extra observation of publication lag."""
    money = code == "000009"
    target = outcomes(code, history)
    errors, base_errors, days = [], [], []
    for i in range(WINDOW + 2, len(target)):
        window = target[i - WINDOW - 1:i - 1]
        prediction, baseline = forecast(code, window)
        errors.append(abs(target[i] - prediction))
        base_errors.append(abs(target[i] - baseline))
        days.append(history[i]["day"])
    return {"code": code, "name": FUNDS[code], "n": len(errors), "start": days[0], "end": days[-1],
            "unit": "元/万份" if money else "百分点", "mae": mean(errors),
            "baseline_mae": mean(base_errors), "baseline": "上次可用万份收益" if money else "零变动",
            "gain_interval": gain_interval([b - e for b, e in zip(base_errors, errors)]),
            "better": mean(errors) < mean(base_errors), "horizon": "下一净值观察日",
            "method": "过去20个已观察结果中位数，与目标之间隔一个完整观察日。历史逐笔公布时刻未封存。"}


def update_forward(prior, histories, cutoff):
    """Keep the first registration. Settle against the first subsequent published valuation."""
    records = [dict(r) for r in prior]
    known = {(record["code"], record["origin_day"]) for record in records}
    for code in ("000009", "006662", "000205"):
        history = histories[code]
        days = [r["day"] for r in history]
        values = outcomes(code, history)
        for record in records:
            origin = record["origin_day"]
            if record["code"] != code or record.get("settled_at") or origin not in days:
                continue
            i = days.index(origin) + 1
            if i < len(days) and days[i] <= cutoff.date().isoformat():
                actual = values[i]
                record.update(settled_at=cutoff.isoformat(timespec="seconds"), target_day=days[i],
                              actual=actual, error=abs(actual - record["prediction"]),
                              baseline_error=abs(actual - record["baseline"]))
        origin = days[-1]
        if origin == cutoff.date().isoformat() and (code, origin) not in known:
            prediction, baseline = forecast(code, values[-WINDOW - 1:-1])
            records.append({"code": code, "origin_day": origin, "registered_at": cutoff.isoformat(timespec="seconds"),
                            "target": "管理人继登记日之后公布的首个估值日", "prediction": prediction, "baseline": baseline,
                            "unit": "元/万份" if code == "000009" else "百分点", "settled_at": None})
    return records

def surrender_irr(premium, count, years, terminal):
    if not 0 < count <= years or min(premium, terminal) <= 0:
        raise ValueError("无效的现金流")
    def difference(rate):
        return sum(premium * (1 + rate) ** (years - i) for i in range(count)) - terminal
    lo, hi = -1.0, 1.0
    while difference(hi) < 0:
        hi *= 2
    for _ in range(100):
        mid = (lo + hi) / 2
        if difference(mid) > 0:
            hi = mid
        else:
            lo = mid
    return 100 * (lo + hi) / 2


def capture(root):
    folder = root / DIR
    today = datetime.now(CST).date()
    start = today - timedelta(days=35)
    urls = {"f" + code: ("易方达管理人净值 · " + n, f"https://cdn.efunds.com.cn/market/2.0/{code}_1y.js")
            for code, n in FUNDS.items()}
    urls.update({s: ("腾讯行情 · " + s, "https://qt.gtimg.cn/q=" + s) for s in CODES})
    urls.update({s + "bars": ("腾讯未复权历史收盘 · " + s,
                              f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={s},day,{start},{today},40,")
                 for s in BARS})
    urls["fx"] = ("中国银行人民币外汇牌价 · 美元现汇", FX_URL)
    urls["xlre_income"] = ("道富 XLRE 基金30日标准化收益率", XLRE_INCOME_URL)
    urls.update({key: ("上交所正式日收盘 · " + key[4:], url) for key, url in CB_SSE_FEEDS.items()})

    def fetch(item):
        key, (name, url) = item
        try:
            raw = download(url)
            received_at = datetime.now(CST)
            body = raw.decode("gb18030" if key in CODES else "utf-8")
            if key == "fx":
                receipt = build_bank_fx_receipt(raw, received_at=received_at, name=name, url=url)
                if verified_bank_quote(receipt, received_at) is None:
                    raise ValueError("银行牌价原网页与收件校验未通过")
                return key, receipt
            else:
                if key == "xlre_income":
                    xlre_sec_yield(body)
                elif key in CB_SSE_FEEDS:
                    proof = {"text": body, "url": url, "raw_sha256": sha256(raw).hexdigest(),
                             "received_at": received_at.isoformat()}
                    if verified_sse_close(key, proof, received_at) is None:
                        raise ValueError("上交所正式收盘待核")
                elif key in CODES:
                    read_quote(key, body)
                elif key.endswith("bars"):
                    closes(key[:-4], body)
                else:
                    fund_history(key[1:], body)
                value = {"text": body}
            return key, {"name": name, "url": url, "raw_sha256": sha256(raw).hexdigest(),
                         "received_at": received_at.isoformat(timespec="microseconds"),
                         **value}
        except (OSError, ValueError, IndexError, KeyError, StopIteration) as exc:
            return key, {"failed": type(exc).__name__}
    with ThreadPoolExecutor(max_workers=8) as executor:
        feeds = dict(executor.map(fetch, urls.items()))
    now = datetime.now(CST)
    with state_write_lock(root):
        previous = read_packet(folder) if (folder / "latest.json").exists() else {}
        failures = {k: v["failed"] for k, v in feeds.items() if "failed" in v}
        required = urls.keys() - {"xlre_income", *CB_SSE_FEEDS}
        if required <= failures.keys() or ((failures.keys() & required) and not previous):
            raise ValueError("尚无足够的可核产品来源，保留上次完整观察")
        if previous and now < datetime.fromisoformat(previous["captured_at"]):
            raise ValueError("晚完成的旧抓取不得覆盖更新的观察包")
        for k in failures:
            old_feed = (previous.get("feeds") or {}).get(k)
            if old_feed is None:
                feeds.pop(k, None)
                continue
            feeds[k] = dict(old_feed)
            feeds[k].setdefault("received_at", previous["captured_at"])
        histories = {code: fund_history(code, feeds["f" + code]["text"]) for code in FUNDS}
        static_files = {key: (folder / (key + ".json")).read_bytes() for key in ("disclosures", "coverage")}
        packet = {"schema": 1, "as_of": now.date().isoformat(), "captured_at": now.isoformat(timespec="microseconds"),
                  "feeds": feeds, "carried": failures, "forward": update_forward(previous.get("forward", []), histories, now)}
        writes = []
        for key, data in static_files.items():
            digest = sha256(data).hexdigest()
            packet[key + "_sha256"] = digest
            path = folder / ("basis-" + digest + ".json")
            if not path.exists():
                writes.append((path, data))
        report = evaluate(folder, packet)
        body = packed(packet)
        rel = "observations-" + now.strftime("%Y%m%dT%H%M%S%f") + ".json"
        head = {"file": rel, "sha256": sha256(body).hexdigest()}
        if (folder / rel).exists():
            raise ValueError("观察包文件已存在")
        install_locked(root, writes + [(folder / rel, body), (folder / "latest.json", packed(head))])
    return report


def read_packet(folder):
    head = json.loads((folder / "latest.json").read_bytes())
    if not re.fullmatch(r"observations-\d{8}T\d{12}\.json", head["file"]):
        raise ValueError("观察包名称无效")
    raw = (folder / head["file"]).read_bytes()
    if sha256(raw).hexdigest() != head["sha256"]:
        raise ValueError("产品观察包摘要不符")
    return json.loads(raw)


def load_verified(root):
    root = Path(root)
    folder = root / DIR
    with state_read_lock(root):
        return evaluate(folder, read_packet(folder))


def read_basis(folder, packet, key):
    digest = packet[key + "_sha256"]
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("产品依据摘要格式错误")
    archive = folder / ("basis-" + digest + ".json")
    path = archive if archive.exists() else folder / (key + ".json")
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"{key} 底稿摘要不符")
    return json.loads(data)


def evaluate(folder, packet):
    if packet.get("schema") != 1:
        raise ValueError("产品观察包版本错误")
    docs = read_basis(folder, packet, "disclosures")
    rows = read_basis(folder, packet, "coverage")
    by_id = {r["id"]: r for r in rows}
    cutoff = datetime.fromisoformat(packet["captured_at"])
    if cutoff.utcoffset() != timedelta(hours=8) or cutoff.date().isoformat() != packet["as_of"]:
        raise ValueError("观察日与截点不符")
    day = packet["as_of"]
    feeds = packet["feeds"]
    histories, quotes, kbars, sources = {}, {}, {}, {}
    fx = verified_bank_quote(feeds.get("fx"), cutoff)
    for key, s in docs.items():
        if not s["anchors"] or date.fromisoformat(s["date"]) > cutoff.date():
            raise ValueError(f"{key} 披露日期或核对原句无效")
        sources[key] = {"name": s["name"], "url": s["url"], "as_of": s["date"]}
    for key, s in feeds.items():
        if key not in {"fx", "xlre_income"}:
            raw = s["text"]
            codec = "gb18030" if key in CODES else "utf-8"
            if sha256(raw.encode(codec)).hexdigest() != s["raw_sha256"]:
                raise ValueError(f"{key} 原始行情摘要不符")
        if key.startswith("f") and key != "fx":
            code = key[1:]
            histories[code] = fund_history(code, s["text"])
            when = histories[code][-1]["day"]
        elif key in CODES:
            quotes[key] = read_quote(key, s["text"])
            when = quotes[key][2].isoformat()
            if quotes[key][2] > cutoff:
                raise ValueError(f"{key} 出现截点后的证券报价")
        elif key == "fx":
            when = fx["stamp"] if fx is not None else None
        elif key == "xlre_income":
            income = verified_xlre_sec_yield(s, cutoff)
            when = income["observation_date"] if income is not None else None
        elif key in CB_SSE_FEEDS:
            exchange_close = verified_sse_close(key, s, cutoff, packet_at=cutoff)
            when = exchange_close["observed_at"] if exchange_close is not None else None
        elif key.endswith("bars") and key[:-4] in BARS:
            kbars[key[:-4]] = closes(key[:-4], s["text"])
            when = max(kbars[key[:-4]])
        else:
            raise ValueError(f"不识别的动态源 {key}")
        if when is not None and when[:10] > day:
            raise ValueError(f"{key} 出现截点后的观测")
        sources[key] = {"name": s["name"], "url": s["url"], "as_of": when,
                        "received_at": s.get("received_at", packet["captured_at"]), "carried": key in packet.get("carried", {})}
    for row in rows:
        row["checks"] = []
        row["sources"] = [sources[k] for k in row["evidence_ids"]]
    def facts(key):
        return docs[key]["facts"]
    def add(channel, name, value, unit, as_of, detail):
        by_id[channel]["checks"].append({"name": name, "value": round(finite(value), 10), "unit": unit,
                                         "as_of": as_of, "detail": detail})
    def assess(channel, text):
        by_id[channel]["assessment"] = text

    repo = "reverse_repo"
    _, rate, stamp = quotes["sh204001"]
    add(repo, "GC001" + quote_label("sh204001", stamp) + "利率下的单日毛息", 10000 * rate / 100 / 365, "元/万元",
        stamp.date().isoformat(), f"行情年化 {rate:g}%，占款一日，尚需减去本人佣金。")
    money = histories["000009"][-1]
    add(repo, "货基当日每万份已公布收益", money["other"], "元/万份", money["day"],
        f"易方达天天理财货币A当日公布的过去七日年化为 {money['level']:g}%。")
    assess(repo, "回购到账由实际成交和结算日决定。货基可直接核对收益归属日的万份收益。")

    deposits = "large_cds"
    for key, label, principal in (("cny", "中行人民币整存整取", 10000), ("cd", "中行大额存单", facts("cd")["minimum"])):
        f = facts(key)
        add(deposits, label + "持满一年毛息", principal * f["one_year_pct"] / 100, "元", docs[key]["date"],
            f"该期挂牌或发行年利率 {f['one_year_pct']:g}%，本金 {principal:,} 元。提前支取规则及在售额度另核。")
    assess(deposits, "两个样本按公布时对应的产品条款计息，是否还能签得同样的利率取决于银行当日发行与账户。")

    exchange = "fx_deposits_wm"
    if fx is not None and fx["stamp"][:10] == day:
        bid, ask = fx["bid"], fx["ask"]
        usd_rate = facts("usd")["usd_one_year_pct"] / 100
        hypothesis = (f"用中行牌价时点的现汇卖价 {ask:g} 作换入情景，假设仍可按 "
                      f"{docs['usd']['date']} 挂牌年利率 {usd_rate:.2%} 存满一年。")
        add(exchange, "一年后换回人民币的盈亏平衡现汇买价", ask / (1 + usd_rate), "人民币/美元", fx["stamp"], hypothesis)
        add(exchange, "退出买价保持牌价水平时的人民币净变动", 10000 * (bid * (1 + usd_rate) / ask - 1),
            "元/万元", fx["stamp"], f"{hypothesis} 到期按 {bid:g} 换回，未计其他费用。")
        assess(exchange, "这是中行公布时点的双边牌价情景。实际成交、锁汇和可签订的存款期限均应以合同及交易凭证为准。")
    else:
        assess(exchange, "当日银行双边现汇牌价的原网页与收件待核。一年换汇情景留空。")

    bonds = "bonds"
    gov = facts("savings")
    add(bonds, "第九期电子式储蓄国债每年合同票息", 10000 * gov["annual_pct"] / 100, "元/万元", docs["savings"]["date"],
        f"合同期限 {gov['years']} 年，年付一次。该期销售已于 {gov['sales_end']} 结束，提前兑取另算。")
    assess(bonds, "储蓄国债可依合同列出现金流。信用债基金净值还受期限、信用利差、违约与流动性影响。")
    funds = "funds_wm"
    w, q = facts("wealth"), facts("fund_q")
    add(funds, "广银理财A类到期分配总金额", w["aggregate_class_a_cash"], "元", docs["wealth"]["date"],
        f"{w['share']}，共 {w['days']} 天，管理人披露A类年化 {w['reported_annual_pct']:g}%。总金额含全体对应份额。")
    if "class_a_units" in w:
        add(funds, "广银理财A类每万份实际分配金额", 10000 * w["aggregate_class_a_cash"] / w["class_a_units"],
            "元/万份", docs["wealth"]["date"], f"到期公告列A类兑付 {w['class_a_units']:,} 份，用同一份额类别和同次分配总金额复算。")
    add(funds, "易方达安悦超短债A当季相对基准收益", q["fund_pct"] - q["benchmark_pct"], "百分点",
        docs["fund_q"]["date"], f"管理人三季报列份额收益 {q['fund_pct']}% 与基准 {q['benchmark_pct']}%。")
    assess(funds, "理财到期金额取自清算披露。只有取得个人份额、份额级费率和申赎日期，才能还原个人收益。")

    insurance = "savings_insurance"
    f = facts("insurance")
    for years in (5, 10):
        cash = f[f"surrender_year{years}"]
        add(insurance, f"示例合同第{years}年末按保证现金价值退保的年化收益率",
            surrender_irr(f["annual_premium"], f["payments"], years, cash), "%", docs["insurance"]["date"],
            f"{f['sample_age']}岁男性，年初交 {f['annual_premium']:,} 元、共 {f['payments']} 次，年末退保金 {cash:,} 元，未计非保证红利。")
    assess(insurance, "同一份合同在第5年和第10年退保，会得到不同的真实年化收益率。实际保单须代入自己的现金价值表。")

    pension = "tax_advantaged_accounts"
    f = facts("pension")
    add(pension, "假设边际税率10%时当年少缴税", f["annual_cap"] * .10, "元", docs["pension"]["date"],
        f"示例缴存 {f['annual_cap']:,} 元并全额抵扣，假设抵扣前后均在同一税档。")
    add(pension, "假设本金无增长时的领取税额", f["annual_cap"] * f["withdrawal_pct"] / 100, "元",
        docs["pension"]["date"], f"按同笔本金和领取环节 {f['withdrawal_pct']:g}% 单独计税，实际领取金额取决于账户持仓。")
    assess(pension, "税收影响跨越缴存年和领取年。还需个人税档、持有年数和账户内产品收益，才能评价账户的税后年化结果。")

    for channel, symbol in (("qdii_mrf", "sz161125"), ("commodity_etfs", "sz161129")):
        code = symbol[2:]
        nav = {r["day"]: r["level"] for r in histories[code]}
        hist = kbars[symbol]
        same_days = sorted(d for d in nav.keys() & hist.keys() if d < day or (cutoff.hour >= 15 and
                           quotes[symbol][2].date().isoformat() == d and quote_label(symbol, quotes[symbol][2]) == "收盘"))
        by_id[channel]["sources"].append(sources[symbol + "bars"])
        if same_days:
            aligned = same_days[-1]
            add(channel, FUNDS[code] + "同一估值日事后价差", 100 * (hist[aligned] / nav[aligned] - 1), "%",
                aligned, f"人民币场内收盘 {hist[aligned]:g}，管理人同估值日份额净值 {nav[aligned]:g}。境外收盘与净值公布均可能晚于境内收市。")
        name, price, stamp = quotes[symbol]
        add(channel, name + "最新场内报价", price, "元/份", stamp.isoformat(),
            f"管理人最新可核净值日 {max(nav)}，价格和净值分别保留各自时钟。")
    assess("qdii_mrf", f"标普LOF已有同日收盘与事后净值。另一产品国泰纳指ETF（513100）在 {docs['qdii']['date']} 下午开市至收盘临时停牌，后续状态、交易时点申购渠道及套利容量仍须逐次查证。")
    assess("commodity_etfs", "原油LOF的基金净值已经体现持仓结构和人民币折算，持有人的场内结果还要加上溢价变动。白银另核管理人风险公告。")
    silver = facts("silver")
    add("commodity_etfs", "白银LOF风险公告所列收盘对前一期净值的价差",
        (silver["close"] / silver["nav"] - 1) * 100, "%", docs["silver"]["date"],
        f"{silver['close_date']} 收盘 {silver['close']:g} 元，参照 {silver['nav_date']} 净值 {silver['nav']:g} 元。两日错开，此数仅复核公告风险提示。")

    convertible = "convertible_bonds"
    stock, bond, term = quotes["sh688300"], quotes["sh118064"], facts("convert")
    both_closed = all(quote_label(s, quotes[s][2]) == "收盘" for s in ("sh688300", "sh118064"))
    synchronized = both_closed or abs((stock[2] - bond[2]).total_seconds()) <= 300
    if synchronized and stock[2].date() == bond[2].date() and stock[2].date().isoformat() == docs["convert"]["terms_review_date"]:
        parity = term["par"] * stock[1] / term["conversion"]
        add(convertible, "联瑞转债每百元面值转股价值", parity, "元", stock[2].date().isoformat(),
            f"正股 {stock[1]:g} 元、公告转股价 {term['conversion']:g} 元，未计转股操作成本。")
        add(convertible, "联瑞转债转股溢价", (bond[1] / parity - 1) * 100, "%", bond[2].date().isoformat(),
            f"转债{quote_label('sh118064', bond[2])} {bond[1]:g} 元。债底、剩余票息和信用风险另核。")
    assess(convertible, f"联瑞转债达到观察窗 {term['window']} 个交易日中 {term['qualifying']} 日的强赎条件，门槛 {term['threshold']:g} 元。公司公告将提前赎回权延后，承诺至 {term['no_call_to']} 均不行使。转股价随条款变动需复核。")

    reits = "c_reits"
    f = facts("reit")
    add(reits, "南方润泽数据REIT登记1000份对应的公告分派", 1000 * f["per_ten"] / 10, "元", docs["reit"]["date"],
        f"登记 {f['register']}，场内除息 {f['on_ex']}，计划场内付款 {f['on_pay']}、场外付款 {f['off_pay']}。实际到账须核持有人记录。")
    _, price, stamp = quotes["sz180901"]
    if stamp.date().isoformat() == f["register"] and quote_label("sz180901", stamp) == "收盘":
        add(reits, "本次单笔分派占登记日收盘比例", f["per_ten"] * 10 / price, "%", f["register"],
            f"每10份分派 {f['per_ten']:.4f} 元，登记日收盘 {price:g} 元。未年化，含除息影响。")
    historical = facts("reit_cash")
    add(reits, "华夏合肥高新产业园REIT历史公告每千份分派", 100 * historical["per_ten"], "元/千份",
        docs["reit_cash"]["date"], f"当次公告所列场内现金发放日为 {historical['on_pay']}，可对照持有人账户。")
    if "reits_h1" in docs:
        operations = facts("reits_h1")
        add(reits, "南方润泽数据REIT中报可供分配金额", operations["available"], "元", operations["period_end"],
            f"中报经营现金净流入 {operations['operations_cash']:,.2f} 元，购置项目等资本开支 {operations['capex']:,.2f} 元，A-18数据中心期末上架率 {operations['occupancy_pct']:g}%。可分配金额受预留、应收应付及其他调整影响。")
    assess(reits, "单笔分派有公告金额和资格日。产权型仍需租约及资本开支，经营权型还需特许期限、终值和逐期现金流才能算持有回报。")

    assess("private_funds_trust", "公开规则可校验披露义务。当前未取得对应份额净值、合同、审计报告和清算单，个人收益暂缺。另核得的资产管理信托新办法于2027年1月1日生效。")
    f = facts("ipo")
    add("ipo_toolbox", "圣晖转债网上最终每一配号的中签比例", 100 * f["assigned"] / f["valid"], "%",
        docs["ipo"]["date"], f"公众配售 {f['assigned']:,} 手，有效申购 {f['valid']:,} 手，每中一手缴款 {f['ticket']:,} 元。")
    if "ipo_stock" in docs:
        stock_ipo = facts("ipo_stock")
        lot = stock_ipo["valid_shares"] // stock_ipo["tickets"]
        add("ipo_toolbox", "猎奇智能股票网上最终单配号中签比例",
            100 * stock_ipo["issued_shares"] / stock_ipo["valid_shares"], "%", docs["ipo_stock"]["date"],
            f"回拨后网上发行 {stock_ipo['issued_shares']:,} 股，有效申购 {stock_ipo['valid_shares']:,} 股。")
        add("ipo_toolbox", "猎奇智能股票每中一签对应认购金额", lot * stock_ipo["issue_price"], "元/签",
            docs["ipo_stock"]["date"], f"每个配号对应 {lot} 股，发行价 {stock_ipo['issue_price']:g} 元。上市可成交价格尚待观察。")
    assess("ipo_toolbox", "转债和新股均可从当次发行公告复核中签率和缴款金额。盈利还取决于分配结果、上市卖价、缴款占用与费用。")

    trials = []
    for code, channel in (("000009", repo), ("000205", bonds), ("006662", funds), ("161125", "qdii_mrf"),
                          ("161129", "commodity_etfs")):
        trial = fund_test(code, histories[code])
        trials.append(trial)
        if code != "000009":
            h = histories[code][-1]
            add(channel, FUNDS[code] + "最新管理人单位净值", h["level"], "元/份", h["day"], "按管理人披露的估值日，历史总回报按其收益曲线复算。")
        lo, hi = trial["gain_interval"]
        add(channel, FUNDS[code] + "历史单步预测平均绝对误差", trial["mae"], trial["unit"],
            trial["end"], f"{trial['start']} 起逐次滚动共 {trial['n']} 次，基准“{trial['baseline']}”误差 {trial['baseline_mae']:.5f} {trial['unit']}。基准减模型的平均误差改善区间 {lo:+.5f} 至 {hi:+.5f}（校正五阶自相关的近似95%区间）。")
    checks = [dict(channel=r["id"], **c) for r in rows for c in r["checks"]]
    for row in rows:
        stale = [s["name"] for s in row["sources"] if s.get("carried")]
        if stale:
            row["assessment"] += " 本次抓取未取得更新，沿用上次成功记录，" + "、".join(stale) + "。"
    return {"as_of": day, "captured_at": packet["captured_at"], "rows": rows, "examples": checks,
            "sources": sources, "trials": trials, "forward": packet.get("forward", []), "limits": [
                "报价和净值逐项保留各自时刻。示例中采用的存款合同、缴费、税档或持仓数量需替换为个人实际条件。",
                "五条逐日基金序列来自现存产品的滚动一年样本。历史公布时刻、幸存者偏差、个人申赎费用和压力时期均限制外推。",
                "合同、清算与公告证据均保留原出处及摘要。需要成交单、账户结算或未公开现金流的产品继续列出缺口。"]}


def verify_disclosures(folder):
    docs = json.loads((folder / "disclosures.json").read_bytes())
    def check(item):
        key, s = item
        try:
            matches = sha256(download(s["url"])).hexdigest() == s["document_sha256"]
            return key, "原文摘要一致" if matches else "原文件已变化，请重核依据原句"
        except OSError as exc:
            return key, f"本次获取失败（{type(exc).__name__}）"
    with ThreadPoolExecutor(max_workers=8) as executor:
        return dict(executor.map(check, docs.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "check", "check-sources"))
    args = parser.parse_args()
    if args.action == "check-sources":
        audit = verify_disclosures(ROOT / DIR)
        for key, status in audit.items():
            print(f"{key}  {status}")
        if any(s != "原文摘要一致" for s in audit.values()):
            raise SystemExit(1)
        return
    report = capture(ROOT) if args.action == "capture" else load_verified(ROOT)
    print(f"{report['captured_at']}  核对 {len(report['rows'])} 项渠道/工具、{len(report['examples'])} 项实算、{len(report['sources'])} 个来源。")
    for t in report["trials"]:
        print(f"{t['code']}  {t['start']} 至 {t['end']}  n={t['n']}  平均绝对误差 {t['mae']:.5f}，基准 {t['baseline_mae']:.5f} {t['unit']}")


if __name__ == "__main__":
    main()
