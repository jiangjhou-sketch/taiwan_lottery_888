#!/usr/bin/env python3
"""
台灣彩券 AI — 一鍵伺服器（只用 Python 標準函式庫）

    python server.py          → 自動開啟 http://localhost:8000

為什麼需要它：瀏覽器無法直接讀取台彩 / 奧索網（CORS 限制）。
由本伺服器在後端抓資料，網頁只跟自己的伺服器要資料，就能「打開即最新」。

  /                  網頁
  /api/latest?game=daily539|all   取得資料（過期會先即時抓取再回傳）
  /api/refresh?game=daily539|all  強制重新抓取
  /api/status        各彩種最後檢查時間、來源、錯誤（除錯用）

選用環境變數：
  PORT               監聽埠（雲端平台會自動設定；本機預設 8000）
  ANTHROPIC_API_KEY  設定後，當官方 API 與奧索網都抓不到時，才用 AI 網路搜尋當最後備援
                     （AI 結果可能有誤，畫面會標示「請自行核對」，並會被官方資料覆蓋）
"""
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass
import lottery_core as core  # noqa: E402

CLOUD = "PORT" in os.environ
PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("HOST", "0.0.0.0" if CLOUD else "127.0.0.1")
AI_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()


def log(msg):
    print(f"[{core.now_tw().strftime('%H:%M:%S')}] {msg}", flush=True)


class Store:
    def __init__(self, gid):
        self.gid = gid
        self.rows = core.load_rows(gid)
        self.lock = threading.Lock()
        self.checked = 0.0
        self.info = {}
        self.ai_last = 0.0


STORES = {gid: Store(gid) for gid in core.GAMES}


def ttl():
    return 60 if core.in_draw_window() else 300


def refresh(gid, force=False, wait=60):
    st = STORES[gid]
    fresh = lambda: st.rows and time.time() - st.checked < ttl()  # noqa: E731
    if not force and fresh():
        return
    if not st.lock.acquire(timeout=wait):
        return
    try:
        if not force and fresh():  # 等鎖期間別的執行緒已更新
            return
        months = 8 if len(st.rows) < 20 else 2
        ai_ok = bool(AI_KEY) and time.time() - st.ai_last > 3600  # 每彩種最多每小時一次
        before = max(st.rows) if st.rows else None
        info = core.refresh_game(gid, st.rows, months=months, ai_key=AI_KEY or None, ai_ok=ai_ok)
        if info.get("ai_used") or any("AI網搜" in e for e in info["errors"]):
            st.ai_last = time.time()
        st.checked, st.info = time.time(), info
        if info["added"] or info["fixed"] or not os.path.exists(os.path.join(core.DATA_DIR, f"{gid}.json")):
            core.save_rows(gid, st.rows)
        after = max(st.rows) if st.rows else None
        tag = "🆕 " if after and after != before else ""
        log(f"{tag}{core.GAMES[gid]['name']}: 最新 {after}（+{info['added']} 更正 {info['fixed']}，來源 {info.get('source')}）"
            + (f" ⚠ {info['errors'][0]}" if info["errors"] else ""))
    finally:
        st.lock.release()


def refresh_many(gids, force=False):
    ts = [threading.Thread(target=refresh, args=(g, force), daemon=True) for g in gids]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=120)


def payload(gid):
    st = STORES[gid]
    rows = sorted(list(st.rows.values()), key=lambda r: r["y"], reverse=True)[:400]
    return {
        "game": gid, "name": core.GAMES[gid]["name"], "rows": rows,
        "latest": rows[0]["y"] if rows else None,
        "today": core.today_tw().isoformat(),
        "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(st.checked)) if st.checked else None,
        "source": core.latest_source(st.rows),
        "stale": core.is_stale(gid, st.rows),
        "errors": st.info.get("errors", []),
        "aiEnabled": bool(AI_KEY),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "LotteryAI/8"

    def log_message(self, *a):  # 靜音預設存取紀錄
        pass

    def _send(self, code, body, ctype, extra=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain", {"Access-Control-Allow-Methods": "GET, OPTIONS",
                                            "Access-Control-Allow-Headers": "*",
                                            "Access-Control-Allow-Private-Network": "true"})

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path
        try:
            if p in ("/", "/index.html"):
                with open(os.path.join(ROOT, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
            if p == "/healthz":
                return self._send(200, "ok", "text/plain")
            if p in ("/api/latest", "/api/refresh"):
                game = (q.get("game") or ["all"])[0]
                force = p == "/api/refresh"
                gids = list(core.GAMES) if game == "all" else [game]
                if any(g not in core.GAMES for g in gids):
                    return self._json({"error": "unknown game"}, 404)
                refresh_many(gids, force=force) if len(gids) > 1 else refresh(gids[0], force=force)
                return self._json(payload(gids[0]) if game != "all" else {g: payload(g) for g in gids})
            if p == "/api/status":
                return self._json({
                    "today": core.today_tw().isoformat(), "inDrawWindow": core.in_draw_window(),
                    "aiEnabled": bool(AI_KEY), "apiBase": core.API_BASE,
                    "games": {g: {"latest": max(s.rows) if s.rows else None, "rows": len(s.rows),
                                  "gapDays": core.gap_days(s.rows), "source": core.latest_source(s.rows),
                                  "lastChecked": s.checked and time.strftime("%H:%M:%S", time.localtime(s.checked)),
                                  "errors": s.info.get("errors", [])} for g, s in STORES.items()}})
            if p.startswith("/data/") and p.endswith(".json") and "/" not in p[6:] and ".." not in p:
                fp = os.path.join(core.DATA_DIR, p[6:])
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        return self._send(200, f.read(), "application/json; charset=utf-8", {"Cache-Control": "no-store"})
            self._send(404, "not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            log(f"請求錯誤 {p}: {e}")
            try:
                self._json({"error": str(e)}, 500)
            except Exception:  # noqa: BLE001
                pass


def warm():
    refresh_many(list(core.GAMES), force=True)  # 啟動即抓一次（空資料會自動補抓 8 個月）


def loop():
    while True:
        time.sleep(15)
        for gid, st in STORES.items():
            if time.time() - st.checked >= ttl():
                try:
                    refresh(gid, wait=1)
                except Exception as e:  # noqa: BLE001
                    log(f"背景更新失敗 {gid}: {e}")


def main():
    srv, port = None, PORT
    for i in range(1 if CLOUD else 10):
        try:
            srv = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError:
            port += 1
    if srv is None:
        sys.exit(f"無法監聽埠 {PORT}，請設定環境變數 PORT")
    url = f"http://localhost:{port}/"
    print("=" * 56)
    print(f" 台灣彩券 AI 已啟動：{url}")
    print(f" 今天（台灣）：{core.today_tw()}　AI 網搜備援：{'已啟用' if AI_KEY else '未啟用（設定 ANTHROPIC_API_KEY 才會用）'}")
    print(" 關閉請按 Ctrl+C。除錯頁：/api/status")
    print("=" * 56, flush=True)
    threading.Thread(target=warm, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    if not CLOUD and not os.environ.get("NO_BROWSER"):
        threading.Timer(1.0, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已關閉")


if __name__ == "__main__":
    main()
