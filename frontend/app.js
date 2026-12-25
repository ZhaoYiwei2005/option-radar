import { RadarApi } from "./api.js";

const EXIT_LABELS = {
  STOCK_STOP: "正股失效止损",
  OPTION_STOP: "期权硬止损",
  TAKE_PROFIT: "自动止盈 (ROI)",
  DTE_STOP: "临期保护 (DTE)",
  TIME_STOP: "时间止损",
  EOD_CLOSE: "尾盘防过夜平仓",
  MANUAL: "手动平仓",
};

const state = {
  activeTab: "candidates",
  connected: false,
  dashboard: null,
  settings: null,
  candidates: [],
  candDirFilter: "ALL",
  candDecisionFilter: "ALL",
  positions: [],
  posShadowFilter: 0,
  posStatusFilter: "OPEN",
  analytics: null,
  journalPoolFilter: "ALL",
  notifications: [],
  seenNotifIds: new Set(),
  secondsToNextScan: null,
  equityChart: null,
  exitChart: null,
  pollTimer: null,
};

// =========================================================================
// Formatters & Visual Helpers
// =========================================================================
const $ = (id) => document.getElementById(id);

function fmtMoney(val, showSign = false) {
  const num = Number(val || 0);
  const abs = Math.abs(num).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  if (showSign) return `${num >= 0 ? "+" : "-"}$${abs}`;
  return `${num < 0 ? "-" : ""}$${abs}`;
}

function fmtPct(val, showSign = true) {
  const num = Number(val || 0);
  const sign = showSign && num >= 0 ? "+" : "";
  return `${sign}${num.toFixed(2)}%`;
}

function fmtPrice(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  return `$${Number(val).toFixed(2)}`;
}

function fmtStrike(val) {
  const n = Number(val);
  return Number.isInteger(n) ? `$${n}` : `$${n.toFixed(1)}`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function renderStrikeLadderHtml(c) {
  const isBear = c.direction === "BEARISH";
  const points = [
    Number(c.short_strike),
    Number(c.long_strike),
    Number(c.spot_price),
    Number(c.breakeven),
    Number(c.invalidation_price),
  ];
  const minP = Math.min(...points);
  const maxP = Math.max(...points);
  const span = Math.max(1, maxP - minP);
  const pad = span * 0.14;
  const lo = minP - pad;
  const hi = maxP + pad;
  const pos = (v) => Math.max(5, Math.min(95, ((Number(v) - lo) / (hi - lo)) * 100));
  const clampLabel = (p) => Math.max(11, Math.min(89, p));

  const pShort = pos(c.short_strike);
  const pLong = pos(c.long_strike);
  const pSpot = pos(c.spot_price);
  const pStop = pos(c.invalidation_price);
  const zoneLeft = Math.min(pShort, pLong);
  const zoneWidth = Math.max(2, Math.abs(pLong - pShort));
  const zoneBg = isBear ? "rgba(198, 55, 55, 0.22)" : "rgba(13, 133, 89, 0.22)";
  const accent = isBear ? "#c63737" : "#0d8559";

  return `
    <div class="strike-ladder">
      <div class="ladder-rail"></div>
      <div class="ladder-zone" style="left:${zoneLeft.toFixed(1)}%;width:${zoneWidth.toFixed(1)}%;background:${zoneBg};"></div>
      <div class="ladder-dot" style="left:${pShort.toFixed(1)}%;background:#938e83;"></div>
      <div class="ladder-dot" style="left:${pLong.toFixed(1)}%;background:${accent};"></div>
      <div class="ladder-dot" style="left:${pSpot.toFixed(1)}%;background:#161513;"></div>
      <div class="ladder-dot" style="left:${pStop.toFixed(1)}%;background:#c63737;"></div>

      <span class="ladder-label text-[#938e83]" style="left:${clampLabel(pShort).toFixed(1)}%;top:2px;">Sell ${fmtStrike(c.short_strike)}</span>
      <span class="ladder-label text-[#161513] font-medium" style="left:${clampLabel(pSpot).toFixed(1)}%;bottom:2px;">现价 ${fmtPrice(c.spot_price)}</span>
      <span class="ladder-label text-[#c63737]" style="left:${clampLabel(pStop).toFixed(1)}%;top:2px;">止损 ${fmtPrice(c.invalidation_price)}</span>
    </div>`;
}

function showToast(title, message = "", level = "INFO") {
  const container = $("toast-container");
  const edgeMap = {
    PROFIT: "border-l-[#0d8559]",
    STOP: "border-l-[#c63737]",
    SIGNAL: "border-l-[#161513]",
    WARNING: "border-l-[#9a6700]",
    INFO: "border-l-[#938e83]",
  };
  const tagMap = {
    PROFIT: "tag-bull",
    STOP: "tag-bear",
    SIGNAL: "tag-neutral",
    WARNING: "tag-warn",
    INFO: "tag-neutral",
  };
  const el = document.createElement("div");
  el.className = `toast-item ${edgeMap[level] || edgeMap.INFO}`;
  el.innerHTML = `
    <div class="flex items-start justify-between gap-2">
      <div class="flex items-center gap-2 min-w-0">
        <span class="tag ${tagMap[level] || tagMap.INFO} mono !text-[10px]">${escapeHtml(level)}</span>
        <span class="text-xs font-semibold text-[#161513] truncate">${escapeHtml(title)}</span>
      </div>
      <button class="text-[#938e83] hover:text-[#161513] text-xs leading-none" aria-label="close">✕</button>
    </div>
    ${message ? `<p class="text-xs text-[#5c5850] mt-1.5 leading-relaxed">${escapeHtml(message)}</p>` : ""}
  `;
  el.querySelector("button").addEventListener("click", () => el.remove());
  container.appendChild(el);
  setTimeout(() => {
    if (el.parentNode) el.remove();
  }, 6000);
}

function openModal(id) {
  $(id)?.classList.remove("hidden");
}

function closeModal(id) {
  $(id)?.classList.add("hidden");
}

function updateEtClock() {
  const now = new Date();
  try {
    const etStr = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    }).format(now);
    $("et-clock").textContent = `${etStr} ET`;
  } catch {
    $("et-clock").textContent = `${now.toTimeString().slice(0, 8)} ET`;
  }

  if (state.secondsToNextScan !== null) {
    if (state.secondsToNextScan > 0) state.secondsToNextScan -= 1;
    const s = state.secondsToNextScan;
    const hrs = String(Math.floor(s / 3600)).padStart(2, "0");
    const mins = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
    const secs = String(s % 60).padStart(2, "0");
    $("next-scan-countdown").textContent = `${hrs}:${mins}:${secs}`;
  }
}

// =========================================================================
// Data Loaders
// =========================================================================
async function refreshAll(silent = false) {
  if (!RadarApi.isConfigured()) {
    setConnectedUI(false);
    return;
  }
  try {
    const [dash, notifRes] = await Promise.all([
      RadarApi.getDashboard(),
      RadarApi.getNotifications(60),
    ]);
    state.dashboard = dash;
    setConnectedUI(true);
    renderHeaderAndKpis(dash);
    processIncomingNotifications(notifRes.notifications || [], notifRes.unread_count || 0, silent);

    if (state.activeTab === "candidates") await loadCandidates();
    else if (state.activeTab === "positions") await loadPositions();
    else if (state.activeTab === "analytics") await loadAnalytics();
    else if (state.activeTab === "settings") await loadSettings();
  } catch (err) {
    setConnectedUI(false);
    if (!silent) {
      showToast("连接异常", err.message, "WARNING");
    }
  }
}

function setConnectedUI(isConnected) {
  state.connected = isConnected;
  const dot = $("conn-dot");
  dot.className = `status-dot ${isConnected ? "online" : "offline"}`;
  $("disconnected-banner").classList.toggle("hidden", isConnected);
  if (!isConnected) {
    $("provider-badge").textContent = "未连接";
    $("provider-badge").className = "tag tag-bear mono";
  }
}

function renderHeaderAndKpis(dash) {
  const acct = dash.account;
  const perf = dash.performance;
  const shadow = dash.shadow_summary || {};
  const market = dash.market;

  // Provider tag
  const pBadge = $("provider-badge");
  if (dash.provider === "mock") {
    pBadge.textContent = "Mock 仿真";
    pBadge.className = "tag tag-shadow mono";
  } else {
    pBadge.textContent = "Yahoo";
    pBadge.className = "tag tag-neutral mono";
  }

  // Market session tag
  const sessBadge = $("market-session-badge");
  sessBadge.textContent = market.session;
  if (market.session === "Market Open") sessBadge.className = "tag tag-bull";
  else if (market.session === "Pre-Market" || market.session === "After-Hours")
    sessBadge.className = "tag tag-warn";
  else sessBadge.className = "tag tag-neutral";
  state.secondsToNextScan = market.seconds_to_next_scan;

  // Hero Equity
  $("kpi-equity").textContent = fmtMoney(acct.total_equity);
  const retEl = $("kpi-return");
  retEl.textContent = `${fmtPct(acct.total_return_pct)} (${fmtMoney(acct.total_pnl, true)})`;
  retEl.className = `mono text-sm font-medium ${
    acct.total_pnl > 0 ? "text-profit" : acct.total_pnl < 0 ? "text-loss" : "text-[#5c5850]"
  }`;

  // Clean Hairline Portfolio Heat Bar
  const heatPct = Number(acct.open_risk_pct || 0);
  const maxHeat = Number(acct.max_open_risk_pct || 20);
  $("kpi-heat-pct").textContent = `${heatPct.toFixed(1)}% / ${maxHeat.toFixed(0)}%`;
  $("kpi-heat-dollars").textContent = `${fmtMoney(acct.open_risk_used)} / ${fmtMoney(acct.max_open_risk_dollars)}`;
  const barRatio = maxHeat > 0 ? Math.min(100, (heatPct / maxHeat) * 100) : 0;
  const bar = $("kpi-heat-bar");
  bar.style.width = `${barRatio.toFixed(1)}%`;
  bar.className = `bar-fill ${
    barRatio >= 85 ? "bg-[#c63737]" : barRatio >= 60 ? "bg-[#9a6700]" : "bg-[#161513]"
  }`;

  // 4-Column Quiet Ledger
  $("kpi-cash").textContent = fmtMoney(acct.available_cash);
  $("kpi-open-mv").textContent = `持仓市值 ${fmtMoney(acct.open_market_value)}`;

  const realEl = $("kpi-realized");
  realEl.textContent = fmtMoney(acct.realized_pnl_cum, true);
  realEl.className = `mono text-lg font-semibold mt-1 ${
    acct.realized_pnl_cum > 0 ? "text-profit" : acct.realized_pnl_cum < 0 ? "text-loss" : "text-[#161513]"
  }`;

  const unrealEl = $("kpi-unrealized");
  unrealEl.textContent = `浮盈 ${fmtMoney(acct.unrealized_pnl, true)}`;
  unrealEl.className = `mono text-[11px] mt-0.5 ${
    acct.unrealized_pnl > 0 ? "text-profit" : acct.unrealized_pnl < 0 ? "text-loss" : "text-[#938e83]"
  }`;

  $("kpi-winrate").textContent = `${Number(perf.win_rate || 0).toFixed(1)}%`;
  $("kpi-expectancy").textContent = `期望 ${fmtMoney(perf.expectancy, true)} · ${perf.closed_count} 笔已平`;

  // Shadow benchmark cell
  const sPnl = Number(shadow.net_pnl || 0);
  $("kpi-shadow-count").textContent = `${shadow.open_count || 0} 持仓 · ${shadow.closed_count || 0} 已平`;
  const sPnlEl = $("kpi-shadow-pnl");
  sPnlEl.textContent = fmtMoney(sPnl, true);
  sPnlEl.className = `mono text-lg font-semibold mt-1 ${
    sPnl > 0 ? "text-profit" : sPnl < 0 ? "text-loss" : "text-[#5c5850]"
  }`;
  $("kpi-shadow-meta").textContent = `影子胜率 ${Number(shadow.win_rate || 0).toFixed(1)}%`;

  $("tab-badge-positions").textContent = acct.open_positions_count > 0 ? `${acct.open_positions_count}` : "";

  const run = dash.latest_scan_run;
  if (run) {
    if (run.qqq_price !== null) {
      $("bench-qqq").innerHTML = `$${Number(run.qqq_price).toFixed(2)} <span class="${
        run.qqq_chg_pct >= 0 ? "text-profit" : "text-loss"
      }">${fmtPct(run.qqq_chg_pct)}</span>`;
    }
    if (run.spy_price !== null) {
      $("bench-spy").innerHTML = `$${Number(run.spy_price).toFixed(2)} <span class="${
        run.spy_chg_pct >= 0 ? "text-profit" : "text-loss"
      }">${fmtPct(run.spy_chg_pct)}</span>`;
    }
  }

  renderMockPanel(dash.provider === "mock" ? dash.mock_state : null);
}

function processIncomingNotifications(items, unreadCount, suppressToasts = false) {
  const isFirstLoad = state.seenNotifIds.size === 0;
  state.notifications = items;

  const badge = $("unread-badge");
  if (unreadCount > 0) {
    badge.textContent = unreadCount > 99 ? "99+" : String(unreadCount);
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }

  for (const n of items) {
    if (!state.seenNotifIds.has(n.id)) {
      state.seenNotifIds.add(n.id);
      if (!isFirstLoad && !suppressToasts && n.is_read === 0) {
        showToast(n.title, n.message, n.level);
      }
    }
  }
  renderNotificationDrawer();
}

function renderNotificationDrawer() {
  const list = $("notif-list");
  if (!state.notifications.length) {
    list.innerHTML = `<div class="text-center text-xs text-[#938e83] py-12">暂无通知记录</div>`;
    return;
  }
  const tagMap = {
    PROFIT: "tag-bull",
    STOP: "tag-bear",
    SIGNAL: "tag-neutral",
    WARNING: "tag-warn",
    INFO: "tag-neutral",
  };
  list.innerHTML = state.notifications
    .map(
      (n) => `
      <div class="p-3.5 rounded-lg border ${
        n.is_read ? "bg-white/70 border-[#ece9e1]" : "bg-white border-[#d6d2c7] shadow-sm"
      }">
        <div class="flex items-center justify-between gap-2">
          <span class="tag ${tagMap[n.level] || "tag-neutral"} mono !text-[10px]">${escapeHtml(n.level)}</span>
          <span class="mono text-[10px] text-[#938e83]">${escapeHtml(n.created_at_utc.replace("T", " ").slice(0, 19))} UTC</span>
        </div>
        <div class="text-xs font-semibold text-[#161513] mt-2">${escapeHtml(n.title)}</div>
        <p class="text-xs text-[#5c5850] mt-1 leading-relaxed">${escapeHtml(n.message)}</p>
      </div>`
    )
    .join("");
}

// =========================================================================
// TAB 1: CANDIDATES
// =========================================================================
async function loadCandidates() {
  if (!RadarApi.isConfigured()) return;
  const res = await RadarApi.getCandidates({
    direction: state.candDirFilter,
    decision: state.candDecisionFilter,
  });
  state.candidates = res.candidates || [];
  const pendingCount = state.candidates.filter((c) => c.decision === "PENDING").length;
  $("tab-badge-candidates").textContent = pendingCount > 0 ? `${pendingCount}` : "";

  const run = res.latest_scan_run;
  if (run) {
    $("last-scan-meta").textContent = `最近扫描 ${run.market_date_et} · ${run.candidates_found} 只候选`;
  } else {
    $("last-scan-meta").textContent = "尚未扫描";
  }

  renderCandidates(res.latest_scan_run);
}

function buildRobinhoodChecklist(c) {
  const isBear = c.direction === "BEARISH";
  const optType = isBear ? "Put" : "Call";
  const totalEquity = state.dashboard?.account?.total_equity || 100000;
  const riskTotal = c.recommended_contracts * c.per_spread_max_loss;
  const riskPct = ((riskTotal / totalEquity) * 100).toFixed(2);
  return [
    `=== Options Radar | Robinhood 人工下单核对清单 ===`,
    `标的: ${c.symbol} (${isBear ? "看空 Put Debit Spread" : "看多 Call Debit Spread"})`,
    `到期日: ${c.expiration} (${c.dte} DTE)`,
    `买入腿 (Buy to Open):  ${fmtStrike(c.long_strike)} ${optType}  (Mid ${fmtPrice(c.long_mid)} | OI ${c.long_oi})`,
    `卖出腿 (Sell to Open): ${fmtStrike(c.short_strike)} ${optType}  (Mid ${fmtPrice(c.short_mid)} | OI ${c.short_oi})`,
    `价差宽度 (Width): $${c.width} | 建议限价 (Limit Debit): ${fmtPrice(c.spread_mid)} (Ask ${fmtPrice(c.spread_ask)})`,
    `推荐组数 (Contracts): ${c.recommended_contracts} 组 (预计总最大亏损 ${fmtMoney(riskTotal)} · 占总权益 ${riskPct}%)`,
    `理论最大盈利: ${fmtMoney(c.recommended_contracts * c.per_spread_max_profit)} | 盈亏比: ${c.rr_ratio}:1 | 盈亏平衡: ${fmtPrice(c.breakeven)}`,
    `风控纪律:`,
    `  1) 正股失效止损位: ${fmtPrice(c.invalidation_price)} (${isBear ? "突破向上止损" : "跌破向下止损"})`,
    `  2) 期权硬止损: -${state.settings?.option_stop_pct ?? 40}% | 自动止盈: 本金 +${state.settings?.tp_max_profit_pct ?? 35}% ROI | 最长持有 ${state.settings?.max_hold_trading_days ?? 10} 交易日或剩余 ${state.settings?.min_dte_exit ?? 14} DTE`,
    `免责提示: 请在 Robinhood App 手动核对盘口点差后用 Limit Order 下单。`,
  ].join("\n");
}

function renderCandidates(latestRun) {
  const container = $("candidates-container");
  if (!state.candidates.length) {
    const isCashDay = latestRun && latestRun.candidates_found === 0;
    container.innerHTML = `
      <div class="sheet col-span-full py-14 px-6 text-center space-y-2.5">
        <div class="font-serif-editorial italic text-4xl text-[#161513]">${
          isCashDay ? "Cash is a position." : "Ready for the opening bell."
        }</div>
        <p class="text-xs text-[#5c5850] max-w-md mx-auto leading-relaxed">
          ${
            isCashDay
              ? `最近一次扫描（${latestRun.market_date_et}）未发现同时满足相对强弱、放量与价差赔率的高质量标的，今日空仓观望。`
              : "当前筛选条件下暂无候选信号，点击右上角「立即扫描」开始多空双扫。"
          }
        </p>
      </div>`;
    return;
  }

  const totalEquity = state.dashboard?.account?.total_equity || 100000;

  container.innerHTML = state.candidates
    .map((c, idx) => {
      const isBear = c.direction === "BEARISH";
      const optWord = isBear ? "Put" : "Call";
      const estTotalRisk = c.recommended_contracts * c.per_spread_max_loss;
      const estTotalProfit = c.recommended_contracts * c.per_spread_max_profit;
      const riskPct = totalEquity > 0 ? (estTotalRisk / totalEquity) * 100 : 0;

      const blockedReason = c.execute_blocked_reason || "";
      const blockedBadge = c.execute_blocked_badge || "";
      const decisionTag =
        c.decision === "EXECUTED"
          ? `<span class="tag tag-bull">已执行</span>`
          : c.decision === "SKIPPED"
          ? `<span class="tag tag-shadow">已跳过 · 影子追踪</span>`
          : c.decision === "EXPIRED"
          ? `<span class="tag tag-neutral">已过期</span>`
          : blockedBadge
          ? `<span class="tag tag-neutral" title="${escapeHtml(blockedReason)}">${escapeHtml(blockedBadge)}</span>`
          : `<span class="tag tag-warn">待决策</span>`;

      const rationaleHtml = (c.rationale || [])
        .map((r) => `<li class="text-xs text-[#5c5850] leading-relaxed">· ${escapeHtml(r)}</li>`)
        .join("");

      return `
      <article class="ticket-card flex flex-col justify-between stagger-in" style="animation-delay:${idx * 35}ms">
        <div class="p-6 space-y-4">
          <!-- Quiet Top Header -->
          <div class="flex items-start justify-between gap-3">
            <div>
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-2xl font-bold tracking-tight text-[#161513] mono">${escapeHtml(c.symbol)}</span>
                <span class="tag ${isBear ? "tag-bear" : "tag-bull"}">${isBear ? "做空 Put Spread" : "做多 Call Spread"}</span>
                ${decisionTag}
              </div>
              <div class="flex flex-wrap items-center gap-x-3 gap-y-1 mt-1.5 text-xs mono text-[#5c5850]">
                <span class="text-[#161513] font-medium">${fmtPrice(c.spot_price)}</span>
                <span class="${c.day_chg_pct >= 0 ? "text-profit" : "text-loss"} font-medium">${fmtPct(c.day_chg_pct)}</span>
                <span>RS <strong class="font-medium ${c.rs_vs_qqq_pct >= 0 ? "text-profit" : "text-loss"}">${fmtPct(c.rs_vs_qqq_pct)}</strong></span>
                <span>RVOL <strong class="font-medium text-[#161513]">${Number(c.rvol || 0).toFixed(2)}x</strong></span>
                <span>VWAP ${fmtPrice(c.vwap)}</span>
              </div>
            </div>

            <div class="text-right shrink-0">
              <div class="text-[11px] text-[#938e83]">评分</div>
              <div class="mono text-xl font-semibold text-[#161513]">${Number(c.score).toFixed(0)}</div>
            </div>
          </div>

          <!-- Clean Spread Panel + Minimal Strike Ladder -->
          <div class="rounded-lg bg-[#faf9f6] border border-[#ece9e1] p-4 space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2 text-xs mono">
              <div class="font-medium text-[#161513]">
                ${escapeHtml(c.expiration)} <span class="text-[#938e83]">(${c.dte}d)</span>
                <span class="text-[#d6d2c7] mx-1">·</span>
                Buy ${fmtStrike(c.long_strike)} / Sell ${fmtStrike(c.short_strike)} ${optWord}
              </div>
              <span class="text-[#938e83]">宽 $${c.width}</span>
            </div>

            ${renderStrikeLadderHtml(c)}

            <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-2.5 border-t border-[#ece9e1] text-xs mono">
              <div>
                <div class="text-[11px] font-sans text-[#938e83]">Mid 限价</div>
                <div class="text-[#161513] font-semibold mt-0.5">${fmtPrice(c.spread_mid)} <span class="font-normal text-[#938e83]">(${Number(c.debit_pct_of_width).toFixed(0)}%)</span></div>
              </div>
              <div>
                <div class="text-[11px] font-sans text-[#938e83]">盈亏比</div>
                <div class="text-profit font-semibold mt-0.5">${Number(c.rr_ratio).toFixed(2)} : 1</div>
              </div>
              <div>
                <div class="text-[11px] font-sans text-[#938e83]">盈亏平衡</div>
                <div class="text-[#161513] font-medium mt-0.5">${fmtPrice(c.breakeven)}</div>
              </div>
              <div>
                <div class="text-[11px] font-sans text-[#938e83]">正股止损</div>
                <div class="text-loss font-medium mt-0.5">${fmtPrice(c.invalidation_price)}</div>
              </div>
            </div>
          </div>

          <!-- Auto-Sizing Summary Row -->
          <div class="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 rounded-lg bg-[#faf9f6] border border-[#ece9e1] text-xs">
            <div class="mono text-[#161513]">
              推荐 <strong class="font-semibold">${c.recommended_contracts} 组</strong>
              <span class="text-[#5c5850] ml-1.5">最大亏损 ${fmtMoney(estTotalRisk)} (${riskPct.toFixed(2)}%)</span>
            </div>
            <div class="mono text-profit font-medium">最大盈利 ${fmtMoney(estTotalProfit)}</div>
            ${
              c.sizing_warning
                ? `<div class="w-full text-[11px] text-[#9a6700] bg-[#fbf6e8] border border-[#ecdba8] rounded px-2.5 py-1 mt-1">${escapeHtml(c.sizing_warning)}</div>`
                : ""
            }
          </div>

          ${
            blockedReason
              ? `<div class="text-[11px] text-[#5c5850] bg-[#faf9f6] border border-[#e8e5dd] rounded-md px-3 py-2">${escapeHtml(blockedReason)}</div>`
              : ""
          }

          <!-- Clean Collapsible Rationale -->
          <details class="rationale-toggle">
            <summary class="flex items-center gap-1.5 text-xs text-[#938e83] hover:text-[#161513] transition-colors">
              <span class="chev inline-block transition-transform text-[10px]">▸</span>
              <span>查看入选理由 (${(c.rationale || []).length} 项门禁通过)</span>
            </summary>
            <ul class="mt-2.5 pl-3 space-y-1 border-l border-[#e8e5dd]">${rationaleHtml}</ul>
          </details>
        </div>

        <!-- Clean Action Footer -->
        <div class="px-6 py-3.5 border-t border-[#f0eee8] flex flex-wrap items-center justify-between gap-2">
          <button class="btn btn-ghost btn-checklist" data-id="${c.id}">复制 Robinhood 清单</button>
          <div class="flex items-center gap-2">
            ${
              c.decision === "PENDING"
                ? `
                  <button class="btn btn-ghost btn-skip-cand" data-id="${c.id}">跳过</button>
                  ${
                    blockedReason
                      ? `<button class="btn btn-ghost cursor-not-allowed" disabled title="${escapeHtml(blockedReason)}">${escapeHtml(blockedBadge || "已限开仓")}</button>`
                      : `<button class="btn btn-ink btn-exec-cand" data-id="${c.id}">执行</button>`
                  }
                `
                : `<span class="mono text-[11px] text-[#938e83]">${escapeHtml((c.decided_at || "").replace("T", " ").slice(0, 16))}</span>`
            }
          </div>
        </div>
      </article>`;
    })
    .join("");

  container.querySelectorAll(".btn-checklist").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cand = state.candidates.find((x) => x.id === Number(btn.dataset.id));
      if (!cand) return;
      const text = buildRobinhoodChecklist(cand);
      $("checklist-text").textContent = text;
      openModal("modal-checklist");
      try {
        await navigator.clipboard.writeText(text);
        showToast("已复制清单", `${cand.symbol} 下单核对清单已写入剪贴板`, "INFO");
      } catch {
        // Modal displays full text fallback
      }
    });
  });

  container.querySelectorAll(".btn-exec-cand").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cand = state.candidates.find((x) => x.id === Number(btn.dataset.id));
      if (cand) openExecuteModal(cand);
    });
  });

  container.querySelectorAll(".btn-skip-cand").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.id);
      const cand = state.candidates.find((x) => x.id === id);
      btn.disabled = true;
      try {
        await RadarApi.skipCandidate(id);
        showToast("已转入影子池", `${cand?.symbol || ""} 将按相同纪律后台对照跟踪`, "INFO");
        await refreshAll(true);
      } catch (err) {
        showToast("操作失败", err.message, "WARNING");
      } finally {
        btn.disabled = false;
      }
    });
  });
}

function openExecuteModal(cand) {
  const s = state.settings || {};
  $("exec-candidate-id").value = cand.id;
  $("exec-modal-title").textContent = `确认执行 — ${cand.symbol} ${
    cand.direction === "BEARISH" ? "Put Spread" : "Call Spread"
  }`;
  $("exec-summary-box").innerHTML = `
    <div class="mono font-medium text-[#161513]">${escapeHtml(cand.symbol)} ${escapeHtml(cand.expiration)} (${cand.dte}d) · Buy ${fmtStrike(cand.long_strike)} / Sell ${fmtStrike(cand.short_strike)}</div>
    <div class="mono text-[#5c5850]">Mid ${fmtPrice(cand.spread_mid)} · 推荐 ${cand.recommended_contracts} 组 · 单组最大亏损 ${fmtMoney(cand.per_spread_max_loss)}</div>
  `;
  $("exec-live-sync").checked = false;
  $("exec-contracts").value = Math.max(1, cand.recommended_contracts || 1);
  $("exec-actual-price").value = "";
  $("exec-stock-stop").value = cand.invalidation_price;
  $("exec-opt-stop").value = s.option_stop_pct ?? 40;
  $("exec-tp-pct").value = s.tp_max_profit_pct ?? 35;
  $("exec-max-days").value = s.max_hold_trading_days ?? 10;
  $("exec-notes").value = "";
  openModal("modal-execute");
}

// =========================================================================
// TAB 2: ACTIVE & SHADOW TRACKER POOL
// =========================================================================
async function loadPositions() {
  if (!RadarApi.isConfigured()) return;
  const res = await RadarApi.getPositions({
    status: state.posStatusFilter,
    shadow: state.posShadowFilter,
  });
  state.positions = res.positions || [];
  renderPositions();
}

function calcStockStopProgress(p) {
  const entry = Number(p.entry_spot);
  const spot = Number(p.current_spot ?? entry);
  const stop = Number(p.stock_stop_price);
  const isBear = p.direction === "BEARISH";
  const bufferPct = isBear ? ((stop - spot) / spot) * 100 : ((spot - stop) / spot) * 100;
  const initDist = Math.max(0.01, Math.abs(stop - entry));
  const curDist = isBear ? stop - spot : spot - stop;
  const dangerPct = Math.max(0, Math.min(100, (1 - curDist / initDist) * 100));
  return {
    bufferText: bufferPct >= 0 ? `缓冲 ${bufferPct.toFixed(2)}%` : `已触及止损`,
    pct: dangerPct,
    color: dangerPct >= 75 ? "bg-[#c63737]" : dangerPct >= 45 ? "bg-[#9a6700]" : "bg-[#0d8559]",
  };
}

function renderPositions() {
  const container = $("positions-container");
  if (!state.positions.length) {
    const poolLabel = state.posShadowFilter === 1 ? "影子池" : "执行池";
    const statusLabel = state.posStatusFilter === "OPEN" ? "持仓中" : "已平仓";
    container.innerHTML = `
      <div class="sheet py-14 px-6 text-center space-y-2">
        <div class="font-serif-editorial italic text-3xl text-[#161513]">No positions in view.</div>
        <p class="text-xs text-[#938e83]">${poolLabel}暂无「${statusLabel}」记录，在「今日候选」中执行或跳过即可加入自动盯盘。</p>
      </div>`;
    return;
  }

  container.innerHTML = state.positions
    .map((p, idx) => {
      const isBear = p.direction === "BEARISH";
      const isOpen = p.status === "OPEN";
      const pnl = isOpen ? Number(p.unrealized_pnl || 0) : Number(p.realized_pnl || 0);
      const pnlPct = isOpen ? Number(p.unrealized_pct || 0) : Number(p.realized_pct || 0);

      const stockBar = calcStockStopProgress(p);
      const optStopUsed = Math.max(
        0,
        Math.min(100, pnlPct < 0 ? (Math.abs(pnlPct) / Number(p.option_stop_pct || 40)) * 100 : 0)
      );
      const tpRoiTarget = Number(p.tp_max_profit_pct || 35);
      const tpTargetDollars = Number(p.total_cost_basis || 0) * (tpRoiTarget / 100);
      const tpProgress =
        tpRoiTarget > 0 ? Math.max(0, Math.min(100, (pnlPct / tpRoiTarget) * 100)) : 0;
      const timeProgress = Math.max(
        0,
        Math.min(100, (Number(p.trading_days_held || 0) / Number(p.max_hold_trading_days || 10)) * 100)
      );

      return `
      <article class="ticket-card stagger-in" style="animation-delay:${idx * 35}ms">
        <div class="p-6 space-y-4">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div>
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-xl font-bold text-[#161513] mono">${escapeHtml(p.symbol)}</span>
                <span class="tag ${isBear ? "tag-bear" : "tag-bull"}">${isBear ? "Put Spread" : "Call Spread"}</span>
                ${
                  p.is_shadow
                    ? `<span class="tag tag-shadow">影子追踪</span>`
                    : `<span class="tag ${p.mode === "LIVE_SYNC" ? "tag-warn" : "tag-neutral"}">${
                        p.mode === "LIVE_SYNC" ? "Robinhood 实盘同步" : "模拟追踪"
                      }</span>`
                }
                ${p.is_quote_stale ? `<span class="tag tag-warn">盘口滞后保护中</span>` : ""}
                ${
                  !isOpen
                    ? `<span class="tag ${p.exit_reason === "TAKE_PROFIT" ? "tag-bull" : "tag-bear"}">${escapeHtml(
                        EXIT_LABELS[p.exit_reason] || p.exit_reason || "已平仓"
                      )}</span>`
                    : ""
                }
              </div>
              <div class="mono text-xs text-[#5c5850] mt-1.5">
                ${escapeHtml(p.expiration)} · Buy ${fmtStrike(p.long_strike)} / Sell ${fmtStrike(p.short_strike)}
                · <strong class="text-[#161513] font-medium">${p.contracts} 组</strong>
                · 成本 ${fmtMoney(p.total_cost_basis)} (入场 ${fmtPrice(p.entry_debit)})
              </div>
            </div>

            <div class="text-right mono">
              <div class="text-xl font-semibold ${pnl >= 0 ? "text-profit" : "text-loss"}">${fmtMoney(pnl, true)}</div>
              <div class="text-xs font-medium ${pnlPct >= 0 ? "text-profit" : "text-loss"}">${fmtPct(pnlPct)}</div>
            </div>
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-5 divide-y sm:divide-y-0 sm:divide-x divide-[#ece9e1] rounded-lg bg-[#faf9f6] border border-[#ece9e1] text-xs mono">
            <div class="p-3">
              <div class="text-[11px] font-sans text-[#938e83]">正股现价 / 入场</div>
              <div class="text-[#161513] font-medium mt-0.5">${fmtPrice(isOpen ? p.current_spot : p.exit_spot)} <span class="text-[#938e83]">/ ${fmtPrice(p.entry_spot)}</span></div>
            </div>
            <div class="p-3">
              <div class="text-[11px] font-sans text-[#938e83]">${isOpen ? "Spread 估值" : "结算平仓价"}</div>
              <div class="text-[#161513] font-semibold mt-0.5">${fmtPrice(isOpen ? p.current_spread_mid : p.exit_price)}</div>
            </div>
            <div class="p-3">
              <div class="text-[11px] font-sans text-[#938e83]">保守平仓价</div>
              <div class="text-[#5c5850] font-medium mt-0.5">${fmtPrice(p.current_spread_conservative)}</div>
            </div>
            <div class="p-3">
              <div class="text-[11px] font-sans text-[#938e83]">止盈目标 (+${tpRoiTarget}% ROI)</div>
              <div class="text-profit font-medium mt-0.5">+${fmtMoney(tpTargetDollars)}</div>
            </div>
            <div class="p-3">
              <div class="text-[11px] font-sans text-[#938e83]">剩余 DTE / 已持</div>
              <div class="text-[#161513] font-medium mt-0.5">${p.remaining_dte ?? "--"}d / ${p.trading_days_held} 天</div>
            </div>
          </div>

          <!-- 4 Clean Progress Bars -->
          <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 text-xs">
            <div class="space-y-1.5">
              <div class="flex justify-between">
                <span class="text-[#938e83]">正股止损 (${fmtPrice(p.stock_stop_price)})</span>
                <span class="mono text-[#161513]">${stockBar.bufferText}</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill ${stockBar.color}" style="width: ${stockBar.pct.toFixed(0)}%"></div>
              </div>
            </div>

            <div class="space-y-1.5">
              <div class="flex justify-between">
                <span class="text-[#938e83]">期权止损 (-${p.option_stop_pct}%)</span>
                <span class="mono ${optStopUsed > 60 ? "text-loss" : "text-[#161513]"}">${optStopUsed.toFixed(0)}%</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill ${optStopUsed > 65 ? "bg-[#c63737]" : "bg-[#9a6700]"}" style="width: ${optStopUsed.toFixed(0)}%"></div>
              </div>
            </div>

            <div class="space-y-1.5">
              <div class="flex justify-between">
                <span class="text-[#938e83]">自动止盈 (+${tpRoiTarget}% ROI)</span>
                <span class="mono ${pnlPct >= 0 ? "text-profit" : "text-[#938e83]"}">${pnlPct >= 0 ? `+${pnlPct.toFixed(1)}%` : "0.0%"} / +${tpRoiTarget}%</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill bg-[#0d8559]" style="width: ${tpProgress.toFixed(0)}%"></div>
              </div>
            </div>

            <div class="space-y-1.5">
              <div class="flex justify-between">
                <span class="text-[#938e83]">时间 / DTE (≤${p.min_dte_exit}d)</span>
                <span class="mono text-[#161513]">${p.trading_days_held}/${p.max_hold_trading_days} 天</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill ${timeProgress >= 80 || (p.remaining_dte ?? 99) <= p.min_dte_exit + 3 ? "bg-[#9a6700]" : "bg-[#161513]"}" style="width: ${timeProgress.toFixed(0)}%"></div>
              </div>
            </div>
          </div>

          ${p.notes ? `<div class="text-xs text-[#5c5850] bg-[#faf9f6] px-3 py-2 rounded-md border border-[#ece9e1]">备注：${escapeHtml(p.notes)}</div>` : ""}
        </div>

        ${
          isOpen
            ? `<div class="px-6 py-3 border-t border-[#f0eee8] flex items-center justify-end gap-2">
                <button class="btn btn-ghost btn-edit-rules" data-id="${p.id}">调整风控</button>
                <button class="btn btn-bear-soft btn-manual-close" data-id="${p.id}">手动平仓</button>
              </div>`
            : `<div class="px-6 py-2.5 border-t border-[#f0eee8] mono text-[11px] text-[#938e83] text-right">平仓日期 ${escapeHtml(p.exit_date_et || "")}</div>`
        }
      </article>`;
    })
    .join("");

  container.querySelectorAll(".btn-edit-rules").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pos = state.positions.find((x) => x.id === Number(btn.dataset.id));
      if (!pos) return;
      $("rules-pos-id").value = pos.id;
      $("rules-modal-title").textContent = `调整风控 — ${pos.symbol} #${pos.id}`;
      $("rules-stock-stop").value = pos.stock_stop_price;
      $("rules-opt-stop").value = pos.option_stop_pct;
      $("rules-tp-pct").value = pos.tp_max_profit_pct;
      $("rules-max-days").value = pos.max_hold_trading_days;
      $("rules-min-dte").value = pos.min_dte_exit;
      $("rules-notes").value = pos.notes || "";
      openModal("modal-rules");
    });
  });

  container.querySelectorAll(".btn-manual-close").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pos = state.positions.find((x) => x.id === Number(btn.dataset.id));
      if (!pos) return;
      $("close-pos-id").value = pos.id;
      $("close-modal-title").textContent = `手动平仓 — ${pos.symbol} x${pos.contracts}`;
      $("close-modal-desc").textContent = `当前 Mid 估值 ${fmtPrice(pos.current_spread_mid)}，保守盘口 ${fmtPrice(
        pos.current_spread_conservative
      )}。如已在 Robinhood 平仓，可填入实际成交收回价。`;
      $("close-actual-price").value = "";
      $("close-notes").value = pos.notes || "";
      openModal("modal-close-pos");
    });
  });
}

// =========================================================================
// TAB 3: ANALYTICS & JOURNAL
// =========================================================================
async function loadAnalytics() {
  if (!RadarApi.isConfigured()) return;
  const data = await RadarApi.getAnalytics();
  state.analytics = data;
  renderAnalytics(data);
}

function renderAnalytics(data) {
  const ex = data.executed;
  const sh = data.shadow;
  const alpha = data.human_filter_alpha;

  $("ana-exec-count").textContent = `${ex.closed_count} 已平 / ${ex.open_count} 持仓`;
  $("ana-exec-pnl").textContent = fmtMoney(ex.net_pnl, true);
  $("ana-exec-pnl").className = `mono text-2xl sm:text-3xl font-semibold mt-2 ${ex.net_pnl >= 0 ? "text-profit" : "text-loss"}`;
  $("ana-exec-meta").textContent = `胜率 ${ex.win_rate}% · 盈亏比 ${ex.payoff_ratio} · 期望 ${fmtMoney(ex.expectancy, true)} · 均持 ${ex.avg_hold_days} 天`;

  $("ana-shadow-count").textContent = `${sh.closed_count} 已平 / ${sh.open_count} 持仓`;
  $("ana-shadow-pnl").textContent = fmtMoney(sh.net_pnl, true);
  $("ana-shadow-pnl").className = `mono text-2xl sm:text-3xl font-semibold mt-2 ${sh.net_pnl >= 0 ? "text-profit" : "text-loss"}`;
  $("ana-shadow-meta").textContent = `胜率 ${sh.win_rate}% · 盈亏比 ${sh.payoff_ratio} · 期望 ${fmtMoney(sh.expectancy, true)} · 均持 ${sh.avg_hold_days} 天`;

  $("ana-alpha-delta").textContent = `${fmtMoney(alpha.expectancy_vs_all, true)} / 笔`;
  $("ana-alpha-delta").className = `mono text-2xl sm:text-3xl font-semibold mt-2 ${
    alpha.expectancy_vs_all > 0 ? "text-profit" : alpha.expectancy_vs_all < 0 ? "text-loss" : "text-[#161513]"
  }`;
  $("ana-alpha-verdict").textContent = alpha.verdict;

  renderEquityChart(data.equity_curve || []);
  renderExitReasonChart(data.exit_reason_breakdown || []);
  renderJournalTable(data.closed_trades || []);
}

function renderEquityChart(points) {
  const ctx = $("equity-chart");
  if (!ctx || typeof Chart === "undefined") return;
  if (state.equityChart) state.equityChart.destroy();

  const labels = points.map((p) => p.label);
  const execSeries = points.map((p) => p.executed_equity);
  const allSeries = points.map((p) => p.all_signals_equity);

  state.equityChart = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [
        {
          label: "执行池净值 ($)",
          data: execSeries,
          borderColor: "#0d8559",
          backgroundColor: "rgba(13, 133, 89, 0.06)",
          borderWidth: 2,
          tension: 0.22,
          fill: true,
          pointRadius: 3.5,
          pointBackgroundColor: "#0d8559",
          pointBorderColor: "#ffffff",
          pointBorderWidth: 1.5,
        },
        {
          label: "全量信号基准（执行 + 跳过）",
          data: allSeries,
          borderColor: "#5b4bb7",
          borderDash: [5, 4],
          borderWidth: 1.8,
          tension: 0.22,
          fill: false,
          pointRadius: 3,
          pointBackgroundColor: "#5b4bb7",
          pointBorderColor: "#ffffff",
          pointBorderWidth: 1.5,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          labels: { color: "#5c5850", font: { family: "IBM Plex Sans", size: 11 } },
        },
      },
      scales: {
        x: {
          ticks: { color: "#938e83", font: { family: "IBM Plex Mono", size: 10 } },
          grid: { color: "#f0eee8" },
        },
        y: {
          ticks: {
            color: "#938e83",
            font: { family: "IBM Plex Mono", size: 10 },
            callback: (v) => `$${Number(v).toLocaleString()}`,
          },
          grid: { color: "#f0eee8" },
        },
      },
    },
  });
}

function renderExitReasonChart(breakdown) {
  const ctx = $("exit-reason-chart");
  if (!ctx || typeof Chart === "undefined") return;
  if (state.exitChart) state.exitChart.destroy();

  const labels = breakdown.length ? breakdown.map((b) => b.label) : ["暂无已平仓数据"];
  const counts = breakdown.length ? breakdown.map((b) => b.count) : [1];
  const colors = breakdown.length
    ? breakdown.map((b) => {
        if (b.reason === "TAKE_PROFIT") return "#0d8559";
        if (b.reason === "STOCK_STOP") return "#c63737";
        if (b.reason === "OPTION_STOP") return "#e06c6c";
        if (b.reason === "DTE_STOP") return "#b8860b";
        if (b.reason === "TIME_STOP") return "#5b4bb7";
        if (b.reason === "EOD_CLOSE") return "#d97706";
        return "#938e83";
      })
    : ["#ece9e1"];

  state.exitChart = new Chart(ctx, {
    type: "doughnut",
    data: {
      labels,
      datasets: [{ data: counts, backgroundColor: colors, borderColor: "#ffffff", borderWidth: 2 }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "68%",
      plugins: {
        legend: {
          position: "bottom",
          labels: { color: "#5c5850", font: { family: "IBM Plex Sans", size: 11 }, boxWidth: 10 },
        },
      },
    },
  });
}

function renderJournalTable(trades) {
  const tbody = $("journal-tbody");
  const filtered = trades.filter((t) => {
    if (state.journalPoolFilter === "EXECUTED") return Number(t.is_shadow) === 0;
    if (state.journalPoolFilter === "SHADOW") return Number(t.is_shadow) === 1;
    return true;
  });

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="py-10 text-center text-[#938e83]">暂无已平仓交易记录</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((t) => {
      const pnl = Number(t.realized_pnl || 0);
      const pct = Number(t.realized_pct || 0);
      const optWord = t.direction === "BEARISH" ? "Put" : "Call";
      return `
      <tr class="hover:bg-[#faf9f6] transition-colors whitespace-nowrap">
        <td class="py-3 pl-5 pr-3">
          ${
            t.is_shadow
              ? `<span class="tag tag-shadow">影子池</span>`
              : `<span class="tag tag-bull">执行池</span>`
          }
        </td>
        <td class="py-3 px-3 mono">
          <strong class="text-[#161513] font-semibold">${escapeHtml(t.symbol)}</strong>
          <span class="text-[#5c5850]"> ${escapeHtml(t.expiration)} ${fmtStrike(t.long_strike)}/${fmtStrike(t.short_strike)} ${optWord}</span>
        </td>
        <td class="py-3 px-3 mono text-[#5c5850]">${t.contracts}</td>
        <td class="py-3 px-3 mono text-[#5c5850]">${fmtPrice(t.entry_debit)} → ${fmtPrice(t.exit_price)}</td>
        <td class="py-3 px-3 mono text-[#938e83]">${t.trading_days_held} 天</td>
        <td class="py-3 px-3">
          <span class="tag ${
            t.exit_reason === "TAKE_PROFIT"
              ? "tag-bull"
              : t.exit_reason === "EOD_CLOSE"
              ? "tag-warn"
              : t.exit_reason === "MANUAL"
              ? "tag-neutral"
              : "tag-bear"
          }">
            ${escapeHtml(EXIT_LABELS[t.exit_reason] || t.exit_reason || "--")}
          </span>
        </td>
        <td class="py-3 pl-3 pr-5 text-right mono font-semibold ${pnl >= 0 ? "text-profit" : "text-loss"}">
          ${fmtMoney(pnl, true)} (${fmtPct(pct)})
        </td>
      </tr>`;
    })
    .join("");
}

// =========================================================================
// TAB 4: SETTINGS & SIMULATION
// =========================================================================
async function loadSettings() {
  if (!RadarApi.isConfigured()) return;
  const res = await RadarApi.getSettings();
  const s = res.settings;
  state.settings = s;

  const fieldKeys = [
    "data_provider",
    "webhook_url",
    "starting_capital",
    "risk_per_trade_pct",
    "max_open_risk_pct",
    "max_contracts_cap",
    "option_stop_pct",
    "tp_max_profit_pct",
    "eod_close_mode",
    "eod_keep_winner_min_roi_pct",
    "max_hold_trading_days",
    "min_dte_exit",
    "stock_stop_buffer_pct",
    "slippage_per_leg",
    "fee_per_leg",
    "earnings_blackout_days",
    "min_rs_vs_qqq_pct",
    "min_rvol",
    "dte_min",
    "dte_max",
    "min_leg_oi",
    "max_leg_spread_pct",
    "min_debit_pct_of_width",
    "max_debit_pct_of_width",
  ];
  for (const key of fieldKeys) {
    const el = $(`set-${key}`);
    if (el && s[key] !== undefined && s[key] !== null) {
      el.value = String(s[key]);
    }
  }
  $("set-scheduler_enabled").value = s.scheduler_enabled ? "true" : "false";
  $("set-watchlist").value = (s.watchlist || []).join(", ");

  renderMockPanel(s.data_provider === "mock" ? state.dashboard?.mock_state : null);
}

function renderMockPanel(mockState) {
  const panel = $("mock-sim-panel");
  if (!mockState) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  $("mock-date-badge").textContent = `模拟美东日期 ${mockState.market_date_et}${
    mockState.empty_scan_mode ? " · 空仓日" : ""
  }`;
  const tape = $("mock-ticker-tape");
  tape.innerHTML = Object.entries(mockState.tracked_symbols || {})
    .map(
      ([sym, info]) => `
      <button type="button" class="mock-tape-chip px-2.5 py-1 rounded-md bg-white hover:bg-[#f4f2fc] border border-[#e6e2f5] hover:border-[#5b4bb7]/40 transition-colors cursor-pointer" data-sym="${escapeHtml(sym)}">
        <strong class="text-[#161513] font-semibold">${escapeHtml(sym)}</strong>
        <span class="text-[#5c5850] ml-1">$${Number(info.spot).toFixed(2)}</span>
        <span class="ml-1 ${info.day_chg_pct >= 0 ? "text-profit" : "text-loss"}">${fmtPct(info.day_chg_pct)}</span>
      </button>`
    )
    .join("");

  tape.querySelectorAll(".mock-tape-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("mock-shock-symbol").value = chip.dataset.sym;
    });
  });
}

async function runMockStep(payload, label) {
  try {
    const res = await RadarApi.mockStep(payload);
    renderMockPanel(res.mock_state);
    const closedCount = res.refresh?.closed_count || 0;
    showToast(
      `仿真推演完成 · ${label}`,
      closedCount > 0 ? `自动触发 ${closedCount} 笔持仓平仓！请查看通知中心或复盘统计。` : "已更新最新估值与持仓进度。",
      closedCount > 0 ? "SIGNAL" : "INFO"
    );
    await refreshAll(false);
  } catch (err) {
    showToast("仿真推演失败", err.message, "WARNING");
  }
}

// =========================================================================
// Event Wiring
// =========================================================================
function initEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tab = btn.dataset.tab;
      state.activeTab = tab;
      document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("hidden", p.id !== `tab-${tab}`);
      });
      if (state.connected) {
        if (tab === "candidates") await loadCandidates();
        if (tab === "positions") await loadPositions();
        if (tab === "analytics") await loadAnalytics();
        if (tab === "settings") await loadSettings();
      }
    });
  });

  document.querySelectorAll(".modal-close").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.target));
  });

  $("btn-open-notifications").addEventListener("click", () => $("notif-drawer").classList.remove("hidden"));
  $("btn-close-notifs").addEventListener("click", () => $("notif-drawer").classList.add("hidden"));
  $("notif-drawer").addEventListener("click", (e) => {
    if (e.target === $("notif-drawer")) $("notif-drawer").classList.add("hidden");
  });
  $("btn-read-all-notifs").addEventListener("click", async () => {
    try {
      await RadarApi.readAllNotifications();
      const res = await RadarApi.getNotifications(60);
      processIncomingNotifications(res.notifications || [], 0, true);
    } catch (err) {
      showToast("操作失败", err.message, "WARNING");
    }
  });

  const openConnModal = () => {
    const cfg = RadarApi.getConfig();
    $("conn-url").value = cfg.baseUrl || "";
    $("conn-token").value = cfg.token || "";
    $("conn-test-result").classList.add("hidden");
    openModal("modal-connection");
  };
  $("btn-open-connection").addEventListener("click", openConnModal);
  $("btn-banner-connect").addEventListener("click", openConnModal);

  $("btn-test-conn").addEventListener("click", async () => {
    const box = $("conn-test-result");
    box.className = "mono text-xs p-3 rounded-md bg-[#faf9f6] border border-[#e8e5dd] text-[#5c5850]";
    box.textContent = "正在探测后端连接与 Token 校验...";
    try {
      const res = await RadarApi.testConnection($("conn-url").value, $("conn-token").value);
      box.className = "mono text-xs p-3 rounded-md bg-[#ecf7f2] border border-[#c5e7d7] text-[#0d8559]";
      box.textContent = `连接成功！v${res.health.version} · ${res.health.provider} · ${res.health.market.session}`;
    } catch (err) {
      box.className = "mono text-xs p-3 rounded-md bg-[#fdf1f1] border border-[#f4cccc] text-[#c63737]";
      box.textContent = `连接失败：${err.message}`;
    }
  });

  $("btn-save-conn").addEventListener("click", async () => {
    const url = $("conn-url").value.trim();
    const token = $("conn-token").value.trim();
    if (!url || !token) {
      showToast("配置不完整", "请同时填写 API Base URL 与 Bearer Token", "WARNING");
      return;
    }
    RadarApi.saveConfig(url, token);
    closeModal("modal-connection");
    state.seenNotifIds.clear();
    await refreshAll(false);
    if (state.connected) {
      showToast("已连接后端", `当前数据源：${state.dashboard?.provider || ""}`, "SIGNAL");
    }
  });

  document.querySelectorAll(".cand-dir-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.candDirFilter = btn.dataset.dir;
      document.querySelectorAll(".cand-dir-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      await loadCandidates();
    });
  });

  $("cand-decision-filter").addEventListener("change", async (e) => {
    state.candDecisionFilter = e.target.value;
    await loadCandidates();
  });

  $("btn-run-scan").addEventListener("click", async () => {
    const btn = $("btn-run-scan");
    btn.disabled = true;
    const orig = btn.innerHTML;
    btn.textContent = "扫描中...";
    try {
      const res = await RadarApi.runScan();
      const cnt = res.candidates?.length || 0;
      showToast(
        cnt > 0 ? `扫描完成 · 发现 ${cnt} 只候选` : "扫描完成 · 今日空仓",
        res.scan_run?.note || "",
        cnt > 0 ? "SIGNAL" : "INFO"
      );
      await refreshAll(true);
    } catch (err) {
      showToast("扫描失败", err.message, "WARNING");
    } finally {
      btn.disabled = false;
      btn.innerHTML = orig;
    }
  });

  $("form-execute").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = Number($("exec-candidate-id").value);
    const actualPriceRaw = $("exec-actual-price").value.trim();
    const payload = {
      mode: $("exec-live-sync").checked ? "LIVE_SYNC" : "PAPER",
      contracts: Number($("exec-contracts").value),
      actual_entry_price: actualPriceRaw ? Number(actualPriceRaw) : null,
      stock_stop_price: Number($("exec-stock-stop").value),
      option_stop_pct: Number($("exec-opt-stop").value),
      tp_max_profit_pct: Number($("exec-tp-pct").value),
      max_hold_trading_days: Number($("exec-max-days").value),
      notes: $("exec-notes").value.trim() || null,
    };
    try {
      const res = await RadarApi.executeCandidate(id, payload);
      closeModal("modal-execute");
      showToast(
        `已入池追踪 · ${res.position.symbol} x${res.position.contracts}`,
        `成本 ${fmtMoney(res.position.total_cost_basis)} · 失效止损 ${fmtPrice(res.position.stock_stop_price)}`,
        "PROFIT"
      );
      await refreshAll(true);
    } catch (err) {
      showToast("执行失败", err.message, "WARNING");
    }
  });

  $("btn-copy-checklist-again").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("checklist-text").textContent);
      showToast("已复制", "下单复核清单已复制到剪贴板", "INFO");
    } catch {
      showToast("提示", "请手动选中清单文本复制", "INFO");
    }
  });

  document.querySelectorAll(".pool-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.posShadowFilter = Number(btn.dataset.shadow);
      document.querySelectorAll(".pool-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      await loadPositions();
    });
  });

  document.querySelectorAll(".pos-status-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.posStatusFilter = btn.dataset.status;
      document.querySelectorAll(".pos-status-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      await loadPositions();
    });
  });

  $("btn-refresh-positions").addEventListener("click", async () => {
    const btn = $("btn-refresh-positions");
    btn.disabled = true;
    try {
      const res = await RadarApi.refreshPositions();
      showToast(
        "盯盘刷新完成",
        `检查 ${res.checked_count} 笔持仓，触发自动平仓 ${res.closed_count} 笔（滞后保护 ${res.stale_count} 笔）`,
        res.closed_count > 0 ? "SIGNAL" : "INFO"
      );
      await refreshAll(false);
    } catch (err) {
      showToast("刷新失败", err.message, "WARNING");
    } finally {
      btn.disabled = false;
    }
  });

  $("form-rules").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = Number($("rules-pos-id").value);
    try {
      await RadarApi.updatePositionRules(id, {
        stock_stop_price: Number($("rules-stock-stop").value),
        option_stop_pct: Number($("rules-opt-stop").value),
        tp_max_profit_pct: Number($("rules-tp-pct").value),
        max_hold_trading_days: Number($("rules-max-days").value),
        min_dte_exit: Number($("rules-min-dte").value),
        notes: $("rules-notes").value.trim(),
      });
      closeModal("modal-rules");
      showToast("风控规则已更新", `持仓 #${id} 新风控阈值已生效`, "INFO");
      await loadPositions();
    } catch (err) {
      showToast("更新失败", err.message, "WARNING");
    }
  });

  $("form-close-pos").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = Number($("close-pos-id").value);
    const rawPrice = $("close-actual-price").value.trim();
    try {
      const res = await RadarApi.closePosition(id, {
        actual_exit_price: rawPrice ? Number(rawPrice) : null,
        notes: $("close-notes").value.trim() || null,
      });
      closeModal("modal-close-pos");
      showToast(
        `已平仓 · ${res.position.symbol}`,
        `净盈亏 ${fmtMoney(res.position.realized_pnl, true)} (${fmtPct(res.position.realized_pct)})`,
        res.position.realized_pnl >= 0 ? "PROFIT" : "INFO"
      );
      await refreshAll(true);
    } catch (err) {
      showToast("平仓失败", err.message, "WARNING");
    }
  });

  $("journal-pool-filter").addEventListener("change", (e) => {
    state.journalPoolFilter = e.target.value;
    if (state.analytics) renderJournalTable(state.analytics.closed_trades || []);
  });

  $("btn-export-csv").addEventListener("click", async () => {
    try {
      const blob = await RadarApi.exportAnalyticsCsv();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "options_radar_trades.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast("导出成功", "已下载 options_radar_trades.csv", "INFO");
    } catch (err) {
      showToast("导出失败", err.message, "WARNING");
    }
  });

  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawWatchlist = $("set-watchlist").value
      .split(/[\s,]+/)
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean);

    const payload = {
      data_provider: $("set-data_provider").value,
      scheduler_enabled: $("set-scheduler_enabled").value === "true",
      webhook_url: $("set-webhook_url").value.trim(),
      starting_capital: Number($("set-starting_capital").value),
      risk_per_trade_pct: Number($("set-risk_per_trade_pct").value),
      max_open_risk_pct: Number($("set-max_open_risk_pct").value),
      max_contracts_cap: Number($("set-max_contracts_cap").value),
      option_stop_pct: Number($("set-option_stop_pct").value),
      tp_max_profit_pct: Number($("set-tp_max_profit_pct").value),
      eod_close_mode: $("set-eod_close_mode").value,
      eod_keep_winner_min_roi_pct: Number($("set-eod_keep_winner_min_roi_pct").value),
      max_hold_trading_days: Number($("set-max_hold_trading_days").value),
      min_dte_exit: Number($("set-min_dte_exit").value),
      stock_stop_buffer_pct: Number($("set-stock_stop_buffer_pct").value),
      slippage_per_leg: Number($("set-slippage_per_leg").value),
      fee_per_leg: Number($("set-fee_per_leg").value),
      earnings_blackout_days: Number($("set-earnings_blackout_days").value),
      earnings_filter_enabled: Number($("set-earnings_blackout_days").value) > 0,
      min_rs_vs_qqq_pct: Number($("set-min_rs_vs_qqq_pct").value),
      min_rvol: Number($("set-min_rvol").value),
      dte_min: Number($("set-dte_min").value),
      dte_max: Number($("set-dte_max").value),
      min_leg_oi: Number($("set-min_leg_oi").value),
      max_leg_spread_pct: Number($("set-max_leg_spread_pct").value),
      min_debit_pct_of_width: Number($("set-min_debit_pct_of_width").value),
      max_debit_pct_of_width: Number($("set-max_debit_pct_of_width").value),
      watchlist: rawWatchlist,
      apply_to_open_positions: Boolean($("set-apply_to_open_positions")?.checked),
    };
    try {
      const res = await RadarApi.updateSettings(payload);
      state.settings = res.settings;
      const syncMsg =
        res.synced_open_positions > 0
          ? ` · 已同步 ${res.synced_open_positions} 笔持仓${
              res.refresh?.closed_count ? `（触发平仓 ${res.refresh.closed_count} 笔）` : ""
            }`
          : "";
      showToast(
        "设置已保存",
        `数据源：${res.settings.data_provider} · 止盈 +${res.settings.tp_max_profit_pct}% ROI${syncMsg}`,
        "PROFIT"
      );
      await refreshAll(true);
    } catch (err) {
      showToast("保存失败", err.message, "WARNING");
    }
  });

  $("btn-mock-day1").addEventListener("click", () =>
    runMockStep({ action: "advance_day", days: 1, auto_refresh: true }, "推进 +1 交易日")
  );
  $("btn-mock-day5").addEventListener("click", () =>
    runMockStep({ action: "advance_day", days: 5, auto_refresh: true }, "推进 +5 交易日")
  );
  $("btn-mock-eod").addEventListener("click", () =>
    runMockStep({ action: "eod_close", auto_refresh: true }, "模拟 15:50 ET 尾盘防过夜检查")
  );
  $("btn-mock-empty").addEventListener("click", () => {
    const nextMode = !(state.dashboard?.mock_state?.empty_scan_mode);
    runMockStep(
      { action: "empty_scan_mode", empty_scan: nextMode, auto_refresh: false },
      nextMode ? "开启空仓日行情" : "恢复正常趋势行情"
    );
  });
  $("btn-mock-reset").addEventListener("click", () =>
    runMockStep({ action: "reset", auto_refresh: false }, "重置仿真价格")
  );
  $("btn-mock-shock-apply").addEventListener("click", () => {
    const sym = $("mock-shock-symbol").value.trim().toUpperCase();
    const pct = Number($("mock-shock-pct").value);
    if (!sym || Number.isNaN(pct)) {
      showToast("参数错误", "请输入有效标的与涨跌幅", "WARNING");
      return;
    }
    runMockStep({ action: "shock", symbol: sym, pct_change: pct, auto_refresh: true }, `${sym} ${pct >= 0 ? "+" : ""}${pct}%`);
  });
  document.querySelectorAll(".mock-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sym = btn.dataset.sym;
      const pct = Number(btn.dataset.pct);
      $("mock-shock-symbol").value = sym;
      $("mock-shock-pct").value = pct;
      runMockStep({ action: "shock", symbol: sym, pct_change: pct, auto_refresh: true }, `${sym} ${pct >= 0 ? "+" : ""}${pct}%`);
    });
  });
}

// =========================================================================
// Bootstrap
// =========================================================================
async function boot() {
  initEvents();
  updateEtClock();
  setInterval(updateEtClock, 1000);

  if (!RadarApi.isConfigured()) {
    setConnectedUI(false);
    openModal("modal-connection");
  } else {
    await refreshAll(true);
    if (state.connected) {
      RadarApi.getSettings()
        .then((r) => (state.settings = r.settings))
        .catch(() => {});
    }
  }

  state.pollTimer = setInterval(() => {
    if (state.connected) refreshAll(false);
  }, 30000);
}

boot();
