// 策略紙上交易場：靜態網站，讀 data/summary.json 自動產生卡片。
// 加新策略不用改網頁：只要 strategies.yaml 多一筆、run.py 多產一筆，這裡就會自動出現。
const DISCLAIMER = "本站僅為紙上模擬交易，不是真實下單，也不構成任何投資建議。";
let DATA = null;
let sortKey = "total_return_pct";
let sortDir = -1;
let fStrategy = "", fSymbol = "", fPos = "";

function fmt(n, d = 2) { if (n === null || n === undefined || isNaN(n)) return "—"; return Number(n).toLocaleString("zh-Hant", { minimumFractionDigits: d, maximumFractionDigits: d }); }
function fmtPct(n) { if (n === null || n === undefined) return "—"; return (n >= 0 ? "+" : "") + fmt(n) + "%"; }
function taipei(ms) {
  if (!ms) return "—";
  return new Date(ms).toLocaleString("zh-Hant", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
}
function taipeiFull(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("zh-Hant", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
}
function esc(s) { return String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function coin(sym) { return sym.replace("-USDT-SWAP", ""); }

async function load() {
  const r = await fetch("data/summary.json");
  if (!r.ok) throw new Error("讀不到 data/summary.json（HTTP " + r.status + "）");
  DATA = await r.json();
  document.getElementById("updated").innerHTML = "資料最後更新：<b>" + taipeiFull(DATA.updated_at) + "</b>（台北時間）";
  const ageH = (Date.now() - new Date(DATA.updated_at).getTime()) / 3600000;
  document.getElementById("stale").innerHTML = ageH > 2
    ? '<div class="stale">提醒：資料已經超過 2 小時沒有更新，可能是排程還沒跑或出錯，請稍後再看。</div>' : "";
  render();
  window.addEventListener("hashchange", render);
}

function filtered() {
  let list = [...DATA.accounts];
  if (fStrategy) list = list.filter(a => a.strategy === fStrategy);
  if (fSymbol) list = list.filter(a => a.symbol === fSymbol);
  // 持倉判斷：組合帳戶（G1L）的 position 永遠是 null，真正持倉在 positions；
  // 單一幣帳戶維持看 position。
  const hasPos = a => a.kind === "portfolio" ? (a.positions && a.positions.length > 0) : !!a.position;
  if (fPos === "holding") list = list.filter(a => hasPos(a));
  if (fPos === "flat") list = list.filter(a => !hasPos(a));
  list.sort((a, b) => (a[sortKey] - b[sortKey]) * sortDir);
  return list;
}

function posHtml(a) {
  if (a.kind === "portfolio") {
    const n = (a.positions || []).length;
    const lev = a.total_leverage || 0;
    const filter = a.filter_on ? '<span class="up">濾網開</span>' : '<span class="down">濾網關</span>';
    const label = a.position_status || (n + " 個幣持有");
    return n ? `<span class="pos long">${esc(label)}</span> · 總槓桿 ${fmt(lev)} 倍 · ${filter}`
             : `<span class="pos flat">空手</span> · 總槓桿 ${fmt(lev)} 倍 · ${filter}`;
  }
  if (!a.position) return '<span class="pos flat">空手</span>';
  const p = a.position;
  const cls = p.direction === "long" ? "long" : "short";
  const label = p.direction === "long" ? "多" : "空";
  const sign = p.unrealized_pnl >= 0 ? "up" : "down";
  return `<span class="pos ${cls}">${label}</span> <span class="${sign}">${p.unrealized_pnl >= 0 ? "+" : ""}${fmt(p.unrealized_pnl)} USDT (${fmtPct(p.unrealized_pct)})</span>`;
}

function renderOverview() {
  const app = document.getElementById("app");
  const strategies = [...new Set(DATA.accounts.map(a => a.strategy_name))];
  const symbols = [...new Set(DATA.accounts.map(a => a.symbol))];
  const opts = (arr, cur) => arr.map(v => `<option ${v === cur ? "selected" : ""}>${esc(v)}</option>`).join("");
  app.innerHTML = `
  <div class="controls">
    <select id="sSort" title="排序">
      <option value="total_return_pct">依報酬排序</option>
      <option value="max_drawdown_pct">依最大回撤排序</option>
      <option value="win_rate">依勝率排序</option>
      <option value="profit_factor">依獲利因子排序</option>
      <option value="trades_count">依交易次數排序</option>
    </select>
    <select id="sStrat"><option value="">全部策略</option>${opts(strategies, fStrategy)}</select>
    <select id="sSym"><option value="">全部幣種</option>${opts(symbols, fSymbol)}</select>
    <select id="sPos">
      <option value="">全部持倉狀態</option>
      <option value="holding" ${fPos === "holding" ? "selected" : ""}>有持倉</option>
      <option value="flat" ${fPos === "flat" ? "selected" : ""}>空手</option>
    </select>
  </div>
  <div class="grid">${filtered().map(a => `
    <div class="card" onclick="location.hash='#/account/${a.id}'">
      <h3>${a.kind === "portfolio" ? esc(a.strategy_name) : esc(a.strategy_name) + " · " + esc(coin(a.symbol))}</h3>
      <div class="meta">${a.kind === "portfolio" ? "多幣組合 · 12H · " + esc(a.id) : esc(a.symbol) + " · " + esc(a.timeframe) + " · " + esc(a.id)}</div>
      <div class="big ${a.total_return_pct >= 0 ? "up" : "down"}">${fmtPct(a.total_return_pct)}</div>
      <div>資金 ${fmt(a.equity)} USDT</div>
      <div>持倉：${posHtml(a)}</div>
      <div class="kv">
        <span>勝率 <b>${fmt(a.win_rate, 1)}%</b></span><span>獲利因子 <b>${fmt(a.profit_factor)}</b></span>
        <span>最大回撤 <b>-${fmt(a.max_drawdown_pct)}%</b></span><span>交易次數 <b>${a.trades_count}</b></span>
      </div>
    </div>`).join("")}</div>
  <p class="sub">共 ${DATA.accounts.length} 個獨立帳戶。點一張卡片看詳細頁。</p>`;
  document.getElementById("sSort").value = sortKey;
  document.getElementById("sSort").onchange = e => { sortKey = e.target.value; sortDir = sortKey === "max_drawdown_pct" ? 1 : -1; render(); };
  document.getElementById("sStrat").onchange = e => { fStrategy = e.target.value; render(); };
  document.getElementById("sSym").onchange = e => { fSymbol = e.target.value; render(); };
  document.getElementById("sPos").onchange = e => { fPos = e.target.value; render(); };
}

function drawCurve(canvas, curve) {
  const ctx = canvas.getContext("2d");
  const W = canvas.width = canvas.clientWidth * 2, H = canvas.height = 440;
  ctx.clearRect(0, 0, W, H);
  if (!curve || curve.length < 2) { ctx.fillStyle = "#8b949e"; ctx.font = "28px sans-serif"; ctx.fillText("還沒有資金曲線（剛上線，等第一根 K 線收盤後才有資料）", 20, 60); return; }
  const vals = curve.map(p => p.equity);
  const mn = Math.min(...vals), mx = Math.max(...vals);
  const pad = (mx - mn) * 0.1 || 1;
  const x = i => 20 + (W - 40) * i / (curve.length - 1);
  const y = v => H - 30 - (H - 60) * (v - (mn - pad)) / ((mx + pad) - (mn - pad));
  ctx.strokeStyle = "#30363d"; ctx.beginPath(); ctx.moveTo(20, y(10000)); ctx.lineTo(W - 20, y(10000)); ctx.stroke();
  ctx.strokeStyle = "#58a6ff"; ctx.lineWidth = 3; ctx.beginPath();
  curve.forEach((p, i) => i ? ctx.lineTo(x(i), y(p.equity)) : ctx.moveTo(x(i), y(p.equity)));
  ctx.stroke();
  ctx.fillStyle = "#8b949e"; ctx.font = "24px sans-serif";
  ctx.fillText("最高 " + fmt(mx) + " USDT", 20, 30);
  ctx.fillText("最低 " + fmt(mn) + " USDT", 20, H - 8);
}

function renderDetail(id) {
  const a = DATA.accounts.find(x => x.id === id);
  const app = document.getElementById("app");
  if (!a) { app.innerHTML = "<p>找不到這個帳戶。<a href='#/'>回總覽</a></p>"; return; }
  const isPf = a.kind === "portfolio";
  const p = a.position;
  const holdHrs = p ? ((Date.now() - p.entry_ts) / 3600000) : 0;
  const coinCell = t => isPf ? `<td>${esc(t.slice ? (t.coin || "") + "@" + t.slice : (t.coin || ""))}</td>` : "";
  const rows = (a.trades || []).slice().reverse().map(t => `<tr>
    ${coinCell(t)}<td>${taipei(t.entry_ts)}</td><td>${taipei(t.exit_ts)}</td>
    <td>${t.direction === "long" ? "多" : "空"}</td>
    <td>${fmt(t.entry_price, 4)}</td><td>${fmt(t.exit_price, 4)}</td><td>${fmt(t.qty, 4)}</td>
    <td class="${t.net_pnl >= 0 ? "up" : "down"}">${fmt(t.net_pnl)}</td>
    <td>${fmt(t.r_multiple)}R</td><td>${esc(t.exit_reason)}</td></tr>`).join("");
  const posRows = (a.positions || []).map(pp => `<tr>
    <td>${esc(pp.coin)}</td><td>${pp.slice ? esc(pp.slice) + " 切法" : "—"}</td><td>${fmt(pp.entry_price, 4)}</td><td>${fmt(pp.qty, 4)}</td>
    <td>${fmt(pp.notional)}</td><td>${fmt(pp.mark_price, 4)}</td>
    <td class="${pp.unrealized_pnl >= 0 ? "up" : "down"}">${fmt(pp.unrealized_pnl)}（${fmtPct(pp.unrealized_pct)}）</td>
    <td>${fmt(pp.stop_price, 4)}</td><td>${fmt(pp.r_current)}R</td>
    <td>${pp.bars_held === undefined ? "—" : pp.bars_held + " 根"}</td>
    <td>${pp.saw_1r_close === undefined ? "—" : (pp.saw_1r_close ? "已達" : "未達")}</td>
    <td>${pp.partial_tp_done === undefined ? "—" : (pp.partial_tp_done ? "已半倉" : "尚未")}</td>
    <td>${pp.breakeven_active ? "已啟動" : "尚未"}</td><td>${fmt(pp.funding_total, 4)}</td></tr>`).join("");
  const fundingRows = (a.funding_status && (a.top30 || []).map(c => {
    const f = a.funding_status[c];
    if (!f) return "";
    const rate = f.rate === null || f.rate === undefined ? "抓不到" : (f.rate * 100).toFixed(4) + "%";
    return `<tr><td>${esc(c)}</td><td>${rate}</td><td class="${f.ok ? "up" : "down"}">${f.ok ? "通過" : "不通過"}</td></tr>`;
  }).join("")) || "";
  const filterPanel = isPf ? `<div class="panel"><h2>大盤濾網與幣池</h2><div class="kv">
    <span>大盤濾網（BTC 日線收盤 &gt; EMA150） <b class="${a.filter_on ? "up" : "down"}">${a.filter_on ? "開（可以開新倉）" : "關（不開新倉）"}</b></span>
    ${a.altseason_on === undefined ? "" : `<span>山寨季濾網（ETH/BTC 日比值 &gt; 比值 EMA50） <b class="${a.altseason_on ? "up" : "down"}">${a.altseason_on ? "開（山寨幣可以開新倉）" : "關（山寨幣不開新倉，BTC、ETH 不受限制）"}</b></span>`}
    <span>當前總槓桿 <b>${fmt(a.total_leverage)} 倍（上限 1.5 倍）</b></span>
    <span>候選幣池 <b>${a.universe_count || 40} 個幣，抓得到 ${a.available_coins || 0} 個</b></span>
  </div>
  <p class="sub">這一輪前 30 名（過去 30 天成交額由大到小）：${(a.top30 || []).map(esc).join("、") || "—"}</p>
  ${(a.skipped_coins && a.skipped_coins.length) ? `<p class="sub">OKX 上抓不到、已跳過的幣：${a.skipped_coins.map(s => esc(s.coin)).join("、")}</p>` : ""}
  ${fundingRows ? `<p class="sub">資金費率濾網（最後一次已結算的費率 ≤ 0.05% 才可以開新倉，抓不到就允許）：</p><div class="wrap"><table><tr><th>幣</th><th>最後結算費率</th><th>濾網</th></tr>${fundingRows}</table></div>` : ""}
  </div>` : "";
  const posUnit = (a.positions || []).some(pp => pp.slice) ? "個子倉" : "個幣";
  const posPanel = isPf ? `<div class="panel"><h2>目前持倉（${(a.positions || []).length} ${posUnit}）</h2>
    ${(a.positions && a.positions.length) ? `<div class="wrap"><table><tr><th>幣</th><th>切法</th><th>進場價</th><th>數量</th><th>名目價值</th><th>標記價</th><th>浮盈虧</th><th>止損價</th><th>目前幾 R</th><th>已過幾根 12H</th><th>1R 收盤</th><th>半倉停利</th><th>保本止損</th><th>資金費累計</th></tr>${posRows}</table></div>` : "<p>目前空手。</p>"}</div>` : `
  <div class="panel"><h2>目前持倉</h2>${p ? `
    <div class="kv">
      <span>方向 <b class="pos ${p.direction === "long" ? "long" : "short"}">${p.direction === "long" ? "多" : "空"}</b></span>
      <span>進場價 <b>${fmt(p.entry_price, 4)}</b></span>
      <span>數量 <b>${fmt(p.qty, 4)}</b></span><span>名目價值 <b>${fmt(p.notional)} USDT</b></span>
      <span>目前標記價格 <b>${p.mark_price ? fmt(p.mark_price, 4) : "—"}</b></span>
      <span>未實現損益 <b class="${p.unrealized_pnl >= 0 ? "up" : "down"}">${fmt(p.unrealized_pnl)} USDT（${fmtPct(p.unrealized_pct)}）</b></span>
      <span>止損價 <b>${fmt(p.stop_price, 4)}</b></span><span>止盈 <b>訊號出場</b></span>
      <span>目前幾 R <b>${fmt(p.r_current)}R</b></span><span>持倉多久 <b>${fmt(holdHrs, 1)} 小時</b></span>
      <span>保本止損是否啟動 <b>${p.breakeven_active ? "已啟動" : "尚未"}</b></span>
      <span>資金費累計 <b>${fmt(p.funding_total, 4)} USDT</b></span>
    </div>` : "<p>目前空手。</p>"}</div>`;
  app.innerHTML = `
  <a class="back" href="#/">← 回總覽</a>
  <h1>${isPf ? esc(a.strategy_name) : esc(a.strategy_name) + " · " + esc(coin(a.symbol))}</h1>
  <div class="sub">${isPf ? "多幣組合 · 12H · 資金 " + fmt(a.equity) + " USDT · 總報酬 " + fmtPct(a.total_return_pct) + " · 總槓桿 " + fmt(a.total_leverage) + " 倍" : esc(a.symbol) + " · " + esc(a.timeframe) + " · 資金 " + fmt(a.equity) + " USDT · 總報酬 " + fmtPct(a.total_return_pct)}</div>
  <div class="panel"><h2>資金曲線</h2><canvas id="curve"></canvas></div>
  ${posPanel}
  ${filterPanel}
  <div class="panel"><h2>績效統計</h2><div class="kv">
    <span>總報酬 <b>${fmtPct(a.total_return_pct)}</b></span><span>勝率 <b>${fmt(a.win_rate, 1)}%</b></span>
    <span>獲利因子 <b>${fmt(a.profit_factor)}</b></span><span>最大回撤 <b>-${fmt(a.max_drawdown_pct)}%</b></span>
    <span>平均每筆（扣成本前） <b>${fmt(a.avg_gross_pnl)} USDT</b></span><span>平均每筆（扣成本後） <b>${fmt(a.avg_net_pnl)} USDT</b></span>
    <span>平均持倉時間 <b>${fmt(a.avg_holding_hours, 1)} 小時</b></span><span>交易次數 <b>${a.trades_count}</b></span>
  </div></div>
  <div class="panel"><h2>交易紀錄（${a.trades_count} 筆，含手續費、滑價與資金費）</h2>
    <div class="wrap">${a.trades && a.trades.length ? `<table><tr>${isPf ? "<th>幣</th>" : ""}<th>進場時間</th><th>出場時間</th><th>方向</th><th>進場價</th><th>出場價</th><th>數量</th><th>損益</th><th>R</th><th>出場原因</th></tr>${rows}</table>` : "<p>還沒有已平倉的交易。</p>"}</div></div>
  <div class="panel"><h2>策略規則（白話）</h2><div class="rules">${esc(a.rules_zh)}</div></div>
  <div class="disclaimer">${DISCLAIMER}</div>`;
  drawCurve(document.getElementById("curve"), a.equity_curve);
}

function render() {
  if (!DATA) return;
  const m = location.hash.match(/#\/account\/(.+)/);
  if (m) renderDetail(decodeURIComponent(m[1])); else renderOverview();
}

load().catch(e => { document.getElementById("app").innerHTML = "<p>載入失敗：" + esc(e.message) + "。請確認 run.py 已跑過、docs/data/summary.json 已產生。</p>"; });
