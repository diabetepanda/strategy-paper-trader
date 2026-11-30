# 策略紙上交易場

只用 OKX「公開」行情做紙上模擬交易，不下任何真單、不需要任何交易所帳號、API 金鑰、密碼或 Secrets。

> 本站僅為紙上模擬交易，不是真實下單，也不構成任何投資建議。

## 這是什麼

每一個「策略 × 幣種」都是一個完全獨立的虛擬帳戶，各自從 10,000 USDT 起跑，讓你逐一比較績效。

| 策略 | 時框 | 幣種 |
|---|---|---|
| 肯特納通道突破 | 4H | BTC、ETH、SOL、BNB |
| Dual Thrust A 版 | 1H | BTC、SOL |
| 布林回歸 + EMA200 | 4H | ETH、SOL |
| R-Breaker B 版 | 1H | BTC、ETH、SOL |
| 拋物線 SAR + EMA200 | 4H | ETH、SOL |
| G1L 12H Keltner 多頭組合 | 12H | 40 個幣的幣池，每輪取成交額前 30 名，一個帳戶同時持有多個幣 |

**注意：** 規格標題寫 14 個帳戶，但逐項列出的幣種加總是 13 個（4+2+2+3+2）。這裡照「明確列出的幣種」做 13 個，不自行多加；若要第 14 個，請指定是哪個策略 × 幣種。G1L 是第 14 個帳戶，但它是一個多幣組合帳戶，不是單一幣種帳戶。

## 怎麼跑

```bash
python3 run.py   # 抓 OKX 公開 K 線 → 引擎逐根處理 → 寫 data/state.json、data/summary.json、docs/data/summary.json
python3 -m unittest discover -s tests   # 測試，75 項（原 49 項 + G1L 26 項）
```

- 只用 Python 標準庫，零外部依賴（連 PyYAML 都不用，`config.py` 自己解析本專案用的簡單 YAML）。
- 排程：GitHub Actions `workflow_dispatch`（由 cron-job.org 每小時整點過 3 分鐘觸發）+ 備用 `schedule` 每小時第 7 分鐘；`concurrency` 保證同一時間只跑一個。
- 網站：GitHub Pages 發布 `docs/`，讀 `docs/data/summary.json`。加新策略 = 新增 `strategies/*.py` + 在 `strategies.yaml` 加一筆，網站自動出現新卡片。

## 引擎規則（摘要）

- 只在 K 線收盤後判斷訊號，下一根開盤價成交，絕不偷看未來。
- 同一根 K 線內止損和其他出場同時可能發生，先算止損。
- 成本：手續費每邊 0.05%、滑價每邊 0.01%，再加資金費（持倉跨 UTC 00/08/16 結算，照實際費率）。
- 倉位：每筆風險 = 資金 1%，數量 = 風險 ÷ |進場價 − 初始止損|，名目最多 5 倍資金。
- 保本：賺到 +1R 後，止損移到「保本 +0.14%」，只收緊不放鬆。不做移動止盈。
- 反手：先平舊倉再開新倉，兩筆都扣成本，都在同一下一根開盤價成交。
- 日線一律 UTC 日界（用 1H 合成 UTC 00:00–24:00），不用 OKX 預設的香港時間 1D。
- 從第一次執行那一刻開始往前跑，不用歷史資料預先灌交易紀錄。啟動時往回抓 600 根暖機（才算得出 EMA200）。
- 策略 3 的止損與保本以「收盤價」判斷；策略 2 被止損打掉的那一根不反手。

### G1L 多頭組合（第 14 個帳戶，`g1l-12h`）

- 一個帳戶同時持有多個幣，共用同一份資金，各自只做多。幣池 40 個 USDT 永續合約，每根 12H K 線收盤時用過去 30 天成交額（USDT）排名，只有當下前 30 名可以開新倉；已持有的不會因掉出前 30 名而被平倉。OKX 上沒有或抓不到的幣會跳過，網站上註明。
- 指標：12H K 線，中軌 = 收盤價 EMA15，上軌 = 中軌 + 2.5 × ATR20，停損用 ATR14。大盤濾網：BTC 最後一根已收盤日線收盤價 > 日線 EMA150。
  注意：OKX 原生的 12H K 線是按 UTC+8 對齊的（開盤在 UTC 04:00 / 16:00），跟規格「UTC 00:00 和 12:00 收盤」對不上，所以 12H K 線是用 1H K 線合成的（每幣抓 1200 根 1H，合成 100 根 UTC 12H），跟日線一律用 UTC 日界是同一個道理。
- 進場：某幣 12H 收盤 > 上軌、濾網開、目前沒持倉，下一根 12H 開盤做多；倉位大小讓進場價到初始停損的距離 = 已實現權益的 0.5%。總槓桿上限 1.5 倍，分母是總權益（已實現權益 + 以開盤價計的浮動損益，跟網站顯示同一套），超了整筆略過不縮小；同一根多個訊號按成交額由大到小處理。
- 出場：初始停損 = 進場價 − 2.5 × ATR14（K 線內碰到就出場，跳空用開盤價）；+1R 後從下一根起止損移到進場價 +0.14%；12H 收盤 < 中軌時下一根開盤出場；同一根內止損優先。同一根被止損出場的幣，當根收盤訊號完全跳過，不會立刻又掛進場單，下一根起才可以再依規則判斷。待成交單在某根沒有該幣 K 線時留到下一根再試，不直接作廢。
- 大盤濾網的日線暖機抓 650 根（EMA150 種子誤差才夠小；只抓 200 根時 EMA150 約 71,407，600 根約 73,433，差約 2,026）。BTC 日線與各幣 1H 在 history-candles 之外還會補抓最新一頁，避免 12H 剛收盤時湊不滿 12 根 1H、整根被丟掉。
- 12H 策略只在新的 12H K 線收盤後才動作，其他時間只更新浮盈虧，不重複下單。40 個幣分批抓，每幣之間留 0.2 秒間隔，避開 OKX 頻率限制。

## cron-job.org 設定步驟

GitHub 內建定時常常延遲或漏跑，所以用 cron-job.org 每小時觸發一次 workflow（repo 裡還有備用排程每小時第 7 分鐘，重複觸發沒關係）：

1. 到 GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token。
2. Token name 填 strategy-paper-trader-cron；Repository access 選 Only select repositories，只選 strategy-paper-trader 這個 repo；Repository permissions 只開 Actions，選 Read and write，其他權限都不要開。按 Generate token。
3. 打開 cron-job.org，登入後按 Create cronjob，Title 填 strategy-paper-trader。
4. URL 填 https://api.github.com/repos/diabetepanda/strategy-paper-trader/actions/workflows/run.yml/dispatches，方法選 POST，內容填 {"ref":"main"}。
5. Headers 加三個：Authorization 填 Bearer （貼上你剛建立的 token），Accept 填 application/vnd.github+json，X-GitHub-Api-Version 填 2022-11-28。
6. Schedule 設每小時第 3 分鐘執行，存檔。token 只貼進 cron-job.org，絕對不要貼進對話。

## 檔案

- `engine.py` — 共用引擎（成本、倉位、保本、止損優先、防重複、補漏跑）
- `indicators.py` — ATR（Wilder）、EMA、布林（母體標準差）、PSAR、UTC 日 K 合成
- `okx.py` — OKX 公開 API（candles、history-candles、mark-price、funding-rate-history，只取 confirm="1"）
- `strategies/*.py` — 每個策略一個外掛檔，含白話中文規則 `RULES_ZH`
- `strategies.yaml` — 帳戶設定檔
- `run.py` — 主程式
- `docs/` — 靜態網站（總覽卡片 + 詳細頁，台北時間）
- `tests/` — 測試
