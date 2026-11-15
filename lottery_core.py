"""
台灣彩券資料核心（只用 Python 標準函式庫）

資料來源優先順序（同一天有衝突時，高者覆蓋低者）：
  3. 官方 API  api.taiwanlottery.com   （伺服器端直連，無 CORS 問題）
  2. 奧索樂透網 lotto.auzonet.com      （僅今彩539）
  1. AI 網路搜尋（選用，需 ANTHROPIC_API_KEY；結果可能有誤，畫面會標示請核對）
"""
import datetime as dt
import html as htmlmod
import json
import os
import re
import time
import urllib.error
import urllib.request

API_BASE = os.environ.get("LOTTERY_API_BASE", "https://api.taiwanlottery.com/TLCAPIWeB/Lottery")
AUZO_BASE = os.environ.get("AUZONET_BASE", "https://lotto.auzonet.com")
ANTHROPIC_BASE = os.environ.get("ANTHROPIC_API_BASE", "https://api.anthropic.com")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
TZ = dt.timezone(dt.timedelta(hours=8))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
PRI = {"official": 3, "auzonet": 2, "ai": 1}

# kind=ball：drawNumberSize 為已排序號碼（bonus>0 時第 pick+1 個為特別號/第二區）
# kind=digit：drawNumberAppear 為開出順序的數字
GAMES = {
    "daily539":  dict(name="今彩539",  ep="Daily539Result",      key="daily539Res",       kind="ball",  pick=5,  pool=39, bonus=0,  daily=True),
    "lotto649":  dict(name="大樂透",   ep="Lotto649Result",      key="lotto649Res",       kind="ball",  pick=6,  pool=49, bonus=49, daily=False),
    "super638":  dict(name="威力彩",   ep="SuperLotto638Result", key="superLotto638Res",  kind="ball",  pick=6,  pool=38, bonus=8,  daily=False),
    "lotto1224": dict(name="雙贏彩",   ep="Lotto1224Result",     key="lotto1224Res",      kind="ball",  pick=12, pool=24, bonus=0,  daily=False),
    "lotto49m6": dict(name="49樂合彩", ep="49M6Result",          key="m649Res",           kind="ball",  pick=6,  pool=49, bonus=0,  daily=False),
    "lotto39m5": dict(name="39樂合彩", ep="39M5Result",          key="m539Res",           kind="ball",  pick=5,  pool=39, bonus=0,  daily=True),
    "lotto38m6": dict(name="38樂合彩", ep="38M6Result",          key="m638Res",           kind="ball",  pick=6,  pool=38, bonus=0,  daily=False),
    "lotto3d":   dict(name="3星彩",    ep="3DHistoryResult",     key="lotto3DHistoryRes", kind="digit", digits=3, daily=True),
    "lotto4d":   dict(name="4星彩",    ep="4DHistoryResult",     key="lotto4DHistoryRes", kind="digit", digits=4, daily=True),
}


# ───────────── 時間 ─────────────
def today_tw():
    fake = os.environ.get("FAKE_TODAY")  # 僅供測試
    return dt.date.fromisoformat(fake) if fake else dt.datetime.now(TZ).date()


def now_tw():
    return dt.datetime.now(TZ)


def in_draw_window():
    n = now_tw()
    return 20 * 60 <= n.hour * 60 + n.minute <= 23 * 60 + 30


def months_back(n):
    t = today_tw()
    y, m, out = t.year, t.month, []
    for _ in range(n):
        out.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def gap_days(rows):
    """最新一期距今天幾天；無資料回傳 None。rows 為 {y: row}。"""
    if not rows:
        return None
    return (today_tw() - dt.date.fromisoformat(max(rows))).days


def expected_daily():
    """週一至週六開獎的彩種，『現在理應已公布』的最新開獎日：晚上 9 點前算前一天，週日不開獎。"""
    d = today_tw()
    hhmm = int(os.environ.get("FAKE_HHMM", "1200")) if os.environ.get("FAKE_TODAY") else now_tw().hour * 100 + now_tw().minute
    if hhmm < 2100:
        d -= dt.timedelta(days=1)
    while d.weekday() == 6:  # Sunday
        d -= dt.timedelta(days=1)
    return d


def is_stale(gid, rows, extra=0):
    if not rows:
        return True
    latest = dt.date.fromisoformat(max(rows))
    if GAMES[gid]["daily"]:
        return latest < expected_daily() - dt.timedelta(days=extra)
    return (today_tw() - latest).days >= 4 + extra


# ───────────── HTTP ─────────────
def http_get(url, timeout=20, tries=2, headers=None):
    hdr = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-TW,zh;q=0.9"}
    hdr.update(headers or {})
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            last = e
            if i < tries - 1:
                time.sleep(1.5)
    raise RuntimeError(f"{url.split('?')[0]} → {last}")


# ───────────── 官方 API ─────────────
def fetch_official_month(gid, year, month):
    cfg = GAMES[gid]
    url = f"{API_BASE}/{cfg['ep']}?period&month={year}-{month:02d}&pageSize=31"
    j = json.loads(http_get(url, headers={"Accept": "application/json"}))
    return (j.get("content") or {}).get(cfg["key"]) or []


def normalize_official(cfg, item):
    m = re.search(r"(\d{4})[-/](\d{2})[-/](\d{2})", str(item.get("lotteryDate", "")))
    if not m:
        return None
    row = {"y": f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "p": str(item.get("period", "")), "s": "official"}
    if cfg["kind"] == "digit":
        a = item.get("drawNumberAppear")
        s = re.sub(r"\D", "", "".join(str(x) for x in a) if isinstance(a, list) else str(a if a is not None else ""))
        if len(s) != cfg["digits"]:
            return None
        row["n"] = s
        return row
    arr = [int(x) for x in (item.get("drawNumberSize") or []) if str(x).lstrip("-").isdigit()]
    k = cfg["pick"]
    if len(arr) < k:
        return None
    main = arr[:k]
    if any(x < 1 or x > cfg["pool"] for x in main):
        return None
    row["n"] = sorted(main)
    if cfg["bonus"] and len(arr) > k and 1 <= arr[k] <= cfg["bonus"]:
        row["b"] = arr[k]
    return row


# ───────────── 奧索樂透網（今彩539）─────────────
def html_to_text(h):
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", htmlmod.unescape(h).replace("\u00a0", " "))


def parse_auzonet539(html_text):
    text = html_to_text(html_text)
    rows = []
    for m in re.finditer(r"(\d{9})\s*(\d{4})-(\d{2})-(\d{2})(.{0,60}?)大小順序[：:]\s*([\d\s]+?)\s*落球順序", text):
        raw = m.group(6).strip()
        nums = [int(x) for x in (raw.split() if " " in raw else re.findall(r"\d{2}", raw))]
        if len(nums) == 5 and all(1 <= x <= 39 for x in nums):
            rows.append({"y": f"{m.group(2)}-{m.group(3)}-{m.group(4)}", "p": m.group(1),
                         "n": sorted(nums), "s": "auzonet"})
    return rows


def fetch_auzonet539(months=2):
    rows, ok, last = [], False, ""
    for (y, m) in months_back(months):
        try:
            rows += parse_auzonet539(http_get(f"{AUZO_BASE}/daily539/list_{y}_{m}.html"))
            ok = True
        except Exception as e:  # noqa: BLE001
            last = str(e)
    if not ok:
        raise RuntimeError(last or "auzonet 無回應")
    return rows


# ───────────── AI 網路搜尋（選用）─────────────
def valid_row(gid, r):
    cfg = GAMES[gid]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("y", ""))):
        return False
    try:
        if dt.date.fromisoformat(r["y"]) > today_tw():
            return False
    except ValueError:
        return False
    n = r.get("n")
    if cfg["kind"] == "digit":
        return isinstance(n, str) and len(n) == cfg["digits"] and n.isdigit()
    return (isinstance(n, list) and len(n) == cfg["pick"] and len(set(n)) == len(n)
            and all(isinstance(x, int) and 1 <= x <= cfg["pool"] for x in n))


def ai_search(gid, api_key, count=6):
    cfg = GAMES[gid]
    today = today_tw().isoformat()
    if cfg["kind"] == "digit":
        shape = f'{{"y":"YYYY-MM-DD","n":"{"0" * cfg["digits"]}"}}'
        rule = f'n 為 {cfg["digits"]} 位數字字串（含前導零）'
    else:
        shape = '{"y":"YYYY-MM-DD","n":[由小到大的號碼]' + (',"b":特別號/第二區' if cfg["bonus"] else "") + "}"
        rule = f'n 為 {cfg["pick"]} 個不重複整數，範圍 1-{cfg["pool"]}'
    prompt = (f"今天是 {today}。請用網路搜尋台灣彩券「{cfg['name']}」最近 {count} 期的開獎號碼，"
              f"優先採信台灣彩券官方或大型新聞網站。只回傳 JSON，不要任何其他文字：\n"
              f'{{"draws":[{shape}]}}\n{rule}。不確定的期數請省略，不要猜。')
    body = json.dumps({
        "model": ANTHROPIC_MODEL, "max_tokens": 1500,
        "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(f"{ANTHROPIC_BASE}/v1/messages", data=body, method="POST", headers={
        "content-type": "application/json", "x-api-key": api_key, "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=90) as r:
        resp = json.loads(r.read().decode("utf-8"))
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{[\s\S]*\"draws\"[\s\S]*\}", text)
    if not m:
        raise RuntimeError("AI 回應中找不到 JSON")
    out = []
    for d in json.loads(m.group(0)).get("draws", []):
        row = {"y": d.get("y"), "p": "", "n": d.get("n"), "s": "ai"}
        if isinstance(row["n"], list):
            row["n"] = sorted(row["n"])
        if d.get("b"):
            row["b"] = d["b"]
        if valid_row(gid, row):
            out.append(row)
    return out


# ───────────── 合併 / 存取 ─────────────
def merge(rows_by_y, new_rows, src):
    """高優先來源可覆蓋低優先來源。回傳 (新增數, 更正數)。"""
    added = fixed = 0
    for r in new_rows:
        r = dict(r, s=src)
        old = rows_by_y.get(r["y"])
        if old is None:
            rows_by_y[r["y"]] = r
            added += 1
            continue
        if PRI[src] >= PRI.get(old.get("s", "auzonet"), 2):
            if old.get("n") != r["n"] or old.get("b") != r.get("b"):
                fixed += 1
            keep_p = old.get("p") if not r.get("p") else r["p"]
            rows_by_y[r["y"]] = dict(r, p=keep_p or "")
    return added, fixed


def load_rows(gid):
    try:
        with open(os.path.join(DATA_DIR, f"{gid}.json"), encoding="utf-8") as f:
            return {r["y"]: r for r in json.load(f).get("rows", []) if r.get("y")}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_rows(gid, rows_by_y):
    os.makedirs(DATA_DIR, exist_ok=True)
    rows = sorted(rows_by_y.values(), key=lambda r: r["y"], reverse=True)
    doc = {"game": gid, "name": GAMES[gid]["name"], "updated": now_tw().isoformat(timespec="seconds"),
           "latest": rows[0]["y"] if rows else None, "rows": rows}
    path = os.path.join(DATA_DIR, f"{gid}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def latest_source(rows_by_y):
    return rows_by_y[max(rows_by_y)].get("s", "auzonet") if rows_by_y else None


def refresh_game(gid, rows_by_y, months=2, ai_key=None, ai_ok=False):
    """依序嘗試各來源，直接修改 rows_by_y。回傳 info。"""
    cfg = GAMES[gid]
    info = {"errors": [], "added": 0, "fixed": 0, "official_ok": False}

    # ① 官方 API
    got = False
    for (y, m) in months_back(months):
        try:
            items = fetch_official_month(gid, y, m)
            rows = [r for r in (normalize_official(cfg, it) for it in items) if r]
            a, f = merge(rows_by_y, rows, "official")
            info["added"] += a
            info["fixed"] += f
            got = True
        except Exception as e:  # noqa: BLE001
            info["errors"].append(f"官方API {y}-{m:02d}：{e}")
    info["official_ok"] = got
    if got:  # 官方有回應就只保留最後一個錯誤摘要，避免整月失敗洗版
        info["errors"] = info["errors"][-1:] if len(info["errors"]) == months else []

    # ② 奧索網（今彩539）
    if gid == "daily539" and is_stale(gid, rows_by_y):
        try:
            a, f = merge(rows_by_y, fetch_auzonet539(months), "auzonet")
            info["added"] += a
            info["fixed"] += f
        except Exception as e:  # noqa: BLE001
            info["errors"].append(f"奧索網：{e}")

    # ③ AI 網搜（選用，且僅在仍落後時）
    if ai_key and ai_ok and is_stale(gid, rows_by_y):
        try:
            a, f = merge(rows_by_y, ai_search(gid, ai_key), "ai")
            info["added"] += a
            info["fixed"] += f
            info["ai_used"] = True
        except Exception as e:  # noqa: BLE001
            info["errors"].append(f"AI網搜：{e}")

    info["source"] = latest_source(rows_by_y)
    info["stale"] = is_stale(gid, rows_by_y)
    return info
