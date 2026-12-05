# 策略紙上交易場

## English summary

**Strategy Paper Trader** ([live site](https://diabetepanda.github.io/strategy-paper-trader/)) is an automated paper-trading system. It runs fully rule-based strategies on public market data only — OKX public quotes for crypto perpetuals and Yahoo Finance data for US stock ETFs. No real orders are ever placed, and it needs no exchange account, API key, or password.

Eight virtual accounts run side by side, each starting with a virtual balance of 10,000: three single-coin crypto strategies, three multi-coin crypto portfolios (G1L, V2X, V2XTP), and two US ETF dip-buying portfolios (1x and 2x leverage). Results refresh automatically every hour (US ETF portfolios update after the US market close). Accounts that failed to show stable profit after fees in backtesting were removed on 2026-12-01.

This is a simulation only — not real trading, and not investment advice.

只用 OKX「公開」行情做紙上模擬交易，不下任何真單、不需要任何交易所帳號、API 金鑰、密碼或 Secrets。

> 本站僅為紙上模擬交易，不是真實下單，也不構成任何投資建議。

## 這是什麼

目前共有 8 個虛擬帳戶，各自從 10,000 起跑，讓你逐一比較績效：3 個單幣加密策略、3 個加密多幣組合、2 個美股 ETF 組合。

| 策略 | 時框 | 幣種 |
|---|---|---|
| 肯特納通道突破 | 4H | BTC、ETH |
| Dual Thrust A 版 | 1H | SOL |
| G1L 12H Keltner 多頭組合 | 12H | 40 個幣的幣池，每輪取成交額前 30 名，一個帳戶同時持有多個幣 |
| V2X：V2x-T 分散切K＋時間停損 | 12H | 40 個幣的幣池，每輪取成交額前 30 名，三種切法（00/04/08 UTC），同一幣最多三個子倉 |
| V2XTP：V2x-T＋5R 半倉停利 | 12H | 和 V2X 完全相同，只多一條 5R 半倉停利 |
| 美股 ETF 跌深反彈（1 倍槓桿） | 日線 | 美股 ETF（38 檔池），最多同時持 5 檔 |
| 美股 ETF 跌深反彈（2 倍槓桿） | 日線 | 美股 ETF（38 檔池），最多同時持 5 檔 |

其他帳戶因為回測扣掉手續費後沒有穩定獲利，已於 2026-12-01 下架（下架的帳戶：4H Keltner SOL、BNB；1H Dual Thrust BTC；4H 布林通道 ETH、SOL；1H R-Breaker BTC、ETH、SOL；PSAR＋EMA200 ETH、SOL）。它們的歷史資料封存在 `data/archive/removed-accounts-2026-12-01.json`，策略程式檔留著不刪，只是不再被呼叫。

## 怎麼跑

```bash
python3 run.py   # 抓 OKX 公開 K 線 → 引擎逐根處理 → 寫 data/state.json、data/summary.json、docs/data/summary.json
python3 -m unittest discover -s tests   # 測試，101 項（原 49 項 + G1L 27 項 + V2X 19 項 + 2026-12-01 修正 6 項）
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

### V2X / V2XTP（第 15、16 個帳戶，`v2x-12h` / `v2xtp-12h`）

兩個帳戶規則完全相同，只差在 V2XTP 多一條「半倉停利」。兩個帳戶的資金和持倉完全分開，各自從 10,000 USDT 起跑。

- 引擎：沿用 G1L 的多倉位組合引擎（`portfolio.py`），改成可以設定參數的版本，沒有複製一份再改。G1L 的行為和結果不受影響（有黃金對照測試守著：同一份歷史跑出來的結果和改版前完全一樣）。
- 三份子策略（分散切 K）：用 1H K 線自己合成 12H K 線，切 K 起點有三種：00/12、04/16、08/20 UTC。每一種是獨立的子策略、指標各自計算；每個子策略在每個幣最多一個倉位，所以同一個幣最多有三個子倉。網站上每個子倉會標示切法。
- 指標（每個子策略自己的 12H K）：中軌 = 收盤價 EMA15，上軌 = 中軌 + 2.0 × ATR20，停損用 ATR14（Wilder 算法）。
- 進場（只做多）：前一根收盤 ≤ 前一根上軌，而且這一根收盤 > 這一根上軌（穿越訊號），下一根 12H 開盤以市價買進。模擬成交價 = 下一根 12H 的開盤價，也就是那一小時 1H K 的開盤價。
- 三個濾網都在訊號 K 收盤時判斷，只用當下已收盤的資料：(a) BTC 最後一根已收盤日線收盤 > BTC 日線 EMA150（日線抓 650 根，跟 G1L 一樣）；(b) 該幣最後一次已結算的資金費率 ≤ 0.05%，抓不到就允許；(c) 山寨季：BTC、ETH 以外的幣，要求 ETH/BTC 日比值 > 比值自己的日 EMA50，BTC 和 ETH 不受這條限制。
- 出場：初始停損 = 進場價 − 2.5 × ATR14（用訊號 K 的 ATR14），R = 進場價 − 初始停損。保本：最高價一碰到進場價 + 1R，從下一根起把停損移到進場價 × 1.0014。跌破出場：該子策略的 12H 收盤 < 中軌，下一根開盤出場。時間停損：從進場那根起算，連同進場那根共 10 根 12H 收盤內，如果沒有任何一根收盤價 ≥ 進場價 + 1R，就在第 10 根收盤後的下一根開盤平倉；只要有一根收盤到過 1R，就不再受時間停損限制。注意時間停損看收盤價，保本移停損看最高價。停損在 K 線內觸發，同一根先檢查停損。同一個子策略在同一個幣被停損出場後，同一根 K 不可以再進場。不做空、不反手。V2X 沒有停利。
- 只有 V2XTP：半倉停利。最高價第一次碰到進場價 + 5R 時，在 5R 這個價格平掉這個子倉的一半數量（模擬限價成交，一樣算手續費和滑價），每個子倉只會半倉停利一次；剩下的一半照上面所有出場規則繼續。同一根 K 如果同時碰到停損和 5R，先算停損。
- 部位與槓桿：每筆風險 = 當下含浮動盈虧的帳戶權益 × 0.5% ÷ 3，數量 = 風險 ÷（進場價 − 停損價）。開倉前總名目 ÷ 含浮動盈虧的權益 > 1.5 就整筆跳過，不縮小部位。同一根多個訊號按 30 天成交額由大到小處理。
- 資料與穩定性：如果某根 K 抓不到，掛著的進場或出場單（包含時間停損出場）保留到下一次執行，不丟掉。每次執行都把最新一頁 K 線合併進來（跟 G1L 同一套做法）。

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
