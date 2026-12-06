"""
台灣彩券資料核心（只用 Python 標準函式庫）

資料來源優先順序（同一天有衝突時，高者覆蓋低者）：
  3. 官方 API  api.taiwanlottery.com   （伺服器端直連，無 CORS 問題）
  2. 奧索樂透網 lotto.auzonet.com      （今彩539／大樂透／威力彩／3星彩／4星彩；樂合彩沿用對應彩種號碼）
  1. AI 網路搜尋（選用，需 ANTHROPIC_API_KEY；結果可能有誤，畫面會標示請自行核對）
"""
import datetime as dt
import html as htmlmod
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = os.environ.get("LOTTERY_API_BASE", "https://api.taiwanlottery.com/TLCAPIWeB/Lottery")
AUZO_BASE = os.environ.get("AUZONET_BASE", "https://lotto.auzonet.com")
ANTHROPIC_BASE = os.environ.get("ANTHROPIC_API_BASE", "https://api.anthropic.com")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
TZ = dt.timezone(dt.timedelta(hours=8))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
PRI = {"official": 3, "auzonet": 2, "ai": 1}

# kind=ball ：drawNumberSize 為已排序號碼（bonus>0 時第 pick+1 個為特別號／第二區）
# kind=digit：drawNumberAppear 為開出順序的數字
# days：開獎星期（週一=0）。38樂合彩、雙贏彩已不在官方開獎時程（資料止於 2023-12），故不收錄。
GAMES = {
    "daily539":  dict(name="今彩539",  eps=["Daily539Result"],              key="daily539Res",      kind="ball",  pick=5, pool=39, bonus=0,  days=[0, 1, 2, 3, 4, 5]),
    "lotto649":  dict(name="大樂透",   eps=["Lotto649Result"],              key="lotto649Res",      kind="ball",  pick=6, pool=49, bonus=49, days=[1, 4]),
    "super638":  dict(name="威力彩",   eps=["SuperLotto638Result"],         key="superLotto638Res", kind="ball",  pick=6, pool=38, bonus=8,  days=[0, 3]),
    "lotto49m6": dict(name="49樂合彩", eps=["49M6Result"],                  key="m649Res",          kind="ball",  pick=6, pool=49, bonus=0,  days=[1, 4]),
    "lotto39m5": dict(name="39樂合彩", eps=["39M5Result"],                  key="m539Res",          kind="ball",  pick=5, pool=39, bonus=0,  days=[0, 1, 2, 3, 4, 5]),
    "lotto3d":   dict(name="3星彩",    eps=["3DResult", "3DHistoryResult"], key="lotto3DRes",       kind="digit", digits=3, days=[0, 1, 2, 3, 4, 5]),
    "lotto4d":   dict(name="4星彩",    eps=["4DResult", "4DHistoryResult"], key="lotto4DRes",       kind="digit", digits=4, days=[0, 1, 2, 3, 4, 5]),
}
PUBLISH_HHMM = 2145  # 官方每晚 21:30 公布號碼；21:45 之後才視為「理應已公布」

AUZO_BALL = {"daily539": "daily539", "lotto649": "biglotto", "super638": "power"}
AUZO_DIGIT = {"lotto3d": "three-star", "lotto4d": "four-star"}
DERIVED_FROM = {"lotto39m5": "daily539", "lotto49m6": "lotto649"}  # 39樂合彩=今彩539 號碼；49樂合彩=大樂透主號（不含特別號）
OFFICIAL_HEADERS = {"Accept": "application/json, text/plain, */*",
                    "Origin": "https://www.taiwanlottery.com", "Referer": "https://www.taiwanlottery.com/"}


# ───────────── 時間 ─────────────
def today_tw():
    fake = os.environ.get("FAKE_TODAY")  # 僅供測試
    return dt.date.fromisoformat(fake) if fake else dt.datetime.now(TZ).date()


def now_tw():
    return dt.datetime.now(TZ)


def in_draw_window():
    n = now_tw()
    return 20 * 60 + 30 <= n.hour * 60 + n.minute <= 23 * 60 + 30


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
    return None if not rows else (today_tw() - dt.date.fromisoformat(max(rows))).days


def expected_draw(gid):
    """依開獎星期與 21:45 公布時間，推算『現在理應已公布』的最新開獎日。"""
    d = today_tw()
    if os.environ.get("FAKE_TODAY"):
        hhmm = int(os.environ.get("FAKE_HHMM", "1200"))
    else:
        n = now_tw()
        hhmm = n.hour * 100 + n.minute
    if hhmm < PUBLISH_HHMM:
        d -= dt.timedelta(days=1)
    for _ in range(8):
        if d.weekday() in GAMES[gid]["days"]:
            return d
        d -= dt.timedelta(days=1)
    return d


def is_stale(gid, rows, extra=0):
    if not rows:
        return True
    return dt.date.fromisoformat(max(rows)) < expected_draw(gid) - dt.timedelta(days=extra)


# ───────────── HTTP ─────────────
def _ssl_ctx():
    if os.environ.get("INSECURE_SSL") == "1":  # 憑證驗證一直失敗時的最後手段（Mac 請先試 Install Certificates.command）
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return None


def explain(e):
    """把例外轉成人看得懂、可據以排除的訊息。"""
    if isinstance(e, urllib.error.HTTPError):
        body = ""
        try:
            body = e.read(160).decode("utf-8", errors="replace").replace("\n", " ")
        except Exception:  # noqa: BLE001
            pass
        return f"HTTP {e.code} {e.reason} {body}".strip()
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(e):
        return "SSL 憑證驗證失敗（Mac：執行 Python 資料夾內的 Install Certificates.command；或設定 INSECURE_SSL=1）"
    if isinstance(reason, socket.gaierror):
        return f"DNS 解析失敗，無法連到主機（{reason}）"
    if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in str(e):
        return "連線逾時（網路／防火牆／代理設定？）"
    return f"{type(e).__name__}: {reason}"


def http_get(url, timeout=20, tries=2, headers=None):
    hdr = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-TW,zh;q=0.9"}
    hdr.update(headers or {})
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            last = e
            if i < tries - 1:
                time.sleep(1.5)
    raise RuntimeError(f"{url.split('?')[0]} → {explain(last)}")


# ───────────── 官方 API ─────────────
def extract_items(content, key):
    """取出開獎清單。優先用已知欄位名；欄位名變動時，退而取第一個含 lotteryDate 的清單。"""
    if isinstance(content.get(key), list):
        return content[key]
    for v in content.values():
        if isinstance(v, list) and v and isinstance(v[0], dict) and "lotteryDate" in v[0]:
            return v
    return []


def fetch_official_month(gid, year, month):
    cfg = GAMES[gid]
    last = None
    for ep in cfg["eps"]:
        url = f"{API_BASE}/{ep}?period&month={year}-{month:02d}&pageSize=31"
        try:
            j = json.loads(http_get(url, headers=OFFICIAL_HEADERS))
            return extract_items(j.get("content") or {}, cfg["key"])
        except Exception as e:  # noqa: BLE001
            last = e
    raise last


def normalize_official(cfg, item):
    m = re.search(r"(\d{4})[-/](\d{2})[-/](\d{2})", str(item.get("lotteryDate", "")))
    if not m:
        return None
    row = {"y": f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "p": str(item.get("period", "")), "s": "official"}
    if cfg["kind"] == "digit":
        for fld in ("drawNumberAppear", "drawNumberSize"):
            a = item.get(fld)
            s = re.sub(r"\D", "", "".join(str(x) for x in a) if isinstance(a, list) else str(a if a is not None else ""))
            if len(s) == cfg["digits"]:
                row["n"] = s
                return row
        return None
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


# ───────────── 奧索樂透網 ─────────────
# 版面（2026-11 實際頁面）：
#   今彩539    「115000288 2026-11-28 (星期六) 大小順序： 04 12 17 28 34 落球順序： …」
#   大樂透/威力彩「115000109 2026-11-27 落球順序： … 大小順序： 11 20 27 32 37 47 30 $94,933,150」
#               （大小順序之後的下一個數字是特別號／第二區）
#   3星/4星    整年表格「115000253 | 7 6 1 | 2026-10-19 (星期一)」
def html_to_text(h):
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", htmlmod.unescape(h).replace("\u00a0", " "))


def parse_auzonet_ball(html_text, gid):
    cfg = GAMES[gid]
    text = html_to_text(html_text)
    heads = list(re.finditer(r"(\d{9})\s+(\d{4})-(\d{2})-(\d{2})", text))
    rows = []
    for i, m in enumerate(heads):
        blk = text[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        k = blk.find("大小順序")
        if k < 0:
            continue
        nums = []
        for tok in re.sub(r"^[：:\s]+", "", blk[k + 4:]).split():
            if re.fullmatch(r"\d{1,2}", tok):
                nums.append(int(tok))
            else:
                break
        if len(nums) < cfg["pick"]:
            continue
        main = nums[:cfg["pick"]]
        if len(set(main)) != cfg["pick"] or any(x < 1 or x > cfg["pool"] for x in main):
            continue
        row = {"y": f"{m.group(2)}-{m.group(3)}-{m.group(4)}", "p": m.group(1), "n": sorted(main), "s": "auzonet"}
        if cfg["bonus"] and len(nums) > cfg["pick"] and 1 <= nums[cfg["pick"]] <= cfg["bonus"]:
            row["b"] = nums[cfg["pick"]]
        rows.append(row)
    return rows


def parse_auzonet539(html_text):  # 向下相容
    return parse_auzonet_ball(html_text, "daily539")


def parse_auzonet_digits(html_text, gid):
    d = GAMES[gid]["digits"]
    text = html_to_text(html_text)
    pat = re.compile(r"(\d{9})\s+" + r"\s+".join([r"(\d)"] * d) + r"\s+(\d{4})-(\d{2})-(\d{2})")
    rows = []
    for m in pat.finditer(text):
        g = m.groups()
        rows.append({"y": f"{g[d + 1]}-{g[d + 2]}-{g[d + 3]}", "p": g[0], "n": "".join(g[1:d + 1]), "s": "auzonet"})
    return rows


def fetch_auzonet(gid, months=2):
    """回傳列表；失敗丟例外。球類依月份頁、數字型依年度頁。"""
    rows, ok, last = [], False, ""
    if gid in AUZO_BALL:
        for (y, m) in months_back(months):
            try:
                rows += parse_auzonet_ball(http_get(f"{AUZO_BASE}/{AUZO_BALL[gid]}/list_{y}_{m}.html"), gid)
                ok = True
            except Exception as e:  # noqa: BLE001
                last = str(e)
    elif gid in AUZO_DIGIT:
        for y in sorted({y for (y, _m) in months_back(months)}, reverse=True):
            try:
                rows += parse_auzonet_digits(http_get(f"{AUZO_BASE}/lotto_historylist_{AUZO_DIGIT[gid]}_{y}.html"), gid)
                ok = True
            except Exception as e:  # noqa: BLE001
                last = str(e)
    else:
        raise RuntimeError("奧索網不支援此彩種")
    if not ok:
        raise RuntimeError(last or "奧索網無回應")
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
    with urllib.request.urlopen(req, timeout=90, context=_ssl_ctx()) as r:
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


def refresh_game(gid, rows_by_y, months=2, ai_key=None, ai_ok=False, sibling_rows=None):
    """依序嘗試各來源，直接修改 rows_by_y。回傳 info。sibling_rows：樂合彩所對應彩種的 {y: row}。"""
    cfg = GAMES[gid]
    info = {"errors": [], "added": 0, "fixed": 0, "official_ok": False}

    # ① 官方 API
    got, errs = False, []
    for (y, m) in months_back(months):
        try:
            items = fetch_official_month(gid, y, m)
            rows = [r for r in (normalize_official(cfg, it) for it in items) if r]
            a, f = merge(rows_by_y, rows, "official")
            info["added"] += a
            info["fixed"] += f
            got = True
        except Exception as e:  # noqa: BLE001
            errs.append(f"官方API {y}-{m:02d}：{e}")
    info["official_ok"] = got
    info["errors"] += errs[-1:] if (not got or len(errs) == months) else []

    # ② 奧索網（官方抓不到、或資料仍落後時）
    if (gid in AUZO_BALL or gid in AUZO_DIGIT) and is_stale(gid, rows_by_y):
        try:
            a, f = merge(rows_by_y, fetch_auzonet(gid, months), "auzonet")
            info["added"] += a
            info["fixed"] += f
        except Exception as e:  # noqa: BLE001
            info["errors"].append(f"奧索網：{e}")

    # ②b 樂合彩：仍落後時沿用所對應彩種的號碼（39樂合彩=今彩539；49樂合彩=大樂透主號）
    if gid in DERIVED_FROM and sibling_rows and is_stale(gid, rows_by_y):
        derived = []
        for r in sibling_rows.values():
            if isinstance(r.get("n"), list) and len(r["n"]) >= cfg["pick"]:
                derived.append({"y": r["y"], "p": r.get("p", ""), "n": sorted(r["n"][:cfg["pick"]])})
        a, f = merge(rows_by_y, derived, "auzonet")
        info["added"] += a
        info["fixed"] += f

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


# ───────────── 連線診斷 ─────────────
def diagnose():
    """逐項測試並回傳 [{name, ok, ms, detail}]。給 check_api.py 與 /api/diag 使用。"""
    import platform
    out = []

    def add(name, ok, detail, t0=None):
        out.append({"name": name, "ok": ok, "detail": detail, "ms": int((time.time() - t0) * 1000) if t0 else None})

    add("環境", True, f"Python {platform.python_version()}｜{platform.system()}｜台灣日期 {today_tw()}｜{ssl.OPENSSL_VERSION}")
    for base in (API_BASE, AUZO_BASE):
        host = urllib.parse.urlparse(base).hostname
        t0 = time.time()
        try:
            add(f"DNS {host}", True, socket.gethostbyname(host), t0)
        except Exception as e:  # noqa: BLE001
            add(f"DNS {host}", False, explain(e), t0)

    y, m = months_back(1)[0]
    for gid in ("daily539", "lotto649", "lotto3d"):
        cfg = GAMES[gid]
        for ep in cfg["eps"]:
            url = f"{API_BASE}/{ep}?period&month={y}-{m:02d}&pageSize=31"
            t0 = time.time()
            try:
                body = http_get(url, timeout=20, tries=1, headers=OFFICIAL_HEADERS)
                j = json.loads(body)
                items = extract_items(j.get("content") or {}, cfg["key"])
                rows = [r for r in (normalize_official(cfg, it) for it in items) if r]
                detail = f"HTTP 200，{len(items)} 筆、可解析 {len(rows)} 筆" + (f"，最新 {max(r['y'] for r in rows)}" if rows else "")
                if items and not rows:
                    detail += f"｜無法解析，原始欄位：{sorted(items[0].keys())}"
                elif not items:
                    detail += f"｜清單為空，回應開頭：{body[:160]}"
                add(f"官方API {cfg['name']} ({ep})", bool(rows) or not items, detail, t0)
                if rows or not items:
                    break
            except Exception as e:  # noqa: BLE001
                add(f"官方API {cfg['name']} ({ep})", False, str(e), t0)

    for gid in ("daily539", "lotto649"):
        t0 = time.time()
        try:
            rows = parse_auzonet_ball(http_get(f"{AUZO_BASE}/{AUZO_BALL[gid]}/list_{y}_{m}.html", timeout=20, tries=1), gid)
            add(f"奧索網 {GAMES[gid]['name']}", bool(rows), f"可解析 {len(rows)} 筆" + (f"，最新 {max(r['y'] for r in rows)}" if rows else ""), t0)
        except Exception as e:  # noqa: BLE001
            add(f"奧索網 {GAMES[gid]['name']}", False, str(e), t0)
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    add("AI 網搜備援", bool(key), "已設定 ANTHROPIC_API_KEY" if key else "未設定（選用）")
    return out
