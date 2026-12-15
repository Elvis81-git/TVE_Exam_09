# 統測歷屆試題練習系統（全類別自動更新版）

這是 `Elvis81-git/TVE_Exam_09` 的升級套件：共同科目（國文、英文、數學 A/B/C）＋
01～20 類專業科目（一）、（二），共每年 45 份試卷，保留近四學年度。
題目與標準答案每年自動從官方網站抓取、解析、驗證後更新，不需要有人手動改網頁。

官方來源：`https://web1.tcte.edu.tw/EXAM/{學年度}_4y/`
（程式會解析該頁的 `downloader.php?obj=...` 連結，不靠猜檔名。）

## 怎麼套用到 GitHub 專案

1. 把本資料夾內容複製到專案根目錄，覆蓋 `index.html`、`app.js`、`style.css`，
   並新增 `data/`、`tools/`、`tests/`、`reports/`、`requirements.txt`、
   `.github/workflows/update-exams.yml`。
2. 舊的 `exams.js`、`questions_data.json` 可以刪除（新版改讀 `data/manifest.json`
   ＋ `data/exams/*.json`，學生選哪份試卷才載入哪份，不會一次下載全部題庫）。
   `Code.gs` 不用改，`app.js` 裡原本的 `GAS_URL` 已原樣保留，登入、成績與錯題
   同步到 Google 試算表的行為不變。
3. Commit 並 push 到 GitHub。
4. 到專案 **Settings → Actions → General**，確認 Actions 已啟用，且
   **Workflow permissions** 選「Read and write permissions」
   （自動更新需要把新題庫 commit 回專案）。
5. 到 **Settings → Pages**，確認來源是 main 分支根目錄（和現在一樣即可）。
6. 到 **Actions** 分頁，手動執行一次「自動更新統測題庫」
   （Run workflow），確認綠燈。之後就不用再管它。

## 每年自動更新怎麼運作

- 5～6 月（考試季）每天檢查一次，其餘時間每週一檢查一次（台灣時間約 13:17）。
- 程式先找最新學年度的官方頁面；新年度試題與答案都公布後，
  下載全部 45 份試題與標準答案 PDF，解析題目、選項、題組與答案。
- 共用試卷已處理：03/04 專一、12/13 專一、09/15/16 專一是同一份試卷，
  官方只公布一份，程式會自動對應到各類別。
- 07 設計群專二是術科，沒有標準答案：系統會列出試題說明並標示
  「術科無標準答案」，不會捏造答案，也不能線上計分。
- 多答案（例如 AC）與「送分／一律給分」都有處理，計分邏輯沿用原版。
- 驗證通過才發布：每份試卷題數必須等於標準答案題數、題號連續、
  每題四個選項、答案齊全。任一項失敗，**不更新網站**（保留上一版題庫），
  Actions 會上傳失敗報告並自動開一個 Issue 通知維護者。
- 新年度完整發布後，manifest 只保留近四學年度，最舊一年自動移除。
  重複執行是安全的（idempotent），資料沒變就不會 commit。

## 手動更新 / 回填

Actions →「自動更新統測題庫」→ Run workflow：

- `years`：指定學年度，逗號分隔，例如 `112,113,114,115`。
- `backfill`：回填最近 N 年，例如 `4`。
- 兩者都留空：只檢查並更新最新年度（排程也是這樣跑）。

本機執行也可以：

```bash
pip install -r requirements.txt
python tools/update_exams.py --backfill 4
python tools/validate_data.py --report reports/validation-report.json
python -m unittest discover -s tests
```

## 圖表／公式題與題目裁切圖

PDF 文字擷取對純文字題很可靠，但圖形、電路圖、化學結構、數學公式、
表格與圖片選項可能擷取不完整。這類題目會被標記 `qualityFlags`
（例如 `figure_or_table_reference`、`empty_option_text_image_likely`、
`formula_heavy_check_original`）。更新程式會把被標記的題目從官方 PDF
裁切成 WebP 圖片（`data/images/{試卷id}/q{題號}.webp`，題組圖為
`group{起}-{迄}.webp`，共用試卷只存一份），作答與錯題檢討畫面直接顯示，
點圖可放大，不需要下載 PDF；官方原卷連結保留為次要出處。
裁切定位失敗的題目不會擋下發布，會保留原卷提示並列在
`reports/update-report.json` 的 `imageFailures`。

數學（A）／（B）／（C）試卷的「參考公式」框也會裁成
`data/images/{試卷id}/reference.webp`，作答畫面有「參考公式」按鈕可開關，
和紙本試題本一樣隨時查閱；第 1 題題幹與裁圖都從第 1 題開始，
不含參考公式內容。

### 已上線專案升級到裁切圖版（不用上傳圖片）

只需要覆蓋這幾個文字檔：`tools/update_exams.py`、`app.js`、
`index.html`、`style.css`、`requirements.txt`、`README.md`
（`tests/test_parser.py` 可選）。`.github/workflows/update-exams.yml`
不用改（它本來就會 commit `data/` 的變更，含圖片）。
覆蓋後到 **Actions → 自動更新統測題庫 → Run workflow**，
`backfill` 填 `4` 執行一次，Actions 會自己產生近四學年度全部裁切圖
並 commit，之後每年排程自動產生新年度的圖。

## 交接給學校（你不在學校之後）

1. 建議把 GitHub 專案轉到學校／科別的公用帳號或組織：
   Settings → General → Danger Zone → Transfer ownership。
   轉移後 Actions 排程與 Pages 會跟著走，記得重新確認
   Workflow permissions 是 Read and write。
2. Google 試算表與 Apps Script（`Code.gs`）也建議改由學校公用 Google 帳號持有，
   並把試算表分享給接手老師。若換了 Apps Script 部署網址，
   記得同步更新 `app.js` 上方的 `GAS_URL`。
3. 之後每年不需要任何人操作；只有官方網站大改版導致解析失敗時，
   GitHub 會自動開 Issue，這時才需要找人看 `tools/update_exams.py`。

## 學生登入碼說明

學生登入碼的主要用途是避免登錯帳號、混到別人的成績與錯題紀錄，
不是保護重要資料。請學生自訂簡單登入碼即可，並明確提醒不要使用
其他網站的常用密碼。前端已將欄位改稱「練習登入碼」並加上提示。
試算表仍應限制分享對象；若未來系統用途擴大、開始存放更敏感資料，
再評估改用加鹽雜湊儲存登入碼。

## 檔案說明

- `index.html` / `app.js` / `style.css`：前端（類別／年度／科目選單由 manifest 產生）。
- `data/manifest.json`：試卷索引；`data/exams/*.json`：每份試卷一檔，逐卷載入。
- `data/images/`：圖表題裁切圖與數學參考公式圖（由 Actions 產生，不用手動上傳）。
- `tools/update_exams.py`：官方連結探索、下載、PDF 解析、驗證、發布。
- `tools/validate_data.py`：驗證已發布資料，含舊版 09 類答案迴歸比對選項。
- `tests/test_parser.py`：解析器單元測試。
- `reports/`：每次更新與驗證的報告。
- `.github/workflows/update-exams.yml`：排程與手動更新。
