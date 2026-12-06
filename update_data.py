#!/usr/bin/env python3
"""
從台灣彩券官方 API（失敗時今彩539再試奧索網）抓取開獎資料，維護 data/<game>.json。
只用標準函式庫，GitHub Actions 不需 pip install。

  python scripts/update_data.py              # 更新最近 2 個月
  python scripts/update_data.py --months 8   # 補抓最近 8 個月（首次建議）
  python scripts/update_data.py --only daily539
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

import lottery_core as core  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=2, help="往回抓幾個月（預設 2）")
    ap.add_argument("--only", help="只更新指定彩種，例如 daily539")
    args = ap.parse_args()

    ok_games, failed = 0, []
    for gid, cfg in core.GAMES.items():
        if args.only and gid != args.only:
            continue
        rows = core.load_rows(gid)
        before = len(rows)
        info = core.refresh_game(gid, rows, months=args.months)
        for e in info["errors"]:
            print(f"  ! {gid}: {e}", file=sys.stderr)
        if info["official_ok"] or info["added"]:
            core.save_rows(gid, rows)
            latest = max(rows) if rows else "-"
            print(f"[{gid}] {cfg['name']}: {before} → {len(rows)} 期（新增 {info['added']}、更正 {info['fixed']}），最新 {latest}")
            ok_games += 1
        else:
            failed.append(gid)
            print(f"[{gid}] {cfg['name']}: 抓取失敗，保留舊資料", file=sys.stderr)

    print(f"完成：成功 {ok_games} 個彩種，失敗 {len(failed)} 個 {failed}")
    sys.exit(0 if ok_games else 1)  # 全部失敗才回傳非 0，讓 Actions 亮紅燈


if __name__ == "__main__":
    main()
