const els = {
  startBtn: document.querySelector("#startBtn"),
  stopBtn: document.querySelector("#stopBtn"),
  closeAllBtn: document.querySelector("#closeAllBtn"),
  resetBtn: document.querySelector("#resetBtn"),
  syncBtn: document.querySelector("#syncBtn"),
  scanBtn: document.querySelector("#scanBtn"),
  form: document.querySelector("#settingsForm"),
  settingsTabs: document.querySelector("#settingsTabs"),
  runningText: document.querySelector("#runningText"),
  scanText: document.querySelector("#scanText"),
  sourceText: document.querySelector("#sourceText"),
  exchangeBadge: document.querySelector("#exchangeBadge"),
  equityText: document.querySelector("#equityText"),
  availableText: document.querySelector("#availableText"),
  tpCount: document.querySelector("#tpCount"),
  slCount: document.querySelector("#slCount"),
  pnlText: document.querySelector("#pnlText"),
  exposureText: document.querySelector("#exposureText"),
  exposureMeter: document.querySelector("#exposureMeter"),
  drawdownText: document.querySelector("#drawdownText"),
  drawdownMeter: document.querySelector("#drawdownMeter"),
  winRateText: document.querySelector("#winRateText"),
  profitFactorText: document.querySelector("#profitFactorText"),
  scanDurationText: document.querySelector("#scanDurationText"),
  candidateRows: document.querySelector("#candidateRows"),
  cooldownRows: document.querySelector("#cooldownRows"),
  oldReboundWhitelistInput: document.querySelector("#oldReboundWhitelistInput"),
  oldReboundWhitelistAdd: document.querySelector("#oldReboundWhitelistAdd"),
  oldReboundWhitelistItems: document.querySelector("#oldReboundWhitelistItems"),
  positionRows: document.querySelector("#positionRows"),
  historyRows: document.querySelector("#historyRows"),
  eventLog: document.querySelector("#eventLog"),
  momentumChart: document.querySelector("#momentumChart"),
  fundingChart: document.querySelector("#fundingChart"),
  riskChart: document.querySelector("#riskChart"),
  toast: document.querySelector("#toast"),
  chartTooltip: document.querySelector("#chartTooltip"),
};

let currentState = null;
let toastTimer = null;
const chartHitAreas = new WeakMap();

function selectSettingsTab(tab, focus = false) {
  if (!tab || !els.settingsTabs) return;
  for (const item of els.settingsTabs.querySelectorAll('[data-settings-tab]')) {
    const selected = item === tab;
    item.setAttribute('aria-selected', String(selected));
    item.tabIndex = selected ? 0 : -1;
    const panel = document.getElementById(item.getAttribute('aria-controls'));
    if (panel) panel.hidden = !selected;
  }
  if (focus) tab.focus();
}

els.settingsTabs?.addEventListener('click', (event) => {
  selectSettingsTab(event.target.closest('[data-settings-tab]'));
});

els.settingsTabs?.addEventListener('keydown', (event) => {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const tabs = [...els.settingsTabs.querySelectorAll('[data-settings-tab]')];
  const index = tabs.indexOf(document.activeElement);
  if (index < 0) return;
  event.preventDefault();
  const next = event.key === 'Home' ? 0
    : event.key === 'End' ? tabs.length - 1
      : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
  selectSettingsTab(tabs[next], true);
});

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "\"": "&quot;",
    "'": "&#039;",
  })[char]);
}

function showToast(message, type = "info") {
  if (!els.toast) return;
  clearTimeout(toastTimer);
  els.toast.textContent = message;
  els.toast.className = `toast show ${type}`;
  toastTimer = setTimeout(() => {
    els.toast.className = "toast";
  }, type === "error" ? 5200 : 3200);
}

function normalizeLiveTradingToggle() {
  const input = els.form?.elements?.live_trading_enabled;
  const label = input?.closest("label");
  if (!input || !label) return;
  label.classList.add("settings-check", "live-toggle");
  for (const node of [...label.childNodes]) {
    if (node.nodeType === Node.TEXT_NODE && node.textContent.trim()) {
      node.textContent = "";
    }
  }
  let text = label.querySelector("span");
  if (!text) {
    text = document.createElement("span");
    label.appendChild(text);
  }
  text.textContent = "启动实盘交易";
  label.title = "默认关闭。开启后会使用 BINANCE_LIVE_API_KEY 在币安实盘合约账户真实下单。";
}

function normalizeSettingsLabels() {
  normalizeLiveTradingToggle();
  const labelTextMap = {
    margin_per_trade_usdt: "基础开仓保证金 (U)",
    leverage: "最高杠杆上限",
    margin_type: "默认仓位模式（强波动池）",
    pre_start_margin_per_trade_usdt: "预启动保证金 (U)",
    pre_start_leverage: "预启动杠杆上限",
    pre_start_margin_type: "预启动仓位模式",
    pre_start_take_profit_roi_pct: "预启动初始止盈 ROI (%)",
    pre_start_stop_loss_roi_pct: "预启动初始止损 ROI (%)",
    take_profit_roi_pct: "初始止盈 ROI (%)",
    stop_loss_roi_pct: "初始止损 ROI (%)",
    take_profit_trigger_price_type: "止盈触发价格",
    stop_loss_trigger_price_type: "止损触发价格",
    max_candidates_per_scan: "候选币数量",
    shared_pool_max_candidates: "双策略候选数",
    shared_pool_24h_min_pct: "双策略24h涨幅下限 (%)",
    shared_pool_24h_max_pct: "双策略24h涨幅上限 (%)",
    shared_pool_min_quote_volume_usdt: "双策略24h最低成交额 (U)",
    old_rebound_whitelist_enabled: "启用老币反弹涨幅白名单",
    old_rebound_whitelist_min_24h_change_pct: "自动入白名单涨幅阈值 (%)",
    pre_start_volume_15m_min_usdt: "15m单根最低成交额 (U)",
    pre_start_volume_relative_min: "15m相对放量下限 (x)",
    pre_start_volume_growth_min: "后两根/前两根量比 (x)",
    pre_start_volume_taker_min: "15m主动买入下限 (x)",
    pre_start_oi_1h_min_pct: "预启动OI 1h下限 (%)",
    pre_start_funding_abs_max_pct: "预启动资金费率上限 (%)",
    pre_start_top_short_account_max_pct: "预启动 5m 大户空仓账户占比上限 (%)",
    pre_start_market_confirm_min_score: "持续放量确认分阈值",
    tradfi_enabled: "启用股票 TradFi 候选池",
    tradfi_auto_trade_enabled: "允许股票 TradFi 自动开仓",
    tradfi_long_enabled: "启用股票做多",
    tradfi_short_enabled: "启用股票做空",
    tradfi_priority: "多空优先验证",
    tradfi_max_candidates: "TradFi 候选数",
    tradfi_min_quote_volume_usdt: "TradFi 24h 最低成交额 (U)",
    tradfi_min_24h_change_pct: "TradFi 24h 涨幅下限 (%)",
    tradfi_max_4h_change_pct: "TradFi 4h 涨幅上限 (%)",
    tradfi_min_15m_quote_volume_usdt: "TradFi 15m 最低成交额 (U)",
    tradfi_long_margin_per_trade_usdt: "股票做多保证金 (U)",
    tradfi_long_leverage: "股票做多杠杆",
    tradfi_long_margin_type: "股票做多仓位模式",
    tradfi_long_take_profit_roi_pct: "股票做多初始止盈 ROI (%)",
    tradfi_long_stop_loss_roi_pct: "股票做多初始止损 ROI (%)",
    tradfi_short_margin_per_trade_usdt: "股票做空保证金 (U)",
    tradfi_short_leverage: "股票做空杠杆",
    tradfi_short_margin_type: "股票做空仓位模式",
    tradfi_short_take_profit_roi_pct: "股票做空初始止盈 ROI (%)",
    tradfi_short_stop_loss_roi_pct: "股票做空初始止损 ROI (%)",
    old_rebound_short_min_low_distance_pct: "老币距24h低点最小距离 (%)",
    old_rebound_short_min_historical_low_distance_pct: "老币距历史低价最小距离 (%)",
    old_rebound_short_15m_min_pct: "老币15m跌幅下限 (%)",
    signal_score_threshold: "系统分阈值",
    strong_long_24h_min_change_pct: "强波动做多24h涨幅下限 (%)",
    strong_long_enabled: "启用强波动池做多",
    market_confirm_min_score: "市场确认分阈值",
    short_market_confirm_min_score: "做空确认分阈值",
    short_max_24h_high_drawdown_pct: "做空最大回撤限制 (%)",
    kline_15m_limit: "15m K线根数",
    kline_1h_limit: "1h K线根数",
    long_structure_min_score: "做多结构最低分",
    short_structure_min_score: "做空结构最低分",
    market_regime_min_score: "市场环境最低分",
  };
  for (const [name, textValue] of Object.entries(labelTextMap)) {
    const input = els.form?.elements?.[name];
    const label = input?.closest("label");
    if (!label) continue;
    for (const node of [...label.childNodes]) {
      if (node.nodeType === Node.TEXT_NODE && node.textContent.trim()) node.textContent = `${textValue} `;
    }
  }
  const toggles = {
    old_rebound_short_enabled: "启用老币反弹做空池",
    take_profit_cooldown_enabled: "启用止盈冷静期",
    market_regime_filter_enabled: "启用市场环境过滤",
    long_structure_confirmation_enabled: "启用做多结构确认",
    short_structure_confirmation_enabled: "启用做空结构确认",
    pre_start_long_enabled: "启用持续放量做多观察池",
    pre_start_volume_auto_trade_enabled: "允许持续放量池自动开仓",
    strong_long_enabled: "启用强波动池做多",
    strong_short_enabled: "启用强波动池做空",
  };
  for (const [name, textValue] of Object.entries(toggles)) {
    const input = els.form?.elements?.[name];
    const label = input?.closest("label");
    if (!label) continue;
    label.classList.add("settings-check");
    for (const node of [...label.childNodes]) {
      if (node.nodeType === Node.TEXT_NODE && node.textContent.trim()) node.textContent = "";
    }
    let text = label.querySelector("span");
    if (!text) {
      text = document.createElement("span");
      label.appendChild(text);
    }
    text.textContent = textValue;
  }
  const preStartLongLabel = els.form?.elements?.pre_start_long_enabled?.closest("label");
  if (preStartLongLabel) {
    preStartLongLabel.title = "只开启候选观察。以最近4根已收盘15m成交额持续放大、价格推进和主动买入为信号。";
  }
  const poolPriorityLabel = els.form?.elements?.shared_pool_priority?.closest("label");
  if (poolPriorityLabel) {
    poolPriorityLabel.title = "两个策略都开启时，同一个候选先验证选中的策略；未通过才验证另一个。每个币每轮最多开一单，不会同时开多空。";
  }
  const volumeTradeLabel = els.form?.elements?.pre_start_volume_auto_trade_enabled?.closest("label");
  if (volumeTradeLabel) {
    volumeTradeLabel.title = "默认关闭；开启后本池通过确认可自动开仓。";
  }
  const preStartConfirmLabel = els.form?.elements?.pre_start_market_confirm_min_score?.closest("label");
  if (preStartConfirmLabel) {
    preStartConfirmLabel.title = "持续放量做多池的确认分阈值，默认6.5；仅调整分数，不能跳过量价硬条件。";
  }
  const preStartMarginLabel = els.form?.elements?.pre_start_margin_per_trade_usdt?.closest("label");
  if (preStartMarginLabel) {
    preStartMarginLabel.title = "仅用于持续放量做多池的单笔开仓保证金；初始止盈止损可在旁边单独设置。";
  }
  const preStartLeverageLabel = els.form?.elements?.pre_start_leverage?.closest("label");
  if (preStartLeverageLabel) {
    preStartLeverageLabel.title = "仅用于预启动做多池的杠杆上限。交易所不支持时仍会自动降档。";
  }
  for (const name of ["pre_start_take_profit_roi_pct", "pre_start_stop_loss_roi_pct"]) {
    const label = els.form?.elements?.[name]?.closest("label");
    if (label) label.title = "仅对以后新开的持续放量做多池订单生效。这里是仓位ROI百分比，不是币价涨跌百分比；现有订单保护单不自动修改。";
  }
  for (const name of ["tradfi_long_take_profit_roi_pct", "tradfi_long_stop_loss_roi_pct",
                      "tradfi_short_take_profit_roi_pct", "tradfi_short_stop_loss_roi_pct"]) {
    const label = els.form?.elements?.[name]?.closest("label");
    if (label) label.title = "仅对以后新开的股票 TradFi 订单生效。这里是仓位ROI百分比，不是价格涨跌百分比；现有保护单不自动修改。";
  }
  const marginTypeLabel = els.form?.elements?.margin_type?.closest("label");
  if (marginTypeLabel) {
    marginTypeLabel.title = "强波动池使用此模式；老币反弹、预启动和股票 TradFi 池有自己的仓位模式。全仓会共用账户保证金。";
  }
  for (const name of ["pre_start_margin_type", "old_rebound_short_margin_type",
                      "tradfi_long_margin_type", "tradfi_short_margin_type"]) {
    const label = els.form?.elements?.[name]?.closest("label");
    if (label) label.title = "只影响该策略池以后新开的订单。全仓共用账户保证金；币安通常不允许直接改变已有持仓币种的仓位模式。";
  }
  for (const name of ["take_profit_trigger_price_type", "stop_loss_trigger_price_type"]) {
    const label = els.form?.elements?.[name]?.closest("label");
    if (label) label.title = "所有策略池共用，只影响以后新开的保护单。标记价和最新价是触发依据；触发后按市价平仓，实际成交价可能不同。";
  }

  const systemScoreLabel = els.form?.elements?.signal_score_threshold?.closest("label");
  if (systemScoreLabel) {
    systemScoreLabel.title = "强波动池系统分最低门槛，默认4.0。调高会减少候选继续进入真实K线、结构分和市场确认分；调低会更激进。";
  }
  const strongLongMinChangeLabel = els.form?.elements?.strong_long_24h_min_change_pct?.closest("label");
  if (strongLongMinChangeLabel) {
    strongLongMinChangeLabel.title = "只作用于强波动池做多候选。设置20表示24h涨幅低于20%的币不会进入强波动做多候选；预启动池和做空池不受影响。默认0。";
  }
  const strongLongEnabledLabel = els.form?.elements?.strong_long_enabled?.closest("label");
  if (strongLongEnabledLabel) {
    strongLongEnabledLabel.title = "只控制强波动池做多候选。关闭后不筛选强波动做多币；持续放量做多池仍按自己的开关独立运行。";
  }
  const strongShortEnabledLabel = els.form?.elements?.strong_short_enabled?.closest("label");
  if (strongShortEnabledLabel) {
    strongShortEnabledLabel.title = "只控制强波动池里的24h下跌做空候选。关闭后不再筛选强波动做空币；老币反弹做空池仍按自己的开关独立运行。";
  }
  const marketConfirmLabel = els.form?.elements?.market_confirm_min_score?.closest("label");
  if (marketConfirmLabel) {
    marketConfirmLabel.title = "妖币强波动池做多的第三关阈值，满分10分。分数越高越保守，默认7.0。";
  }
  const shortMarketConfirmLabel = els.form?.elements?.short_market_confirm_min_score?.closest("label");
  if (shortMarketConfirmLabel) {
    shortMarketConfirmLabel.title = "妖币强波动池做空的第三关阈值。做空更看重结构破坏，建议比做多略高，例如7.5。";
  }
  const shortMaxDrawdownLabel = els.form?.elements?.short_max_24h_high_drawdown_pct?.closest("label");
  if (shortMaxDrawdownLabel) {
    shortMaxDrawdownLabel.title = "当前价相对24h最高价的最大允许回撤。超过该值时，即使做空结构和确认分达标，也会禁止追空，默认75%。";
  }
  const kline15mLimitLabel = els.form?.elements?.kline_15m_limit?.closest("label");
  if (kline15mLimitLabel) {
    kline15mLimitLabel.title = "候选通过系统分粗筛后，拉取真实15m K线的根数。默认40根。";
  }
  const kline1hLimitLabel = els.form?.elements?.kline_1h_limit?.closest("label");
  if (kline1hLimitLabel) {
    kline1hLimitLabel.title = "候选通过系统分粗筛后，拉取真实1h K线的根数。默认10根。";
  }
  const longStructureLabel = els.form?.elements?.long_structure_confirmation_enabled?.closest("label");
  if (longStructureLabel) {
    longStructureLabel.title = "开启后，做多候选还要通过上涨结构确认；只过滤明显跌破结构、放量滞涨、主动买入不足等坏结构，不惩罚妖币常见强势过热。";
  }
  const shortStructureLabel = els.form?.elements?.short_structure_confirmation_enabled?.closest("label");
  if (shortStructureLabel) {
    shortStructureLabel.title = "默认开启。关闭后，做空候选不再检查做空结构破坏分，但仍会经过做空最大回撤、市场环境、市场确认分和风控。";
  }
  const longStructureScoreLabel = els.form?.elements?.long_structure_min_score?.closest("label");
  if (longStructureScoreLabel) {
    longStructureScoreLabel.title = "做多结构确认满分按4分理解，默认2.5；分数越低代表上涨结构越可能已经被破坏。";
  }
  const shortStructureScoreLabel = els.form?.elements?.short_structure_min_score?.closest("label");
  if (shortStructureScoreLabel) {
    shortStructureScoreLabel.title = "做空结构破坏确认最低分，默认4.0。调高会减少追空，调低会放宽做空结构门槛。";
  }
  const marketRegimeLabel = els.form?.elements?.market_regime_filter_enabled?.closest("label");
  if (marketRegimeLabel) {
    marketRegimeLabel.title = "开启后，系统会结合BTC/ETH短线方向和全市场涨跌家数判断顺风/逆风；明显逆风时跳过对应方向开仓。";
  }
  const marketRegimeMinLabel = els.form?.elements?.market_regime_min_score?.closest("label");
  if (marketRegimeMinLabel) {
    marketRegimeMinLabel.title = "市场环境分低于该值时，认为当前方向逆风，系统不新增对应方向仓位。默认4.5。";
  }
  const takeProfitCooldownLabel = els.form?.elements?.take_profit_cooldown_enabled?.closest("label");
  if (takeProfitCooldownLabel) {
    takeProfitCooldownLabel.title = "关闭后，止盈/盈利平仓不会进入冷静期；止损/亏损平仓仍然一定进入冷静期。";
  }
  const cooldownMinutesLabel = els.form?.elements?.stop_loss_cooldown_minutes?.closest("label");
  if (cooldownMinutesLabel) {
    cooldownMinutesLabel.title = "同币种平仓后的冷却时长，单位分钟；止损/亏损始终使用这个时间，止盈/盈利在启用止盈冷静期时使用这个时间。默认60分钟。";
  }
}

async function runAction(button, pendingText, successText, fn) {
  const originalText = button ? button.innerHTML : "";
  try {
    if (button) button.disabled = true;
    showToast(pendingText, "info");
    const result = await fn();
    if (result && result.ok === false) {
      showToast(result.error || "操作失败", "error");
      return result;
    }
    showToast(successText, "success");
    return result;
  } catch (error) {
    showToast(error.message || "操作失败", "error");
    throw error;
  } finally {
    if (button) {
      button.disabled = false;
      button.innerHTML = originalText;
    }
  }
}

function money(value) {
  return `${Number(value || 0).toFixed(2)} U`;
}

function pct(value) {
  return `${Number(value || 0).toFixed(2)}%`;
}

function signedPct(value) {
  const n = Number(value || 0);
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function compactUsd(value) {
  const n = Number(value || 0);
  if (n >= 1_000_000_000) return `$${(n / 1_000_000_000).toFixed(2)}B`;
  if (n >= 1_000_000) return `$${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `$${(n / 1_000).toFixed(1)}K`;
  return `$${n.toFixed(0)}`;
}

function ratio(value) {
  return Number(value || 0).toFixed(2);
}

function price(value) {
  const n = Number(value || 0);
  if (n >= 100) return n.toFixed(2);
  if (n >= 1) return n.toFixed(4);
  return n.toFixed(6);
}

function priceOrDash(value) {
  const n = Number(value || 0);
  return n > 0 ? `${price(n)} U` : "-";
}

function titleText(value) {
  return escapeHtml(value || "-").replace(/\n/g, "&#10;");
}

function sidePill(side) {
  const label = side === "LONG" ? "多" : "空";
  const cls = side === "LONG" ? "long" : "short";
  return `<span class="pill ${cls}">${label}</span>`;
}

function signedClass(value) {
  const n = Number(value || 0);
  if (n > 0) return "positive";
  if (n < 0) return "negative";
  return "";
}

function accountModeLabel(config = currentState?.config) {
  return config?.live_trading_enabled ? "实盘" : "模拟仓";
}

function clampPct(value) {
  return Math.max(0, Math.min(100, Number(value || 0)));
}

function formatDate(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

async function refresh() {
  try {
    currentState = await api("/api/state");
    normalizeSettingsLabels();
    render(currentState);
  } catch (error) {
    els.scanText.textContent = "连接服务失败";
    els.sourceText.textContent = error.message;
  }
}

function scanStageLabel(stage) {
  const labels = {
    starting: "启动",
    fetch_tickers: "读取行情",
    update_future_returns: "回填复盘",
    sync_exchange: "同步实盘",
    build_signals: "生成信号",
    open_positions: "执行开仓",
    timeout: "上一轮超时",
    idle: "空闲",
  };
  return labels[String(stage || "idle")] || String(stage || "-");
}

function updatePreStartOrderToggles() {
  const reverse = els.form.elements.pre_start_long_reverse_orders_enabled;
  const dual = els.form.elements.pre_start_dual_orders_enabled;
  if (!reverse || !dual) return;
  reverse.disabled = dual.checked && !reverse.checked;
  dual.disabled = reverse.checked && !dual.checked;
}

function render(payload) {
  const { state, metrics, config } = payload;
  const modeLabel = accountModeLabel(config);
  if (els.syncBtn && !els.syncBtn.disabled) {
    els.syncBtn.innerHTML = `<span class="button-icon">↻</span>同步${modeLabel}`;
  }
  els.runningText.textContent = state.running ? "运行中" : "已停止";
  els.runningText.className = state.running ? "positive" : "danger";

  if (state.running && state.scan_in_progress) {
    els.scanText.textContent = `扫描中：${scanStageLabel(state.scan_stage)}`;
  } else if (state.running && state.next_scan_at) {
    const remain = Math.max(0, Math.round(state.next_scan_at - Date.now() / 1000));
    els.scanText.textContent = `倒计时 ${remain}s`;
  } else if (state.running) {
    els.scanText.textContent = state.last_scan_at ? "等待下轮" : "准备扫描";
  } else {
    els.scanText.textContent = state.last_scan_at ? "已停止" : "尚未扫描";
  }
  els.sourceText.textContent = `行情源：${state.market_source || "-"}`;
  if (state.exchange_status && state.exchange_status !== "unknown") {
    els.sourceText.textContent += ` / ${modeLabel}：${state.exchange_status}`;
  }
  const exchangeStatus = state.exchange_status || "unknown";
  els.exchangeBadge.textContent = exchangeStatus === "connected" ? `${modeLabel}已连接` : `${modeLabel}待同步`;
  els.exchangeBadge.className = `version ${exchangeStatus === "connected" ? "connected" : "offline"}`;

  els.equityText.textContent = money(metrics.equity_usdt);
  els.availableText.textContent = money(metrics.available_margin_usdt);
  els.tpCount.textContent = `${state.take_profit_count || 0} 次`;
  els.slCount.textContent = `${state.stop_loss_count || 0} 次`;
  els.pnlText.textContent = `${Number(metrics.total_pnl_usdt || 0) >= 0 ? "+" : ""}${money(metrics.total_pnl_usdt)}`;
  els.pnlText.className = signedClass(metrics.total_pnl_usdt);
  els.exposureText.textContent = pct(metrics.exposure_pct);
  els.exposureText.className = Number(metrics.exposure_pct || 0) > Number(config.max_exposure_pct || 65) * 0.8 ? "danger" : "positive";
  els.exposureMeter.style.width = `${clampPct(metrics.exposure_pct)}%`;
  els.drawdownText.textContent = pct(metrics.max_drawdown_pct);
  els.drawdownMeter.style.width = `${clampPct(metrics.max_drawdown_pct)}%`;
  els.winRateText.textContent = pct(metrics.win_rate_pct);
  els.profitFactorText.textContent = Number(metrics.profit_factor || 0).toFixed(2);
  els.scanDurationText.textContent = `${Number(state.last_scan_duration_sec || 0).toFixed(2)} s`;

  for (const [key, value] of Object.entries(config)) {
    const input = els.form.elements[key];
    if (input && document.activeElement !== input) {
      if (input.type === "checkbox") {
        input.checked = Boolean(value);
      } else {
        input.value = Array.isArray(value) ? value.join(", ") : value;
      }
    }
  }

  updatePreStartOrderToggles();
  renderOldReboundWhitelist(config.old_rebound_whitelist_symbols || []);
  renderCandidates(state.candidates || []);
  renderCooldowns(state.stop_loss_cooldowns || []);
  renderPositions(state.positions || []);
  renderHistory(state.trade_history || []);
  renderEvents(state.events || []);
  renderCharts((state.candidates || []).filter((row) => !row.scan_deferred));
}

function setupCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  canvas.width = Math.max(1, Math.round(rect.width * dpr));
  canvas.height = Math.max(1, Math.round(rect.height * dpr));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, width: rect.width, height: rect.height };
}

function clearChart(ctx, width, height) {
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "rgba(5, 17, 34, 0.14)";
  ctx.fillRect(0, 0, width, height);
}

function drawGrid(ctx, x, y, width, height) {
  ctx.strokeStyle = "rgba(120, 170, 230, 0.13)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i += 1) {
    const yy = y + (height / 4) * i;
    ctx.beginPath();
    ctx.moveTo(x, yy);
    ctx.lineTo(x + width, yy);
    ctx.stroke();
  }
}

function drawLegend(ctx, items, x, y) {
  let offset = 0;
  ctx.font = "12px Microsoft YaHei, Arial";
  for (const item of items) {
    ctx.fillStyle = item.color;
    ctx.beginPath();
    ctx.roundRect(x + offset, y - 8, 18, 6, 3);
    ctx.fill();
    ctx.fillStyle = "#8ea5c8";
    ctx.fillText(item.label, x + offset + 25, y);
    offset += ctx.measureText(item.label).width + 58;
  }
}

function setChartHits(canvas, hits) {
  if (!canvas) return;
  chartHitAreas.set(canvas, hits);
}

function showChartTooltip(event, html) {
  if (!els.chartTooltip) return;
  els.chartTooltip.innerHTML = html;
  els.chartTooltip.classList.add("show");
  els.chartTooltip.setAttribute("aria-hidden", "false");
  const tooltipRect = els.chartTooltip.getBoundingClientRect();
  const gap = 14;
  let left = event.clientX + gap;
  let top = event.clientY + gap;
  if (left + tooltipRect.width > window.innerWidth - 10) {
    left = event.clientX - tooltipRect.width - gap;
  }
  if (top + tooltipRect.height > window.innerHeight - 10) {
    top = event.clientY - tooltipRect.height - gap;
  }
  els.chartTooltip.style.left = `${Math.max(10, left)}px`;
  els.chartTooltip.style.top = `${Math.max(10, top)}px`;
}

function hideChartTooltip() {
  if (!els.chartTooltip) return;
  els.chartTooltip.classList.remove("show");
  els.chartTooltip.setAttribute("aria-hidden", "true");
}

function bindChartTooltip(canvas) {
  if (!canvas) return;
  canvas.addEventListener("mousemove", (event) => {
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const hits = chartHitAreas.get(canvas) || [];
    const hit = hits.find((item) => x >= item.x && x <= item.x + item.w && y >= item.y && y <= item.y + item.h);
    if (hit) {
      canvas.style.cursor = "crosshair";
      showChartTooltip(event, hit.html);
    } else {
      canvas.style.cursor = "";
      hideChartTooltip();
    }
  });
  canvas.addEventListener("mouseleave", () => {
    canvas.style.cursor = "";
    hideChartTooltip();
  });
}

function tooltipRows(title, rows) {
  const body = rows
    .map(([label, value, cls = ""]) => `<div><span>${escapeHtml(label)}</span><strong class="${cls}">${escapeHtml(value)}</strong></div>`)
    .join("");
  return `<b>${escapeHtml(title)}</b>${body}`;
}

function chartRows(rows) {
  return rows.slice(0, 8).map((row) => ({
    symbol: String(row.symbol || "").replace("USDT", ""),
    fullSymbol: row.symbol || "",
    side: row.side || "",
    score: Number(row.score || 0),
    confirmScore: Number(row.analyzer_confidence_pct || 0) / 10,
    price: Number(row.change_24h_pct || 0),
    price4h: Number(row.change_4h_pct || 0),
    price1h: Number(row.change_1h_pct || 0),
    oi: Number(row.open_interest_24h_pct || 0),
    oiValue: Number(row.open_interest_usdt || 0),
    oi4h: Number(row.open_interest_4h_pct || 0),
    oi1h: Number(row.open_interest_1h_pct || 0),
    volumeRatio: Number(row.volume_4h_ratio || row.volume_ratio || 0),
    funding: Number(row.funding_rate_pct || 0),
    ls: Number(row.long_short_ratio || 0),
    taker: Number(row.taker_long_short_ratio || 0),
    oiVolume: Number(row.oi_volume_ratio || 0),
    risk: row.risk_level || "正常",
  }));
}

function scaleValue(value, maxAbs, height) {
  if (!maxAbs) return height / 2;
  return height / 2 - (value / maxAbs) * (height * 0.42);
}

function drawMomentumChart(rows) {
  if (!els.momentumChart) return;
  const data = chartRows(rows);
  const { ctx, width, height } = setupCanvas(els.momentumChart);
  clearChart(ctx, width, height);
  setChartHits(els.momentumChart, []);
  const pad = { left: 38, right: 18, top: 16, bottom: 28 };
  const chartW = width - pad.left - pad.right;
  const chartH = height - pad.top - pad.bottom;
  drawGrid(ctx, pad.left, pad.top, chartW, chartH);
  drawLegend(ctx, [{ label: "24h涨跌", color: "#31e981" }, { label: "OI 24h", color: "#3aa8ff" }], pad.left, 12);
  if (!data.length) return;
  const maxAbs = Math.max(8, ...data.flatMap((d) => [Math.abs(d.price), Math.abs(d.oi)]));
  const step = chartW / data.length;
  const zeroY = pad.top + chartH / 2;
  const hits = [];
  ctx.strokeStyle = "rgba(180, 205, 240, 0.24)";
  ctx.beginPath();
  ctx.moveTo(pad.left, zeroY);
  ctx.lineTo(pad.left + chartW, zeroY);
  ctx.stroke();
  ctx.fillStyle = "#6f86aa";
  ctx.font = "10px Microsoft YaHei, Arial";
  ctx.textAlign = "left";
  ctx.fillText("0", 8, zeroY + 3);
  ctx.fillText(`+/-${maxAbs.toFixed(1)}%`, 8, pad.top + 4);

  data.forEach((d, i) => {
    const cx = pad.left + step * i + step / 2;
    const barW = Math.max(8, step * 0.26);
    const y = pad.top + scaleValue(d.price, maxAbs, chartH);
    const top = Math.min(y, zeroY);
    const barH = Math.max(2, Math.abs(zeroY - y));
    const grad = ctx.createLinearGradient(0, top, 0, top + barH);
    grad.addColorStop(0, d.price >= 0 ? "rgba(49, 233, 129, 0.92)" : "rgba(255, 82, 104, 0.92)");
    grad.addColorStop(1, d.price >= 0 ? "rgba(49, 233, 129, 0.12)" : "rgba(255, 82, 104, 0.12)");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.roundRect(cx - barW / 2, top, barW, barH, 4);
    ctx.fill();
    ctx.fillStyle = "#8ea5c8";
    ctx.font = "11px Microsoft YaHei, Arial";
    ctx.textAlign = "center";
    ctx.fillText(d.symbol.slice(0, 6), cx, height - 8);
    hits.push({
      x: Math.max(0, cx - step / 2),
      y: pad.top,
      w: step,
      h: chartH,
      html: tooltipRows(d.fullSymbol || d.symbol, [
        ["方向/总分", `${d.side || "-"} / ${d.score.toFixed(1)}`],
        ["市场确认分", `${d.confirmScore.toFixed(1)}/10`],
        ["24h涨跌", signedPct(d.price), signedClass(d.price)],
        ["4h / 1h", `${signedPct(d.price4h)} / ${signedPct(d.price1h)}`],
        ["OI规模", compactUsd(d.oiValue)],
        ["OI 24h", signedPct(d.oi), signedClass(d.oi)],
        ["OI 4h / 1h", `${signedPct(d.oi4h)} / ${signedPct(d.oi1h)}`],
        ["4h量能", `${d.volumeRatio.toFixed(1)}x`],
      ]),
    });
  });

  ctx.strokeStyle = "#3aa8ff";
  ctx.lineWidth = 2;
  ctx.beginPath();
  data.forEach((d, i) => {
    const cx = pad.left + step * i + step / 2;
    const y = pad.top + scaleValue(d.oi, maxAbs, chartH);
    if (i === 0) ctx.moveTo(cx, y);
    else ctx.lineTo(cx, y);
  });
  ctx.stroke();
  data.forEach((d, i) => {
    const cx = pad.left + step * i + step / 2;
    const y = pad.top + scaleValue(d.oi, maxAbs, chartH);
    ctx.fillStyle = "#3aa8ff";
    ctx.beginPath();
    ctx.arc(cx, y, 3, 0, Math.PI * 2);
    ctx.fill();
  });
  setChartHits(els.momentumChart, hits);
}

function drawFundingChart(rows) {
  if (!els.fundingChart) return;
  const data = chartRows(rows).slice(0, 6);
  const { ctx, width, height } = setupCanvas(els.fundingChart);
  clearChart(ctx, width, height);
  setChartHits(els.fundingChart, []);
  const pad = { left: 38, right: 18, top: 18, bottom: 28 };
  const chartW = width - pad.left - pad.right;
  const chartH = height - pad.top - pad.bottom;
  drawGrid(ctx, pad.left, pad.top, chartW, chartH);
  drawLegend(ctx, [{ label: "资金费率", color: "#ffc64b" }, { label: "多空比", color: "#54e7ff" }], pad.left, 12);
  if (!data.length) return;
  const maxFunding = Math.max(0.02, ...data.map((d) => Math.abs(d.funding)));
  const step = chartW / data.length;
  const hits = [];
  const zeroY = pad.top + chartH / 2;
  ctx.strokeStyle = "rgba(180, 205, 240, 0.24)";
  ctx.beginPath();
  ctx.moveTo(pad.left, zeroY);
  ctx.lineTo(pad.left + chartW, zeroY);
  ctx.stroke();
  ctx.fillStyle = "#6f86aa";
  ctx.font = "10px Microsoft YaHei, Arial";
  ctx.textAlign = "left";
  ctx.fillText("FR 0", 5, zeroY + 3);
  data.forEach((d, i) => {
    const cx = pad.left + step * i + step / 2;
    const barH = Math.min(chartH * 0.86, Math.abs(d.funding) / maxFunding * chartH * 0.72);
    ctx.fillStyle = d.funding >= 0 ? "rgba(49, 233, 129, 0.78)" : "rgba(255, 82, 104, 0.78)";
    ctx.beginPath();
    ctx.roundRect(cx - 8, d.funding >= 0 ? zeroY - barH : zeroY, 16, barH, 5);
    ctx.fill();
    const ratioY = pad.top + chartH - Math.min(chartH, d.ls / 3 * chartH);
    ctx.fillStyle = "#54e7ff";
    ctx.beginPath();
    ctx.arc(cx, ratioY, 4, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#8ea5c8";
    ctx.font = "11px Microsoft YaHei, Arial";
    ctx.textAlign = "center";
    ctx.fillText(d.symbol.slice(0, 5), cx, height - 8);
    hits.push({
      x: Math.max(0, cx - step / 2),
      y: pad.top,
      w: step,
      h: chartH,
      html: tooltipRows(d.fullSymbol || d.symbol, [
        ["方向/风险", `${d.side || "-"} / ${d.risk}`],
        ["资金费率 8h", signedPct(d.funding), signedClass(d.funding)],
        ["账户多空比", ratio(d.ls)],
        ["主动买卖比", ratio(d.taker)],
        ["OI/成交额", ratio(d.oiVolume)],
        ["24h涨跌", signedPct(d.price), signedClass(d.price)],
        ["OI 24h", signedPct(d.oi), signedClass(d.oi)],
      ]),
    });
  });
  setChartHits(els.fundingChart, hits);
}

function drawRiskChart(rows) {
  if (!els.riskChart) return;
  const data = chartRows(rows);
  const { ctx, width, height } = setupCanvas(els.riskChart);
  clearChart(ctx, width, height);
  setChartHits(els.riskChart, []);
  const counts = { 正常: 0, 注意: 0, 危险: 0 };
  data.forEach((row) => {
    counts[row.risk] = (counts[row.risk] || 0) + 1;
  });
  const total = Math.max(1, Object.values(counts).reduce((sum, n) => sum + n, 0));
  const colors = { 正常: "#31e981", 注意: "#ffc64b", 危险: "#ff5268" };
  const cx = width * 0.42;
  const cy = height * 0.5;
  const radius = Math.min(width, height) * 0.31;
  let start = -Math.PI / 2;
  const hits = [];
  for (const key of ["正常", "注意", "危险"]) {
    const angle = (counts[key] / total) * Math.PI * 2;
    ctx.strokeStyle = colors[key];
    ctx.lineWidth = 18;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, start, start + angle);
    ctx.stroke();
    hits.push({
      x: cx - radius - 16,
      y: cy - radius - 16,
      w: radius * 2 + 32,
      h: radius * 2 + 32,
      html: tooltipRows("风险分布", [
        ["正常", `${counts["正常"]} 个`],
        ["注意", `${counts["注意"]} 个`],
        ["危险", `${counts["危险"]} 个`],
        ["来源", "当前候选表前 8"],
      ]),
    });
    start += angle;
  }
  ctx.fillStyle = "#f1f7ff";
  ctx.font = "700 24px Microsoft YaHei, Arial";
  ctx.textAlign = "center";
  ctx.fillText(`${total}`, cx, cy + 8);
  ctx.font = "12px Microsoft YaHei, Arial";
  ctx.fillStyle = "#8ea5c8";
  ctx.fillText("候选", cx, cy + 28);
  let y = 68;
  ctx.textAlign = "left";
  for (const key of ["正常", "注意", "危险"]) {
    ctx.fillStyle = colors[key];
    ctx.beginPath();
    ctx.roundRect(width * 0.68, y - 10, 18, 7, 3);
    ctx.fill();
    ctx.fillStyle = "#b8c9e7";
    ctx.font = "13px Microsoft YaHei, Arial";
    ctx.fillText(`${key} ${counts[key]}`, width * 0.68 + 26, y);
    hits.push({
      x: width * 0.68 - 8,
      y: y - 20,
      w: width * 0.3,
      h: 28,
      html: tooltipRows(`${key}风险`, [
        ["数量", `${counts[key]} 个`],
        ["占比", `${((counts[key] / total) * 100).toFixed(1)}%`],
        ["判断", key === "危险" ? "资金费率/OI/量能过热" : key === "注意" ? "信号较强但需观察" : "资金面相对稳定"],
      ]),
    });
    y += 28;
  }
  setChartHits(els.riskChart, hits);
}

function renderCharts(rows) {
  drawMomentumChart(rows);
  drawFundingChart(rows);
  drawRiskChart(rows);
}

function candidateNextAction(row) {
  if (row.scan_deferred) return "等待轮扫";
  const reject = String(row.reject_reason || "");
  const summary = String(row.decision_summary || "");
  const decisionText = `${reject} ${summary}`;

  if (reject.includes("已挂单")) return "已挂单";
  if (reject.includes("挂单状态待确认")) return "待核对挂单";
  if (reject.includes("已成交")) return "已成交";
  if (summary.includes("已提交") || reject.includes("已提交")) return "已提交";
  if (!reject || reject === "待开仓") return "风控下单";
  if (reject.includes("已有持仓")) return "已有持仓";
  if (reject.includes("禁止开仓")) return "禁开跳过";
  if (reject.includes("冷静期")) return "冷静期";
  if (decisionText.includes("今日") || decisionText.includes("敞口") || decisionText.includes("持仓上限")) return "风控拦截";
  if (decisionText.includes("结构破坏")) return "结构过滤";
  if (reject.includes("确认分")) return "市场确认不足";
  return "继续观察";
}

function renderOldReboundWhitelist(symbols) {
  if (!els.oldReboundWhitelistItems) return;
  if (!symbols.length) {
    els.oldReboundWhitelistItems.innerHTML = `<span class="old-whitelist-empty">白名单为空</span>`;
    return;
  }
  els.oldReboundWhitelistItems.innerHTML = symbols.map((value) => {
    const symbol = escapeHtml(value);
    return `<span class="old-whitelist-symbol">${symbol}<button type="button" data-old-whitelist-remove="${symbol}" title="移除 ${symbol}" aria-label="移除 ${symbol}">×</button></span>`;
  }).join("");
}

function renderCooldowns(rows) {
  if (!els.cooldownRows) return;
  if (!rows.length) {
    els.cooldownRows.innerHTML = `<tr><td colspan="8" class="empty">暂无平仓冷静期</td></tr>`;
    return;
  }
  els.cooldownRows.innerHTML = rows
    .map((row) => {
      const symbol = escapeHtml(row.symbol || "-");
      const reason = row.close_reason || "最近平仓";
      const side = ["LONG", "SHORT"].includes(row.side) ? row.side : "BOTH";
      const sideLabel = side === "LONG" ? "做多平仓" : side === "SHORT" ? "做空平仓" : "方向未知（双向冷却）";
      return `
        <tr>
          <td><strong>${symbol}</strong></td>
          <td>${sideLabel}</td>
          <td><span class="score-badge">${Number(row.remaining_minutes || 0)} 分钟</span></td>
          <td>${formatDate(row.closed_at)}</td>
          <td class="${signedClass(row.pnl_usdt)}">${money(row.pnl_usdt)}</td>
          <td class="${signedClass(row.roi_pct)}">${pct(row.roi_pct)}</td>
          <td><span class="decision-chain" title="${titleText(reason)}">${escapeHtml(reason)}</span></td>
          <td><button class="mini-action" type="button" data-clear-cooldown="${symbol}" data-cooldown-side="${side}">解除</button></td>
        </tr>
      `;
    })
    .join("");
}

function isTopAccountMode(mode) {
  return mode === "top_account_long" || mode === "top_account_short";
}

function candidateModeBadge(row) {
  const mode = String(row.signal_mode || "strong_momentum");
  if (mode === "top_account_long") {
    return { text: "妖币多空比做多", className: "mode-pre-start" };
  }
  if (mode === "top_account_short") {
    return { text: "妖币多空比做空", className: "mode-old-short" };
  }
  if (mode === "tradfi_us_equity") {
    return { text: "股票 TradFi", className: "mode-tradfi" };
  }
  if (mode === "pre_start_long") {
    return { text: "持续放量做多", className: "mode-pre-start" };
  }
  if (mode === "old_rebound_short") {
    return { text: "老币做空", className: "mode-old-short" };
  }
  return { text: "强波动", className: "mode-strong" };
}

function candidateConfirmThreshold(row) {
  const config = currentState?.config || {};
  const mode = String(row.signal_mode || "strong_momentum");
  if (mode === "pre_start_long") {
    return Number(config.pre_start_market_confirm_min_score || 6.5);
  }
  if (mode === "tradfi_us_equity") {
    return 8;
  }
  if (mode === "old_rebound_short") {
    return Number(config.old_rebound_short_confirm_min_score || 6.8);
  }
  if (row.side === "SHORT") {
    return Number(config.short_market_confirm_min_score || 7.5);
  }
  return Number(config.market_confirm_min_score || 7);
}

function candidateConfirmDisplay(row) {
  if (isTopAccountMode(row.signal_mode)) {
    return { text: "—", passed: false, title: "此策略不使用确认分" };
  }
  const value = Number(row.analyzer_confidence_pct || 0);
  const threshold = candidateConfirmThreshold(row);
  return {
    text: `${(value / 10).toFixed(1)}/10`,
    passed: value >= threshold * 10,
    title: `确认分阈值 ${threshold.toFixed(1)}/10`,
  };
}

function candidatePrimaryScore(row) {
  const mode = String(row.signal_mode || "strong_momentum");
  if (isTopAccountMode(mode)) {
    return { text: "—", title: "此策略不使用系统分" };
  }
  const systemScore = Number(row.score || 0);
  const confirmScore = Number(row.analyzer_confidence_pct || 0) / 10;
  if (mode === "tradfi_us_equity") {
    return { text: confirmScore.toFixed(1), title: `股票结构分 ${confirmScore.toFixed(1)}/10` };
  }
  if ((mode === "pre_start_long" || mode === "old_rebound_short") && confirmScore > 0) {
    return {
      text: confirmScore.toFixed(1),
      title: `池子确认分 ${confirmScore.toFixed(1)}/10；强波动系统分 ${systemScore.toFixed(1)}`,
    };
  }
  return {
    text: systemScore.toFixed(1),
    title: `强波动系统分 ${systemScore.toFixed(1)}`,
  };
}

function renderCandidates(rows) {
  if (!els.candidateRows) return;
  if (!rows.length) {
    els.candidateRows.innerHTML = `<tr><td colspan="25" class="empty">候选表空</td></tr>`;
    return;
  }
  const grouped = new Map();
  for (const row of rows) {
    if (!grouped.has(row.symbol)) grouped.set(row.symbol, []);
    grouped.get(row.symbol).push(row);
  }
  els.candidateRows.innerHTML = [...grouped.values()]
    .flatMap((group) => group.map((row, index) => {
      const isTopAccount = isTopAccountMode(row.signal_mode);
      const reject = row.reject_reason || (row.decision_summary?.includes("已提交") ? "-" : "待开仓");
      const decisionSteps = Array.isArray(row.decision_steps) ? row.decision_steps : [];
      const decisionTitle = decisionSteps.length ? decisionSteps.join("\n") : row.decision_summary || reject;
      const decisionText = (isTopAccount && row.analyzer_reason) || row.decision_summary || reject;
      const riskCls = row.risk_level === "危险" ? "risk-high" : row.risk_level === "注意" ? "risk-watch" : "risk-ok";
      const modeBadge = candidateModeBadge(row);
      const regimeScore = Number(row.market_regime_score || 0);
      const regimeText = row.market_regime_label ? `${row.market_regime_label} ${regimeScore.toFixed(1)}` : "-";
      const nextAction = candidateNextAction(row);
      const confirmDisplay = candidateConfirmDisplay(row);
      const primaryScore = candidatePrimaryScore(row);
      return `
        <tr class="${index ? "candidate-continuation" : ""}">
          ${index ? "" : `<td rowspan="${group.length}">${escapeHtml(row.symbol)}</td>`}
          <td><span class="score-badge mode-badge ${modeBadge.className}" title="${titleText(row.signal_mode || "strong_momentum")}">${escapeHtml(modeBadge.text)}</span></td>
          <td><span class="score-badge" title="${titleText(primaryScore.title)}">${primaryScore.text}</span></td>
          <td>${sidePill(row.side)}</td>
          <td>${row.analyzer_direction || "-"}</td>
          <td class="${confirmDisplay.passed ? "positive" : "danger"}" title="${titleText(confirmDisplay.title)}">${confirmDisplay.text}</td>
          <td title="${titleText(row.market_regime_reason || "-")}"><span class="score-badge">${escapeHtml(regimeText)}</span></td>
          <td><span class="next-action" title="${titleText(decisionTitle)}">${escapeHtml(nextAction)}</span></td>
          <td>${isTopAccount ? `<span class="candidate-detail">${escapeHtml(reject)}</span>` : escapeHtml(reject)}</td>
          <td><span class="${isTopAccount ? "candidate-detail" : "decision-chain"}" title="${titleText(decisionTitle)}">${escapeHtml(decisionText)}</span></td>
          <td>${price(row.price)} U</td>
          <td class="${signedClass(row.change_24h_pct)}">${signedPct(row.change_24h_pct)}</td>
          ${row.scan_deferred ? `<td colspan="13">-</td>` : `
          <td class="${signedClass(row.change_4h_pct)}">${signedPct(row.change_4h_pct)}</td>
          <td class="${signedClass(row.change_1h_pct)}">${signedPct(row.change_1h_pct)}</td>
          <td>${compactUsd(row.open_interest_usdt)}</td>
          <td class="${signedClass(row.open_interest_24h_pct)}">${signedPct(row.open_interest_24h_pct)}</td>
          <td class="${signedClass(row.open_interest_4h_pct)}">${signedPct(row.open_interest_4h_pct)}</td>
          <td class="${signedClass(row.open_interest_1h_pct)}">${signedPct(row.open_interest_1h_pct)}</td>
          <td>${Number(row.volume_4h_ratio || row.volume_ratio || 0).toFixed(1)}x</td>
          <td class="${signedClass(row.funding_rate_pct)}">${row.funding_rate_pct == null ? "-" : signedPct(row.funding_rate_pct)}</td>
          <td>${Number(row.long_short_ratio || 0).toFixed(2)}</td>
          <td>${Number(row.taker_long_short_ratio || 0).toFixed(2)}</td>
          <td>${Number(row.oi_volume_ratio || 0).toFixed(1)}</td>
          <td><span class="risk-chip ${riskCls}">${row.risk_level || "正常"}</span></td>
          <td class="priority">${row.priority}</td>`}
        </tr>
      `;
    }))
    .join("");
}

function renderHistory(rows) {
  if (!els.historyRows) return;
  if (!rows.length) {
    els.historyRows.innerHTML = `<tr><td colspan="10" class="empty">暂无历史</td></tr>`;
    return;
  }
  els.historyRows.innerHTML = rows
    .slice(0, 60)
    .map((row) => {
      const strategy = strategyReasonDisplay(row);
      return `
        <tr>
          <td>${row.symbol}</td>
          <td>${sidePill(row.side)}</td>
          <td>${formatDate(row.opened_at)}</td>
          <td>${formatDate(row.closed_at)}</td>
          <td>${priceOrDash(row.entry_price)}</td>
          <td>${priceOrDash(row.exit_price)}</td>
          <td>${row.close_reason}</td>
          <td><span class="decision-chain" title="${titleText(strategy.title)}">${escapeHtml(strategy.text)}</span></td>
          <td class="${signedClass(row.pnl_usdt)}">${money(row.pnl_usdt)}</td>
          <td class="${signedClass(row.roi_pct)}">${pct(row.roi_pct)}</td>
        </tr>
      `;
    })
    .join("");
}

function strategyReasonDisplay(row) {
  const strategyParts = [];
  if (Number(row.strategy_score || row.score || 0) > 0) strategyParts.push(`分 ${Number(row.strategy_score || row.score || 0).toFixed(1)}`);
  if (["市场确认", "持续放量确认", "老币反弹确认", "美股结构确认", "股票结构确认"].includes(row.analyzer_direction)) {
    strategyParts.push(`${row.analyzer_direction} ${(Number(row.analyzer_confidence_pct || 0) / 10).toFixed(1)}/10`);
  } else if (["做多", "做空", "观望"].includes(row.analyzer_direction)) {
    strategyParts.push(`历史确认：${row.analyzer_direction}`);
  }
  if (row.decision_summary) strategyParts.push(row.decision_summary);
  const text = strategyParts.join(" / ") || row.trigger_reason || "-";
  const title = Array.isArray(row.decision_steps) && row.decision_steps.length ? row.decision_steps.join("\n") : text;
  return { text, title };
}

function renderPositions(rows) {
  if (!els.positionRows) return;
  if (!rows.length) {
    els.positionRows.innerHTML = `<tr><td colspan="9" class="empty">暂无持仓</td></tr>`;
    return;
  }
  els.positionRows.innerHTML = rows
    .map((row) => {
      const strategy = strategyReasonDisplay(row);
      return `
        <tr>
          <td>${row.symbol}</td>
          <td><span class="decision-chain" title="${titleText(strategy.title)}">${escapeHtml(strategy.text)}</span></td>
          <td>${sidePill(row.side)}</td>
          <td>${formatDate(row.opened_at)}</td>
          <td><strong>${price(row.last_price)} U</strong></td>
          <td>${Number(row.quantity || 0).toFixed(4)}</td>
          <td>${money(row.margin_usdt)}</td>
          <td class="${signedClass(row.unrealized_pnl_usdt)}">${money(row.unrealized_pnl_usdt)}</td>
          <td class="${signedClass(row.roi_pct)}">${pct(row.roi_pct)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderEvents(events) {
  if (!events.length) {
    els.eventLog.innerHTML = `<div class="event"><span>暂无日志</span><time>-</time></div>`;
    return;
  }
  els.eventLog.innerHTML = events
    .slice(0, 14)
    .map((event) => {
      return `<div class="event"><span>${event.message}</span><time>${formatDate(event.time)}</time></div>`;
    })
    .join("");
}

els.startBtn.addEventListener("click", async () => {
  await runAction(els.startBtn, "正在启动机器人...", "机器人已启动", async () => {
    currentState = await api("/api/start", { method: "POST" });
    render(currentState);
    return currentState;
  });
});

els.stopBtn.addEventListener("click", async () => {
  await runAction(els.stopBtn, "正在停止机器人...", "机器人已停止", async () => {
    currentState = await api("/api/stop", { method: "POST" });
    render(currentState);
    return currentState;
  });
});

els.closeAllBtn.addEventListener("click", async () => {
  await runAction(els.closeAllBtn, "正在提交全部平仓...", "全部平仓请求已提交", async () => {
    currentState = await api("/api/close-all", { method: "POST" });
    render(currentState);
    return currentState;
  });
});

els.resetBtn.addEventListener("click", async () => {
  const ok = window.confirm("确认清空所有历史记录并重新开始测试？请先确保 Binance Testnet 已经没有持仓。");
  if (!ok) return;
  await runAction(els.resetBtn, "正在重置测试数据...", "测试数据已清空", async () => {
    const payload = await api("/api/reset-test", { method: "POST" });
    currentState = payload;
    render(currentState);
    if (payload.ok === false) {
      els.scanText.textContent = "重置失败";
      els.sourceText.textContent = payload.error || "请先确认模拟仓没有持仓";
    }
    return payload;
  });
});

els.syncBtn.addEventListener("click", async () => {
  const modeLabel = accountModeLabel();
  await runAction(els.syncBtn, `正在同步${modeLabel}...`, `${modeLabel}同步完成`, async () => {
    currentState = await api("/api/sync-exchange", { method: "POST" });
    render(currentState);
    return currentState;
  });
});

els.scanBtn.addEventListener("click", async () => {
  await runAction(els.scanBtn, "正在刷新候选...", "刷新任务已提交", async () => {
    const result = await api("/api/scan", { method: "POST" });
    setTimeout(refresh, 400);
    return result;
  });
});

els.cooldownRows?.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-clear-cooldown]");
  if (!button) return;
  const symbol = button.dataset.clearCooldown || "";
  const side = button.dataset.cooldownSide || "BOTH";
  const sideLabel = side === "LONG" ? "做多" : side === "SHORT" ? "做空" : "方向未知的双向";
  const ok = window.confirm(`确认解除 ${symbol} ${sideLabel}平仓冷静期？如果后续再次平仓，冷静期会重新生效。`);
  if (!ok) return;
  await runAction(button, `正在解除 ${symbol} 冷静期...`, `${symbol} 冷静期已解除`, async () => {
    currentState = await api("/api/clear-cooldown", {
      method: "POST",
      body: JSON.stringify({ symbol, side }),
    });
    render(currentState);
    return currentState;
  });
});

els.oldReboundWhitelistAdd?.addEventListener("click", async () => {
  const symbol = els.oldReboundWhitelistInput.value.trim();
  if (!symbol) {
    showToast("请先输入币种", "error");
    return;
  }
  await runAction(els.oldReboundWhitelistAdd, "正在添加白名单...", "已加入老币反弹白名单", async () => {
    currentState = await api("/api/old-rebound-whitelist", {
      method: "POST", body: JSON.stringify({ action: "add", symbol }),
    });
    els.oldReboundWhitelistInput.value = "";
    render(currentState);
    return currentState;
  });
});

els.oldReboundWhitelistInput?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    els.oldReboundWhitelistAdd.click();
  }
});

els.oldReboundWhitelistItems?.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-old-whitelist-remove]");
  if (!button) return;
  const symbol = button.dataset.oldWhitelistRemove;
  await runAction(button, `正在移除 ${symbol}...`, `已移除 ${symbol}`, async () => {
    currentState = await api("/api/old-rebound-whitelist", {
      method: "POST", body: JSON.stringify({ action: "remove", symbol }),
    });
    render(currentState);
    return currentState;
  });
});

els.form.addEventListener("change", (event) => {
  if (["pre_start_long_reverse_orders_enabled", "pre_start_dual_orders_enabled"].includes(event.target.name)) {
    updatePreStartOrderToggles();
  }
});

els.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const invalid = els.form.querySelector("input:invalid, select:invalid, textarea:invalid");
  if (invalid) {
    const panel = invalid.closest('[role="tabpanel"]');
    if (panel?.hidden) {
      selectSettingsTab(document.getElementById(panel.getAttribute("aria-labelledby")));
    }
    invalid.focus();
    invalid.reportValidity();
    return;
  }
  await runAction(els.form.querySelector("button[type='submit']"), "正在保存参数...", "参数已保存", async () => {
    const data = Object.fromEntries(new FormData(els.form).entries());
    const previousLiveTradingEnabled = Boolean(currentState?.config?.live_trading_enabled);
    for (const input of els.form.querySelectorAll("input[type='checkbox']")) {
      data[input.name] = input.checked ? "true" : "false";
    }
    if (data.pre_start_dual_orders_enabled === "true" && data.pre_start_long_reverse_orders_enabled === "true") {
      throw new Error("预启动双向订单和反向订单不能同时开启");
    }
    if (data.live_trading_enabled === "true" && !previousLiveTradingEnabled) {
      const ok = window.confirm("确认启动实盘交易？开启后机器人会使用 BINANCE_LIVE_API_KEY 在币安实盘合约账户真实下单。");
      if (!ok) return currentState;
    }
    if (data.tradfi_auto_trade_enabled === "true" && !currentState?.config?.tradfi_auto_trade_enabled) {
      const ok = window.confirm("确认允许股票 TradFi 自动开仓？美股和港股可在数据与流动性达标时开仓；财报和临时停市事件未自动过滤，请先确认账户已签署币安 TradFi 合约协议。");
      if (!ok) return currentState;
    }
    currentState = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify(data),
    });
    if (Boolean(currentState?.config?.live_trading_enabled) !== previousLiveTradingEnabled) {
      try {
        currentState = await api("/api/sync-exchange", { method: "POST" });
      } catch (error) {
        showToast(`${accountModeLabel(currentState?.config)}账户同步失败：${error.message}`, "error");
      }
    }
    normalizeSettingsLabels();
    render(currentState);
    return currentState;
  });
});

bindChartTooltip(els.momentumChart);
bindChartTooltip(els.fundingChart);
bindChartTooltip(els.riskChart);

refresh();
setInterval(refresh, 2000);
