#!/usr/bin/env python3
"""連線診斷：不用開網頁，直接檢查這台電腦能不能抓到台彩官方 API。
   Windows 雙擊 check.bat；或 python check_api.py。把輸出貼給我即可定位問題。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass
import lottery_core as core  # noqa: E402

print("=" * 60)
print(" 台灣彩券 連線診斷")
print("=" * 60)
res = core.diagnose()
for r in res:
    ms = f" ({r['ms']} ms)" if r.get("ms") is not None else ""
    print(f"{'✅' if r['ok'] else '❌'} {r['name']}{ms}\n     {r['detail']}")
print("-" * 60)
off = [r for r in res if r["name"].startswith("官方API")]
auz = [r for r in res if r["name"].startswith("奧索網")]
if off and all(r["ok"] for r in off):
    print("結論：這台電腦可以抓到官方 API，直接執行 server.py 即可。")
elif auz and any(r["ok"] for r in auz):
    print("結論：官方 API 連不上，但奧索網可以。server.py 會自動改用奧索網取得最新開獎（今彩539、大樂透、威力彩、3星、4星）。")
elif any("憑證" in r["detail"] for r in res):
    print("結論：SSL 憑證驗證失敗。Mac 請執行 Python 資料夾內的 Install Certificates.command；\n"
          "      或暫時用 INSECURE_SSL=1（Windows：set INSECURE_SSL=1 && python server.py）。")
elif any("DNS" in r["name"] and not r["ok"] for r in res):
    print("結論：網路／DNS 有問題，連不到主機。請確認網路、VPN、公司防火牆或代理設定。")
elif any("逾時" in r["detail"] for r in res):
    print("結論：連線逾時。可能是防火牆、VPN 或對方限制；換網路（例如手機熱點）再試一次。")
else:
    print("結論：官方 API 與奧索網都回傳異常，請把以上完整輸出貼給我。")
