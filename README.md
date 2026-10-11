# 台灣彩券大數據分析預測系統 V7.0

## 修正說明
- ✅ 直連台灣彩券**官方 API** (`api.taiwanlottery.com/TLCAPIWeB/Lottery`)
- ✅ 支援全部 8 種彩券自動更新
- ✅ 啟動時自動抓取最新開獎資料
- ✅ 每 30 分鐘自動背景刷新
- ✅ 7 大 AI 演算法 × Walk-Forward 回測

## 支援彩券
| 彩券 | 開獎 | 號碼 |
|------|------|------|
| 大樂透 | 週一/四 | 6+1/49 |
| 威力彩 | 週一/四 | 6/38 + 1/8 |
| 今彩539 | 每日 | 5/39 |
| 雙贏彩 | 週二/五 | 12/24 |
| 49樂合彩 | 週一/四 | 6/49 |
| 39樂合彩 | 每日 | 5/39 |
| 3星彩 | 每日 | 3位數 |
| 4星彩 | 每日 | 4位數 |

## 使用方法
1. 雙擊 `index.html` 用瀏覽器開啟（建議 Chrome/Edge）
2. 頁面載入後自動從官方 API 更新資料
3. 選擇彩種 → 點「⚡ 分析」→ 查看預測

## GitHub Pages 部署
```bash
git init && git add . && git commit -m "init"
git branch -M main
git remote add origin https://github.com/YOUR_NAME/lottery-ai.git
git push -u origin main
# GitHub Settings → Pages → Deploy from main branch
```

## ⚠️ 免責聲明
彩券為純隨機事件，AI 分析僅供學術娛樂，不保證中獎。
