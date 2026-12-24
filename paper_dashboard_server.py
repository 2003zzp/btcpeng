#!/usr/bin/env python3
"""币安 U 本位合约策略服务：行情扫描、信号生成、风控下单和网页 API。

阅读顺序：DEFAULT_CONFIG 配置默认值 -> PaperBot.scan_once 单轮扫描 ->
    build_candidate_pool 加密候选池 / build_tradfi_signals 股票 TradFi 池 ->
open_from_signals 开仓前复核 -> exchange_open_position_with_sizing 下单和保护单。
实盘与测试网共用策略逻辑，由 live_trading_enabled 选择账户和接口。
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import json
import math
import mimetypes
import os
import random
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_CEILING, ROUND_DOWN
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import tradfi_strategy


ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
CONFIG_PATH = ROOT / "paper_dashboard_config.json"
STATE_PATH = ROOT / "data" / "paper_dashboard_state.json"
SIGNAL_REVIEW_STATE_PATH = ROOT / "data" / "signal_review_state.json"
SQUARE_POST_SKILL_DIR = Path(os.environ.get("BINANCE_SQUARE_SKILL_DIR", r"C:\Users\Administrator\.codex\skills\square-post"))
RETRYABLE_HTTP_EXCEPTIONS = (
    TimeoutError,
    socket.timeout,
    ssl.SSLError,
    urllib.error.URLError,
    http.client.IncompleteRead,
    http.client.RemoteDisconnected,
    ConnectionResetError,
    ConnectionAbortedError,
)
TOP_ACCOUNT_MODES = {
    "top_account_long": ("LONG", "min_drop_pct"),
    "top_account_short": ("SHORT", "min_rise_pct"),
}


# 配置文件只覆盖这里的默认值；.env 单独保存实盘/测试网 API 密钥。
DEFAULT_CONFIG: dict[str, Any] = {
    "initial_equity_usdt": 100.0,
    "execution_mode": "binance_futures_testnet",
    "live_trading_enabled": False,
    "scan_interval_sec": 20,
    "max_scan_runtime_sec": 180,
    "market_base_url": "https://fapi.binance.com",
    "request_timeout_sec": 10,
    "quote_asset": "USDT",
    "min_quote_volume_usdt": 20_000_000,
    "min_abs_24h_change_pct": 6.0,
    "strong_long_24h_min_change_pct": 0.0,
    "strong_long_enabled": True,
    "strong_short_enabled": True,
    "long_24h_change_pct": 7.0,
    "short_24h_change_pct": -7.0,
    "short_term_move_pct": 1.2,
    "volume_spike_ratio": 1.5,
    "old_rebound_short_reverse_orders_enabled": False,
    "pre_start_long_reverse_orders_enabled": False,
    "pre_start_dual_orders_enabled": False,
    "pre_start_entry_type": "MARKET",
    "pre_start_limit_offset_pct": 5.0,
    "signal_score_threshold": 4.0,
    "market_confirm_min_score": 7.0,
    "short_market_confirm_min_score": 7.5,
    "short_max_24h_high_drawdown_pct": 75.0,
    "short_structure_confirmation_enabled": True,
    "short_structure_min_score": 4.0,
    "long_structure_confirmation_enabled": False,
    "long_structure_min_score": 2.5,
    "market_regime_filter_enabled": True,
    "market_regime_min_score": 4.5,
    "max_candidates_per_scan": 18,
    "shared_pool_max_candidates": 8,
    "shared_pool_24h_min_pct": 1.0,
    "shared_pool_24h_max_pct": 100.0,
    "shared_pool_min_quote_volume_usdt": 5_000_000.0,
    "shared_pool_priority": "old_rebound_short",
    "old_rebound_whitelist_enabled": False,
    "old_rebound_whitelist_min_24h_change_pct": 50.0,
    "old_rebound_whitelist_symbols": [],
    "pre_start_long_enabled": False,
    "top_account_long_enabled": False,
    "top_account_long_reverse_orders_enabled": False,
    "top_account_long_ratio_limit": 30,
    "top_account_long_min_drop_pct": 30.0,
    "top_account_long_min_side_account_pct": 50.0,
    "top_account_long_funding_abs_max_pct": 1.0,
    "top_account_long_min_24h_pct": 0.0,
    "top_account_long_max_24h_pct": 200.0,
    "top_account_long_min_quote_volume_usdt": 5_000_000.0,
    "top_account_long_max_quote_volume_usdt": 0.0,
    "top_account_long_margin_per_trade_usdt": None,
    "top_account_long_leverage": None,
    "top_account_long_entry_type": "MARKET",
    "top_account_long_limit_offset_pct": 5.0,
    "top_account_long_take_profit_roi_pct": None,
    "top_account_long_stop_loss_roi_pct": None,
    "top_account_short_enabled": False,
    "top_account_short_reverse_orders_enabled": False,
    "top_account_short_ratio_limit": 20,
    "top_account_short_min_rise_pct": 20.0,
    "top_account_short_min_long_account_rise_pct": 8.0,
    "top_account_short_min_side_account_pct": 50.0,
    "top_account_short_funding_abs_max_pct": 1.0,
    "top_account_short_min_historical_low_distance_pct": 60.0,
    "top_account_short_min_24h_pct": 0.0,
    "top_account_short_max_24h_pct": 200.0,
    "top_account_short_min_quote_volume_usdt": 5_000_000.0,
    "top_account_short_max_quote_volume_usdt": 0.0,
    "top_account_short_margin_per_trade_usdt": None,
    "top_account_short_leverage": None,
    "top_account_short_entry_type": "MARKET",
    "top_account_short_limit_offset_pct": 5.0,
    "top_account_short_take_profit_roi_pct": None,
    "top_account_short_stop_loss_roi_pct": None,
    "pre_start_volume_auto_trade_enabled": False,
    "pre_start_volume_15m_min_usdt": 250_000.0,
    "pre_start_volume_relative_min": 1.25,
    "pre_start_volume_growth_min": 1.1,
    "pre_start_volume_taker_min": 1.05,
    "pre_start_24h_min_pct": 1.0,
    "pre_start_24h_max_pct": 12.0,
    "pre_start_15m_min_pct": 0.4,
    "pre_start_15m_max_pct": 4.0,
    "pre_start_1h_min_pct": 0.8,
    "pre_start_1h_max_pct": 8.0,
    "pre_start_volume_ratio_min": 1.5,
    "pre_start_volume_ratio_max": 5.0,
    "pre_start_taker_ratio_min": 1.05,
    "pre_start_oi_1h_min_pct": 0.0,
    "pre_start_funding_abs_max_pct": 0.06,
    "pre_start_top_short_account_max_pct": 55.0,
    "pre_start_long_short_max": 2.5,
    "pre_start_market_confirm_min_score": 6.5,
    "pre_start_margin_per_trade_usdt": 3.0,
    "pre_start_leverage": 2,
    "pre_start_margin_type": None,
    "pre_start_take_profit_roi_pct": None,
    "pre_start_stop_loss_roi_pct": None,
    "old_rebound_short_enabled": False,
    "old_rebound_short_15m_max_pct": 0.3,
    "old_rebound_short_1h_max_pct": 0.5,
    "old_rebound_short_15m_min_pct": -5.0,
    "old_rebound_short_15m_break_min_pct": 0.2,
    "old_rebound_short_max_high_drawdown_pct": 35.0,
    "old_rebound_short_min_low_distance_pct": 5.0,
    "old_rebound_short_min_historical_low_distance_pct": 25.0,
    "old_rebound_short_volume_ratio_min": 0.8,
    "old_rebound_short_volume_ratio_max": 6.0,
    "old_rebound_short_taker_ratio_max": 0.95,
    "old_rebound_short_long_short_min": 1.2,
    "old_rebound_short_oi_1h_min_pct": -5.0,
    "old_rebound_short_funding_abs_max_pct": 0.08,
    "old_rebound_short_confirm_min_score": 6.8,
    "old_rebound_short_margin_per_trade_usdt": 3.0,
    "old_rebound_short_leverage": 2,
    "old_rebound_short_entry_type": "MARKET",
    "old_rebound_short_limit_offset_pct": 5.0,
    "old_rebound_short_margin_type": None,
    "tradfi_enabled": False,
    "tradfi_auto_trade_enabled": False,
    "tradfi_long_enabled": True,
    "tradfi_short_enabled": True,
    "tradfi_priority": "SHORT",
    "tradfi_max_candidates": 5,
    "tradfi_min_quote_volume_usdt": 1_000_000.0,
    "tradfi_min_24h_change_pct": -10.0,
    "tradfi_max_4h_change_pct": 10.0,
    "tradfi_min_15m_quote_volume_usdt": 50_000.0,
    "tradfi_margin_per_trade_usdt": 3.0,
    "tradfi_leverage": 2,
    "tradfi_margin_type": "ISOLATED",
    "tradfi_take_profit_roi_pct": 10.0,
    "tradfi_stop_loss_roi_pct": 8.0,
    "tradfi_long_margin_per_trade_usdt": None,
    "tradfi_long_leverage": None,
    "tradfi_long_margin_type": None,
    "tradfi_long_entry_type": "MARKET",
    "tradfi_long_limit_offset_pct": 5.0,
    "tradfi_long_take_profit_roi_pct": None,
    "tradfi_long_stop_loss_roi_pct": None,
    "tradfi_short_margin_per_trade_usdt": None,
    "tradfi_short_leverage": None,
    "tradfi_short_margin_type": None,
    "tradfi_short_entry_type": "MARKET",
    "tradfi_short_limit_offset_pct": 5.0,
    "tradfi_short_take_profit_roi_pct": None,
    "tradfi_short_stop_loss_roi_pct": None,
    "max_kline_enriched_candidates": 8,
    "kline_15m_limit": 40,
    "kline_1h_limit": 10,
    "max_new_positions_per_scan": 2,
    "margin_per_trade_usdt": 9.0,
    "leverage": 3,
    "margin_type": "ISOLATED",
    "max_open_positions": 15,
    "max_exposure_pct": 200.0,
    "stop_loss_cooldown_enabled": True,
    "stop_loss_cooldown_minutes": 60,
    "take_profit_cooldown_enabled": True,
    "take_profit_roi_pct": 90.0,
    "stop_loss_roi_pct": 86.0,
    "take_profit_trigger_price_type": "MARK_PRICE",
    "stop_loss_trigger_price_type": "MARK_PRICE",
    "square_publish_enabled": True,
    "square_publish_on_open": True,
    "square_publish_disclaimer": "本人观点仅供参考，不构成投资建议。",
    "exclude_symbols": ["USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "USDPUSDT", "EURUSDT"],
    "blocked_symbols": [],
    "manual_watchlist": [],
    "futures_testnet": {
        "base_url": "https://testnet.binancefuture.com",
        "recv_window": 5000,
        "margin_type": "ISOLATED",
        "working_type": "MARK_PRICE",
        "quantity_safety_factor": 0.98,
    },
    "futures_live": {
        "base_url": "https://fapi.binance.com",
        "recv_window": 5000,
        "margin_type": "ISOLATED",
        "working_type": "MARK_PRICE",
        "quantity_safety_factor": 0.98,
    },
}


@dataclass
class Signal:
    """一轮扫描中某个币的候选结果；未通过的币也保留拒绝原因供前端复盘。"""
    symbol: str
    side: str
    score: float
    price: float
    quote_volume: float
    change_24h_pct: float
    change_4h_pct: float
    change_1h_pct: float
    short_move_pct: float
    volume_ratio: float
    open_interest_usdt: float
    open_interest_24h_pct: float
    open_interest_4h_pct: float
    open_interest_1h_pct: float
    funding_rate_pct: float | None
    long_short_ratio: float
    volume_4h_ratio: float
    taker_long_short_ratio: float
    oi_volume_ratio: float
    signal_mode: str
    signal_heat_level: str
    market_regime_score: float
    market_regime_label: str
    market_regime_reason: str
    risk_level: str
    analyzer_direction: str
    # 历史字段名沿用前端协议：这里存的是市场/策略确认分乘以 10，不是分析器置信度。
    analyzer_confidence_pct: float
    analyzer_reason: str
    trigger_reason: str
    reject_reason: str
    decision_summary: str
    decision_steps: list[str]
    priority: str
    planned_stop_price: float = 0.0
    planned_take_profit_price: float = 0.0
    signal_model: str = ""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().isoformat(timespec="seconds")


def parse_time_ms(value: Any) -> int:
    number = fnum(value)
    if number > 10_000_000_000:
        return int(number)
    if number > 1_000_000_000:
        return int(number * 1000)
    if isinstance(value, str) and value.strip():
        raw = value.strip().replace("Z", "+00:00")
        try:
            return int(datetime.fromisoformat(raw).timestamp() * 1000)
        except ValueError:
            return 0
    return 0


def closed_klines(klines: list[list[Any]], now_ms: int | None = None) -> list[list[Any]]:
    """按第 7 项收盘时间过滤未完成 K 线；缺时间戳的旧数据仍保留。"""
    cutoff = now_ms if now_ms is not None else int(time.time() * 1000)
    closed: list[list[Any]] = []
    for kline in klines:
        close_time = parse_time_ms(kline[6] if len(kline) > 6 else 0)
        if close_time <= 0 or close_time <= cutoff:
            closed.append(kline)
    return closed


def latest_unclosed_kline(klines: list[list[Any]], now_ms: int | None = None) -> list[Any] | None:
    """取正在形成的最后一根 K 线，供实时反抽/延续辅助判断。"""
    if not klines:
        return None
    cutoff = now_ms if now_ms is not None else int(time.time() * 1000)
    latest = klines[-1]
    close_time = parse_time_ms(latest[6] if len(latest) > 6 else 0)
    return latest if close_time > cutoff else None


def fnum(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
        if math.isfinite(number):
            return number
    except (TypeError, ValueError):
        pass
    return default


def first_present(item: dict[str, Any], keys: list[str], default: Any = None) -> Any:
    for key in keys:
        if key in item and item.get(key) not in {None, ""}:
            return item.get(key)
    return default


def normalize_symbol_list(value: Any, quote_asset: str = "USDT") -> list[str]:
    if isinstance(value, str):
        raw_items = value.replace("，", ",").replace("\n", ",").replace(" ", ",").split(",")
    elif isinstance(value, list):
        raw_items = value
    else:
        raw_items = []
    symbols = []
    seen = set()
    quote = quote_asset.upper()
    for item in raw_items:
        symbol = str(item).strip().upper().replace("/", "").replace("-", "")
        if not symbol:
            continue
        if not symbol.endswith(quote):
            symbol = f"{symbol}{quote}"
        if symbol in seen:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def price_text(value: Any) -> str:
    number = fnum(value)
    if number >= 100:
        return f"{number:.2f}"
    if number >= 1:
        return f"{number:.4f}"
    return f"{number:.8f}"


def load_json(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def load_json_lenient(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        return load_json(path, fallback)
    except UnicodeDecodeError:
        try:
            raw = path.read_bytes()
            return json.loads(raw.decode("utf-8-sig", errors="replace"))
        except Exception:
            corrupt_path = path.with_suffix(path.suffix + ".corrupt")
            try:
                path.replace(corrupt_path)
            except Exception:
                pass
            return fallback
    except json.JSONDecodeError:
        corrupt_path = path.with_suffix(path.suffix + ".corrupt")
        try:
            path.replace(corrupt_path)
        except Exception:
            pass
        return fallback


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, sort_keys=True)
    tmp_path.replace(path)


def decode_http_body(resp: Any) -> str:
    raw = resp.read()
    try:
        charset = resp.headers.get_content_charset() or "utf-8"
    except Exception:
        charset = "utf-8"
    try:
        return raw.decode(charset)
    except UnicodeDecodeError:
        return raw.decode(charset, errors="replace")


def deep_update(target: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            deep_update(target[key], value)
        else:
            target[key] = value
    return target


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def http_get_json(base_url: str, path: str, params: dict[str, Any] | None = None, timeout: float = 6) -> Any:
    query = urllib.parse.urlencode(params or {})
    url = f"{base_url.rstrip('/')}{path}"
    if query:
        url = f"{url}?{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "paper-futures-dashboard/1.0",
        },
    )
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(decode_http_body(resp))
        except RETRYABLE_HTTP_EXCEPTIONS as exc:
            last_error = exc
            if attempt >= 2:
                break
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"HTTP GET failed after retries: {last_error}") from last_error


def http_get_json_once(
    base_url: str,
    path: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 2.5,
) -> Any:
    query = urllib.parse.urlencode(params or {})
    url = f"{base_url.rstrip('/')}{path}"
    if query:
        url = f"{url}?{query}"
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "paper-futures-dashboard/1.0", **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(decode_http_body(response))


def http_request_json(
    method: str,
    base_url: str,
    path: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 6,
    error_label: str = "HTTP",
) -> Any:
    query = urllib.parse.urlencode(params or {}, doseq=True)
    url = f"{base_url.rstrip('/')}{path}"
    data = None
    request_headers = {
        "Accept": "application/json",
        "User-Agent": "testnet-futures-dashboard/1.0",
        **(headers or {}),
    }
    if method.upper() in {"POST", "DELETE", "PUT"}:
        data = query.encode("utf-8")
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif query:
        url = f"{url}?{query}"
    req = urllib.request.Request(url, data=data, headers=request_headers, method=method.upper())
    last_error: Exception | None = None
    # A timed-out order submission is reconciled by client ID, not replayed.
    attempts = 1 if method.upper() == "POST" and (
        "newClientOrderId" in (params or {}) or "clientAlgoId" in (params or {})
    ) else 3
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = decode_http_body(resp)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"{error_label} HTTP {exc.code}: {body}") from exc
        except RETRYABLE_HTTP_EXCEPTIONS as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                break
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"Binance request failed after retries: {last_error}") from last_error


def quantize_down(value: float | Decimal, step: str) -> str:
    step_dec = Decimal(str(step))
    if step_dec <= 0:
        return str(value)
    value_dec = Decimal(str(value))
    units = (value_dec / step_dec).to_integral_value(rounding=ROUND_DOWN)
    result = units * step_dec
    return format(result.normalize(), "f")


def pct(current: float, previous: float) -> float:
    if previous == 0:
        return 0.0
    return (current - previous) / previous * 100.0


def ema(values: list[float]) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (len(values) + 1.0)
    result = values[0]
    for value in values[1:]:
        result = value * alpha + result * (1.0 - alpha)
    return result


def infer_trend(closes: list[float]) -> str:
    if len(closes) < 30:
        return "neutral"
    fast = ema(closes[-12:])
    slow = ema(closes[-30:])
    last = closes[-1]
    if last > fast > slow:
        return "up"
    if last < fast < slow:
        return "down"
    return "neutral"


class PaperBot:
    """策略运行器；持有配置、运行状态、交易所缓存和扫描线程。"""

    def __init__(self, config_path: Path, state_path: Path) -> None:
        self.config_path = config_path
        self.state_path = state_path
        self.lock = threading.RLock()
        self.limit_entry_lock = threading.RLock()
        self.config = self.load_config()
        self.state = self.load_state()
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.exchange_time_offsets: dict[str, dict[str, float]] = {}
        self.position_mode_cache: dict[str, Any] = {"mode": "", "synced_at_ms": 0}
        self.exchange_symbols_cache: dict[str, Any] = {"symbols": {}, "synced_at_ms": 0}
        self.market_exchange_symbols_cache: dict[str, Any] = {"symbols": {}, "synced_at_ms": 0}
        self.crypto_symbols: set[str] = set()
        self.crypto_classification_error = ""
        self.coingecko_low_cache: dict[str, dict[str, Any]] = {}

    def load_config(self) -> dict[str, Any]:
        """合并默认配置与用户配置，并清理已移除功能的旧参数。"""
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        saved_config = load_json(self.config_path, {}) if self.config_path.exists() else {}
        deep_update(config, saved_config)
        for key in list(config):
            if key.startswith("high_pullback_short_") or key in {
                "max_daily_profit_enabled", "max_daily_profit_usdt",
                "max_daily_loss_enabled", "max_daily_loss_usdt",
                "equity_take_profit_enabled", "equity_take_profit_usdt",
                "previous_day_equity_usdt", "telegram_enabled",
                "telegram_hourly_status_enabled", "telegram_hourly_status_interval_minutes",
                "daily_excel_report_enabled", "daily_excel_report_path",
                "confirmation_mode", "analyzer_confirmation_enabled",
                "analyzer_min_confidence_pct", "analyzer_timeout_sec",
                "analyzer_cache_ttl_sec", "analyzer_failed_cache_ttl_sec",
                "analyzer_realtime_before_open", "analyzer_max_workers",
                "pending_open_queue_enabled", "pending_open_queue_ttl_sec",
                "pre_start_max_candidates", "pre_start_volume_24h_min_pct",
                "pre_start_volume_24h_max_pct", "pre_start_volume_24h_min_usdt",
                "old_rebound_short_max_candidates", "old_rebound_short_24h_min_pct",
                "old_rebound_short_24h_max_pct", "old_rebound_short_min_quote_volume_usdt",
                "old_rebound_short_max_quote_volume_usdt",
                "old_rebound_short_1h_min_pct", "old_rebound_short_2h_min_pct",
                "old_rebound_short_min_history_days",
                "tradfi_max_stop_distance_pct", "tradfi_reward_risk", "tradfi_symbols",
                "tradfi_max_spread_pct", "tradfi_min_depth_multiple",
                "trade_direction_mode", "reverse_orders_enabled",
            }:
                config.pop(key)
        if config.get("pre_start_take_profit_roi_pct") is None:
            config["pre_start_take_profit_roi_pct"] = float(config["take_profit_roi_pct"])
        if config.get("pre_start_stop_loss_roi_pct") is None:
            config["pre_start_stop_loss_roi_pct"] = float(config["stop_loss_roi_pct"])
        for mode in TOP_ACCOUNT_MODES:
            for suffix in ("margin_per_trade_usdt", "leverage", "take_profit_roi_pct", "stop_loss_roi_pct"):
                key = f"{mode}_{suffix}"
                value = fnum(config[key])
                if value <= 0 or (suffix == "leverage" and not value.is_integer()):
                    value = fnum(config[suffix], DEFAULT_CONFIG[suffix])
                config[key] = max(1, int(value)) if suffix == "leverage" else value
        global_margin_type = str(config.get("margin_type", "ISOLATED")).upper()
        config["margin_type"] = global_margin_type if global_margin_type in {"ISOLATED", "CROSSED"} else "ISOLATED"
        for key in ("pre_start_margin_type", "old_rebound_short_margin_type", "tradfi_margin_type"):
            margin_type = str(config.get(key) or config["margin_type"]).upper()
            config[key] = margin_type if margin_type in {"ISOLATED", "CROSSED"} else config["margin_type"]
        for side in ("long", "short"):
            for suffix in ("margin_per_trade_usdt", "leverage", "margin_type",
                           "take_profit_roi_pct", "stop_loss_roi_pct"):
                key = f"tradfi_{side}_{suffix}"
                if config.get(key) is None:
                    config[key] = config[f"tradfi_{suffix}"]
            margin_key = f"tradfi_{side}_margin_type"
            margin_type = str(config[margin_key]).upper()
            config[margin_key] = margin_type if margin_type in {"ISOLATED", "CROSSED"} else config["tradfi_margin_type"]
            entry_key = f"tradfi_{side}_entry_type"
            entry_type = str(config[entry_key]).strip().upper()
            config[entry_key] = entry_type if entry_type in {"MARKET", "LIMIT"} else DEFAULT_CONFIG[entry_key]
            offset_key = f"tradfi_{side}_limit_offset_pct"
            offset = fnum(config[offset_key], -1)
            config[offset_key] = (
                offset if offset >= 0 and (side == "short" or offset < 100) else DEFAULT_CONFIG[offset_key]
            )
        for key in ("take_profit_trigger_price_type", "stop_loss_trigger_price_type"):
            value = str(config.get(key, "MARK_PRICE")).upper()
            config[key] = value if value in {"MARK_PRICE", "CONTRACT_PRICE"} else "MARK_PRICE"
        config["old_rebound_whitelist_symbols"] = normalize_symbol_list(
            config.get("old_rebound_whitelist_symbols", []), str(config.get("quote_asset", "USDT"))
        )
        threshold = fnum(config.get("old_rebound_whitelist_min_24h_change_pct"), 50.0)
        config["old_rebound_whitelist_min_24h_change_pct"] = threshold if 0 <= threshold <= 1000 else 50.0
        entry_type = str(config.get("old_rebound_short_entry_type", "MARKET")).upper()
        config["old_rebound_short_entry_type"] = entry_type if entry_type in {"MARKET", "LIMIT"} else "MARKET"
        offset = fnum(config.get("old_rebound_short_limit_offset_pct"), -1)
        config["old_rebound_short_limit_offset_pct"] = offset if offset >= 0 else 5.0
        if "pre_start_entry_type" not in saved_config and config["pre_start_long_reverse_orders_enabled"]:
            config["pre_start_entry_type"] = "LIMIT"
        if config["pre_start_long_reverse_orders_enabled"]:
            config["pre_start_dual_orders_enabled"] = False
        entry_type = str(config["pre_start_entry_type"]).strip().upper()
        config["pre_start_entry_type"] = entry_type if entry_type in {"MARKET", "LIMIT"} else "MARKET"
        legacy_offset = config.pop("pre_start_reverse_limit_offset_pct", DEFAULT_CONFIG["pre_start_limit_offset_pct"])
        offset = fnum(saved_config.get("pre_start_limit_offset_pct", legacy_offset), -1)
        config["pre_start_limit_offset_pct"] = offset if offset >= 0 else DEFAULT_CONFIG["pre_start_limit_offset_pct"]
        key = "pre_start_top_short_account_max_pct"
        config[key] = fnum(config[key], DEFAULT_CONFIG[key])
        config.pop("top_account_long_min_drop", None)
        config.pop("top_account_long_bypass_kline_drop_pct", None)
        for mode, (_, threshold_field) in TOP_ACCOUNT_MODES.items():
            entry_key = f"{mode}_entry_type"
            entry_type = str(config[entry_key]).strip().upper()
            config[entry_key] = entry_type if entry_type in {"MARKET", "LIMIT"} else "MARKET"
            offset_key = f"{mode}_limit_offset_pct"
            offset = fnum(config[offset_key], -1)
            config[offset_key] = offset if 0 <= offset < 100 else DEFAULT_CONFIG[offset_key]
            limit_key = f"{mode}_ratio_limit"
            ratio_limit = fnum(str(config[limit_key]))
            config[limit_key] = (int(ratio_limit) if ratio_limit >= 2 and ratio_limit.is_integer()
                                 else DEFAULT_CONFIG[limit_key])
            share_key = f"{mode}_min_side_account_pct"
            share = fnum(config[share_key], DEFAULT_CONFIG[share_key])
            config[share_key] = share if 0 <= share <= 100 else DEFAULT_CONFIG[share_key]
            if mode == "top_account_short":
                rise_key = f"{mode}_min_long_account_rise_pct"
                rise_threshold = fnum(config[rise_key], DEFAULT_CONFIG[rise_key])
                config[rise_key] = (
                    rise_threshold if rise_threshold >= 0 else DEFAULT_CONFIG[rise_key]
                )
                low_key = f"{mode}_min_historical_low_distance_pct"
                low_distance = fnum(config[low_key], DEFAULT_CONFIG[low_key])
                config[low_key] = (
                    low_distance if 0 <= low_distance <= 100 else DEFAULT_CONFIG[low_key]
                )
            for field in (threshold_field, "funding_abs_max_pct", "min_24h_pct", "max_24h_pct",
                          "min_quote_volume_usdt", "max_quote_volume_usdt"):
                key = f"{mode}_{field}"
                value = fnum(config[key], DEFAULT_CONFIG[key])
                config[key] = (DEFAULT_CONFIG[key] if value < 0 and field not in {"min_24h_pct", "max_24h_pct"}
                               else value)
        for key in ("tradfi_min_24h_change_pct", "tradfi_max_4h_change_pct",
                    "tradfi_min_15m_quote_volume_usdt"):
            value = fnum(config.get(key), float(DEFAULT_CONFIG[key]))
            if key == "tradfi_min_15m_quote_volume_usdt":
                value = max(0.01, value)
            config[key] = value
        return config

    def load_state(self) -> dict[str, Any]:
        """读取展示/复盘状态；启动后不自动恢复扫描，持仓以交易所同步结果为准。"""
        state = load_json(self.state_path, {})
        state["running"] = False
        state["next_scan_at"] = None
        state["scan_in_progress"] = False
        state.setdefault("started_at", None)
        state.setdefault("test_started_at", state.get("started_at"))
        state.setdefault("last_scan_at", None)
        state.setdefault("last_scan_finished_at", None)
        state.setdefault("last_scan_duration_sec", 0.0)
        state.setdefault("scan_stage", "idle")
        state.setdefault("scan_count", 0)
        state["mode"] = self.exchange_mode()
        state.setdefault("market_source", "unknown")
        state.setdefault("exchange_status", "unknown")
        state.setdefault("realized_pnl_usdt", 0.0)
        state.setdefault("equity_high_watermark_usdt", float(self.config.get("initial_equity_usdt", 100.0)))
        state.setdefault("max_drawdown_pct", 0.0)
        state.setdefault("take_profit_count", 0)
        state.setdefault("stop_loss_count", 0)
        state.setdefault("positions", [])
        state.setdefault("exchange_open_positions", [])
        state.setdefault("reconciled_close_ids", [])
        state.pop("pending_open_signals", None)
        # Keep the existing persisted key so outstanding orders survive upgrades.
        state.setdefault("old_rebound_limit_entries", {})
        state.setdefault("stop_loss_cooldown_overrides", {})
        for key in (
            "last_hourly_status_report_at", "telegram_close_notified_ids",
            "last_daily_excel_report_date", "last_daily_excel_report_path",
            "last_equity_baseline_date", "last_equity_baseline_at",
            "equity_take_profit_triggered", "equity_take_profit_triggered_at",
        ):
            state.pop(key, None)
        if self.exchange_mode() in {"binance_futures_testnet", "binance_futures_live"}:
            state["positions"] = []
        state["candidates"] = [
            item for item in state.get("candidates", [])
            if str(item.get("analyzer_direction", "")) not in {"做多", "做空", "观望", "等待", "错误", "关闭"}
        ]
        state.setdefault("trade_history", [])
        state.setdefault("open_order_history", [])
        open_records = [item for item in state.get("trade_history", []) if item.get("close_reason") == "Binance Testnet 开仓记录"]
        if open_records:
            merged = [*open_records, *state.get("open_order_history", [])]
            seen_open_ids = set()
            open_history = []
            for item in merged:
                key = str(item.get("entry_order_id") or f"{item.get('symbol')}-{item.get('time')}")
                if key in seen_open_ids:
                    continue
                seen_open_ids.add(key)
                open_history.append(item)
            state["open_order_history"] = open_history[:500]
        state["trade_history"] = [
            item
            for item in state.get("trade_history", [])
            if self.record_belongs_to_current_exchange(item)
            and not str(item.get("id", "")).startswith(f"{self.exchange_mode()}-income-")
        ]
        state.setdefault("events", [])
        state.setdefault("old_rebound_whitelist_suppressed", [])
        state.pop("analyzer_cache", None)
        state.setdefault("last_error", "")
        return state

    def persist(self) -> None:
        save_json(self.state_path, self.state)

    def event(self, level: str, message: str) -> None:
        self.state.setdefault("events", []).insert(0, {"time": iso_now(), "level": level, "message": message})
        self.state["events"] = self.state["events"][:80]

    def is_live_trading(self) -> bool:
        return bool(self.config.get("live_trading_enabled", False))

    def exchange_mode(self) -> str:
        return "binance_futures_live" if self.is_live_trading() else "binance_futures_testnet"

    def exchange_label(self) -> str:
        return "Binance Futures 实盘" if self.is_live_trading() else "Binance Futures Testnet"

    def exchange_record_prefix(self) -> str:
        return "Binance Live" if self.is_live_trading() else "Binance Testnet"

    def exchange_config(self) -> dict[str, Any]:
        """根据实盘开关选择接口配置；全局仓位模式覆盖各环境旧配置。"""
        key = "futures_live" if self.is_live_trading() else "futures_testnet"
        futures = dict(self.config.get(key, {}))
        margin_type = str(self.config.get("margin_type", futures.get("margin_type", "ISOLATED"))).upper()
        futures["margin_type"] = margin_type if margin_type in {"ISOLATED", "CROSSED"} else "ISOLATED"
        return futures

    def exchange_base_url(self) -> str:
        futures = self.exchange_config()
        return futures.get("base_url", "https://fapi.binance.com" if self.is_live_trading() else "https://testnet.binancefuture.com")

    def exchange_time_offset_ms(self, force: bool = False) -> int:
        mode = self.exchange_mode()
        now_ms = int(time.time() * 1000)
        cached = self.exchange_time_offsets.get(mode, {})
        if not force and cached and now_ms - int(cached.get("synced_at_ms", 0)) < 5 * 60 * 1000:
            return int(cached.get("offset_ms", 0))
        try:
            started_ms = int(time.time() * 1000)
            payload = http_get_json(
                self.exchange_base_url(),
                "/fapi/v1/time",
                timeout=min(5.0, float(self.config.get("request_timeout_sec", 6))),
            )
            finished_ms = int(time.time() * 1000)
            server_time_ms = int(fnum(payload.get("serverTime")))
            local_midpoint_ms = (started_ms + finished_ms) // 2
            offset_ms = server_time_ms - local_midpoint_ms
            self.exchange_time_offsets[mode] = {"offset_ms": offset_ms, "synced_at_ms": finished_ms}
            return offset_ms
        except Exception:
            return int(cached.get("offset_ms", 0)) if cached else 0

    def record_belongs_to_current_exchange(self, record: dict[str, Any]) -> bool:
        mode = str(record.get("execution_mode", ""))
        if mode:
            return mode == self.exchange_mode()
        return not self.is_live_trading()

    def load_signal_review_state(self) -> dict[str, Any]:
        return load_json_lenient(SIGNAL_REVIEW_STATE_PATH, {"signals": {}, "open_orders": {}})

    def save_signal_review_state(self, review_state: dict[str, Any]) -> None:
        signals = dict(review_state.get("signals", {}))
        if len(signals) > 2000:
            trimmed = sorted(signals.items(), key=lambda item: str(item[1].get("scan_time", "")), reverse=True)[:2000]
            review_state["signals"] = dict(trimmed)
        open_orders = dict(review_state.get("open_orders", {}))
        if len(open_orders) > 1000:
            review_state["open_orders"] = dict(list(open_orders.items())[-1000:])
        save_json(SIGNAL_REVIEW_STATE_PATH, review_state)

    def signal_review_id(self, scan_id: int, symbol: str, signal_mode: str = "") -> str:
        suffix = "-" + signal_mode.replace("_", "-") if signal_mode in TOP_ACCOUNT_MODES else ""
        return f"scan-{scan_id}-{symbol}{suffix}"

    def signal_review_payload(self, signal: Signal, scan_id: int, scan_time: str) -> dict[str, Any]:
        return {
            "id": self.signal_review_id(scan_id, signal.symbol, signal.signal_mode),
            "scan_id": scan_id,
            "scan_time": scan_time,
            "symbol": signal.symbol,
            "side": signal.side,
            "score": signal.score,
            "price": signal.price,
            "quote_volume": signal.quote_volume,
            "change_24h_pct": signal.change_24h_pct,
            "change_4h_pct": signal.change_4h_pct,
            "change_1h_pct": signal.change_1h_pct,
            "volume_ratio": signal.volume_ratio,
            "open_interest_24h_pct": signal.open_interest_24h_pct,
            "funding_rate_pct": signal.funding_rate_pct,
            "long_short_ratio": signal.long_short_ratio,
            "taker_long_short_ratio": signal.taker_long_short_ratio,
            "signal_mode": signal.signal_mode,
            "signal_model": signal.signal_model,
            "signal_heat_level": signal.signal_heat_level,
            "market_regime_score": signal.market_regime_score,
            "market_regime_label": signal.market_regime_label,
            "market_regime_reason": signal.market_regime_reason,
            "risk_level": signal.risk_level,
            "analyzer_direction": signal.analyzer_direction,
            "analyzer_confidence_pct": signal.analyzer_confidence_pct,
            "analyzer_reason": signal.analyzer_reason,
            "trigger_reason": signal.trigger_reason,
            "reject_reason": signal.reject_reason,
            "decision_summary": signal.decision_summary,
            "decision_steps": list(signal.decision_steps),
            "opened": False,
            "open_order_id": "",
            "opened_at": "",
            "entry_price": 0.0,
            "closed": False,
            "closed_at": "",
            "close_reason": "",
            "pnl_usdt": 0.0,
            "roi_pct": 0.0,
            "future_return_15m_pct": None,
            "future_return_60m_pct": None,
            "future_return_240m_pct": None,
        }

    def record_signal_review_scan(self, signals: list[Signal]) -> None:
        """在近期索引中记录每轮候选及拒绝原因。"""
        scan_id = int(self.state.get("scan_count", 0))
        scan_time = str(self.state.get("last_scan_at") or iso_now())
        review_state = self.load_signal_review_state()
        signals_state = review_state.setdefault("signals", {})
        for signal in signals:
            payload = self.signal_review_payload(signal, scan_id, scan_time)
            signals_state[payload["id"]] = payload
        self.save_signal_review_state(review_state)

    def mark_signal_review_opened(self, signal: Signal, record: dict[str, Any]) -> None:
        review_id = record.get("signal_review_id") or self.signal_review_id(
            int(self.state.get("scan_count", 0)), signal.symbol, signal.signal_mode
        )
        review_state = self.load_signal_review_state()
        item = review_state.setdefault("signals", {}).get(review_id)
        if not item:
            item = self.signal_review_payload(signal, int(self.state.get("scan_count", 0)), str(self.state.get("last_scan_at") or iso_now()))
            item["id"] = review_id
            review_state["signals"][review_id] = item
        item.update(
            {
                "opened": True,
                "open_order_id": str(record.get("entry_order_id") or ""),
                "opened_at": record.get("time") or iso_now(),
                "entry_price": fnum(record.get("entry_price"), signal.price),
                "original_side": record.get("original_side", signal.side),
                "executed_side": record.get("side", signal.side),
                "reverse_order": bool(record.get("reverse_order", False)),
                "decision_summary": signal.decision_summary,
                "decision_steps": list(signal.decision_steps),
            }
        )
        review_state.setdefault("open_orders", {})[str(record.get("entry_order_id") or review_id)] = review_id
        self.save_signal_review_state(review_state)

    def mark_signal_review_closed(self, open_record: dict[str, Any], trade_row: dict[str, Any]) -> None:
        review_id = str(open_record.get("signal_review_id") or "")
        entry_order_id = str(open_record.get("entry_order_id") or "")
        review_state = self.load_signal_review_state()
        if not review_id and entry_order_id:
            review_id = str(review_state.get("open_orders", {}).get(entry_order_id, ""))
        if not review_id:
            return
        item = review_state.setdefault("signals", {}).get(review_id)
        if not item:
            return
        item.update(
            {
                "closed": True,
                "closed_at": trade_row.get("closed_at") or iso_now(),
                "close_reason": trade_row.get("close_reason", ""),
                "pnl_usdt": fnum(trade_row.get("pnl_usdt")),
                "roi_pct": fnum(trade_row.get("roi_pct")),
            }
        )
        self.save_signal_review_state(review_state)

    def update_signal_future_returns(self, price_map: dict[str, float]) -> None:
        """用后续扫描价回填信号出现后 15/60/240 分钟的价格变化。"""
        review_state = self.load_signal_review_state()
        signals_state = review_state.setdefault("signals", {})
        now_ms = int(time.time() * 1000)
        changed = False
        horizons = [(15, "future_return_15m_pct"), (60, "future_return_60m_pct"), (240, "future_return_240m_pct")]
        for item in signals_state.values():
            symbol = str(item.get("symbol", ""))
            entry_price = fnum(item.get("price"))
            scan_ms = parse_time_ms(item.get("scan_time"))
            current_price = price_map.get(symbol)
            if not symbol or entry_price <= 0 or not current_price or scan_ms <= 0:
                continue
            for minutes, field in horizons:
                if item.get(field) is not None:
                    continue
                if now_ms - scan_ms < minutes * 60 * 1000:
                    continue
                value = pct(current_price, entry_price)
                item[field] = round(value, 4)
                changed = True
        if changed:
            self.save_signal_review_state(review_state)

    def build_square_open_post(self, signal: Signal, record: dict[str, Any]) -> str:
        execution_side = str(record.get("side") or signal.side)
        side = self.side_cn(execution_side)
        side_view = "\u770b\u591a" if execution_side == "LONG" else "\u770b\u7a7a"
        confirm_text = "-"
        if signal.analyzer_direction:
            confirm_text = f"{signal.analyzer_direction} {signal.analyzer_confidence_pct / 10:.1f}/10"
        mode_text = self.signal_mode_label(signal.signal_mode)
        tier_label = {
            "excellent": "\u9ad8\u8d28\u91cf\u4fe1\u53f7\uff0c\u6309\u5f3a\u5316\u4ed3\u5904\u7406",
            "strong": "\u5f3a\u4fe1\u53f7\uff0c\u7565\u5fae\u52a0\u4ed3\u5904\u7406",
            "standard": "\u8d28\u91cf\u8fbe\u6807\uff0c\u6309\u6807\u51c6\u4ed3\u5904\u7406",
            "low": "\u8fb9\u7f18\u4fe1\u53f7\uff0c\u8f7b\u4ed3\u8bd5\u63a2",
            "fixed": "\u56fa\u5b9a\u4ed3\u4f4d\u6267\u884c",
        }.get(str(record.get("sizing_tier") or ""), "")
        entry = price_text(signal.price)
        take_profit = str(record.get("take_profit", "-"))
        stop_price = str(record.get("stop_price", "-"))
        reason = str(signal.trigger_reason or "-").strip()
        confirm = str(signal.analyzer_reason or "").strip()
        disclaimer = str(self.config.get("square_publish_disclaimer", "")).strip()
        square_symbol = signal.symbol
        quote_asset = str(self.config.get("quote_asset", "USDT")).upper()
        if square_symbol.upper().endswith(quote_asset):
            square_symbol = square_symbol[: -len(quote_asset)]
        seed = f"{record.get('entry_order_id') or ''}-{signal.symbol}-{record.get('time') or iso_now()}"
        template_index = int(hashlib.sha256(seed.encode("utf-8")).hexdigest(), 16) % 5
        templates = [
            [
                f"${square_symbol} \u8fd9\u6ce2\u6211\u504f{side_view}\uff0c\u5148\u8bb0\u5f55\u4e00\u7b14{side}\u5355\u3002",
                f"\u5165\u573a\uff1a{entry}\uff5c\u6b62\u76c8\uff1a{take_profit}\uff5c\u6b62\u635f\uff1a{stop_price}",
                f"\u4fe1\u53f7\uff1a{mode_text}\uff5c\u7cfb\u7edf\u5206 {signal.score:.2f}\uff5c\u786e\u8ba4 {confirm_text}",
                f"\u7406\u7531\uff1a{reason}",
            ],
            [
                f"${square_symbol} \u8fd9\u91cc\u5f00\u59cb\u6709\u70b9\u610f\u601d\u4e86\uff0c\u6211\u73b0\u5728\u504f{side_view}\u3002",
                f"\u8fd9\u5355\u770b\u7684\u662f\u77ed\u7ebf\u5ef6\u7eed\uff0c\u5165\u573a {entry}\uff0c\u9632\u5b88 {stop_price}\uff0c\u76ee\u6807\u5148\u770b {take_profit}\u3002",
                f"{mode_text}\uff0c\u7cfb\u7edf\u5206 {signal.score:.2f}\uff0c\u786e\u8ba4 {confirm_text}\u3002",
                f"\u89e6\u53d1\u70b9\uff1a{reason}",
            ],
            [
                f"${square_symbol} \u5f53\u524d{side_view}\u7ed3\u6784\u6bd4\u8f83\u987a\uff0c\u8bb0\u5f55\u4e00\u7b14{side}\u5355\u3002",
                f"\u6a21\u5f0f\uff1a{mode_text}\uff5c\u7cfb\u7edf\u5206\uff1a{signal.score:.2f}\uff5c\u786e\u8ba4\uff1a{confirm_text}",
                f"\u70b9\u4f4d\uff1a\u5165\u573a {entry}\uff0c\u6b62\u76c8 {take_profit}\uff0c\u6b62\u635f {stop_price}",
                f"\u4e3b\u8981\u903b\u8f91\uff1a{reason}",
            ],
            [
                f"${square_symbol} \u6ce2\u52a8\u8d77\u6765\u4e86\uff0c\u8fd9\u79cd\u7968\u6211\u53ea\u770b\u8282\u594f\uff0c\u4e0d\u604b\u6218\u3002",
                f"\u65b9\u5411\uff1a{side_view}\uff5c\u5165\u573a\uff1a{entry}\uff5c\u6b62\u76c8\uff1a{take_profit}\uff5c\u6b62\u635f\uff1a{stop_price}",
                f"\u4fe1\u53f7\u5171\u632f\uff1a{mode_text}\uff0c\u7cfb\u7edf\u5206 {signal.score:.2f}\uff0c\u786e\u8ba4 {confirm_text}",
                f"\u5982\u679c\u653e\u91cf\u4e0d\u80fd\u5ef6\u7eed\uff0c\u5c31\u6309\u6b62\u635f\u7eaa\u5f8b\u5904\u7406\u3002",
            ],
            [
                f"${square_symbol} \u7ed9\u5230\u4e00\u7b14{side}\u673a\u4f1a\uff0c\u6211\u5148\u8ddf\u968f\u4fe1\u53f7\u8bb0\u5f55\u3002",
                f"\u5165\u573a {entry}\uff0c\u6b62\u76c8 {take_profit}\uff0c\u6b62\u635f {stop_price}\u3002",
                f"\u4f9d\u636e\uff1a{reason}\uff1b\u5e02\u573a\u786e\u8ba4 {confirm_text}\u3002",
            ],
        ]
        lines = templates[template_index]
        if tier_label:
            lines.append(f"\u4ed3\u4f4d\u8ba1\u5212\uff1a{tier_label}")
        if confirm:
            lines.append(f"\u786e\u8ba4\uff1a{confirm}")
        if disclaimer:
            lines.append(disclaimer)
        return "\n".join(lines)

    def publish_square_text(self, text: str) -> dict[str, Any]:
        if not self.config.get("square_publish_enabled", True):
            return {"ok": False, "skipped": True, "error": "Binance Square 自动发布未启用"}
        api_key = os.environ.get("BINANCE_SQUARE_OPENAPI_KEY", "").strip()
        if not api_key:
            raise RuntimeError("未配置 BINANCE_SQUARE_OPENAPI_KEY")
        payload = {"contentType": 1, "bodyTextOnly": text}
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            "https://www.binance.com/bapi/composite/v1/public/pgc/openApi/content/add",
            data=raw_body,
            method="POST",
            headers={
                "X-Square-OpenAPI-Key": api_key,
                "Content-Type": "application/json",
                "clienttype": "binanceSkill",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                response_text = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            response_text = exc.read().decode("utf-8", errors="replace")
            if exc.code == 504:
                return {"ok": True, "id": "unavailable", "link": "unavailable", "output": "Square returned 504 after submission"}
            raise RuntimeError(f"Binance Square HTTP {exc.code}: {response_text}") from exc
        except Exception as exc:
            raise RuntimeError(f"Binance Square 请求失败：{exc}") from exc
        try:
            data = json.loads(response_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Binance Square 返回非 JSON：{response_text[:300]}") from exc
        if data.get("code") != "000000":
            raise RuntimeError(f"Binance Square API error [{data.get('code')}]: {data.get('message')}")
        result = data.get("data") or {}
        return {"ok": True, "id": result.get("id") or "", "link": result.get("shareLink") or "", "output": response_text}

    def record_square_publish_result(self, entry_order_id: Any, payload: dict[str, Any]) -> None:
        entry_id = str(entry_order_id or "")
        if not entry_id:
            return
        with self.lock:
            for item in self.state.get("open_order_history", []):
                if str(item.get("entry_order_id") or "") == entry_id:
                    item.update(payload)
                    break
            self.persist()

    def publish_square_open_position_async(self, signal: Signal, record: dict[str, Any]) -> None:
        if not self.config.get("square_publish_enabled", True) or not self.config.get("square_publish_on_open", True):
            return
        entry_order_id = record.get("entry_order_id")
        text = self.build_square_open_post(signal, record)
        record["square_post_status"] = "pending"
        record["square_post_text"] = text
        self.record_square_publish_result(entry_order_id, {"square_post_status": "pending", "square_post_text": text})

        def worker() -> None:
            try:
                result = self.publish_square_text(text)
                payload = {
                    "square_post_status": "posted",
                    "square_post_id": result.get("id") or "",
                    "square_post_link": result.get("link") or "",
                    "square_post_error": "",
                }
                record.update(payload)
                self.record_square_publish_result(entry_order_id, payload)
                link_text = f"：{payload['square_post_link']}" if payload.get("square_post_link") and payload.get("square_post_link") != "unavailable" else ""
                with self.lock:
                    self.event("info", f"{signal.symbol} 开仓信息已发布到 Binance Square{link_text}")
                    self.persist()
            except Exception as exc:
                payload = {"square_post_status": "failed", "square_post_error": str(exc)}
                record.update(payload)
                self.record_square_publish_result(entry_order_id, payload)
                with self.lock:
                    self.event("warn", f"{signal.symbol} Binance Square 自动发布失败：{exc}")
                    self.persist()

        threading.Thread(target=worker, name=f"square-post-{signal.symbol}", daemon=True).start()

    def start(self) -> None:
        with self.lock:
            if self.state.get("running"):
                return
            self.state["running"] = True
            self.state["mode"] = self.exchange_mode()
            self.state["started_at"] = self.state.get("started_at") or iso_now()
            self.stop_event.clear()
            self.event("info", f"机器人已启动，当前执行层为 {self.exchange_label()}")
            self.persist()
            self.thread = threading.Thread(target=self.run_loop, name="paper-dashboard-bot", daemon=True)
            self.thread.start()

    def stop(self) -> None:
        with self.lock:
            self.state["running"] = False
            self.state["next_scan_at"] = None
            self.stop_event.set()
            self.event("info", "机器人已停止")
            self.persist()

    def close_all_positions(self) -> dict[str, Any]:
        closed = 0
        try:
            self.sync_exchange_state()
            with self.lock:
                positions = list(self.state.get("positions", []))
            for pos in positions:
                self.exchange_close_position(pos)
                closed += 1
            with self.lock:
                self.event("trade", f"已提交 {self.exchange_label()} 全部平仓 {closed} 笔")
                if self.tracked_limit_entries():
                    self.event("warn", "全部平仓不会撤销未成交的限价开仓单，请在交易所单独撤单。")
                self.persist()
        except Exception as exc:
            with self.lock:
                self.state["last_error"] = str(exc)
                self.event("error", f"全部平仓失败：{exc}")
                self.persist()
        self.sync_exchange_state()
        return self.snapshot()

    def sync_exchange_snapshot(self) -> dict[str, Any]:
        try:
            self.sync_exchange_state()
        except Exception as exc:
            with self.lock:
                self.state["exchange_status"] = "error"
                self.state["last_error"] = str(exc)
                self.event("error", f"{self.exchange_label()} 同步失败：{exc}")
                self.persist()
        return self.snapshot()

    def reset_test_state(self) -> dict[str, Any]:
        try:
            self.sync_exchange_state()
        except Exception as exc:
            with self.lock:
                self.state["exchange_status"] = "error"
                self.state["last_error"] = str(exc)
                self.event("error", f"重置前同步 {self.exchange_label()} 失败：{exc}")
                self.persist()
            return {"ok": False, "error": f"重置前同步失败：{exc}", **self.snapshot()}
        with self.lock:
            if self.state.get("positions"):
                return {"ok": False, "error": f"{self.exchange_label()} 仍有持仓，请先全部平仓后再重置。", **self.snapshot()}
            if self.tracked_limit_entries():
                return {"ok": False, "error": "仍有限价开仓单待处理，请先在交易所撤单或等待成交后同步。", **self.snapshot()}
            self.stop_event.set()
            self.state["running"] = False
            self.state["next_scan_at"] = None
            self.state["scan_in_progress"] = False
            self.state["started_at"] = None
            self.state["test_started_at"] = iso_now()
            self.state["last_scan_at"] = None
            self.state["last_scan_finished_at"] = None
            self.state["last_scan_duration_sec"] = 0.0
            self.state["scan_count"] = 0
            self.state["realized_pnl_usdt"] = 0.0
            self.state["equity_high_watermark_usdt"] = float(self.config.get("initial_equity_usdt", 100.0))
            self.state["max_drawdown_pct"] = 0.0
            self.state["take_profit_count"] = 0
            self.state["stop_loss_count"] = 0
            self.state["positions"] = []
            self.state["exchange_open_positions"] = []
            self.state["candidates"] = []
            self.state["trade_history"] = []
            self.state["open_order_history"] = []
            self.state["events"] = []
            self.state["reconciled_close_ids"] = []
            self.state["last_error"] = ""
            self.event("info", "测试数据已清空，已重新开始。")
            self.persist()
        return {"ok": True, **self.snapshot()}

    def validate_top_account_settings(self, patch: dict[str, Any], mode: str, threshold_field: str) -> None:
        label = self.signal_mode_label(mode)
        limits = {}
        for field in (threshold_field, "min_24h_pct", "max_24h_pct", "min_quote_volume_usdt", "max_quote_volume_usdt"):
            key = f"{mode}_{field}"
            value = fnum(patch.get(key, self.config[key]), math.nan)
            if not math.isfinite(value):
                raise ValueError(f"{label}参数须为有效数字")
            limits[field] = value
        if min(limits[threshold_field], limits["min_quote_volume_usdt"], limits["max_quote_volume_usdt"]) < 0:
            raise ValueError(f"{label}多空比门槛和成交额上下限不能为负")
        if limits["min_24h_pct"] > limits["max_24h_pct"]:
            raise ValueError(f"{label}24h涨幅下限不能高于上限")
        if 0 < limits["max_quote_volume_usdt"] < limits["min_quote_volume_usdt"]:
            raise ValueError(f"{label}24h最高成交额不能低于最低成交额，填 0 表示不限")
        share_key = f"{mode}_min_side_account_pct"
        if share_key in patch and not 0 <= fnum(patch[share_key], -1) <= 100:
            raise ValueError(f"{label}账户占比门槛须为 0% 到 100% 之间的有效数字")
        if mode == "top_account_short":
            rise_key = f"{mode}_min_long_account_rise_pct"
            if rise_key in patch and fnum(patch[rise_key], -1) < 0:
                raise ValueError(f"{label}账户占比涨幅门槛须为非负的有效数字")
            low_key = f"{mode}_min_historical_low_distance_pct"
            if low_key in patch and not 0 <= fnum(patch[low_key], -1) <= 100:
                raise ValueError(f"{label}历史低价距离须为 0% 到 100% 之间的有效数字")
        funding_key = f"{mode}_funding_abs_max_pct"
        if funding_key in patch and fnum(patch[funding_key], -1) < 0:
            raise ValueError(f"{label}资金费率绝对值上限须为非负的有效数字")
        limit_key = f"{mode}_ratio_limit"
        if limit_key in patch:
            limit = fnum(str(patch[limit_key]))
            if limit < 2 or not limit.is_integer():
                raise ValueError(f"{label}大户账户多空比拉取条数须为不小于 2 的整数")
        for field in ("margin_per_trade_usdt", "take_profit_roi_pct", "stop_loss_roi_pct"):
            key = f"{mode}_{field}"
            if key in patch and fnum(patch[key]) <= 0:
                raise ValueError(f"{label}保证金、止盈和止损须为正数")
        leverage_key = f"{mode}_leverage"
        if leverage_key in patch:
            leverage = fnum(patch[leverage_key])
            if leverage < 1 or not leverage.is_integer():
                raise ValueError(f"{label}杠杆须为正整数")
        entry_key = f"{mode}_entry_type"
        if entry_key in patch and str(patch[entry_key]).strip().upper() not in {"MARKET", "LIMIT"}:
            raise ValueError(f"{label}开仓方式无效")
        offset_key = f"{mode}_limit_offset_pct"
        if offset_key in patch and not 0 <= fnum(patch[offset_key], -1) < 100:
            raise ValueError(f"{label}限价偏移须为非负且小于 100%，否则无法计算有效买入价")

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "margin_per_trade_usdt": float,
            "leverage": int,
            "take_profit_roi_pct": float,
            "stop_loss_roi_pct": float,
            "take_profit_trigger_price_type": str,
            "stop_loss_trigger_price_type": str,
            "take_profit_cooldown_enabled": str,
            "stop_loss_cooldown_minutes": int,
            "scan_interval_sec": int,
            "max_scan_runtime_sec": int,
            "max_candidates_per_scan": int,
            "shared_pool_max_candidates": int,
            "shared_pool_24h_min_pct": float,
            "shared_pool_24h_max_pct": float,
            "shared_pool_min_quote_volume_usdt": float,
            "shared_pool_priority": str,
            "old_rebound_whitelist_enabled": str,
            "old_rebound_whitelist_min_24h_change_pct": float,
            "pre_start_long_enabled": str,
            "pre_start_volume_auto_trade_enabled": str,
            "pre_start_volume_15m_min_usdt": float,
            "pre_start_volume_relative_min": float,
            "pre_start_volume_growth_min": float,
            "pre_start_volume_taker_min": float,
            "pre_start_24h_min_pct": float,
            "pre_start_24h_max_pct": float,
            "pre_start_15m_min_pct": float,
            "pre_start_15m_max_pct": float,
            "pre_start_1h_min_pct": float,
            "pre_start_1h_max_pct": float,
            "pre_start_volume_ratio_min": float,
            "pre_start_volume_ratio_max": float,
            "pre_start_taker_ratio_min": float,
            "pre_start_oi_1h_min_pct": float,
            "pre_start_funding_abs_max_pct": float,
            "pre_start_top_short_account_max_pct": float,
            "pre_start_long_short_max": float,
            "pre_start_market_confirm_min_score": float,
            "pre_start_margin_per_trade_usdt": float,
            "pre_start_leverage": int,
            "pre_start_margin_type": str,
            "pre_start_take_profit_roi_pct": float,
            "pre_start_stop_loss_roi_pct": float,
            "old_rebound_short_enabled": str,
            "old_rebound_short_15m_max_pct": float,
            "old_rebound_short_15m_min_pct": float,
            "old_rebound_short_1h_max_pct": float,
            "old_rebound_short_min_low_distance_pct": float,
            "old_rebound_short_min_historical_low_distance_pct": float,
            "old_rebound_short_volume_ratio_min": float,
            "old_rebound_short_volume_ratio_max": float,
            "old_rebound_short_taker_ratio_max": float,
            "old_rebound_short_long_short_min": float,
            "old_rebound_short_oi_1h_min_pct": float,
            "old_rebound_short_funding_abs_max_pct": float,
            "old_rebound_short_confirm_min_score": float,
            "old_rebound_short_margin_per_trade_usdt": float,
            "old_rebound_short_leverage": int,
            "old_rebound_short_entry_type": str,
            "old_rebound_short_limit_offset_pct": float,
            "old_rebound_short_margin_type": str,
            "tradfi_enabled": str,
            "tradfi_auto_trade_enabled": str,
            "tradfi_long_enabled": str,
            "tradfi_short_enabled": str,
            "tradfi_priority": str,
            "tradfi_max_candidates": int,
            "tradfi_min_quote_volume_usdt": float,
            "tradfi_min_24h_change_pct": float,
            "tradfi_max_4h_change_pct": float,
            "tradfi_min_15m_quote_volume_usdt": float,
            "tradfi_margin_per_trade_usdt": float,
            "tradfi_leverage": int,
            "tradfi_margin_type": str,
            "tradfi_take_profit_roi_pct": float,
            "tradfi_stop_loss_roi_pct": float,
            "tradfi_long_margin_per_trade_usdt": float,
            "tradfi_long_leverage": int,
            "tradfi_long_margin_type": str,
            "tradfi_long_entry_type": str,
            "tradfi_long_limit_offset_pct": float,
            "tradfi_long_take_profit_roi_pct": float,
            "tradfi_long_stop_loss_roi_pct": float,
            "tradfi_short_margin_per_trade_usdt": float,
            "tradfi_short_leverage": int,
            "tradfi_short_margin_type": str,
            "tradfi_short_entry_type": str,
            "tradfi_short_limit_offset_pct": float,
            "tradfi_short_take_profit_roi_pct": float,
            "tradfi_short_stop_loss_roi_pct": float,
            "kline_15m_limit": int,
            "kline_1h_limit": int,
            "max_open_positions": int,
            "max_exposure_pct": float,
            "signal_score_threshold": float,
            "strong_long_24h_min_change_pct": float,
            "strong_long_enabled": str,
            "strong_short_enabled": str,
            "margin_type": str,
            "market_confirm_min_score": float,
            "short_market_confirm_min_score": float,
            "short_max_24h_high_drawdown_pct": float,
            "short_structure_confirmation_enabled": str,
            "short_structure_min_score": float,
            "long_structure_confirmation_enabled": str,
            "long_structure_min_score": float,
            "market_regime_filter_enabled": str,
            "market_regime_min_score": float,
            "max_new_positions_per_scan": int,
            "old_rebound_short_reverse_orders_enabled": str,
            "pre_start_long_reverse_orders_enabled": str,
            "pre_start_dual_orders_enabled": str,
            "pre_start_entry_type": str,
            "pre_start_limit_offset_pct": float,
            "blocked_symbols": str,
            "live_trading_enabled": str,
            "square_publish_enabled": str,
            "square_publish_on_open": str,
        }
        top_account_toggles = {f"{mode}_enabled" for mode in TOP_ACCOUNT_MODES}
        top_account_ints = {f"{mode}_{field}" for mode in TOP_ACCOUNT_MODES for field in ("leverage", "ratio_limit")}
        for mode, (_, threshold_field) in TOP_ACCOUNT_MODES.items():
            allowed.update({f"{mode}_{field}": float for field in (
                threshold_field, "min_side_account_pct", "funding_abs_max_pct", "ratio_limit", "min_24h_pct", "max_24h_pct",
                "min_quote_volume_usdt", "max_quote_volume_usdt", "margin_per_trade_usdt",
                "leverage", "limit_offset_pct", "take_profit_roi_pct", "stop_loss_roi_pct",
            )})
            if mode == "top_account_short":
                allowed[f"{mode}_min_long_account_rise_pct"] = float
                allowed[f"{mode}_min_historical_low_distance_pct"] = float
            allowed.update({f"{mode}_{field}": str for field in ("enabled", "reverse_orders_enabled", "entry_type")})
        with self.lock:
            shared_min = float(patch.get("shared_pool_24h_min_pct", self.config["shared_pool_24h_min_pct"]))
            shared_max = float(patch.get("shared_pool_24h_max_pct", self.config["shared_pool_24h_max_pct"]))
            if shared_min > shared_max:
                raise ValueError("双策略24h涨幅下限不能高于上限")
            for mode, (_, threshold_field) in TOP_ACCOUNT_MODES.items():
                self.validate_top_account_settings(patch, mode, threshold_field)
            if "old_rebound_whitelist_min_24h_change_pct" in patch:
                threshold = fnum(patch["old_rebound_whitelist_min_24h_change_pct"], float("nan"))
                if not 0 <= threshold <= 1000:
                    raise ValueError("老币反弹白名单涨幅阈值须在0%到1000%之间")
            if "old_rebound_short_15m_min_pct" in patch:
                threshold = fnum(patch["old_rebound_short_15m_min_pct"], float("nan"))
                if not -50 <= threshold <= 0:
                    raise ValueError("老币15m跌幅下限须在-50%到0%之间")
            previous_mode = self.exchange_mode()
            if "live_trading_enabled" in patch:
                use_live = str(patch["live_trading_enabled"]).strip().lower() in {"1", "true", "yes", "on"}
                if use_live != self.is_live_trading() and self.tracked_limit_entries():
                    raise ValueError("仍有限价开仓单待处理，暂不能切换实盘/测试网")
            if "old_rebound_short_entry_type" in patch:
                if str(patch["old_rebound_short_entry_type"]).strip().upper() not in {"MARKET", "LIMIT"}:
                    raise ValueError("老币反弹开仓方式无效")
            if "old_rebound_short_limit_offset_pct" in patch:
                if fnum(patch["old_rebound_short_limit_offset_pct"], -1) < 0:
                    raise ValueError("老币反弹限价偏移须为非负的有效数字")
            if "pre_start_entry_type" in patch:
                if str(patch["pre_start_entry_type"]).strip().upper() not in {"MARKET", "LIMIT"}:
                    raise ValueError("预启动开仓方式无效")
            if "pre_start_limit_offset_pct" in patch:
                if fnum(patch["pre_start_limit_offset_pct"], -1) < 0:
                    raise ValueError("预启动限价偏移须为非负的有效数字")
            if "pre_start_top_short_account_max_pct" in patch:
                if not math.isfinite(fnum(patch["pre_start_top_short_account_max_pct"], math.nan)):
                    raise ValueError("预启动大户空仓账户占比上限须为有效数字")
            for side, label in (("long", "做多"), ("short", "做空")):
                entry_key = f"tradfi_{side}_entry_type"
                offset_key = f"tradfi_{side}_limit_offset_pct"
                if entry_key in patch and str(patch[entry_key]).strip().upper() not in {"MARKET", "LIMIT"}:
                    raise ValueError(f"股票{label}开仓方式无效")
                if offset_key in patch:
                    offset = fnum(patch[offset_key], -1)
                    if offset < 0:
                        raise ValueError(f"股票{label}限价偏移须为非负的有效数字")
                    if side == "long" and offset >= 100:
                        raise ValueError("股票做多限价偏移须小于 100%，否则无法计算有效买入价")
            pre_start_toggles = ("pre_start_dual_orders_enabled", "pre_start_long_reverse_orders_enabled")
            enabled_values = {"1", "true", "yes", "on"}
            if all(str(patch.get(key, self.config[key])).strip().lower() in enabled_values for key in pre_start_toggles):
                raise ValueError("预启动双向订单和反向订单不能同时开启")
            for key, caster in allowed.items():
                if key not in patch:
                    continue
                if key in pre_start_toggles or key.endswith("_reverse_orders_enabled") or key in top_account_toggles or key in {"square_publish_enabled", "square_publish_on_open", "live_trading_enabled", "market_regime_filter_enabled", "long_structure_confirmation_enabled", "old_rebound_whitelist_enabled", "short_structure_confirmation_enabled", "pre_start_long_enabled", "pre_start_volume_auto_trade_enabled", "old_rebound_short_enabled", "strong_long_enabled", "strong_short_enabled", "take_profit_cooldown_enabled", "tradfi_enabled", "tradfi_auto_trade_enabled", "tradfi_long_enabled", "tradfi_short_enabled"}:
                    raw_value = str(patch[key]).strip().lower()
                    value = raw_value in enabled_values
                else:
                    value = caster(patch[key])
                if key.endswith("_entry_type"):
                    value = value.strip().upper()
                if key in top_account_ints:
                    value = int(value)
                if key == "shared_pool_priority" and value not in {"old_rebound_short", "pre_start_long"}:
                    value = "old_rebound_short"
                if key == "tradfi_priority" and value not in {"LONG", "SHORT"}:
                    value = "SHORT"
                if key in {"margin_type", "pre_start_margin_type", "old_rebound_short_margin_type", "tradfi_margin_type", "tradfi_long_margin_type", "tradfi_short_margin_type"}:
                    value = str(value).upper()
                    if value not in {"ISOLATED", "CROSSED"}:
                        value = self.config["margin_type"] if key != "margin_type" else "ISOLATED"
                if key in {"take_profit_trigger_price_type", "stop_loss_trigger_price_type"}:
                    value = str(value).upper()
                    if value not in {"MARK_PRICE", "CONTRACT_PRICE"}:
                        value = "MARK_PRICE"
                if key == "blocked_symbols":
                    value = normalize_symbol_list(value, str(self.config.get("quote_asset", "USDT")))
                if key in {"leverage", "pre_start_leverage", "old_rebound_short_leverage", "tradfi_leverage", "tradfi_long_leverage", "tradfi_short_leverage", "tradfi_max_candidates", "scan_interval_sec", "max_scan_runtime_sec", "max_candidates_per_scan", "shared_pool_max_candidates", "kline_15m_limit", "kline_1h_limit", "max_open_positions", "max_new_positions_per_scan"}:
                    value = max(1, int(value))
                if key in {
                    "margin_per_trade_usdt",
                    "pre_start_margin_per_trade_usdt",
                    "pre_start_take_profit_roi_pct",
                    "pre_start_stop_loss_roi_pct",
                    "old_rebound_short_margin_per_trade_usdt",
                    "tradfi_margin_per_trade_usdt",
                    "tradfi_take_profit_roi_pct",
                    "tradfi_stop_loss_roi_pct",
                    "tradfi_long_margin_per_trade_usdt",
                    "tradfi_long_take_profit_roi_pct",
                    "tradfi_long_stop_loss_roi_pct",
                    "tradfi_short_margin_per_trade_usdt",
                    "tradfi_short_take_profit_roi_pct",
                    "tradfi_short_stop_loss_roi_pct",
                    "take_profit_roi_pct",
                    "stop_loss_roi_pct",
                    "signal_score_threshold",
                    "market_confirm_min_score",
                    "short_market_confirm_min_score",
                    "pre_start_market_confirm_min_score",
                    "shared_pool_24h_max_pct",
                    "shared_pool_min_quote_volume_usdt",
                    "tradfi_min_quote_volume_usdt",
                    "tradfi_min_15m_quote_volume_usdt",
                    "pre_start_volume_15m_min_usdt",
                    "pre_start_volume_relative_min",
                    "pre_start_volume_growth_min",
                    "pre_start_volume_taker_min",
                    "short_max_24h_high_drawdown_pct",
                    "short_structure_min_score",
                    "long_structure_min_score",
                    "market_regime_min_score",
                    "pre_start_24h_min_pct",
                    "pre_start_24h_max_pct",
                    "pre_start_15m_min_pct",
                    "pre_start_15m_max_pct",
                    "pre_start_1h_min_pct",
                    "pre_start_1h_max_pct",
                    "pre_start_volume_ratio_min",
                    "pre_start_volume_ratio_max",
                    "pre_start_taker_ratio_min",
                    "pre_start_funding_abs_max_pct",
                    "pre_start_long_short_max",
                    "old_rebound_short_15m_max_pct",
                    "old_rebound_short_1h_max_pct",
                    "old_rebound_short_volume_ratio_min",
                    "old_rebound_short_volume_ratio_max",
                    "old_rebound_short_taker_ratio_max",
                    "old_rebound_short_long_short_min",
                    "old_rebound_short_funding_abs_max_pct",
                    "old_rebound_short_confirm_min_score",
                    "max_exposure_pct",
                }:
                    value = max(0.01, float(value))
                if key == "pre_start_oi_1h_min_pct":
                    value = float(value)
                if key == "shared_pool_24h_min_pct":
                    value = float(value)
                if key in {"tradfi_min_24h_change_pct", "tradfi_max_4h_change_pct"}:
                    value = fnum(value, float(DEFAULT_CONFIG[key]))
                if key == "old_rebound_short_oi_1h_min_pct":
                    value = float(value)
                if key in {"old_rebound_short_min_low_distance_pct", "strong_long_24h_min_change_pct"}:
                    value = max(0.0, float(value))
                if key == "old_rebound_short_min_historical_low_distance_pct":
                    if not math.isfinite(value) or not 0 <= value <= 100:
                        raise ValueError("老币距历史低价最小距离须在0%到100%之间")
                self.config[key] = value
            save_json(self.config_path, self.config)
            current_mode = self.exchange_mode()
            self.state["mode"] = current_mode
            if current_mode != previous_mode:
                for key in {
                    "available_balance_usdt",
                    "account_equity_usdt",
                    "wallet_balance_usdt",
                    "account_unrealized_pnl_usdt",
                    "exchange_account_mode",
                }:
                    self.state.pop(key, None)
                self.state["positions"] = []
                self.state["exchange_open_positions"] = []
                self.state["trade_history"] = []
                self.state["exchange_status"] = "unknown"
                self.state["last_error"] = ""
                self.state["equity_high_watermark_usdt"] = float(self.config.get("initial_equity_usdt", 100.0))
                self.state["max_drawdown_pct"] = 0.0
            self.event("info", "参数已保存")
            self.persist()
            return self.snapshot()

    def run_loop(self) -> None:
        """后台按配置间隔串行执行扫描；stop_event 用于及时停止等待。"""
        while not self.stop_event.is_set():
            with self.lock:
                running = bool(self.state.get("running"))
            if not running:
                return
            self.scan_once()
            interval = max(2, int(self.config.get("scan_interval_sec", 20)))
            with self.lock:
                self.state["next_scan_at"] = time.time() + interval
                self.persist()
            self.stop_event.wait(interval)

    def update_scan_stage(self, stage: str) -> None:
        with self.lock:
            self.state["scan_stage"] = stage

    def scan_once(self) -> None:
        """单轮主流程：公开行情 -> 交易所持仓 -> 候选信号 -> 开仓 -> 状态落盘。"""
        started = time.monotonic()
        def set_scan_stage(stage: str) -> None:
            self.update_scan_stage(stage)

        with self.lock:
            if self.state.get("scan_in_progress"):
                max_runtime = max(60, int(self.config.get("max_scan_runtime_sec", 180)))
                last_scan_ms = parse_time_ms(self.state.get("last_scan_at"))
                elapsed_sec = (int(time.time() * 1000) - last_scan_ms) / 1000 if last_scan_ms > 0 else 0
                if last_scan_ms > 0 and elapsed_sec > max_runtime:
                    self.event("error", f"上一轮扫描超过 {max_runtime} 秒未结束，已自动释放扫描状态")
                    self.state["scan_in_progress"] = False
                    self.state["scan_stage"] = "timeout"
                    self.state["last_scan_finished_at"] = iso_now()
                    self.state["last_scan_duration_sec"] = round(elapsed_sec, 2)
                else:
                    self.event("warn", "已有扫描正在进行，已跳过重复触发")
                    self.persist()
                    return
            self.state["scan_in_progress"] = True
            self.state["scan_stage"] = "starting"
            self.state["scan_count"] = int(self.state.get("scan_count", 0)) + 1
            self.state["last_scan_at"] = iso_now()
            self.state["last_error"] = ""
        try:
            try:
                set_scan_stage("fetch_tickers")
                tickers = self.fetch_tickers()
                with self.lock:
                    self.state["market_source"] = "binance_public"
            except Exception as exc:
                with self.lock:
                    self.state["market_source"] = "binance_public_error"
                    self.state["last_error"] = str(exc)
                    self.event("error", f"Binance 真实合约公开行情读取失败，本轮停止扫描且不会开仓：{exc}")
                    self.persist()
                return

            # 行情或持仓同步失败时整轮停止，避免用旧状态继续开仓。
            price_map = {item["symbol"]: fnum(item.get("lastPrice")) for item in tickers}
            set_scan_stage("update_future_returns")
            self.update_signal_future_returns(price_map)
            try:
                set_scan_stage("sync_exchange")
                self.sync_exchange_state()
            except Exception as exc:
                with self.lock:
                    self.state["exchange_status"] = "error"
                    self.state["last_error"] = str(exc)
                    self.event("error", f"{self.exchange_label()} 同步失败：{exc}")
                    self.persist()
                return
            with self.lock:
                for pos in self.state.get("positions", []):
                    if pos.get("symbol") in price_map:
                        pos["last_price"] = price_map[pos["symbol"]]
                open_sides = set(self.entries_by_side(self.state.get("positions", [])))
            set_scan_stage("build_signals")
            unscanned: dict[str, list[dict[str, Any]]] = {}
            if self.crypto_classification_error:
                signals = []
                with self.lock:
                    self.state["last_error"] = self.crypto_classification_error
                    self.event("error", f"加密合约分类数据不可用，本轮只更新持仓行情、不生成新开仓信号：{self.crypto_classification_error}")
            else:
                signals = self.build_signals(tickers, open_sides)
                top_account_requests = {}
                funding_cache = {}
                for mode in TOP_ACCOUNT_MODES:
                    signals.extend(self.build_top_account_signals(
                        tickers, open_sides, mode, top_account_requests, unscanned=unscanned, funding_cache=funding_cache,
                    ))
                signals.extend(self.build_tradfi_signals(tickers, open_sides))
            with self.lock:
                visible_symbols = dict.fromkeys(signal.symbol for signal in signals)
                visible_symbols.update(dict.fromkeys(row["symbol"] for row in self.tracked_limit_entries()))
                self.state["candidates"] = [
                    *(signal.__dict__ for signal in signals),
                    *(row for symbol in visible_symbols for row in unscanned.get(symbol, ())),
                ]
                self.record_signal_review_scan(signals)
                self.persist()
            set_scan_stage("open_positions")
            opened = 0 if self.crypto_classification_error else self.open_from_signals(signals)
            with self.lock:
                if opened:
                    self.event("trade", f"本轮 {self.exchange_label()} 开仓 {opened} 笔")
                    self.persist()
            if opened:
                self.sync_exchange_state()
        finally:
            with self.lock:
                self.update_risk_state()
                self.state["scan_in_progress"] = False
                self.state["scan_stage"] = "idle"
                self.state["last_scan_finished_at"] = iso_now()
                self.state["last_scan_duration_sec"] = round(time.monotonic() - started, 2)
                self.persist()

    def fetch_tickers(self) -> list[dict[str, Any]]:
        """获取 24h 行情；加密合约与股票类 TradFi 分开标记。"""
        timeout = float(self.config.get("request_timeout_sec", 6))
        payload = http_get_json(self.config["market_base_url"], "/fapi/v1/ticker/24hr", timeout=timeout)
        quote = str(self.config.get("quote_asset", "USDT"))
        excluded = set(self.config.get("exclude_symbols", []))
        try:
            exchange_symbols = self.get_market_exchange_symbols()
            self.crypto_classification_error = ""
        except Exception as exc:
            self.crypto_symbols = set()
            self.crypto_classification_error = str(exc)
            existing_symbols = {
                str(position.get("symbol", "")).upper()
                for position in self.state.get("positions", [])
                if str(position.get("symbol", "")).strip()
            }
            return [
                {**item, "_crypto_candidate_allowed": False}
                for item in payload
                if item.get("symbol") in existing_symbols
                and str(item.get("symbol", "")).endswith(quote)
                and item.get("symbol") not in excluded
                and fnum(item.get("lastPrice")) > 0
            ]
        self.crypto_symbols = {
            symbol for symbol, info in exchange_symbols.items() if self.is_crypto_contract(info)
        }
        existing_symbols = {
            str(position.get("symbol", "")).upper()
            for position in self.state.get("positions", [])
            if str(position.get("symbol", "")).strip()
        }
        tradfi_enabled = bool(self.config.get("tradfi_enabled", False))
        result = []
        for item in payload:
            symbol = item.get("symbol", "")
            symbol_info = exchange_symbols.get(symbol)
            if (
                symbol.endswith(quote)
                and symbol not in excluded
                and fnum(item.get("lastPrice")) > 0
                and symbol in exchange_symbols
                and (symbol in self.crypto_symbols or symbol in existing_symbols
                     or (tradfi_enabled and tradfi_strategy.is_equity_contract(symbol_info)))
            ):
                enriched = dict(item)
                enriched["_crypto_candidate_allowed"] = symbol in self.crypto_symbols
                enriched["_contract_underlying_type"] = str(symbol_info.get("underlyingType", ""))
                enriched["_contract_type"] = str(symbol_info.get("contractType", ""))
                result.append(enriched)
        return result

    def signed_exchange_request(self, method: str, path: str, params: dict[str, Any] | None = None) -> Any:
        """按当前账户密钥签名请求；时间戳偏差 -1021 时同步服务器时间后重试。"""
        if self.is_live_trading():
            api_key = os.environ.get("BINANCE_LIVE_API_KEY", "").strip()
            api_secret = os.environ.get("BINANCE_LIVE_API_SECRET", "").strip()
            key_hint = "BINANCE_LIVE_API_KEY 或 BINANCE_LIVE_API_SECRET"
        else:
            api_key = os.environ.get("BINANCE_API_KEY", "").strip()
            api_secret = os.environ.get("BINANCE_API_SECRET", "").strip()
            key_hint = "BINANCE_API_KEY 或 BINANCE_API_SECRET"
        if not api_key or not api_secret:
            raise RuntimeError(f"缺少 {key_hint}，请在 .env 配置 {self.exchange_label()} key")
        futures = self.exchange_config()

        def send(force_time_sync: bool = False) -> Any:
            payload = dict(params or {})
            payload.setdefault("recvWindow", max(60000, int(futures.get("recv_window", 5000))))
            payload["timestamp"] = int(time.time() * 1000) + self.exchange_time_offset_ms(force=force_time_sync)
            query = urllib.parse.urlencode(payload, doseq=True)
            signature = hmac.new(api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
            signed = dict(payload)
            signed["signature"] = signature
            return http_request_json(
                method,
                self.exchange_base_url(),
                path,
                signed,
                headers={"X-MBX-APIKEY": api_key},
                timeout=float(self.config.get("request_timeout_sec", 6)),
                error_label=self.exchange_label(),
            )

        try:
            return send()
        except RuntimeError as exc:
            if '"code":-1021' in str(exc) or "outside of the recvWindow" in str(exc):
                self.exchange_time_offsets.pop(self.exchange_mode(), None)
                time.sleep(0.3)
                try:
                    return send(force_time_sync=True)
                except RuntimeError as retry_exc:
                    if '"code":-1021' in str(retry_exc) or "outside of the recvWindow" in str(retry_exc):
                        self.exchange_time_offsets.pop(self.exchange_mode(), None)
                        time.sleep(0.8)
                        return send(force_time_sync=True)
                    raise
            raise

    def unsigned_exchange_request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        futures = self.exchange_config()
        return http_get_json(
            self.exchange_base_url(),
            path,
            params,
            timeout=float(self.config.get("request_timeout_sec", 6)),
        )

    def get_exchange_symbols(self) -> dict[str, dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        cache_ttl_ms = max(5, int(self.config.get("exchange_info_cache_sec", 30))) * 1000
        cached_at = int(self.exchange_symbols_cache.get("synced_at_ms", 0))
        cached_symbols = self.exchange_symbols_cache.get("symbols")
        if cached_at > 0 and now_ms - cached_at < cache_ttl_ms and isinstance(cached_symbols, dict):
            return dict(cached_symbols)
        payload = self.unsigned_exchange_request("/fapi/v1/exchangeInfo")
        result: dict[str, dict[str, Any]] = {}
        for item in payload.get("symbols", []):
            symbol = item.get("symbol")
            if item.get("status") == "TRADING" and item.get("quoteAsset") == "USDT":
                result[symbol] = item
        self.exchange_symbols_cache = {"symbols": result, "synced_at_ms": now_ms}
        return result

    def get_market_exchange_symbols(self) -> dict[str, dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        cache_ttl_ms = max(5, int(self.config.get("exchange_info_cache_sec", 30))) * 1000
        cached_at = int(self.market_exchange_symbols_cache.get("synced_at_ms", 0))
        cached_symbols = self.market_exchange_symbols_cache.get("symbols")
        if cached_at > 0 and now_ms - cached_at < cache_ttl_ms and isinstance(cached_symbols, dict):
            return dict(cached_symbols)
        payload = http_get_json(
            self.config["market_base_url"],
            "/fapi/v1/exchangeInfo",
            timeout=float(self.config.get("request_timeout_sec", 6)),
        )
        result = {
            str(item.get("symbol")): item
            for item in payload.get("symbols", [])
            if item.get("symbol") and item.get("status") == "TRADING"
        }
        if not result:
            raise RuntimeError("Binance exchangeInfo 未返回可用交易对，停止筛选")
        self.market_exchange_symbols_cache = {"symbols": result, "synced_at_ms": now_ms}
        return result

    @staticmethod
    def is_crypto_contract(symbol_info: dict[str, Any]) -> bool:
        underlying_type = str(symbol_info.get("underlyingType", "")).upper()
        contract_type = str(symbol_info.get("contractType", "")).upper()
        underlying_subtypes = {
            str(item).upper() for item in symbol_info.get("underlyingSubType", [])
        }
        if underlying_type != "COIN":
            return False
        if contract_type.startswith("TRADIFI"):
            return False
        return not underlying_subtypes or "TRADFI" not in underlying_subtypes

    @staticmethod
    def get_symbol_filter(symbol_info: dict[str, Any], filter_type: str) -> dict[str, Any]:
        for item in symbol_info.get("filters", []):
            if item.get("filterType") == filter_type:
                return item
        return {}

    def round_quantity(self, symbol_info: dict[str, Any], qty: float) -> str:
        lot_filter = self.get_symbol_filter(symbol_info, "LOT_SIZE")
        return quantize_down(qty, lot_filter.get("stepSize", "0.00000001"))

    def round_price(self, symbol_info: dict[str, Any], price: float | Decimal) -> str:
        price_filter = self.get_symbol_filter(symbol_info, "PRICE_FILTER")
        return quantize_down(price, price_filter.get("tickSize", "0.00000001"))

    def get_available_balance(self) -> float:
        payload = self.signed_exchange_request("GET", "/fapi/v2/balance")
        for item in payload:
            if item.get("asset") == "USDT":
                return fnum(item.get("availableBalance"))
        return 0.0

    def get_account_balance_snapshot(self) -> dict[str, float]:
        payload = self.signed_exchange_request("GET", "/fapi/v2/account")
        assets = payload.get("assets", []) if isinstance(payload, dict) else []
        quote_asset = str(self.config.get("quote_asset", "USDT")).upper()
        asset_row = next((item for item in assets if item.get("asset") == quote_asset), {})
        return {
            "equity_usdt": fnum(payload.get("totalMarginBalance") or asset_row.get("marginBalance")),
            "available_balance_usdt": fnum(payload.get("availableBalance") or asset_row.get("availableBalance")),
            "wallet_balance_usdt": fnum(payload.get("totalWalletBalance") or asset_row.get("walletBalance")),
            "unrealized_pnl_usdt": fnum(payload.get("totalUnrealizedProfit") or asset_row.get("unrealizedProfit")),
        }

    def sync_exchange_state(self) -> None:
        """以交易所实际持仓/余额为准更新本地状态，并补齐平仓及交易历史。"""
        self.reconcile_limit_entries()
        settled_limits = [row["client_id"] for row in self.tracked_limit_entries() if row["status"] == "PROTECTED"]
        payload = self.signed_exchange_request("GET", "/fapi/v2/positionRisk")
        with self.lock:
            open_history = [item for item in self.state.get("open_order_history", []) if self.record_belongs_to_current_exchange(item)]
            previous_positions = [dict(item) for item in self.state.get("positions", [])]
            reconciled_ids = {str(item) for item in self.state.get("reconciled_close_ids", [])}
        positions = []
        for item in payload:
            amount = fnum(item.get("positionAmt"))
            if abs(amount) <= 0:
                continue
            entry = fnum(item.get("entryPrice"))
            mark = fnum(item.get("markPrice"))
            unrealized = fnum(item.get("unRealizedProfit"))
            side = "LONG" if amount > 0 else "SHORT"
            open_record = self.find_open_record_for_position(str(item.get("symbol", "")), side, open_history)
            leverage = fnum(item.get("leverage"))
            margin_type = str(item.get("marginType") or "").upper()
            if margin_type == "CROSS":
                margin_type = "CROSSED"
            margin = abs(fnum(item.get("isolatedMargin"))) or max(0.01, abs(entry * amount) / max(1.0, leverage))
            positions.append(
                {
                    "id": f"binance-{item.get('symbol')}-{side}",
                    "symbol": item.get("symbol"),
                    "side": side,
                    "entry_price": entry,
                    "last_price": mark,
                    "quantity": abs(amount),
                    "margin_usdt": margin,
                    "leverage": leverage,
                    "margin_type": margin_type,
                    "notional_usdt": abs(mark * amount),
                    "trigger_reason": f"{self.exchange_label()} 持仓同步",
                    "opened_at": item.get("updateTime") or iso_now(),
                    "unrealized_pnl_usdt": unrealized,
                    "roi_pct": unrealized / max(0.01, margin) * 100.0,
                    "liquidation_price": fnum(item.get("liquidationPrice")),
                    "entry_order_id": open_record.get("entry_order_id", ""),
                    "stop_algo_id": open_record.get("stop_algo_id", ""),
                    "stop_price": open_record.get("stop_price", ""),
                    "stop_loss_roi_pct": open_record.get("stop_loss_roi_pct"),
                    "take_profit_algo_id": open_record.get("take_profit_algo_id", ""),
                    "take_profit": open_record.get("take_profit", ""),
                    "take_profit_roi_pct": open_record.get("take_profit_roi_pct"),
                    "signal_mode": open_record.get("signal_mode", ""),
                    "stop_lift_stage": open_record.get("stop_lift_stage", ""),
                    "stop_lift_roi_pct": open_record.get("stop_lift_roi_pct", 0.0),
                    "signal_review_id": open_record.get("signal_review_id", ""),
                    "score": fnum(open_record.get("score")),
                    "analyzer_direction": open_record.get("analyzer_direction", ""),
                    "analyzer_confidence_pct": fnum(open_record.get("analyzer_confidence_pct")),
                    "decision_summary": open_record.get("decision_summary", ""),
                    "decision_steps": open_record.get("decision_steps", []),
                }
            )
        with self.lock:
            closed_records = self.reconcile_exchange_closed_positions(previous_positions, positions, reconciled_ids)
            for record in closed_records:
                self.record_exchange_closed_position(record["position"], record["summary"], record["close_id"])
            self.state["positions"] = positions
            self.state["exchange_open_positions"] = positions
            self.state["exchange_status"] = "connected"
            self.state["exchange_account_mode"] = self.exchange_mode()
            for client_id in settled_limits:
                self.state["old_rebound_limit_entries"].pop(client_id, None)
            self.persist()

        position_history: list[dict[str, Any]] | None = None
        try:
            position_history = self.fetch_today_position_history(open_history)
        except Exception as exc:
            with self.lock:
                self.event("warn", f"{self.exchange_label()} 仓位历史同步失败，已保留持仓对账结果：{exc}")

        account_balance = self.get_account_balance_snapshot()
        with self.lock:
            if position_history is not None and (position_history or not closed_records):
                self.state["trade_history"] = self.merge_trade_history(position_history, self.state.get("trade_history", []))
            self.state["account_equity_usdt"] = account_balance["equity_usdt"]
            self.state["available_balance_usdt"] = account_balance["available_balance_usdt"]
            self.state["wallet_balance_usdt"] = account_balance["wallet_balance_usdt"]
            self.state["account_unrealized_pnl_usdt"] = account_balance["unrealized_pnl_usdt"]
            self.refresh_trade_counters()
            self.update_risk_state()
            self.persist()

    def fetch_recent_user_trades(self, symbol: str, start_time_ms: int = 0) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"symbol": symbol, "limit": 1000}
        if start_time_ms > 0:
            params["startTime"] = max(0, start_time_ms)
        payload = self.signed_exchange_request("GET", "/fapi/v1/userTrades", params)
        return payload if isinstance(payload, list) else []

    def find_open_record_for_position(self, symbol: str, side: str, open_history: list[dict[str, Any]]) -> dict[str, Any]:
        candidates = [
            record
            for record in open_history
            if str(record.get("symbol", "")) == symbol and str(record.get("side", "")) == side
        ]
        if not candidates:
            return {}
        return max(candidates, key=lambda record: parse_time_ms(record.get("time")))

    def estimate_exit_price_from_pnl(self, open_record: dict[str, Any], pnl: float) -> float:
        entry = fnum(open_record.get("entry_price"))
        qty = abs(fnum(open_record.get("quantity")))
        side = str(open_record.get("side", ""))
        if entry <= 0 or qty <= 0:
            return 0.0
        move = pnl / qty
        if side == "SHORT":
            return max(0.0, entry - move)
        return max(0.0, entry + move)

    def display_exit_price(self, trade: dict[str, Any]) -> float:
        price = fnum(trade.get("exit_price"))
        if price > 0:
            return price
        return self.estimate_exit_price_from_pnl(trade, fnum(trade.get("pnl_usdt")))

    def today_local_range_ms(self) -> tuple[int, int]:
        start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        return int(start.timestamp() * 1000), int(end.timestamp() * 1000)

    def open_history_symbols(self, open_history: list[dict[str, Any]]) -> list[str]:
        symbols = []
        seen = set()
        for record in open_history:
            symbol = str(record.get("symbol", ""))
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            symbols.append(symbol)
        return symbols

    def find_open_record_for_trade_window(
        self,
        symbol: str,
        side: str,
        closed_ms: int,
        open_history: list[dict[str, Any]],
    ) -> dict[str, Any]:
        candidates = [
            record
            for record in open_history
            if str(record.get("symbol", "")) == symbol
            and str(record.get("side", "")) == side
            and parse_time_ms(record.get("time")) <= closed_ms
        ]
        if not candidates:
            return {}
        return max(candidates, key=lambda record: parse_time_ms(record.get("time")))

    def fetch_today_position_history(self, open_history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        start_ms, end_ms = self.today_local_range_ms()
        rows: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for symbol in self.open_history_symbols(open_history):
            trades = self.fetch_recent_user_trades(symbol, max(0, start_ms - 24 * 60 * 60 * 1000))
            close_groups = self.group_closed_position_trades(symbol, trades, start_ms, end_ms)
            for group in close_groups:
                close_ms = int(group.get("time_ms", 0))
                side = str(group.get("side", ""))
                open_record = self.find_open_record_for_trade_window(symbol, side, close_ms, open_history)
                row = self.closed_position_row_from_trade_group(symbol, group, open_record)
                trade_id = str(row.get("id", ""))
                if not trade_id or trade_id in seen_ids:
                    continue
                seen_ids.add(trade_id)
                if open_record:
                    self.mark_signal_review_closed(open_record, row)
                rows.append(row)
        rows.sort(key=lambda row: str(row.get("closed_at", "")), reverse=True)
        return rows

    def trade_merge_keys(self, trade: dict[str, Any]) -> list[str]:
        keys = []
        trade_id = str(trade.get("id", "")).strip()
        close_order_id = str(trade.get("close_order_id", "")).strip()
        mode = str(trade.get("execution_mode") or self.exchange_mode())
        symbol = str(trade.get("symbol", "")).strip()
        side = str(trade.get("side", "")).strip()
        closed_ms = parse_time_ms(trade.get("closed_at"))
        qty = f"{fnum(trade.get('quantity')):.8f}"
        if trade_id:
            keys.append(f"id:{trade_id}")
        if close_order_id:
            keys.append(f"close_order:{mode}:{symbol}:{side}:{close_order_id}")
        if symbol and side and closed_ms > 0:
            keys.append(f"semantic:{mode}:{symbol}:{side}:{closed_ms // 1000}:{qty}")
        return keys

    def merge_trade_history(self, exchange_rows: list[dict[str, Any]], current_history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        local_by_key: dict[str, dict[str, Any]] = {}
        used_local_ids: set[int] = set()
        for trade in current_history:
            for key in self.trade_merge_keys(trade):
                local_by_key.setdefault(key, trade)

        merged: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        exchange_fields = {
            "id",
            "execution_mode",
            "symbol",
            "side",
            "entry_price",
            "exit_price",
            "quantity",
            "margin_usdt",
            "pnl_usdt",
            "roi_pct",
            "opened_at",
            "closed_at",
            "close_reason",
            "entry_order_id",
            "close_order_id",
        }
        strategy_fields = {
            "trigger_reason",
            "strategy_score",
            "score",
            "analyzer_direction",
            "analyzer_confidence_pct",
            "analyzer_reason",
            "decision_summary",
            "decision_steps",
            "signal_review_id",
            "signal_mode",
            "signal_heat_level",
        }
        for row in exchange_rows:
            keys = self.trade_merge_keys(row)
            local = next((local_by_key[key] for key in keys if key in local_by_key), None)
            if local:
                used_local_ids.add(id(local))
            merged_row = dict(local or {})
            for field in exchange_fields:
                value = row.get(field)
                if value not in (None, ""):
                    merged_row[field] = value
            for field in strategy_fields:
                if not merged_row.get(field) and row.get(field):
                    merged_row[field] = row.get(field)
            merged.append(merged_row)
            seen_keys.update(keys)

        for trade in current_history:
            if id(trade) in used_local_ids:
                continue
            keys = self.trade_merge_keys(trade)
            if keys and any(key in seen_keys for key in keys):
                continue
            merged.append(trade)
            seen_keys.update(keys)

        merged.sort(key=lambda item: str(item.get("closed_at") or item.get("time") or ""), reverse=True)
        return merged[:200]

    def group_closed_position_trades(
        self,
        symbol: str,
        trades: list[dict[str, Any]],
        start_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for trade in sorted(trades, key=lambda item: fnum(item.get("time"))):
            pnl = fnum(first_present(trade, ["realizedPnl", "realizedProfit"]))
            trade_time = int(fnum(trade.get("time")))
            if abs(pnl) <= 0 or trade_time < start_ms or trade_time >= end_ms:
                continue
            position_side = str(trade.get("positionSide", "")).upper()
            trade_side = str(trade.get("side", "")).upper()
            if position_side in {"LONG", "SHORT"}:
                side = position_side
            else:
                side = "LONG" if trade_side == "SELL" else "SHORT"
            qty = abs(fnum(first_present(trade, ["qty", "executedQty"])))
            price = fnum(first_present(trade, ["price"]))
            order_id = str(trade.get("orderId", ""))
            if (
                current
                and current.get("side") == side
                and order_id
                and str(current.get("last_order_id", "")) == order_id
                and trade_time - int(current.get("time_ms", 0)) <= 10 * 60 * 1000
            ):
                current["pnl"] = fnum(current.get("pnl")) + pnl
                current["qty"] = fnum(current.get("qty")) + qty
                current["notional"] = fnum(current.get("notional")) + price * qty
                current["time_ms"] = max(int(current.get("time_ms", 0)), trade_time)
                current.setdefault("trade_ids", []).append(str(trade.get("id", "")))
            else:
                if current:
                    groups.append(current)
                current = {
                    "symbol": symbol,
                    "side": side,
                    "pnl": pnl,
                    "qty": qty,
                    "notional": price * qty,
                    "time_ms": trade_time,
                    "last_order_id": order_id,
                    "trade_ids": [str(trade.get("id", ""))],
                }
        if current:
            groups.append(current)
        return groups

    def closed_position_row_from_trade_group(
        self,
        symbol: str,
        group: dict[str, Any],
        open_record: dict[str, Any],
    ) -> dict[str, Any]:
        pnl = fnum(group.get("pnl"))
        qty = fnum(group.get("qty"))
        exit_price = fnum(group.get("notional")) / qty if qty > 0 else 0.0
        closed_ms = int(fnum(group.get("time_ms")))
        closed_at = datetime.fromtimestamp(closed_ms / 1000, tz=timezone.utc).isoformat(timespec="seconds") if closed_ms > 0 else iso_now()
        margin = fnum(open_record.get("margin_usdt"))
        reason = "止盈平仓" if pnl > 0 else "止损平仓"
        row_id = f"{self.exchange_mode()}-position-{symbol}-{group.get('side')}-{closed_ms}-{group.get('last_order_id')}"
        row = {
            "id": row_id,
            "execution_mode": self.exchange_mode(),
            "symbol": symbol,
            "side": str(group.get("side", "")),
            "entry_price": fnum(open_record.get("entry_price")),
            "exit_price": exit_price,
            "quantity": qty or fnum(open_record.get("quantity")),
            "margin_usdt": margin,
            "pnl_usdt": pnl,
            "roi_pct": pnl / max(0.01, margin) * 100.0 if margin > 0 else 0.0,
            "opened_at": open_record.get("time") or "",
            "closed_at": closed_at,
            "close_reason": f"{self.exchange_label()} {reason}",
            "trigger_reason": open_record.get("trigger_reason", f"{self.exchange_label()} 仓位历史"),
            "entry_order_id": open_record.get("entry_order_id", ""),
            "close_order_id": group.get("last_order_id", ""),
            "signal_review_id": open_record.get("signal_review_id", ""),
            "signal_mode": open_record.get("signal_mode", ""),
            "signal_heat_level": open_record.get("signal_heat_level", ""),
            "strategy_score": fnum(open_record.get("score")),
            "analyzer_direction": open_record.get("analyzer_direction", ""),
            "analyzer_confidence_pct": fnum(open_record.get("analyzer_confidence_pct")),
            "decision_summary": open_record.get("decision_summary", ""),
            "decision_steps": open_record.get("decision_steps", []),
        }
        if fnum(row.get("exit_price")) <= 0:
            row["exit_price"] = self.display_exit_price(row)
        return row

    def summarize_exit_trades(self, pos: dict[str, Any]) -> dict[str, float]:
        symbol = str(pos.get("symbol", ""))
        if not symbol:
            return {"exit_price": fnum(pos.get("last_price"), fnum(pos.get("entry_price"))), "pnl": 0.0, "qty": 0.0, "time_ms": 0.0}
        opened_ms = parse_time_ms(pos.get("opened_at"))
        start_ms = opened_ms or int(max(0, (time.time() - 7 * 24 * 3600) * 1000))
        trades = self.fetch_recent_user_trades(symbol, start_ms)
        close_side = self.close_side(str(pos.get("side", "")))
        target_qty = abs(fnum(pos.get("quantity")))
        exit_trades = []
        collected_qty = 0.0
        for trade in sorted(trades, key=lambda item: fnum(item.get("time"))):
            if str(trade.get("side", "")).upper() != close_side:
                continue
            position_side = str(trade.get("positionSide", "")).upper()
            if position_side in {"LONG", "SHORT"} and position_side != pos.get("side"):
                continue
            if opened_ms and fnum(trade.get("time")) < opened_ms:
                continue
            qty = abs(fnum(first_present(trade, ["qty", "executedQty"])))
            if qty <= 0:
                continue
            exit_trades.append(trade)
            collected_qty += qty
            if target_qty > 0 and collected_qty >= target_qty * 0.98:
                break
        if not exit_trades:
            return {"exit_price": fnum(pos.get("last_price"), fnum(pos.get("entry_price"))), "pnl": 0.0, "qty": 0.0, "time_ms": 0.0}

        pnl = sum(fnum(first_present(trade, ["realizedPnl", "realizedProfit"])) for trade in exit_trades)
        qty = sum(abs(fnum(first_present(trade, ["qty", "executedQty"]))) for trade in exit_trades)
        notional = sum(fnum(first_present(trade, ["price"])) * abs(fnum(first_present(trade, ["qty", "executedQty"]))) for trade in exit_trades)
        exit_price = notional / qty if qty > 0 else fnum(pos.get("last_price"), fnum(pos.get("entry_price")))
        time_ms = max(fnum(trade.get("time")) for trade in exit_trades)
        return {"exit_price": exit_price, "pnl": pnl, "qty": qty, "time_ms": time_ms}

    def reconcile_exchange_closed_positions(
        self,
        previous_positions: list[dict[str, Any]],
        current_positions: list[dict[str, Any]],
        reconciled_ids: set[str],
    ) -> list[dict[str, Any]]:
        current_sides = {(pos.get("symbol"), pos.get("side")) for pos in current_positions}
        closed_records = []
        for pos in previous_positions:
            symbol = str(pos.get("symbol", ""))
            if not symbol or (symbol, pos.get("side")) in current_sides:
                continue
            close_id = f"{symbol}-{pos.get('side')}-{pos.get('entry_price')}-{pos.get('quantity')}-{pos.get('opened_at')}"
            if close_id in reconciled_ids:
                continue
            try:
                summary = self.summarize_exit_trades(pos)
            except Exception as exc:
                self.event("warn", f"{symbol} 平仓对账失败：{exc}")
                continue
            closed_records.append({"position": pos, "summary": summary, "close_id": close_id})
        return closed_records

    def record_exchange_closed_position(self, pos: dict[str, Any], summary: dict[str, float], close_id: str) -> None:
        pnl = fnum(summary.get("pnl"))
        exit_price = fnum(summary.get("exit_price"), fnum(pos.get("last_price"), fnum(pos.get("entry_price"))))
        margin = max(0.01, fnum(pos.get("margin_usdt")))
        roi = pnl / margin * 100.0
        reason = "止盈平仓" if pnl >= 0 else "止损平仓"
        if pnl >= 0:
            self.state["take_profit_count"] = int(self.state.get("take_profit_count", 0)) + 1
        else:
            self.state["stop_loss_count"] = int(self.state.get("stop_loss_count", 0)) + 1
        self.state["realized_pnl_usdt"] = fnum(self.state.get("realized_pnl_usdt")) + pnl
        closed_at_ms = fnum(summary.get("time_ms"))
        closed_at = datetime.fromtimestamp(closed_at_ms / 1000, tz=timezone.utc).isoformat(timespec="seconds") if closed_at_ms > 0 else iso_now()
        row = {
            "id": close_id,
            "execution_mode": self.exchange_mode(),
            "symbol": pos.get("symbol"),
            "side": pos.get("side"),
            "entry_price": fnum(pos.get("entry_price")),
            "exit_price": exit_price,
            "quantity": fnum(pos.get("quantity")),
            "margin_usdt": margin,
            "pnl_usdt": pnl,
            "roi_pct": roi,
            "opened_at": pos.get("opened_at"),
            "closed_at": closed_at,
            "close_reason": f"{self.exchange_label()} {reason}",
            "trigger_reason": pos.get("trigger_reason", f"{self.exchange_label()} 持仓同步"),
            "entry_order_id": pos.get("entry_order_id", ""),
            "signal_review_id": pos.get("signal_review_id", ""),
            "strategy_score": fnum(pos.get("score")),
            "analyzer_direction": pos.get("analyzer_direction", ""),
            "analyzer_confidence_pct": fnum(pos.get("analyzer_confidence_pct")),
            "decision_summary": pos.get("decision_summary", ""),
            "decision_steps": pos.get("decision_steps", []),
        }
        self.state.setdefault("trade_history", []).insert(0, row)
        self.mark_signal_review_closed(pos, row)
        self.state["trade_history"] = self.state["trade_history"][:200]
        reconciled = list(dict.fromkeys([close_id, *[str(item) for item in self.state.get("reconciled_close_ids", [])]]))
        self.state["reconciled_close_ids"] = reconciled[:500]
        self.event("trade", f"{pos.get('symbol')} {self.side_cn(str(pos.get('side', '')))} {self.exchange_label()} {reason}，PnL {pnl:+.2f} U")

    def collect_backfill_closed_trade_records(
        self,
        history: list[dict[str, Any]],
        current_positions: list[dict[str, Any]],
        reconciled_ids: set[str],
    ) -> list[dict[str, Any]]:
        current_symbols = {str(pos.get("symbol", "")) for pos in current_positions}
        closed_ids = {str(item.get("id", "")) for item in history if item.get("closed_at")}
        records = []
        for record in list(history):
            if record.get("closed_at") or record.get("close_reason") != "Binance Testnet 开仓记录":
                continue
            symbol = str(record.get("symbol", ""))
            if not symbol or symbol in current_symbols:
                continue
            close_id = f"backfill-{record.get('entry_order_id') or symbol}-{record.get('time')}"
            if close_id in closed_ids or close_id in reconciled_ids:
                continue
            pos = {
                "symbol": symbol,
                "side": record.get("side"),
                "entry_price": record.get("entry_price") or 0.0,
                "last_price": record.get("entry_price") or 0.0,
                "quantity": record.get("quantity"),
                "margin_usdt": record.get("margin_usdt"),
                "opened_at": record.get("time"),
                "trigger_reason": record.get("trigger_reason"),
            }
            try:
                summary = self.summarize_exit_trades(pos)
            except Exception as exc:
                self.event("warn", f"{symbol} 历史平仓回填失败：{exc}")
                continue
            if fnum(summary.get("qty")) <= 0:
                continue
            records.append({"position": pos, "summary": summary, "close_id": close_id})
        return records

    @staticmethod
    def futures_side(signal_side: str) -> str:
        return "BUY" if signal_side == "LONG" else "SELL"

    def execution_side(self, signal_side: str, signal_mode: str) -> str:
        """反向订单只在执行层翻转方向，原始策略信号方向保留供归因。"""
        original_side = str(signal_side).upper()
        if (signal_mode not in {"old_rebound_short", "pre_start_long", *TOP_ACCOUNT_MODES}
                or not self.config.get(f"{signal_mode}_reverse_orders_enabled", False)):
            return original_side
        return "SHORT" if original_side == "LONG" else "LONG"

    @staticmethod
    def close_side(signal_side: str) -> str:
        return "SELL" if signal_side == "LONG" else "BUY"

    def position_mode(self, force: bool = False) -> str:
        now_ms = int(time.time() * 1000)
        cached_mode = str(self.position_mode_cache.get("mode") or "")
        cached_at = int(self.position_mode_cache.get("synced_at_ms") or 0)
        if not force and cached_mode and now_ms - cached_at < 5 * 60 * 1000:
            return cached_mode
        payload = self.signed_exchange_request("GET", "/fapi/v1/positionSide/dual")
        mode = "hedge" if bool(payload.get("dualSidePosition")) else "one_way"
        self.position_mode_cache = {"mode": mode, "synced_at_ms": now_ms}
        return mode

    def position_side_params(self, side: str, force: bool = False) -> dict[str, str]:
        return {"positionSide": side} if self.position_mode(force=force) == "hedge" else {}

    def market_close_order_params(self, symbol: str, signal_side: str, quantity: Any) -> dict[str, Any]:
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": self.close_side(signal_side),
            "type": "MARKET",
            "quantity": str(quantity),
        }
        if self.position_mode() != "hedge":
            params["reduceOnly"] = "true"
        return params

    def signed_exchange_request_position_aware(
        self,
        method: str,
        path: str,
        params: dict[str, Any],
        signal_side: str,
    ) -> Any:
        if "positionSide" in params:
            return self.signed_exchange_request(method, path, params)
        payload = {**params, **self.position_side_params(signal_side)}
        try:
            return self.signed_exchange_request(method, path, payload)
        except RuntimeError as exc:
            if "-4061" in str(exc) or "position side does not match" in str(exc):
                self.position_mode_cache = {"mode": "", "synced_at_ms": 0}
                payload = {**params, **self.position_side_params(signal_side, force=True)}
                return self.signed_exchange_request(method, path, payload)
            raise

    def ensure_exchange_settings(
        self, symbol: str, target_leverage: int | None = None, target_margin_type: str | None = None
    ) -> int:
        """开仓前按策略设置逐仓/全仓与杠杆；不支持目标杠杆则逐级降低。"""
        futures = self.exchange_config()
        margin_type = str(target_margin_type or futures.get("margin_type", "ISOLATED")).upper()
        if margin_type not in {"ISOLATED", "CROSSED"}:
            raise ValueError(f"不支持的仓位模式：{margin_type}")
        try:
            self.signed_exchange_request(
                "POST",
                "/fapi/v1/marginType",
                {"symbol": symbol, "marginType": margin_type},
            )
        except RuntimeError as exc:
            if "No need to change margin type" not in str(exc):
                if self.is_live_trading() and margin_type == "ISOLATED" and ("-4168" in str(exc) or "Multi-Assets mode" in str(exc)):
                    raise RuntimeError(
                        "实盘账户已开启多资产模式，币安不允许在 Multi-Assets mode 下切换逐仓。"
                        "请先在币安合约设置里关闭多资产模式/切回单资产模式，再重新开仓。"
                    ) from exc
                raise
        target_leverage = max(1, int(target_leverage if target_leverage is not None else self.config.get("leverage", 3)))
        last_error = ""
        for leverage in range(target_leverage, 0, -1):
            try:
                self.signed_exchange_request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage})
                if leverage != target_leverage:
                    self.event("warn", f"{symbol} 不支持 {target_leverage}x 杠杆，已自动降到 {leverage}x")
                return leverage
            except RuntimeError as exc:
                last_error = str(exc)
                if "Leverage" not in last_error and "-4028" not in last_error:
                    raise
        raise RuntimeError(f"{symbol} 无法设置杠杆：{last_error}")

    def margin_type_for_signal(self, signal: Signal) -> str:
        if signal.signal_mode == "tradfi_us_equity":
            side = "long" if signal.side == "LONG" else "short"
            return str(self.config.get(f"tradfi_{side}_margin_type") or self.config.get("tradfi_margin_type", "ISOLATED")).upper()
        key = {
            "pre_start_long": "pre_start_margin_type",
            "old_rebound_short": "old_rebound_short_margin_type",
        }.get(signal.signal_mode, "margin_type")
        return str(self.config.get(key) or self.config.get("margin_type", "ISOLATED")).upper()

    def position_plan(self, signal: Signal, available: float) -> dict[str, Any]:
        """按信号所属池选择保证金和杠杆，最终保证金不超过账户可用余额。"""
        is_pre_start = signal.signal_mode == "pre_start_long"
        is_old_rebound_short = signal.signal_mode == "old_rebound_short"
        if signal.signal_mode == "tradfi_us_equity":
            side = "long" if signal.side == "LONG" else "short"
            base_margin = float(self.config.get(f"tradfi_{side}_margin_per_trade_usdt") or self.config.get("tradfi_margin_per_trade_usdt", 3.0))
            target_leverage = max(1, int(self.config.get(f"tradfi_{side}_leverage") or self.config.get("tradfi_leverage", 2)))
            tier = f"tradfi_{side}_fixed"
        elif is_pre_start:
            base_margin = float(self.config.get("pre_start_margin_per_trade_usdt", self.config.get("margin_per_trade_usdt", 9.0)))
            target_leverage = max(1, int(self.config.get("pre_start_leverage", self.config.get("leverage", 3))))
            tier = "pre_start_fixed"
        elif is_old_rebound_short:
            base_margin = float(self.config.get("old_rebound_short_margin_per_trade_usdt", self.config.get("margin_per_trade_usdt", 9.0)))
            target_leverage = max(1, int(self.config.get("old_rebound_short_leverage", self.config.get("leverage", 3))))
            tier = "old_rebound_short_fixed"
        elif signal.signal_mode in TOP_ACCOUNT_MODES:
            base_margin = self.config[f"{signal.signal_mode}_margin_per_trade_usdt"]
            target_leverage = self.config[f"{signal.signal_mode}_leverage"]
            tier = f"{signal.signal_mode}_fixed"
        else:
            base_margin = float(self.config.get("margin_per_trade_usdt", 9.0))
            target_leverage = max(1, int(self.config.get("leverage", 3)))
            tier = "fixed"
        margin = min(base_margin, available)
        reason = f"fixed_margin={margin:.2f}U, target_leverage={target_leverage}x"
        signal.decision_steps.append(f"仓位计划：{reason}")
        return {
            "margin_usdt": margin,
            "target_leverage": target_leverage,
            "margin_type": self.margin_type_for_signal(signal),
            "margin_multiplier": 1.0,
            "tier": tier,
            "reason": reason,
        }
    def exchange_open_position(
        self, signal: Signal, symbol_info: dict[str, Any], *, opposite_entry: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        sizing = self.position_plan(signal, self.get_available_balance())
        return self.exchange_open_position_with_sizing(signal, symbol_info, sizing, opposite_entry=opposite_entry)

    def exchange_open_position_with_sizing(self, signal: Signal, symbol_info: dict[str, Any], sizing: dict[str, Any],
                                          *, prepared_hedge: dict[str, Any] | None = None,
                                          opposite_entry: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """按仓位计划开仓；限价单成交后由挂单同步流程补保护单。"""
        margin = fnum(sizing.get("margin_usdt"))
        if margin <= 0:
            raise RuntimeError(f"{self.exchange_label()} 可用 USDT 余额不足")
        futures = self.exchange_config()
        original_side = str(signal.side).upper()
        with self.lock:
            stop_trigger_price_type = self.config["stop_loss_trigger_price_type"]
            take_trigger_price_type = self.config["take_profit_trigger_price_type"]
            exchange_mode = self.exchange_mode()
            execution_side = self.execution_side(original_side, signal.signal_mode)
            reverse_order = execution_side != original_side
            limit_offset = None
            if signal.signal_mode == "pre_start_long":
                if self.config["pre_start_entry_type"] == "LIMIT":
                    limit_offset = self.config["pre_start_limit_offset_pct"]
            elif signal.signal_mode == "tradfi_us_equity" and execution_side in {"LONG", "SHORT"}:
                prefix = f"tradfi_{execution_side.lower()}"
                if self.config[f"{prefix}_entry_type"] == "LIMIT":
                    limit_offset = self.config[f"{prefix}_limit_offset_pct"]
            elif signal.signal_mode in {"old_rebound_short", *TOP_ACCOUNT_MODES}:
                if self.config[f"{signal.signal_mode}_entry_type"] == "LIMIT":
                    limit_offset = self.config[f"{signal.signal_mode}_limit_offset_pct"]
        if reverse_order:
            signal.decision_steps.append(
                f"反向订单：原策略{self.side_cn(original_side)}，实际开{self.side_cn(execution_side)}"
            )
        margin_type = str(sizing.get("margin_type") or self.margin_type_for_signal(signal)).upper()
        if prepared_hedge:
            leverage = prepared_hedge["leverage"]
        elif opposite_entry is not None:
            if opposite_entry.get("side") == execution_side:
                raise RuntimeError("策略下单方向已变化，未提交订单")
            if self.position_mode(force=True) != "hedge":
                raise RuntimeError("合约已有反方向持仓或挂单，需启用币安双向持仓模式")
            # Binance shares leverage and margin type across both directions of a symbol.
            leverage = fnum(opposite_entry.get("leverage"))
            margin_type = str(opposite_entry.get("margin_type") or "").upper()
            if leverage <= 0 or margin_type not in {"ISOLATED", "CROSSED"}:
                raise RuntimeError("反方向持仓或挂单的杠杆、保证金模式未确认，暂不开仓")
            signal.decision_steps.append(f"沿用合约当前设置：{leverage:g}x，{margin_type}")
        else:
            leverage = float(self.ensure_exchange_settings(
                signal.symbol,
                int(sizing.get("target_leverage", self.config.get("leverage", 3))),
                target_margin_type=margin_type,
            ))
        notional = margin * leverage * float(futures.get("quantity_safety_factor", 0.98))
        if not prepared_hedge:
            reserved = sum(fnum(row.get("notional_usdt")) for row in self.unrepresented_limit_entries())
            if self.exposure_pct(extra_notional=notional + reserved) > float(self.config.get("max_exposure_pct", 65.0)):
                self.event("risk", "仓位敞口达到上限，本轮停止新增持仓")
                return None
        independent_roi = signal.signal_mode in {"pre_start_long", "tradfi_us_equity", *TOP_ACCOUNT_MODES}
        if signal.signal_mode in {"pre_start_long", *TOP_ACCOUNT_MODES}:
            prefix = "pre_start" if signal.signal_mode == "pre_start_long" else signal.signal_mode
            stop_roi_pct = float(self.config[f"{prefix}_stop_loss_roi_pct"])
            take_roi_pct = float(self.config[f"{prefix}_take_profit_roi_pct"])
        elif signal.signal_mode == "tradfi_us_equity":
            side = "long" if signal.side == "LONG" else "short"
            stop_roi_pct = float(self.config.get(f"tradfi_{side}_stop_loss_roi_pct") or self.config["tradfi_stop_loss_roi_pct"])
            take_roi_pct = float(self.config.get(f"tradfi_{side}_take_profit_roi_pct") or self.config["tradfi_take_profit_roi_pct"])
        else:
            stop_roi_pct = float(self.config.get("stop_loss_roi_pct", 86.0))
            take_roi_pct = float(self.config.get("take_profit_roi_pct", 90.0))
        if prepared_hedge:
            execution_side = original_side
            reverse_order = False
            exchange_mode = prepared_hedge["exchange_mode"]
            stop_trigger_price_type = prepared_hedge["stop_trigger"]
            take_trigger_price_type = prepared_hedge["take_trigger"]
            stop_roi_pct = prepared_hedge["stop_roi"]
            take_roi_pct = prepared_hedge["take_roi"]
            stop_price, take_profit, qty_text = prepared_hedge["prices"][execution_side]
        elif limit_offset is not None:
            return self.submit_limit_entry(
                signal, symbol_info, sizing, notional, leverage, margin_type, exchange_mode, execution_side,
                limit_offset, stop_roi_pct, take_roi_pct, stop_trigger_price_type, take_trigger_price_type,
                hedge_only=opposite_entry is not None,
            )
        elif not independent_roi and not reverse_order and fnum(signal.planned_stop_price) > 0 and fnum(signal.planned_take_profit_price) > 0:
            stop_price = fnum(signal.planned_stop_price)
            take_profit = fnum(signal.planned_take_profit_price)
        else:
            # ROI 是保证金收益率；换算成价格距离时必须除以实际杠杆。
            stop_pct = stop_roi_pct / max(1.0, leverage) / 100.0
            take_pct = take_roi_pct / max(1.0, leverage) / 100.0
            if execution_side == "LONG":
                stop_price = signal.price * (1.0 - stop_pct)
                take_profit = signal.price * (1.0 + take_pct)
            else:
                stop_price = signal.price * (1.0 + stop_pct)
                take_profit = signal.price * (1.0 - take_pct)
        if independent_roi and not prepared_hedge and (
            stop_price <= 0 or take_profit <= 0
            or fnum(self.round_price(symbol_info, stop_price)) <= 0
            or fnum(self.round_price(symbol_info, take_profit)) <= 0
        ):
            raise RuntimeError("本策略初始止盈或止损 ROI 对当前杠杆无效，未提交开仓")
        if signal.signal_mode in TOP_ACCOUNT_MODES or reverse_order:
            lower, upper = (stop_price, take_profit) if execution_side == "LONG" else (take_profit, stop_price)
            if not 0 < fnum(self.round_price(symbol_info, lower)) < signal.price < fnum(self.round_price(symbol_info, upper)):
                label = self.signal_mode_label(signal.signal_mode) if signal.signal_mode in TOP_ACCOUNT_MODES else "反向订单"
                raise RuntimeError(f"{label}初始止盈或止损 ROI 不符合合约价格步长，未提交开仓")
        if not prepared_hedge:
            qty_text = self.round_quantity(symbol_info, notional / signal.price)
        if fnum(qty_text) <= 0:
            raise RuntimeError(f"{signal.symbol} 计算出的下单数量为 0")
        hedge_params = {"positionSide": execution_side} if prepared_hedge or opposite_entry is not None else {}
        market_client_id = f"psm-{uuid4().hex[:24]}" if prepared_hedge else ""
        market_params = {
            "symbol": signal.symbol, "side": self.futures_side(execution_side),
            "type": "MARKET", "quantity": qty_text, **hedge_params,
        }
        if prepared_hedge:
            market_params.update(newClientOrderId=market_client_id, newOrderRespType="RESULT")
        try:
            entry_order = self.signed_exchange_request_position_aware(
                "POST", "/fapi/v1/order", market_params, execution_side,
            )
        except (RuntimeError, OSError) as exc:
            if not prepared_hedge:
                raise
            try:
                entry_order = self.signed_exchange_request(
                    "GET", "/fapi/v1/order", {"symbol": signal.symbol, "origClientOrderId": market_client_id},
                )
            except (RuntimeError, OSError):
                raise RuntimeError(f"市价成交未确认，请按客户订单号 {market_client_id} 核对：{exc}") from exc

        if prepared_hedge:
            filled_qty = fnum(entry_order.get("executedQty"))
            if not entry_order.get("orderId") or filled_qty <= 0:
                raise RuntimeError(f"市价成交未确认，请按客户订单号 {market_client_id} 核对")
            qty_text = str(entry_order["executedQty"])
        stop_order: dict[str, Any] = {}
        take_order: dict[str, Any] = {}
        try:
            if prepared_hedge:
                fill_price = fnum(entry_order.get("avgPrice")) or signal.price
                direction = 1 if execution_side == "LONG" else -1
                base = Decimal(str(fill_price))
                roi_scale = Decimal(str(leverage)) * 100
                stop_price = base * (1 - direction * Decimal(str(stop_roi_pct)) / roi_scale)
                take_profit = base * (1 + direction * Decimal(str(take_roi_pct)) / roi_scale)
                lower, upper = (stop_price, take_profit) if direction == 1 else (take_profit, stop_price)
                if not 0 < fnum(self.round_price(symbol_info, lower)) < fill_price < fnum(self.round_price(symbol_info, upper)):
                    raise RuntimeError("市价实际成交后的保护价不符合合约价格步长")
            stop_order = self.signed_exchange_request_position_aware(
                "POST",
                "/fapi/v1/algoOrder",
                {
                    "algoType": "CONDITIONAL",
                    "symbol": signal.symbol,
                    "side": self.close_side(execution_side),
                    "type": "STOP_MARKET",
                    "triggerPrice": self.round_price(symbol_info, stop_price),
                    "closePosition": "true",
                    "workingType": stop_trigger_price_type,
                    **hedge_params,
                    **({"clientAlgoId": f"{market_client_id}-sl"} if prepared_hedge else {}),
                },
                execution_side,
            )
            take_order = self.signed_exchange_request_position_aware(
                "POST",
                "/fapi/v1/algoOrder",
                {
                    "algoType": "CONDITIONAL",
                    "symbol": signal.symbol,
                    "side": self.close_side(execution_side),
                    "type": "TAKE_PROFIT_MARKET",
                    "triggerPrice": self.round_price(symbol_info, take_profit),
                    "closePosition": "true",
                    "workingType": take_trigger_price_type,
                    **hedge_params,
                    **({"clientAlgoId": f"{market_client_id}-tp"} if prepared_hedge else {}),
                },
                execution_side,
            )
            if prepared_hedge and (not stop_order.get("algoId") or not take_order.get("algoId")):
                raise RuntimeError("交易所未确认完整市价保护单")
        except Exception as exc:
            self.event("error", f"{signal.symbol} 已开仓但保护单提交失败：{exc}")
            # 市价单已经成交，不能当作普通开仓失败；优先尝试反向市价平掉裸仓。
            try:
                if hedge_params:
                    close_params = {"symbol": signal.symbol, "side": self.close_side(execution_side),
                                    "type": "MARKET", "quantity": qty_text, **hedge_params}
                    if prepared_hedge:
                        close_params["newClientOrderId"] = f"{market_client_id}-exit"
                else:
                    close_params = self.market_close_order_params(signal.symbol, execution_side, qty_text)
                self.signed_exchange_request_position_aware(
                    "POST", "/fapi/v1/order", close_params, execution_side,
                )
                self.event("risk", f"{signal.symbol} 保护单失败，已提交紧急平仓")
            except Exception as close_exc:
                self.event("error", f"{signal.symbol} 紧急平仓失败：{close_exc}")
            raise

        record = {
            "time": iso_now(),
            "execution_mode": exchange_mode,
            "symbol": signal.symbol,
            "side": execution_side,
            "original_side": original_side,
            "reverse_order": reverse_order,
            "entry_order_id": entry_order.get("orderId"),
            "stop_algo_id": stop_order.get("algoId"),
            "take_profit_algo_id": take_order.get("algoId"),
            "quantity": qty_text,
            "margin_usdt": margin,
            "margin_type": margin_type,
            "leverage": leverage,
            "sizing_tier": sizing.get("tier"),
            "sizing_margin_multiplier": sizing.get("margin_multiplier"),
            "sizing_reason": sizing.get("reason"),
            "notional_usdt": notional,
            "stop_price": self.round_price(symbol_info, stop_price),
            "take_profit": self.round_price(symbol_info, take_profit),
            "stop_loss_trigger_price_type": stop_trigger_price_type,
            "take_profit_trigger_price_type": take_trigger_price_type,
            "trigger_reason": signal.trigger_reason,
            "score": signal.score,
            "entry_price": (fnum(entry_order.get("avgPrice")) or signal.price) if prepared_hedge else signal.price,
            "analyzer_direction": signal.analyzer_direction,
            "analyzer_confidence_pct": signal.analyzer_confidence_pct,
            "analyzer_reason": signal.analyzer_reason,
            "signal_mode": signal.signal_mode,
            "signal_heat_level": signal.signal_heat_level,
            "decision_summary": signal.decision_summary,
            "decision_steps": list(signal.decision_steps),
            "signal_review_id": (prepared_hedge["review_id"] + f"-{execution_side.lower()}" if prepared_hedge
                                 else self.signal_review_id(int(self.state.get("scan_count", 0)), signal.symbol, signal.signal_mode)),
        }
        if independent_roi:
            record["stop_loss_roi_pct"] = stop_roi_pct
            record["take_profit_roi_pct"] = take_roi_pct
        self.state.setdefault("open_order_history", []).insert(0, {**record, "close_reason": f"{self.exchange_record_prefix()} 开仓记录"})
        self.state["open_order_history"] = self.state["open_order_history"][:500]
        return record

    def tracked_limit_entries(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(row) for row in self.state["old_rebound_limit_entries"].values()
                    if self.record_belongs_to_current_exchange(row)]

    @staticmethod
    def entries_by_side(entries: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
        result = {}
        for entry in entries:
            symbol = entry.get("symbol")
            side = entry.get("side")
            if symbol:
                for direction in ((side,) if side in {"LONG", "SHORT"} else ("LONG", "SHORT")):
                    result[(symbol, direction)] = entry
        return result

    def occupied_entry_sides(self, open_sides: set[tuple[str, str]] | None = None) -> set[tuple[str, str]]:
        if open_sides is None:
            open_sides = set(self.entries_by_side(self.state.get("positions", [])))
        return open_sides.union(self.entries_by_side(self.tracked_limit_entries()))

    def signal_entry_sides(self, side: str, mode: str) -> tuple[str, ...]:
        if mode == "pre_start_long" and self.config["pre_start_dual_orders_enabled"]:
            return ("LONG", "SHORT")
        return (self.execution_side(side, mode),)

    def unrepresented_limit_entries(self) -> list[dict[str, Any]]:
        positions = {(pos.get("symbol"), pos.get("side")) for pos in self.state.get("positions", [])}
        return [row for row in self.tracked_limit_entries()
                if (row["symbol"], row["side"]) not in positions
                and (row["symbol"], None) not in positions]

    @staticmethod
    def limit_entry_candidate(entry: dict[str, Any]) -> dict[str, Any]:
        if entry["status"] == "PROTECTED":
            label = "已成交，等待持仓同步"
        elif entry.get("filled_qty"):
            label = "已成交，保护单处理中"
        elif entry.get("entry_order_id"):
            label = "已挂单"
        else:
            label = "挂单状态待确认"
        detail = f"{label}：限价 {entry['limit_price']}，订单 {entry.get('entry_order_id') or entry['client_id']}"
        if entry.get("pair_warning"):
            detail = f"{detail}；{entry['pair_warning']}"
        return {**entry["signal"], "side": entry["side"], "reject_reason": label, "decision_summary": detail,
                "decision_steps": [*entry["signal"]["decision_steps"], detail]}

    def submit_limit_entry(
        self, signal: Signal, symbol_info: dict[str, Any], sizing: dict[str, Any],
        notional: float, leverage: float, margin_type: str, exchange_mode: str, side: str,
        offset: float, stop_roi: float, take_roi: float, stop_trigger: str, take_trigger: str,
        *, hedge_only: bool = False,
    ) -> dict[str, Any]:
        current = fnum(self.latest_contract_price(signal.symbol))
        entry = self.prepare_limit_entry(signal, symbol_info, sizing, notional, leverage, margin_type, exchange_mode,
                                         side, offset, stop_roi, take_roi, stop_trigger, take_trigger, current,
                                         hedge_only=hedge_only)
        return self.send_limit_entry(entry)

    def prepare_limit_entry(
        self, signal: Signal, symbol_info: dict[str, Any], sizing: dict[str, Any],
        notional: float, leverage: float, margin_type: str, exchange_mode: str, side: str,
        offset: float, stop_roi: float, take_roi: float, stop_trigger: str, take_trigger: str, current: float,
        hedge_group: str = "", *, hedge_only: bool = False,
    ) -> dict[str, Any]:
        if current <= 0:
            raise RuntimeError("合约最新价无效，未提交限价单")
        tick = Decimal(str(self.get_symbol_filter(symbol_info, "PRICE_FILTER").get("tickSize", "0.00000001")))
        price_direction = -1 if side == "LONG" else 1
        rounding = ROUND_DOWN if side == "LONG" else ROUND_CEILING
        raw_price = Decimal(str(current)) * (1 + price_direction * Decimal(str(offset)) / 100)
        limit_price = (raw_price / tick).to_integral_value(rounding=rounding) * tick if tick > 0 else raw_price
        price_text = format(limit_price.normalize(), "f")
        base = fnum(price_text)
        if base <= 0:
            raise RuntimeError("限价无效，未提交开仓")
        stop = limit_price * (1 + price_direction * Decimal(str(stop_roi)) / Decimal(str(leverage)) / 100)
        take = limit_price * (1 - price_direction * Decimal(str(take_roi)) / Decimal(str(leverage)) / 100)
        stop_price = self.round_price(symbol_info, stop)
        take_price = self.round_price(symbol_info, take)
        qty = self.round_quantity(symbol_info, notional / base)
        lower, upper = (stop_price, take_price) if side == "LONG" else (take_price, stop_price)
        if not 0 < fnum(lower) < base < fnum(upper) or fnum(qty) <= 0:
            raise RuntimeError("限价单数量或止盈止损价格无效，未提交开仓")
        prefix = {"top_account_long": "tal", "top_account_short": "tas", "pre_start_long": "psl",
                  "tradfi_us_equity": "tfl"}.get(signal.signal_mode, "orl")
        client_id = f"{prefix}-{uuid4().hex[:24]}"
        review_id = self.signal_review_id(int(self.state.get("scan_count", 0)), signal.symbol, signal.signal_mode)
        return {
            "client_id": client_id, "execution_mode": exchange_mode, "symbol": signal.symbol,
            "side": side, "original_side": str(signal.side).upper(), "reverse_order": side != str(signal.side).upper(),
            "time": iso_now(), "submitted_ms": int(time.time() * 1000), "status": "SUBMITTING",
            "signal": {**signal.__dict__, "decision_steps": list(signal.decision_steps)},
            "limit_price": price_text, "quantity": qty, "margin_type": margin_type, "leverage": leverage,
            "notional_usdt": base * fnum(qty), "sizing_tier": sizing.get("tier"),
            "sizing_margin_multiplier": sizing.get("margin_multiplier"), "sizing_reason": sizing.get("reason"),
            "stop_price": stop_price, "take_profit": take_price,
            "stop_loss_roi_pct": stop_roi, "take_profit_roi_pct": take_roi,
            "stop_loss_trigger_price_type": stop_trigger, "take_profit_trigger_price_type": take_trigger,
            "signal_review_id": f"{review_id}-{side.lower()}" if hedge_group else review_id,
            **({"hedge_group": hedge_group} if hedge_group else {}),
            **({"hedge_only": True} if hedge_only else {}),
        }

    def send_limit_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        symbol, side, client_id = entry["symbol"], entry["side"], entry["client_id"]
        price_text, qty = entry["limit_price"], entry["quantity"]
        hedge_group = entry.get("hedge_group")
        explicit_side = bool(hedge_group or entry.get("hedge_only"))
        with self.limit_entry_lock:
            with self.lock:
                if self.exchange_mode() != entry["execution_mode"]:
                    raise RuntimeError("交易账户已切换，未提交限价单")
                pending = self.entries_by_side(self.tracked_limit_entries())
                if (symbol, side) in pending:
                    raise RuntimeError("此币种同方向已有待处理的限价开仓单")
                if not explicit_side and any(key[0] == symbol for key in pending):
                    raise RuntimeError("此币种新增了反方向挂单，请等待下轮复核")
                self.state["old_rebound_limit_entries"][client_id] = entry
                self.persist()
            try:
                response = self.signed_exchange_request_position_aware(
                    "POST", "/fapi/v1/order",
                    {"symbol": symbol, "side": self.futures_side(side), "type": "LIMIT", "timeInForce": "GTC",
                     "quantity": qty, "price": price_text, "newClientOrderId": client_id,
                     **({"positionSide": side} if explicit_side else {})},
                    side,
                )
                if hedge_group and (not response.get("orderId") or response.get("status") in {
                    "REJECTED", "EXPIRED", "EXPIRED_IN_MATCH", "CANCELED",
                }):
                    raise RuntimeError("交易所未确认有效挂单")
                with self.lock:
                    entry["entry_order_id"] = response.get("orderId")
                    entry["status"] = str(response.get("status") or "NEW")
                    entry["filled_qty"] = fnum(response.get("executedQty"))
                    self.event("info", f"{symbol} 已挂{self.side_cn(side)}单，限价 {price_text}")
                    self.persist()
            except Exception as exc:
                with self.lock:
                    self.event("warn", f"{symbol} 限价单提交结果待核对：{exc}")
                    self.persist()
        return {"pending_limit_entry": True, **self.limit_entry_candidate(entry)}

    def reconcile_limit_entries(self) -> None:
        """Track GTC orders independently of scans; never expire an unfilled order."""
        if not self.tracked_limit_entries():
            return
        with self.limit_entry_lock:
            for entry in self.tracked_limit_entries():
                if entry["status"] == "PROTECTED":
                    continue
                try:
                    self.reconcile_limit_entry(entry)
                except Exception as exc:
                    with self.lock:
                        stored = self.state["old_rebound_limit_entries"].get(entry["client_id"])
                        if stored and stored.get("last_error") != str(exc):
                            stored["last_error"] = str(exc)
                            self.event("error", f"{entry['symbol']} 限价单处理待重试：{exc}")
                            self.persist()

    def reconcile_limit_entry(self, entry: dict[str, Any]) -> None:
        client_id = entry["client_id"]
        query = {"symbol": entry["symbol"], "origClientOrderId": client_id}
        try:
            order = self.signed_exchange_request("GET", "/fapi/v1/order", query)
        except RuntimeError as exc:
            if ("-2013" in str(exc) and not entry.get("entry_order_id")
                    and int(time.time() * 1000) - entry["submitted_ms"] > 120_000):
                self.finish_unfilled_limit_entry(entry, "交易所确认未找到挂单")
                return
            raise
        status = order.get("status")
        if status not in {"NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}:
            raise RuntimeError("交易所返回未知限价单状态")
        executed = fnum(order.get("executedQty"))
        if status == "PARTIALLY_FILLED":
            with self.lock:
                self.state["old_rebound_limit_entries"][client_id].update(
                    status=status, filled_qty=executed, entry_order_id=order.get("orderId"))
                self.persist()
            order = self.signed_exchange_request("DELETE", "/fapi/v1/order", query)
            status = order.get("status")
            executed = fnum(order.get("executedQty"))
            if status not in {"FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH"} or executed <= 0:
                raise RuntimeError("未确认部分成交后的剩余撤单结果")
        with self.lock:
            stored = self.state["old_rebound_limit_entries"][client_id]
            changes = {"status": status, "filled_qty": executed, "entry_order_id": order.get("orderId")}
            if any(stored.get(key) != value for key, value in changes.items()):
                stored.update(changes)
                self.persist()
        if status == "NEW":
            return
        if executed <= 0:
            if status == "FILLED":
                raise RuntimeError("已成交限价单缺少成交数量")
            self.finish_unfilled_limit_entry(entry, "限价单已撤销或结束，未成交")
            return
        positions = self.signed_exchange_request("GET", "/fapi/v2/positionRisk", {"symbol": entry["symbol"]})
        if not isinstance(positions, list):
            raise RuntimeError("限价成交后无法确认当前持仓")
        position_direction = 1 if entry["side"] == "LONG" else -1
        position_qty = next((abs(Decimal(str(row["positionAmt"]))) for row in positions
                             if row.get("symbol") == entry["symbol"]
                             and position_direction * fnum(row.get("positionAmt")) > 0), Decimal(0))
        if not position_qty:
            filled_at = parse_time_ms(order.get("updateTime"))
            if not filled_at or int(time.time() * 1000) - filled_at < 10_000:
                raise RuntimeError("限价成交后等待交易所同步持仓数量")
            self.clear_limit_entry_protection(entry)
            self.record_filled_limit_entry(entry, order, protected=False)
            return
        if entry.get("protection_crossed"):
            self.close_unprotected_limit_fill(entry, position_qty, order)
            return
        try:
            self.protect_filled_limit_entry(entry)
        except RuntimeError as exc:
            if "-2021" not in str(exc):
                raise
            with self.lock:
                self.state["old_rebound_limit_entries"][client_id]["protection_crossed"] = True
                self.event("risk", f"{entry['symbol']} 成交后已到保护触发价，尝试市价平掉限价成交仓位")
                self.persist()
            self.close_unprotected_limit_fill(entry, position_qty, order)
            return
        self.record_filled_limit_entry(entry, order, protected=True)

    def close_unprotected_limit_fill(self, entry: dict[str, Any], position_qty: Decimal, order: dict[str, Any]) -> None:
        stored = self.state["old_rebound_limit_entries"][entry["client_id"]]
        close_client_id = f"{entry['client_id']}-exit"
        if stored.get("exit_attempted"):
            try:
                self.signed_exchange_request("GET", "/fapi/v1/order",
                                             {"symbol": entry["symbol"], "origClientOrderId": close_client_id})
                raise RuntimeError("限价成交仓位的紧急平仓已提交，等待交易所同步")
            except RuntimeError as exc:
                if "-2013" not in str(exc):
                    raise
        qty = min(position_qty, Decimal(str(order["executedQty"])))
        with self.lock:
            stored["exit_attempted"] = True
            self.persist()
        if entry.get("hedge_group") or entry.get("hedge_only"):
            params = {"symbol": entry["symbol"], "side": self.close_side(entry["side"]),
                      "type": "MARKET", "quantity": format(qty, "f"), "positionSide": entry["side"]}
        else:
            params = self.market_close_order_params(entry["symbol"], entry["side"], format(qty, "f"))
        self.signed_exchange_request_position_aware(
            "POST", "/fapi/v1/order",
            {**params, "newClientOrderId": close_client_id},
            entry["side"],
        )

    def clear_limit_entry_protection(self, entry: dict[str, Any]) -> None:
        for field, suffix in (("stop_algo_id", "sl"), ("take_profit_algo_id", "tp")):
            if not entry.get(f"{field}_attempted"):
                continue
            try:
                self.signed_exchange_request("DELETE", "/fapi/v1/algoOrder",
                                             {"clientAlgoId": f"{entry['client_id']}-{suffix}"})
            except RuntimeError as exc:
                if not any(code in str(exc) for code in ("-2011", "-2013")):
                    raise

    def finish_unfilled_limit_entry(self, entry: dict[str, Any], message: str) -> None:
        with self.lock:
            self.state["old_rebound_limit_entries"].pop(entry["client_id"], None)
            self.state["candidates"] = [
                row for row in self.state.get("candidates", [])
                if row.get("symbol") != entry["symbol"]
                or self.execution_side(row.get("side") or "", row.get("signal_mode") or "") != entry["side"]
            ]
            self.event("info", f"{entry['symbol']} {message}")
            self.persist()

    def protect_filled_limit_entry(self, entry: dict[str, Any]) -> None:
        client_id = entry["client_id"]
        stored = self.state["old_rebound_limit_entries"][client_id]
        for field, kind, price_key, trigger_key, suffix in (
            ("stop_algo_id", "STOP_MARKET", "stop_price", "stop_loss_trigger_price_type", "sl"),
            ("take_profit_algo_id", "TAKE_PROFIT_MARKET", "take_profit", "take_profit_trigger_price_type", "tp"),
        ):
            if stored.get(field):
                continue
            algo_client_id = f"{client_id}-{suffix}"
            algo = {}
            if stored.get(f"{field}_attempted"):
                try:
                    algo = self.signed_exchange_request("GET", "/fapi/v1/algoOrder", {"clientAlgoId": algo_client_id})
                except RuntimeError as exc:
                    if "-2013" not in str(exc) and "-2011" not in str(exc):
                        raise
            if not algo.get("algoId"):
                with self.lock:
                    stored[f"{field}_attempted"] = True
                    self.persist()
                algo = self.signed_exchange_request_position_aware(
                    "POST", "/fapi/v1/algoOrder",
                    {"algoType": "CONDITIONAL", "symbol": entry["symbol"], "side": self.close_side(entry["side"]), "type": kind,
                     "triggerPrice": entry[price_key], "workingType": entry[trigger_key],
                     "closePosition": "true", "clientAlgoId": algo_client_id,
                     **({"positionSide": entry["side"]} if entry.get("hedge_group") or entry.get("hedge_only") else {})},
                    entry["side"],
                )
            if not algo.get("algoId"):
                raise RuntimeError("交易所未确认限价仓位保护单")
            with self.lock:
                stored[field] = algo["algoId"]
                self.persist()

    def record_filled_limit_entry(self, entry: dict[str, Any], order: dict[str, Any], protected: bool) -> None:
        stored = self.state["old_rebound_limit_entries"][entry["client_id"]]
        filled_at = parse_time_ms(order.get("updateTime"))
        qty = str(order["executedQty"])
        actual_price = fnum(order.get("avgPrice")) or fnum(order.get("cumQuote")) / fnum(qty) or fnum(entry["limit_price"])
        signal = Signal(**entry["signal"])
        outcome = "止盈止损按限价计算" if protected else "交易所已无对应持仓，无需补挂保护单"
        self.update_signal_decision(signal, "", f"限价挂单 {entry['limit_price']} 已成交 {qty}，{outcome}")
        signal.decision_summary = f"已提交 {self.exchange_label()} 开仓（限价已成交）"
        record = {
            **{key: entry[key] for key in ("execution_mode", "symbol", "side", "original_side", "reverse_order",
               "limit_price", "margin_type", "leverage", "sizing_tier", "sizing_margin_multiplier", "sizing_reason",
               "stop_price", "take_profit", "stop_loss_roi_pct", "take_profit_roi_pct",
               "stop_loss_trigger_price_type", "take_profit_trigger_price_type", "signal_review_id")},
            "time": datetime.fromtimestamp(filled_at / 1000, tz=timezone.utc).isoformat() if filled_at else iso_now(),
            "entry_order_id": order.get("orderId"), "entry_price": actual_price, "quantity": qty,
            "notional_usdt": actual_price * fnum(qty), "margin_usdt": actual_price * fnum(qty) / entry["leverage"],
            "stop_algo_id": stored.get("stop_algo_id"), "take_profit_algo_id": stored.get("take_profit_algo_id"),
            **{key: getattr(signal, key) for key in ("trigger_reason", "score", "analyzer_direction",
               "analyzer_confidence_pct", "analyzer_reason", "signal_mode", "signal_heat_level",
               "decision_summary", "decision_steps")},
        }
        with self.lock:
            self.state.setdefault("open_order_history", []).insert(0, {**record, "close_reason": f"{self.exchange_record_prefix()} 开仓记录"})
            self.state["open_order_history"] = self.state["open_order_history"][:500]
            stored["status"] = "PROTECTED"
            self.event("trade", f"{signal.symbol} 限价单已成交 {qty}，{outcome}")
            self.persist()
        if signal.signal_mode == "old_rebound_short" and signal.symbol in self.config.get("old_rebound_whitelist_symbols", []):
            try:
                self.update_old_rebound_whitelist("remove", signal.symbol)
            except Exception as exc:
                with self.lock:
                    self.event("error", f"{signal.symbol} 开仓后移出老币白名单失败：{exc}")
        self.mark_signal_review_opened(signal, record)
        if protected:
            self.publish_square_open_position_async(signal, record)

    def exchange_close_position(self, pos: dict[str, Any]) -> None:
        symbol = pos["symbol"]
        self.signed_exchange_request_position_aware(
            "POST",
            "/fapi/v1/order",
            self.market_close_order_params(symbol, str(pos.get("side", "")), pos.get("quantity")),
            str(pos.get("side", "")),
        )

    def fetch_klines(self, symbol: str) -> list[list[Any]]:
        timeout = min(2.0, float(self.config.get("request_timeout_sec", 6)))
        return http_get_json(
            self.config["market_base_url"],
            "/fapi/v1/klines",
            {"symbol": symbol, "interval": "1m", "limit": 45},
            timeout=timeout,
        )

    def fetch_klines_interval(self, symbol: str, interval: str, limit: int) -> list[list[Any]]:
        """读取真实合约 K 线；是否排除未收盘线由具体策略调用方决定。"""
        timeout = min(4.0, float(self.config.get("request_timeout_sec", 6)))
        return http_get_json(
            self.config["market_base_url"],
            "/fapi/v1/klines",
            {"symbol": symbol, "interval": interval, "limit": limit},
            timeout=timeout,
        )

    @staticmethod
    def ema(values: list[float], period: int) -> float:
        clean = [fnum(item) for item in values if fnum(item) > 0]
        if not clean:
            return 0.0
        k = 2 / (period + 1)
        result = clean[0]
        for value in clean[1:]:
            result = value * k + result * (1 - k)
        return result

    @staticmethod
    def atr(klines: list[list[Any]], period: int = 14) -> float:
        if len(klines) < period + 1:
            return 0.0
        trs: list[float] = []
        prev_close = fnum(klines[0][4])
        for row in klines[1:]:
            high = fnum(row[2])
            low = fnum(row[3])
            close = fnum(row[4])
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
            trs.append(tr)
            prev_close = close
        recent = trs[-period:]
        return sum(recent) / len(recent) if recent else 0.0

    @staticmethod
    def adx(klines: list[list[Any]], period: int = 14) -> float:
        if len(klines) < period + 2:
            return 0.0
        plus_dm: list[float] = []
        minus_dm: list[float] = []
        trs: list[float] = []
        for idx in range(1, len(klines)):
            high = fnum(klines[idx][2])
            low = fnum(klines[idx][3])
            prev_high = fnum(klines[idx - 1][2])
            prev_low = fnum(klines[idx - 1][3])
            prev_close = fnum(klines[idx - 1][4])
            up_move = high - prev_high
            down_move = prev_low - low
            plus_dm.append(up_move if up_move > down_move and up_move > 0 else 0.0)
            minus_dm.append(down_move if down_move > up_move and down_move > 0 else 0.0)
            trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
        tr_sum = sum(trs[-period:])
        if tr_sum <= 0:
            return 0.0
        plus_di = 100 * sum(plus_dm[-period:]) / tr_sum
        minus_di = 100 * sum(minus_dm[-period:]) / tr_sum
        total = plus_di + minus_di
        return abs(plus_di - minus_di) / total * 100 if total > 0 else 0.0

    def fetch_signal_market_stats(self, symbol: str, ticker: dict[str, Any]) -> dict[str, float]:
        """拉 OI、资金费率、多空比和主动买卖比；个别接口失败会使用默认/估算值。"""
        timeout = min(2.2, float(self.config.get("request_timeout_sec", 6)))
        price = fnum(ticker.get("lastPrice"))
        quote_volume = fnum(ticker.get("quoteVolume"))
        stats = {
            "open_interest_usdt": 0.0,
            "open_interest_24h_pct": 0.0,
            "open_interest_4h_pct": 0.0,
            "open_interest_1h_pct": 0.0,
            "funding_rate_pct": 0.0,
            "long_short_ratio": 1.0,
            "volume_4h_ratio": 1.0,
            "volume_1h_ratio": 1.0,
            "taker_long_short_ratio": 1.0,
            "oi_volume_ratio": 0.0,
            "funding_rate_available": False,
            "open_interest_1h_available": False,
            "taker_ratio_available": False,
        }
        try:
            oi = http_get_json(self.config["market_base_url"], "/fapi/v1/openInterest", {"symbol": symbol}, timeout=timeout)
            open_interest = fnum(oi.get("openInterest"))
            stats["open_interest_usdt"] = open_interest * price
        except Exception:
            stats["open_interest_usdt"] = quote_volume * 0.22

        try:
            premium = http_get_json(self.config["market_base_url"], "/fapi/v1/premiumIndex", {"symbol": symbol}, timeout=timeout)
            if premium.get("lastFundingRate") is not None:
                stats["funding_rate_pct"] = fnum(premium.get("lastFundingRate")) * 100
                stats["funding_rate_available"] = True
        except Exception:
            stats["funding_rate_pct"] = 0.0

        try:
            oi_hist = http_get_json(
                self.config["market_base_url"],
                "/futures/data/openInterestHist",
                {"symbol": symbol, "period": "1h", "limit": 25},
                timeout=timeout,
            )
            if isinstance(oi_hist, list) and oi_hist:
                values = [fnum(row.get("sumOpenInterestValue")) for row in oi_hist]
                latest = values[-1]
                stats["open_interest_usdt"] = latest or stats["open_interest_usdt"]
                if len(values) > 1:
                    stats["open_interest_1h_pct"] = pct(latest, values[-2])
                    stats["open_interest_1h_available"] = latest > 0 and values[-2] > 0
                if len(values) > 4:
                    stats["open_interest_4h_pct"] = pct(latest, values[-5])
                if len(values) > 24:
                    stats["open_interest_24h_pct"] = pct(latest, values[0])
        except Exception:
            change = fnum(ticker.get("priceChangePercent"))
            stats["open_interest_24h_pct"] = change * 0.55
            stats["open_interest_4h_pct"] = change * 0.16
            stats["open_interest_1h_pct"] = change * 0.05

        try:
            ratios = http_get_json(
                self.config["market_base_url"],
                "/futures/data/globalLongShortAccountRatio",
                {"symbol": symbol, "period": "1h", "limit": 1},
                timeout=timeout,
            )
            if isinstance(ratios, list) and ratios:
                stats["long_short_ratio"] = fnum(ratios[-1].get("longShortRatio"), 1.0)
        except Exception:
            stats["long_short_ratio"] = 1.0

        try:
            taker = http_get_json(
                self.config["market_base_url"],
                "/futures/data/takerlongshortRatio",
                {"symbol": symbol, "period": "1h", "limit": 1},
                timeout=timeout,
            )
            if isinstance(taker, list) and taker:
                buy = fnum(taker[-1].get("buyVol"))
                sell = fnum(taker[-1].get("sellVol"))
                stats["taker_long_short_ratio"] = buy / sell if sell > 0 else 1.0
                if taker[-1].get("buyVol") is not None and sell > 0:
                    stats["taker_ratio_available"] = True
        except Exception:
            stats["taker_long_short_ratio"] = stats["long_short_ratio"]

        stats["volume_4h_ratio"] = max(0.1, min(20.0, fnum(ticker.get("count")) / 120000.0 or 1.0))
        if quote_volume > 0:
            stats["oi_volume_ratio"] = stats["open_interest_usdt"] / quote_volume
        return stats

    def classify_signal_risk(self, score: float, funding_rate_pct: float, oi_change_pct: float, volume_ratio: float) -> str:
        if abs(funding_rate_pct) >= 0.08 or abs(oi_change_pct) >= 35 or volume_ratio >= 8:
            return "危险"
        if score >= 6 and abs(funding_rate_pct) < 0.04 and abs(oi_change_pct) < 25:
            return "正常"
        return "注意"

    def market_confirm_min_score_for_mode(self, signal_mode: str = "", side: str = "") -> float:
        if signal_mode == "pre_start_long":
            return float(self.config.get("pre_start_market_confirm_min_score", 6.5))
        if signal_mode == "old_rebound_short":
            return float(self.config.get("old_rebound_short_confirm_min_score", 6.8))
        if side == "SHORT":
            return float(self.config.get("short_market_confirm_min_score", 7.5))
        return float(self.config.get("market_confirm_min_score", 7.0))

    def market_regime_score(self, side: str, tickers: list[dict[str, Any]]) -> dict[str, Any]:
        """综合大盘与代表币的方向，为多/空分别计算市场环境分。"""
        if not self.config.get("market_regime_filter_enabled", True):
            return {"score": 10.0, "label": "关闭", "reason": "市场环境过滤未启用"}
        score = 5.0
        reasons: list[str] = []
        side = side.upper()
        ticker_by_symbol = {str(item.get("symbol", "")): item for item in tickers}
        btc_change = fnum(ticker_by_symbol.get("BTCUSDT", {}).get("priceChangePercent"))
        eth_change = fnum(ticker_by_symbol.get("ETHUSDT", {}).get("priceChangePercent"))
        if side == "LONG":
            if btc_change > 0:
                score += 0.4
                reasons.append(f"BTC 24h偏强 {btc_change:+.1f}%")
            elif btc_change < -1.8:
                score -= 0.8
                reasons.append(f"BTC 24h拖累 {btc_change:+.1f}%")
            if eth_change > 0:
                score += 0.3
                reasons.append(f"ETH 24h偏强 {eth_change:+.1f}%")
            elif eth_change < -2.5:
                score -= 0.6
                reasons.append(f"ETH 24h拖累 {eth_change:+.1f}%")
        else:
            if btc_change < 0:
                score += 0.4
                reasons.append(f"BTC 24h偏弱 {btc_change:+.1f}%")
            elif btc_change > 1.8:
                score -= 0.8
                reasons.append(f"BTC 24h反弹 {btc_change:+.1f}%")
            if eth_change < 0:
                score += 0.3
                reasons.append(f"ETH 24h偏弱 {eth_change:+.1f}%")
            elif eth_change > 2.5:
                score -= 0.6
                reasons.append(f"ETH 24h反弹 {eth_change:+.1f}%")
        liquid = [
            fnum(item.get("priceChangePercent"))
            for item in tickers
            if fnum(item.get("quoteVolume")) >= float(self.config.get("min_quote_volume_usdt", 20_000_000))
        ]
        if liquid:
            up_count = sum(1 for change in liquid if change > 1.0)
            down_count = sum(1 for change in liquid if change < -1.0)
            total = max(1, len(liquid))
            up_ratio = up_count / total
            down_ratio = down_count / total
            if side == "LONG":
                if up_ratio >= 0.58:
                    score += 0.7
                    reasons.append(f"全市场偏多 {up_ratio:.0%}")
                elif down_ratio >= 0.55:
                    score -= 1.0
                    reasons.append(f"小币退潮 {down_ratio:.0%}")
            else:
                if down_ratio >= 0.55:
                    score += 0.7
                    reasons.append(f"全市场偏空 {down_ratio:.0%}")
                elif up_ratio >= 0.58:
                    score -= 1.0
                    reasons.append(f"小币普涨 {up_ratio:.0%}")
        for symbol, weight in {"BTCUSDT": 0.7, "ETHUSDT": 0.5}.items():
            item = ticker_by_symbol.get(symbol)
            if not item:
                continue
            try:
                price = fnum(item.get("lastPrice"))
                change = fnum(item.get("priceChangePercent"))
                metrics = self.kline_short_metrics(symbol, price, change)
                short_move = fnum(metrics.get("short_move"))
                change_1h = fnum(metrics.get("change_1h"))
                trend = str(metrics.get("trend", "neutral"))
                if side == "LONG":
                    if trend == "up" and short_move > 0.2 and change_1h > 0.2:
                        score += weight
                        reasons.append(f"{symbol[:-4]}短线向上")
                    elif trend == "down" and short_move < -0.4 and change_1h < -0.4:
                        score -= weight + 0.3
                        reasons.append(f"{symbol[:-4]}短线下压")
                else:
                    if trend == "down" and short_move < -0.2 and change_1h < -0.2:
                        score += weight
                        reasons.append(f"{symbol[:-4]}短线向下")
                    elif trend == "up" and short_move > 0.4 and change_1h > 0.4:
                        score -= weight + 0.3
                        reasons.append(f"{symbol[:-4]}短线反弹")
            except Exception:
                continue
        score = max(0.0, min(10.0, score))
        if score >= 6.5:
            label = "顺风"
        elif score >= float(self.config.get("market_regime_min_score", 4.5)):
            label = "中性"
        else:
            label = "逆风"
        return {"score": round(score, 1), "label": label, "reason": " / ".join(reasons[:8]) or "市场环境中性"}

    def short_structure_confirmation(
        self,
        change_4h: float,
        change_1h: float,
        short_move: float,
        trend: str,
        volume_ratio: float,
        stats: dict[str, float],
    ) -> dict[str, Any]:
        """按趋势、15m/1h/4h 跌幅与资金面计算做空结构破坏分。"""
        score = 0.0
        reasons: list[str] = []
        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)
        oi_1h = fnum(stats.get("open_interest_1h_pct"))
        long_short = fnum(stats.get("long_short_ratio"), 1.0)
        if trend == "down":
            score += 1.2
            reasons.append("短线均线向下")
        if short_move <= -1.2:
            score += 1.0
            reasons.append(f"15m下破 {short_move:+.1f}%")
        if change_1h <= -1.5:
            score += 1.0
            reasons.append(f"1h转弱 {change_1h:+.1f}%")
        if change_4h <= -1.2:
            score += 0.8
            reasons.append(f"4h结构下行 {change_4h:+.1f}%")
        if taker_ratio <= 0.92:
            score += 1.2
            reasons.append(f"主动卖出增强 {taker_ratio:.2f}")
        elif taker_ratio >= 1.08:
            score -= 1.0
            reasons.append(f"主动买入反抽 {taker_ratio:.2f}")
        if volume_ratio >= 1.5 and short_move < 0 and taker_ratio <= 0.96:
            score += 0.5
            reasons.append(f"放量下跌 {volume_ratio:.1f}x")
        if oi_1h >= 0:
            score += 0.4
            reasons.append(f"OI跟随 {oi_1h:+.1f}%")
        elif oi_1h < -12:
            score -= 0.4
            reasons.append(f"OI快速撤退 {oi_1h:+.1f}%")
        if long_short >= 1.4 and taker_ratio <= 0.96:
            score += 0.4
            reasons.append("多头拥挤被动回撤")
        threshold = float(self.config.get("short_structure_min_score", 4.0))
        passed = score >= threshold
        return {"score": round(max(0.0, min(6.0, score)), 1), "passed": passed, "reason": " / ".join(reasons[:8]) or "未见明确结构破坏"}

    def long_structure_confirmation(
        self,
        change_4h: float,
        change_1h: float,
        short_move: float,
        trend: str,
        volume_ratio: float,
        stats: dict[str, float],
    ) -> dict[str, Any]:
        """按价格推进、趋势、主动买入和 OI 计算做多结构分。"""
        score = 0.0
        reasons: list[str] = []
        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)
        oi_1h = fnum(stats.get("open_interest_1h_pct"))
        if trend == "up":
            score += 1.0
            reasons.append("短线均线向上")
        else:
            score -= 1.0
            reasons.append("短线均线转弱")
        if short_move >= 0.4:
            score += 0.8
            reasons.append(f"15m仍在推进 {short_move:+.1f}%")
        elif short_move <= -1.2:
            score -= 1.0
            reasons.append(f"15m回落过深 {short_move:+.1f}%")
        if change_1h >= 0.4:
            score += 0.8
            reasons.append(f"1h延续 {change_1h:+.1f}%")
        elif change_1h <= -1.0:
            score -= 0.8
            reasons.append(f"1h转弱 {change_1h:+.1f}%")
        if change_4h >= 0:
            score += 0.5
            reasons.append(f"4h结构未破 {change_4h:+.1f}%")
        elif change_4h <= -1.5:
            score -= 0.6
            reasons.append(f"4h结构回落 {change_4h:+.1f}%")
        if taker_ratio >= 1.03:
            score += 0.8
            reasons.append(f"主动买入占优 {taker_ratio:.2f}")
        elif taker_ratio <= 0.92:
            score -= 0.8
            reasons.append(f"主动买入不足 {taker_ratio:.2f}")
        if oi_1h >= -5 and short_move >= 0:
            score += 0.3
            reasons.append(f"OI未明显撤退 {oi_1h:+.1f}%")
        elif oi_1h < -12:
            score -= 0.4
            reasons.append(f"OI快速撤退 {oi_1h:+.1f}%")
        if volume_ratio >= 1.2 and short_move <= 0:
            score -= 0.5
            reasons.append(f"放量但价格未推进 {volume_ratio:.1f}x")
        threshold = float(self.config.get("long_structure_min_score", 2.5))
        bounded = round(max(0.0, min(4.0, score)), 1)
        return {"score": bounded, "passed": bounded >= threshold, "reason": " / ".join(reasons[:8]) or "多头结构数据不足"}

    def market_confirmation_score(
        self,
        side: str,
        signal_mode: str,
        change_24h: float,
        change_4h: float,
        change_1h: float,
        short_move: float,
        volume_ratio: float,
        trend: str,
        stats: dict[str, float],
    ) -> dict[str, Any]:
        """强波动池的方向确认分；与结构分、市场环境分是不同关卡。"""
        score = 4.0
        reasons: list[str] = []
        caps: list[float] = []
        warnings: list[str] = []
        is_long = side == "LONG"
        direction_ok = trend == ("up" if is_long else "down")
        if direction_ok:
            score += 0.8
            reasons.append("短线趋势同向")
        else:
            score -= 1.4
            caps.append(5.8)
            reasons.append("短线趋势不同向")

        directional_24h = change_24h if is_long else -change_24h
        directional_4h = change_4h if is_long else -change_4h
        directional_1h = change_1h if is_long else -change_1h
        directional_short = short_move if is_long else -short_move
        one_hour_accel = directional_1h > 16.0
        short_accel = 5.5 < directional_short <= 9.0

        if directional_4h >= 1.2:
            score += 0.6
            reasons.append(f"4h方向延续 {directional_4h:+.1f}%")
        elif directional_4h < -0.8:
            score -= 1.0
            caps.append(5.8)
            reasons.append(f"4h反向 {directional_4h:+.1f}%")

        if 0.5 <= directional_1h <= 10.0:
            score += 0.5
            reasons.append(f"1h动量健康 {directional_1h:+.1f}%")
        elif one_hour_accel:
            reasons.append(f"1h强加速 {directional_1h:+.1f}%")
        elif directional_1h < -0.6:
            score -= 1.0
            caps.append(6.0)
            reasons.append(f"1h转弱 {directional_1h:+.1f}%")

        if 0.4 <= directional_short <= 5.5:
            score += 0.5
            reasons.append(f"短线突破 {directional_short:+.1f}%")
        elif short_accel:
            reasons.append(f"短线强加速 {directional_short:+.1f}%")
        elif directional_short < -0.4:
            score -= 1.2
            caps.append(5.8)
            reasons.append(f"短线反向 {directional_short:+.1f}%")

        funding = fnum(stats.get("funding_rate_pct"))
        oi_1h = fnum(stats.get("open_interest_1h_pct"))
        oi_24h = fnum(stats.get("open_interest_24h_pct"))
        long_short = fnum(stats.get("long_short_ratio"), 1.0)
        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)
        funding_aligned = funding if is_long else -funding
        taker_aligned = taker_ratio if is_long else (1.0 / taker_ratio if taker_ratio > 0 else 1.0)
        crowd_ratio = long_short if is_long else (1.0 / long_short if long_short > 0 else 1.0)
        funding_crowded = funding_aligned > 0.08
        crowd_extreme = crowd_ratio > 3.2 or crowd_ratio < 0.55
        oi_spike = oi_1h > 60
        momentum_push = directional_short >= 0.4 and directional_1h >= 0.5 and directional_4h >= 1.2
        taker_strong = taker_aligned >= 1.05
        taker_weak = taker_aligned < 0.92
        volume_state = self.directional_volume_state(side, change_1h, short_move, volume_ratio, stats)

        if bool(volume_state["aligned"]):
            score += 0.6
            reasons.append(f"方向放量 {volume_ratio:.1f}x/1h {fnum(volume_state['volume_1h_ratio']):.1f}x")
        elif bool(volume_state["counter"]):
            score -= 0.6
            caps.append(5.8)
            reasons.append(f"反向放量 {volume_ratio:.1f}x")
        elif volume_ratio > 7.5:
            score -= 0.2
            warnings.append("volume overheated")
            reasons.append(f"量能极强 {volume_ratio:.1f}x")
        elif volume_ratio >= 1.2:
            score -= 0.1
            reasons.append(f"放量待确认 {volume_ratio:.1f}x")
        else:
            score -= 0.7
            reasons.append(f"量能不足 {volume_ratio:.1f}x")

        if one_hour_accel:
            if taker_strong and momentum_push:
                score += 0.2
                reasons.append("1h强加速且主动成交同向")
            elif taker_weak:
                score -= 0.8
                warnings.append("1h加速失速")
                caps.append(6.0)
                reasons.append("1h强加速但主动成交反向")
            else:
                score -= 0.3
                warnings.append("1h加速待确认")
                reasons.append("1h强加速但主动成交不明显")
        if short_accel:
            if taker_strong and momentum_push:
                score += 0.2
                reasons.append("短线强加速且主动成交同向")
            elif taker_weak:
                score -= 0.8
                warnings.append("短线加速失速")
                caps.append(6.0)
                reasons.append("短线强加速但主动成交反向")
            else:
                score -= 0.2
                warnings.append("短线加速待确认")
                reasons.append("短线强加速但主动成交不明显")

        if abs(funding) <= 0.08:
            score += 0.4
            reasons.append(f"资金费率可接受 {funding:+.3f}%")
        elif funding_crowded and taker_strong and momentum_push:
            score += 0.1
            warnings.append("资金费率同向拥挤")
            reasons.append(f"费率拥挤但仍推进 {funding:+.3f}%")
        elif funding_crowded:
            score -= 0.4
            warnings.append("资金费率同向拥挤")
            reasons.append(f"同向资金费率偏热 {funding:+.3f}%")
        else:
            score += 0.2
            reasons.append(f"逆向资金费率不拥挤 {funding:+.3f}%")

        if 0 <= oi_1h <= 35 or 0 <= oi_24h <= 70:
            score += 0.7
            reasons.append(f"OI跟随增加 1h {oi_1h:+.1f}%")
        elif oi_1h < -8:
            score -= 1.0
            caps.append(6.2)
            reasons.append(f"OI承接下降 {oi_1h:+.1f}%")
        elif oi_spike and taker_strong and momentum_push:
            score += 0.2
            warnings.append("OI急增")
            reasons.append(f"OI急增但价格推进 {oi_1h:+.1f}%")
        elif oi_spike:
            score -= 0.3
            warnings.append("OI急增")
            reasons.append(f"OI急增 {oi_1h:+.1f}%")

        if taker_strong:
            score += 0.9
            reasons.append(f"主动成交同向 {taker_ratio:.2f}")
        elif taker_weak:
            score -= 1.2
            caps.append(6.0)
            reasons.append(f"主动成交反向 {taker_ratio:.2f}")
        else:
            score -= 0.2
            caps.append(6.4)
            reasons.append(f"主动成交不明显 {taker_ratio:.2f}")

        if 0.75 <= crowd_ratio <= 2.3:
            score += 0.5
            reasons.append(f"多空拥挤度可接受 {long_short:.2f}")
        elif 2.3 < crowd_ratio <= 3.2:
            if taker_strong and momentum_push:
                score += 0.1
                reasons.append(f"多空偏挤但仍推进 {long_short:.2f}")
            else:
                score -= 0.2
            warnings.append("多空比偏挤")
        else:
            if taker_strong and momentum_push:
                score -= 0.1
                warnings.append("多空比极端")
                reasons.append(f"多空极端但仍推进 {long_short:.2f}")
            else:
                score -= 0.8
                warnings.append("多空比极端")
                reasons.append(f"多空比极端 {long_short:.2f}")

        if directional_24h >= float(self.config.get("min_abs_24h_change_pct", 6.0)):
            score += 0.3
            reasons.append(f"24h强波动确认 {directional_24h:+.1f}%")

        exhausted_crowd = (funding_crowded or crowd_extreme) and (taker_weak or directional_short < 0.4 or directional_1h < 0.5)
        if exhausted_crowd:
            caps.append(6.2)
            reasons.append("拥挤后推进不足")
        if oi_spike and (taker_weak or directional_short < 0.4):
            caps.append(6.0)
            reasons.append("OI急增但成交/价格不配合")
        if funding_crowded and crowd_extreme and not taker_strong:
            caps.append(6.4)
            reasons.append("费率和多空同时拥挤但主动成交不足")
        if len(warnings) >= 3 and not (taker_strong and momentum_push):
            caps.append(6.8)
            reasons.append(f"过热项较多：{'/'.join(warnings[:3])}")
        if caps:
            cap = min(caps)
            if score > cap:
                reasons.append(f"确认分封顶 {cap:.1f}")
                score = cap
        score = max(0.0, min(10.0, score))
        if score >= 7.5:
            label = "强确认"
        elif score >= self.market_confirm_min_score_for_mode(signal_mode, side):
            label = "通过"
        elif score >= 5.0:
            label = "偏弱"
        else:
            label = "不足"
        return {"score": round(score, 1), "label": label, "reason": " / ".join(reasons[:8])}

    def old_rebound_short_confirmation_score(
        self,
        change_24h: float,
        change_1h: float,
        short_move: float,
        volume_ratio: float,
        trend: str,
        stats: dict[str, float],
        live_metrics: dict[str, Any] | None = None,
        symbol: str = "",
    ) -> dict[str, Any]:
        """老币反弹池专用确认分：已收盘 15m 定入场，1h 提前路径低权重计分。"""
        score = 0.0
        reasons: list[str] = []
        live_metrics = live_metrics or {}
        min_24h = float(self.config.get("shared_pool_24h_min_pct", 1.0))
        max_24h = float(self.config.get("shared_pool_24h_max_pct", 100.0))
        max_15m = float(self.config.get("old_rebound_short_15m_max_pct", 0.3))
        max_1h = float(self.config.get("old_rebound_short_1h_max_pct", 0.5))
        min_volume = float(self.config.get("old_rebound_short_volume_ratio_min", 0.8))
        max_volume = float(self.config.get("old_rebound_short_volume_ratio_max", 6.0))
        max_taker = float(self.config.get("old_rebound_short_taker_ratio_max", 0.95))
        min_oi = float(self.config.get("old_rebound_short_oi_1h_min_pct", -5.0))
        max_funding = float(self.config.get("old_rebound_short_funding_abs_max_pct", 0.08))
        min_long_short = float(self.config.get("old_rebound_short_long_short_min", 1.2))
        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)

        if min_24h <= change_24h <= max_24h or self.is_old_rebound_whitelisted(symbol):
            score += 1.0
            reasons.append(f"老币24h反弹 {change_24h:+.1f}%" if min_24h <= change_24h <= max_24h
                           else f"老币24h白名单豁免 {change_24h:+.1f}%")
        if short_move <= max_15m:
            score += 1.3
            reasons.append(f"15m开始转弱 {short_move:+.1f}%")
        early_1h_weak = self.old_rebound_1h_live_weak(change_1h, live_metrics)
        early_uptrend = self.old_rebound_1h_uptrend_early_weak(change_1h, short_move, live_metrics)
        if early_uptrend:
            score += 0.5
            reasons.append(f"1h上行背景下提前转弱 {fnum(live_metrics['live_change_1h']):+.1f}%")
        elif change_1h <= max_1h:
            score += 1.2
            reasons.append(f"1h反弹衰竭 {change_1h:+.1f}%")
        elif early_1h_weak:
            score += 0.5
            reasons.append(f"1h实时转弱提前确认 {fnum(live_metrics['live_change_1h']):+.1f}%")
        if trend == "down":
            score += 1.0
            reasons.append("短线趋势转下")
        elif trend != "up":
            score += 0.4
            reasons.append("短线不再上推")
        if "live_short_move" in live_metrics and short_move <= max_15m:
            live_short_move = fnum(live_metrics.get("live_short_move"))
            if live_short_move <= 0:
                score += 0.2
                reasons.append(f"15m实时继续下压 {live_short_move:+.1f}%")
            elif live_short_move > max_15m:
                score -= 0.4
                reasons.append(f"15m实时反抽 {live_short_move:+.1f}%")
        if "live_change_1h" in live_metrics and (change_1h <= max_1h or early_1h_weak or early_uptrend):
            live_change_1h = fnum(live_metrics.get("live_change_1h"))
            if live_change_1h <= 0:
                score += 0.2
                reasons.append(f"1h实时继续下压 {live_change_1h:+.1f}%")
            elif live_change_1h > max_1h:
                score -= 0.3
                reasons.append(f"1h实时反抽 {live_change_1h:+.1f}%")
        if min_volume <= volume_ratio <= max_volume and taker_ratio <= max_taker and short_move <= max_15m and change_1h <= max_1h:
            score += 0.6
            reasons.append(f"量能可交易 {volume_ratio:.1f}x")

        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)
        oi_1h = fnum(stats.get("open_interest_1h_pct"))
        funding = abs(fnum(stats.get("funding_rate_pct")))
        long_short = fnum(stats.get("long_short_ratio"), 1.0)
        if taker_ratio <= max_taker:
            score += 1.3
            reasons.append(f"主动卖出占优 {taker_ratio:.2f}")
        if oi_1h >= min_oi:
            score += 0.7
            reasons.append(f"OI未快速撤退 {oi_1h:+.1f}%")
        if funding <= max_funding:
            score += 0.6
            reasons.append(f"费率可接受 {funding:.3f}%")
        if long_short >= min_long_short:
            score += 1.0
            reasons.append(f"多头拥挤 {long_short:.2f}")

        score = max(0.0, min(10.0, score))
        threshold = float(self.config.get("old_rebound_short_confirm_min_score", 6.8))
        if score >= 8.0:
            label = "强确认"
        elif score >= threshold:
            label = "通过"
        elif score >= 5.0:
            label = "偏弱"
        else:
            label = "不足"
        return {"score": round(score, 1), "label": label, "reason": " / ".join(reasons[:8])}

    def demo_tickers(self) -> list[dict[str, Any]]:
        symbols = ["BLESSUSDT", "BEATUSDT", "SAHARAUSDT", "VELVETUSDT", "OPNUSDT", "EPICUSDT", "ZKJUSDT"]
        minute = int(time.time() // 60)
        result = []
        for idx, symbol in enumerate(symbols):
            rng = random.Random(minute // 2 + idx * 97)
            base = [0.0068, 3.94, 0.015, 0.317, 0.088, 0.48, 0.19][idx]
            drift = math.sin(minute / 7 + idx) * 0.045 + rng.uniform(-0.018, 0.018)
            change = [-13.2, -9.5, 8.4, -16.8, 7.7, -10.3, 6.9][idx] + rng.uniform(-2.0, 2.0)
            result.append(
                {
                    "symbol": symbol,
                    "lastPrice": f"{max(0.000001, base * (1 + drift)):.8f}",
                    "priceChangePercent": f"{change:.2f}",
                    "quoteVolume": f"{(24 + idx * 9 + rng.random() * 16) * 1_000_000:.2f}",
                }
            )
        return result

    def signal_mode_label(self, signal_mode: str) -> str:
        if signal_mode == "top_account_long":
            return "妖币多空比做多"
        if signal_mode == "top_account_short":
            return "妖币多空比做空"
        if signal_mode == "tradfi_us_equity":
            return "股票TradFi多空"
        if signal_mode == "high_pullback_short":
            return "高位回落做空"
        if signal_mode == "old_rebound_short":
            return "老币反弹做空"
        if signal_mode == "pre_start_long":
            return "持续放量做多"
        return "强波动"

    def fallback_short_metrics(self, change: float) -> dict[str, Any]:
        return {
            "short_move": change / 12.0,
            "change_1h": change / 12.0,
            "change_4h": change / 6.0,
            "volume_ratio": 1.0 + min(2.0, abs(change) / 20.0),
            "trend": "up" if change > 0 else "down",
            "price": 0.0,
            "enriched": False,
        }

    def pre_start_volume_metrics(self, klines: list[list[Any]], current_price: float) -> dict[str, Any]:
        """用最近 4 根已收盘 15m K 线衡量持续放量、主动买入和价格推进。"""
        closed = closed_klines(klines)
        result: dict[str, Any] = {"valid": False, "closed_count": len(closed)}
        if len(closed) < 24:
            result["invalid_reason"] = f"预启动15m已收盘K线不足 {len(closed)}/24"
            return result
        recent = closed[-4:]
        baseline: list[float] = []
        for row in closed[-24:-4]:
            if len(row) <= 7:
                result["invalid_reason"] = "预启动15m基准成交额字段缺失"
                return result
            quote_volume = fnum(row[7], -1)
            if quote_volume < 0:
                result["invalid_reason"] = "预启动15m基准成交额数据无效"
                return result
            baseline.append(quote_volume)
        positive_baseline = [volume for volume in baseline if volume > 0]
        zero_count = len(baseline) - len(positive_baseline)
        result["baseline_zero_count"] = zero_count
        if len(positive_baseline) < 18:
            result["invalid_reason"] = f"预启动15m基准零成交额过多 {zero_count}/20"
            return result
        base = sum(positive_baseline) / len(positive_baseline)
        if any(len(row) <= 7 or fnum(row[7], -1) <= 0 for row in recent):
            result["invalid_reason"] = "预启动最近4根15m成交额缺失或为0"
            return result
        volumes = [fnum(row[7]) for row in recent]
        if any(len(row) <= 10 for row in recent):
            result["invalid_reason"] = "预启动最近4根15m主动买入字段缺失"
            return result
        buys = [fnum(row[10], -1) for row in recent]
        if any(buy < 0 or buy > volume for buy, volume in zip(buys, volumes)):
            result["invalid_reason"] = "预启动最近4根15m主动买入数据无效"
            return result
        closes = [fnum(row[4]) for row in recent]
        highs = [fnum(row[2]) for row in recent]
        lows = [fnum(row[3]) for row in recent]
        if any(price <= 0 for price in closes + highs + lows):
            result["invalid_reason"] = "预启动最近4根15m价格数据无效"
            return result
        total_buy = sum(buys)
        total_sell = sum(volumes) - total_buy
        result.update({
            "valid": True,
            "confirmed_bars": sum(
                volume >= float(self.config.get("pre_start_volume_15m_min_usdt", 250_000))
                and volume >= base * float(self.config.get("pre_start_volume_relative_min", 1.25))
                for volume in volumes
            ),
            "volume_ratio": sum(volumes) / 4 / base,
            "volume_growth": sum(volumes[-2:]) / max(1, sum(volumes[:2])),
            "taker_ratio": total_buy / total_sell if total_sell > 0 else 0.0,
            "price_advance_pct": pct(closes[-1], closes[0]),
            "close_count_up": sum(closes[i] > closes[i - 1] for i in range(1, 4)),
            "latest_is_highest_close": closes[-1] > max(closes[:-1]),
            "close_position": (closes[-1] - lows[-1]) / (highs[-1] - lows[-1]) if highs[-1] > lows[-1] else 0.0,
            "current_move_pct": pct(current_price, closes[-1]),
            "last_closed_price": closes[-1],
            "last_volume": volumes[-1],
            "baseline_volume": base,
        })
        return result

    def pre_start_volume_reject_reason(self, metrics: dict[str, Any]) -> str:
        """持续放量做多池的硬过滤；数据缺失、冲量过热或价量不配合均拒绝。"""
        if not metrics.get("valid"):
            return str(metrics.get("invalid_reason") or "预启动15m真实成交额或主动买入数据不足")
        growth_min = float(self.config.get("pre_start_volume_growth_min", 1.1))
        if int(metrics.get("confirmed_bars", 0)) < 3 or fnum(metrics.get("volume_growth")) < growth_min:
            return "预启动15m成交额未持续放大"
        if fnum(metrics.get("volume_ratio")) > 6.0:
            return "预启动15m量能过热，防止单根冲量追高"
        advance = fnum(metrics.get("price_advance_pct"))
        if not 0.2 <= advance <= 8.0 or int(metrics.get("close_count_up", 0)) < 2 or not metrics.get("latest_is_highest_close") or fnum(metrics.get("close_position")) < 0.35:
            return "预启动放量但价格未持续推进或冲高回落"
        if fnum(metrics.get("taker_ratio")) < float(self.config.get("pre_start_volume_taker_min", 1.05)):
            return "预启动15m主动买入不足"
        if not -1.0 <= fnum(metrics.get("current_move_pct")) <= 2.5:
            return "预启动当前价格偏离已收盘15m过大，暂缓追涨"
        return ""

    def pre_start_volume_confirmation_score(self, metrics: dict[str, Any]) -> dict[str, Any]:
        score = 0.0
        reasons: list[str] = []
        bars = int(metrics.get("confirmed_bars", 0))
        if bars >= 3:
            score += 2.5 if bars == 4 else 2.0
            reasons.append(f"已收盘15m持续放量 {bars}/4")
        volume_ratio = fnum(metrics.get("volume_ratio"))
        if volume_ratio >= 1.25:
            score += 1.5 if volume_ratio >= 1.5 else 1.0
            reasons.append(f"15m均量 {volume_ratio:.1f}x")
        if fnum(metrics.get("volume_growth")) >= float(self.config.get("pre_start_volume_growth_min", 1.1)):
            score += 1.0
            reasons.append("后两根成交额继续增加")
        advance = fnum(metrics.get("price_advance_pct"))
        if 0.2 <= advance <= 8.0:
            score += 1.5
            reasons.append(f"15m价格推进 {advance:+.1f}%")
        up_count = int(metrics.get("close_count_up", 0))
        if up_count >= 2 and metrics.get("latest_is_highest_close"):
            score += 1.5 if up_count == 3 else 1.0
            reasons.append("收盘价持续抬高")
        taker = fnum(metrics.get("taker_ratio"))
        if taker >= float(self.config.get("pre_start_volume_taker_min", 1.05)):
            score += 1.7 if taker >= 1.2 else 1.3
            reasons.append(f"15m主动买入 {taker:.2f}")
        if fnum(metrics.get("close_position")) >= 0.35:
            score += 0.5
            reasons.append("收盘未明显回落")
        if -1.0 <= fnum(metrics.get("current_move_pct")) <= 2.5:
            score += 0.5
        score = round(min(10.0, score), 1)
        threshold = float(self.config.get("pre_start_market_confirm_min_score", 6.5))
        label = "强确认" if score >= 8 else "通过" if score >= threshold else "不足"
        return {"score": score, "label": label, "reason": " / ".join(reasons)}

    def pre_start_market_stats_reject_reason(self, stats: dict[str, float]) -> str:
        """预启动自动交易要求真实资金面数据可用，并限制 OI/费率风险。"""
        if self.config.get("pre_start_volume_auto_trade_enabled", False) and not (stats.get("funding_rate_available") and stats.get("open_interest_1h_available")):
            return "预启动资金面真实数据不足，禁止自动开仓"
        oi_1h = fnum(stats.get("open_interest_1h_pct"))
        funding = abs(fnum(stats.get("funding_rate_pct")))
        min_oi = float(self.config.get("pre_start_oi_1h_min_pct", 0.0))
        max_funding = float(self.config.get("pre_start_funding_abs_max_pct", 0.06))
        if oi_1h < min_oi:
            return f"预启动OI未跟随 {oi_1h:+.1f}%/{min_oi:+.1f}%"
        if funding > max_funding:
            return f"预启动资金费率过热 {funding:.3f}%/{max_funding:.3f}%"
        return ""

    def old_rebound_1h_live_weak(self, closed_move: float, live_metrics: dict[str, Any]) -> bool:
        """Permit an early 1h turn only when the closed rise was mild and live selling is decisive."""
        max_closed = float(self.config.get("old_rebound_short_1h_max_pct", 0.5))
        return (
            max_closed < closed_move <= max(1.5, max_closed)
            and live_metrics.get("trend_1h") in {"down", "neutral"}
            and fnum(live_metrics.get("live_change_1h"), 999.0) <= -max(1.5, closed_move + 0.5)
        )

    def old_rebound_1h_uptrend_early_weak(
        self, closed_move: float, short_move: float, live_metrics: dict[str, Any]
    ) -> bool:
        return (
            live_metrics.get("trend_1h") == "up"
            and live_metrics.get("closed_15m_lower_highs") is True
            and short_move < 0
            and fnum(live_metrics.get("live_change_1h"), 999.0)
            <= -max(1.5, max(0.0, closed_move) + 0.5)
        )

    def old_rebound_short_kline_reject_reason(
        self,
        symbol: str,
        short_move: float,
        change_1h: float,
        volume_ratio: float,
        trend: str,
        live_metrics: dict[str, Any] | None = None,
        high_24h: float = 0.0,
        low_24h: float = 0.0,
        current_price: float = 0.0,
    ) -> str:
        """老币做空硬过滤：已收盘破位、跌幅位置及实时反抽。"""
        max_15m = float(self.config.get("old_rebound_short_15m_max_pct", 0.3))
        max_1h = float(self.config.get("old_rebound_short_1h_max_pct", 0.5))
        min_15m = float(self.config.get("old_rebound_short_15m_min_pct", -5.0))
        min_volume = float(self.config.get("old_rebound_short_volume_ratio_min", 0.8))
        max_volume = float(self.config.get("old_rebound_short_volume_ratio_max", 6.0))
        live_metrics = live_metrics or {}
        live_note = ""
        if fnum(live_metrics.get("live_short_move"), 999.0) <= 0 or fnum(live_metrics.get("live_change_1h"), 999.0) <= 0:
            live_parts = []
            if "live_short_move" in live_metrics:
                live_parts.append(f"15m {fnum(live_metrics.get('live_short_move')):+.1f}%")
            if "live_change_1h" in live_metrics:
                live_parts.append(f"1h {fnum(live_metrics.get('live_change_1h')):+.1f}%")
            live_note = f"（实时转弱观察中 {' / '.join(live_parts)}，不单独放行）"
        if int(live_metrics.get("closed_15m_count", 0)) < 30:
            return "老币反弹15m已收盘K线不足，禁止用24h估算开空"
        if int(live_metrics.get("closed_1h_count", 0)) < 30:
            return "老币反弹1h已收盘K线不足，禁止用24h估算开空"
        if short_move < min_15m:
            return f"老币反弹最新已收盘15m跌幅 {short_move:+.1f}% 低于下限 {min_15m:+.1f}%，禁止追空"
        price = fnum(live_metrics.get("price"))
        if price <= 0:
            return "老币反弹K线价格无效"
        if (current_price > 0 or high_24h > 0 or low_24h > 0) and (high_24h <= 0 or low_24h <= 0):
            return "老币反弹24h高低点数据缺失，暂停开空"
        location_price = current_price if current_price > 0 else price
        if high_24h > 0 and max(0.0, -pct(location_price, high_24h)) >= float(self.config.get("old_rebound_short_max_high_drawdown_pct", 35.0)):
            return "老币反弹距24h高点回撤过深，禁止追空"
        min_low_distance = float(self.config.get("old_rebound_short_min_low_distance_pct", 5.0))
        if min_low_distance > 0 and low_24h > 0 and pct(location_price, low_24h) <= min_low_distance:
            return "老币反弹太靠近24h低点，禁止追空"
        if current_price > 0 and pct(current_price, price) < min_15m:
            return "老币反弹15m实时跌幅过深，禁止追空"
        if short_move > max_15m:
            return f"老币反弹15m未转弱 {short_move:.1f}%/{max_15m:.1f}%{live_note}"
        early_uptrend = self.old_rebound_1h_uptrend_early_weak(change_1h, short_move, live_metrics)
        if (
            live_metrics.get("trend_1h") == "up"
            and live_metrics.get("closed_15m_lower_highs") is not True
            and fnum(live_metrics.get("live_change_1h"), 999.0)
            <= -max(1.5, max(0.0, change_1h) + 0.5)
        ):
            return "老币反弹1h趋势仍上行，已收盘15m未形成连续更低高点"
        if change_1h > max_1h and not (self.old_rebound_1h_live_weak(change_1h, live_metrics) or early_uptrend):
            return f"老币反弹1h未转弱 {change_1h:.1f}%/{max_1h:.1f}%{live_note}"
        if short_move >= 0:
            return "老币反弹15m未明确转弱，短暂横盘或微涨不允许开空"
        if live_metrics.get("trend_1h") == "up" and not early_uptrend:
            return "老币反弹1h趋势仍上行，等待转弱"
        previous_low = fnum(live_metrics.get("closed_15m_previous_low"))
        break_min_pct = float(self.config.get("old_rebound_short_15m_break_min_pct", 0.2))
        if previous_low <= 0 or pct(price, previous_low) > -break_min_pct:
            return f"老币反弹15m未确认破位，需跌破前3根已收盘K线低点至少 {break_min_pct:.1f}%"
        if current_price > 0 and current_price >= previous_low:
            return "老币反弹当前价站回破位线，暂停开空"
        if "live_short_move" in live_metrics:
            live_price = price * (1 + fnum(live_metrics["live_short_move"]) / 100)
            if live_price >= previous_low:
                return "老币反弹15m实时反抽站回破位线，暂停开空"
        if volume_ratio < min_volume:
            return f"老币反弹量能不足 {volume_ratio:.1f}x/{min_volume:.1f}x"
        if volume_ratio > max_volume:
            return f"老币反弹量能过热 {volume_ratio:.1f}x/{max_volume:.1f}x"
        return ""

    def old_rebound_short_market_stats_reject_reason(
        self, stats: dict[str, float], early_uptrend: bool = False
    ) -> str:
        if early_uptrend:
            missing = []
            if not stats.get("taker_ratio_available"):
                missing.append("主动买卖比")
            if not stats.get("open_interest_1h_available"):
                missing.append("OI")
            if missing:
                return f"老币反弹提前转弱缺少真实{'、'.join(missing)}数据，暂停开空"
        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)
        oi_1h = fnum(stats.get("open_interest_1h_pct"))
        funding = abs(fnum(stats.get("funding_rate_pct")))
        long_short = fnum(stats.get("long_short_ratio"), 1.0)
        max_taker = float(self.config.get("old_rebound_short_taker_ratio_max", 0.95))
        min_oi = float(self.config.get("old_rebound_short_oi_1h_min_pct", -5.0))
        max_funding = float(self.config.get("old_rebound_short_funding_abs_max_pct", 0.08))
        min_long_short = float(self.config.get("old_rebound_short_long_short_min", 1.2))
        if taker_ratio > max_taker:
            return f"老币反弹主动卖出不足 {taker_ratio:.2f}/{max_taker:.2f}"
        if oi_1h < min_oi:
            return f"老币反弹OI撤退过快 {oi_1h:+.1f}%/{min_oi:+.1f}%"
        if funding > max_funding:
            return f"老币反弹资金费率过热 {funding:.3f}%/{max_funding:.3f}%"
        if long_short < min_long_short:
            return f"老币反弹多头拥挤不足 {long_short:.2f}/{min_long_short:.2f}"
        return ""

    def kline_short_metrics(self, symbol: str, fallback_price: float, change: float, old_rebound: bool = False, pre_start: bool = False) -> dict[str, Any]:
        """按池子读取真实 15m/1h；老币要求至少 30 根已收盘线，预启动只用 15m。"""
        metrics = self.fallback_short_metrics(change)
        metrics["price"] = fallback_price
        if pre_start:
            metrics["pre_start_volume"] = {"valid": False}
        try:
            limit_15m = max(30 if old_rebound else 25 if pre_start else 2, int(self.config.get("kline_15m_limit", 40))) + (1 if old_rebound or pre_start else 0)
            raw_15m = self.fetch_klines_interval(symbol, "15m", limit_15m)
            # 主指标只使用已收盘线；当前半根另存为 live_short_move，不覆盖收盘结论。
            live15 = latest_unclosed_kline(raw_15m)
            klines15 = closed_klines(raw_15m)
            closes15 = [fnum(k[4]) for k in klines15]
            volumes15 = [fnum(k[7]) for k in klines15]
            if pre_start:
                metrics["pre_start_volume"] = self.pre_start_volume_metrics(raw_15m, fallback_price)
            if old_rebound:
                metrics["closed_15m_count"] = len(klines15)
                metrics["trend_15m"] = infer_trend(closes15)
                if len(klines15) >= 4:
                    lows = [fnum(k[3]) for k in klines15[-4:-1]]
                    if all(low > 0 for low in lows):
                        metrics["closed_15m_previous_low"] = min(lows)
                if len(klines15) >= 3:
                    highs = [fnum(k[2]) for k in klines15[-3:]]
                    metrics["closed_15m_lower_highs"] = (
                        all(high > 0 for high in highs) and highs[0] > highs[1] > highs[2]
                    )
            if closes15:
                metrics["price"] = closes15[-1] or metrics["price"] or fallback_price
                metrics["enriched"] = True
            if live15 is not None and closes15:
                live_close = fnum(live15[4])
                if live_close > 0 and closes15[-1] > 0:
                    metrics["live_short_move"] = pct(live_close, closes15[-1])
            if len(closes15) > 1:
                metrics["short_move"] = pct(closes15[-1], closes15[-2])
            if pre_start and len(closes15) >= 5:
                metrics["change_1h"] = pct(closes15[-1], closes15[-5])
                if len(closes15) >= 17:
                    metrics["change_4h"] = pct(closes15[-1], closes15[-17])
            trend15 = infer_trend(closes15)
            if trend15 != "neutral":
                metrics["trend"] = trend15
            if len(volumes15) > 21:
                base = sum(volumes15[-21:-1]) / 20
                metrics["volume_ratio"] = volumes15[-1] / base if base > 0 else metrics["volume_ratio"]
        except Exception as exc:
            if pre_start:
                metrics["pre_start_volume"] = {
                    "valid": False,
                    "invalid_reason": f"预启动15m K线请求失败或解析异常：{type(exc).__name__}",
                }
        if pre_start:
            metrics["price"] = fallback_price
            return metrics
        try:
            limit_1h = max(30 if old_rebound else 5, int(self.config.get("kline_1h_limit", 10))) + (1 if old_rebound else 0)
            klines1h = self.fetch_klines_interval(symbol, "1h", limit_1h)
            live1h = latest_unclosed_kline(klines1h)
            klines1h = closed_klines(klines1h)
            closes1h = [fnum(k[4]) for k in klines1h]
            volumes1h = [fnum(k[7]) for k in klines1h]
            if old_rebound:
                metrics["closed_1h_count"] = len(klines1h)
                metrics["trend_1h"] = infer_trend(closes1h)
            if closes1h:
                metrics["enriched"] = True
            if live1h is not None and closes1h:
                live_close = fnum(live1h[4])
                if live_close > 0 and closes1h[-1] > 0:
                    metrics["live_change_1h"] = pct(live_close, closes1h[-1])
            if len(closes1h) > 1:
                metrics["change_1h"] = pct(closes1h[-1], closes1h[-2])
            if len(closes1h) > 4:
                metrics["change_4h"] = pct(closes1h[-1], closes1h[-5])
            if len(volumes1h) > 2:
                base_count = min(12, len(volumes1h) - 1)
                base = sum(volumes1h[-base_count - 1 : -1]) / base_count
                metrics["volume_1h_ratio"] = volumes1h[-1] / base if base > 0 else 1.0
            trend1h = infer_trend(closes1h)
            if trend1h != "neutral":
                metrics["trend"] = trend1h
        except Exception:
            pass
        return metrics

    def fetch_top_account_ratio_rows(self, symbol: str, limit: int) -> tuple[list[Any], str]:
        label = "5m 大户账户多空比"
        try:
            rows = http_get_json_once(self.config["market_base_url"], "/futures/data/topLongShortAccountRatio",
                                      {"symbol": symbol, "period": "5m", "limit": limit}, timeout=2.5)
        except urllib.error.HTTPError as exc:
            hint = "（请求过于频繁）" if exc.code == 429 else ""
            return [], f"{label}拉取失败：币安返回 HTTP {exc.code}{hint}"
        except (TimeoutError, urllib.error.URLError) as exc:
            cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            reason = "请求超时" if isinstance(cause, TimeoutError) else "网络连接异常"
            return [], f"{label}拉取失败：{reason}"
        except (json.JSONDecodeError, UnicodeError):
            return [], f"{label}数据不可用：接口返回的不是有效 JSON"
        except (RuntimeError, OSError, http.client.HTTPException, ValueError, TypeError, KeyError) as exc:
            return [], f"{label}拉取失败：{type(exc).__name__}"

        if not isinstance(rows, list):
            code = rows.get("code") if isinstance(rows, dict) else None
            if isinstance(code, int) and code < 0:
                return [], f"{label}拉取失败：币安接口错误码 {code}"
            return [], f"{label}数据不可用：返回格式错误，预期为列表"
        if len(rows) != limit:
            actual_count = f"只返回 {len(rows)} 条" if len(rows) < limit else f"返回 {len(rows)} 条"
            return [], f"{label}数据条数不符：{actual_count}，需要 {limit} 条"
        return rows, ""

    def pre_start_top_short_account_check(self, symbol: str) -> tuple[bool, str]:
        label = "预启动 5m 大户空仓账户占比"
        rows, error = self.fetch_top_account_ratio_rows(symbol, 1)
        if error:
            return False, f"预启动：{error}"
        row = rows[0]
        if not isinstance(row, dict):
            return False, f"{label}数据不可用：记录格式错误"
        try:
            stamp = int(str(row["timestamp"]))
            if stamp <= 0:
                raise ValueError("nonpositive timestamp")
        except (KeyError, ValueError):
            return False, f"{label}数据不可用：时间戳字段无效"
        age_ms = int(utc_now().timestamp() * 1000) - stamp
        if age_ms < 0:
            return False, f"{label}数据不可用：时间戳晚于服务器时间"
        if age_ms >= 300_000:
            return False, f"{label}数据已过期：最新一条距今已过去 {age_ms / 1000:g} 秒，须小于 300 秒"
        try:
            ratio = Decimal(str(row["shortAccount"]))
        except (KeyError, InvalidOperation):
            return False, f"{label}数据不可用：shortAccount 字段无效"
        if not ratio.is_finite() or not 0 <= ratio <= 1:
            return False, f"{label}数据不可用：shortAccount 字段无效"
        threshold = Decimal(str(self.config["pre_start_top_short_account_max_pct"]))
        pct = ratio * 100
        if ratio > threshold.scaleb(-2):
            return False, f"{label} {pct.normalize():f}% 超过上限 {threshold.normalize():f}%"
        return True, f"{label} {pct.normalize():f}%，未超过上限 {threshold.normalize():f}%"

    def top_account_ratio_check(
        self, rows: list[Any], threshold: float, share_threshold: float, *, rising: bool,
        long_account_rise_threshold: float | None = None,
    ) -> tuple[bool, str, float]:
        label = "5m 大户账户多空比"
        series = []
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                return False, f"{label}数据不可用：返回的第 {index} 条记录格式错误", 0.0
            try:
                stamp = int(row["timestamp"])
                if stamp <= 0:
                    raise ValueError("nonpositive timestamp")
            except (KeyError, TypeError, ValueError, OverflowError):
                return False, f"{label}数据不可用：返回的第 {index} 条时间戳字段无效", 0.0
            ratio = fnum(row.get("longShortRatio"), -1)
            if ratio < 0:
                return False, f"{label}数据不可用：返回的第 {index} 条多空比字段无效", 0.0
            series.append((stamp, ratio, row))
        if len({stamp for stamp, _, _ in series}) != len(series):
            return False, f"{label}数据不可用：时间戳重复", 0.0
        series.sort(key=lambda item: item[0])
        latest_stamp, latest, latest_row = series[-1]
        age_ms = int(utc_now().timestamp() * 1000) - latest_stamp
        if age_ms < 0:
            return False, f"{label}数据不可用：最新时间戳晚于服务器时间 {abs(age_ms) / 1000:g} 秒", 0.0
        if age_ms >= 300_000:
            return False, f"{label}数据已过期：最新一条距今已过去 {age_ms / 1000:g} 秒，须小于 300 秒", 0.0

        change_label = "涨幅" if rising else "降幅"
        history_count = len(series) - 1
        historical = (value for _, value, _ in series[:-1] if value > 0)
        # For a fixed latest ratio, the lowest positive baseline maximizes the rise;
        # the highest maximizes the drop.
        select_baseline = min if rising else max
        baseline = Decimal(str(select_baseline(historical, default=0)))
        if baseline <= 0:
            ratio_passed = False
            ratio_detail = f"{label}拉取成功，但前 {history_count} 条没有正数基准，无法计算{change_label}"
        else:
            change = Decimal(str(latest)) - baseline
            change_times_100 = (change if rising else -change) * 100
            change_pct = change_times_100 / baseline
            required = baseline * Decimal(str(threshold))
            if rising:
                ratio_passed = change_times_100 > 0 and change_times_100 >= required
            else:
                ratio_passed = change_times_100 > required
            outcome = f"拉取成功，{change_label}达标" if ratio_passed else f"拉取成功，但多空比{change_label}不足"
            extreme = "最低" if rising else "最高"
            ratio_detail = (f"{label}{outcome}：前 {history_count} 条{extreme} {baseline:g} → 最新 {latest:g}，"
                            f"{change_label} {change_pct:.2f}%，需 {'≥' if rising else '>'} {threshold:g}%")

        if rising and long_account_rise_threshold is not None:
            if not ratio_passed:
                previous_row = series[-2][2]
                account_label = "最新多仓账户占比较上一根"
                try:
                    previous_share = Decimal(str(previous_row["longAccount"]))
                    latest_share = Decimal(str(latest_row["longAccount"]))
                except (KeyError, DecimalException):
                    previous_share = latest_share = Decimal("NaN")
                if (not previous_share.is_finite() or not latest_share.is_finite()
                        or not 0 <= previous_share <= 1 or not 0 <= latest_share <= 1):
                    return (False,
                            f"{ratio_detail}；另一个入场条件：{account_label}涨幅数据无效，无法判断",
                            latest)
                if previous_share <= 0:
                    return (False,
                            f"{ratio_detail}；另一个入场条件：{account_label}上一根为 0，无法计算涨幅",
                            latest)
                account_rise = (latest_share - previous_share) * 100 / previous_share
                account_passed = (account_rise > 0
                                  and account_rise >= Decimal(str(long_account_rise_threshold)))
                account_result = "达标" if account_passed else "未达标"
                account_detail = (
                    f"{account_label}上涨 {account_rise:.2f}%，"
                    f"门槛 ≥ {long_account_rise_threshold:g}%，{account_result}"
                )
                if not account_passed:
                    return False, f"{ratio_detail}；二选一条件：{account_detail}，两项均未达标", latest
                ratio_passed = True
                ratio_detail = f"{ratio_detail}；二选一条件：{account_detail}"
            else:
                ratio_detail = f"{ratio_detail}；二选一条件：多空比涨幅已达标"

        if not ratio_passed:
            return False, ratio_detail, latest

        share_field, share_label = (
            ("longAccount", "大户多仓账户占比") if rising else ("shortAccount", "大户空仓账户占比")
        )
        try:
            share = Decimal(str(latest_row[share_field]))
        except (KeyError, InvalidOperation):
            share = Decimal("NaN")
        if not share.is_finite() or not 0 <= share <= 1:
            return False, f"{ratio_detail}；第二关：{share_label}不可用，最新一条 {share_field} 缺失或无效", latest
        share_pct = share * 100
        share_passed = share_pct > Decimal(str(share_threshold))
        share_result = "达标" if share_passed else "未达标"
        return (share_passed,
                f"{ratio_detail}；第二关：{share_label} {share_pct.normalize():f}%，需 > {share_threshold:g}%，{share_result}",
                latest)

    def fetch_top_account_funding_rate(self, symbol: str) -> tuple[float | None, str]:
        try:
            premium = http_get_json_once(
                self.config["market_base_url"], "/fapi/v1/premiumIndex", {"symbol": symbol}, timeout=2.5,
            )
        except urllib.error.HTTPError as exc:
            return None, f"资金费率拉取失败：币安返回 HTTP {exc.code}"
        except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
            return None, f"资金费率拉取失败：{type(exc).__name__}"
        if isinstance(premium, dict):
            try:
                rate_pct = float(Decimal(str(premium.get("lastFundingRate"))) * 100)
                if math.isfinite(rate_pct):
                    return rate_pct, ""
            except (DecimalException, OverflowError, ValueError):
                pass
        return None, "资金费率数据不可用：lastFundingRate 缺失或无效"

    def build_top_account_signals(
        self, tickers: list[dict[str, Any]], open_sides: set[tuple[str, str]] | None, mode: str,
        request_cache: dict[tuple[str, int], tuple[list[Any], str]] | None = None,
        *, unscanned: dict[str, list[dict[str, Any]]] | None = None,
        funding_cache: dict[str, tuple[float | None, str]] | None = None,
    ) -> list[Signal]:
        if not self.config[f"{mode}_enabled"]:
            return []
        signal_side, threshold_field = TOP_ACCOUNT_MODES[mode]
        rising = signal_side == "SHORT"
        low = self.config[f"{mode}_min_24h_pct"]
        high = self.config[f"{mode}_max_24h_pct"]
        volume_floor = self.config[f"{mode}_min_quote_volume_usdt"]
        volume_ceiling = self.config[f"{mode}_max_quote_volume_usdt"]
        threshold = self.config[f"{mode}_{threshold_field}"]
        share_threshold = self.config[f"{mode}_min_side_account_pct"]
        max_funding = self.config[f"{mode}_funding_abs_max_pct"]
        ratio_limit = self.config[f"{mode}_ratio_limit"]
        long_account_rise_threshold = (
            self.config["top_account_short_min_long_account_rise_pct"] if rising else None
        )
        order_side = self.execution_side(signal_side, mode)
        blocked = set(normalize_symbol_list(self.config.get("blocked_symbols", []),
                                            str(self.config.get("quote_asset", "USDT"))))
        occupied = self.occupied_entry_sides(open_sides)
        cooling = self.cooldown_sides_by_symbol()
        candidates = [
            item for item in tickers
            if (symbol := item.get("symbol")) in self.crypto_symbols
            and item.get("_crypto_candidate_allowed") is not False
            and symbol not in blocked and (symbol, order_side) not in occupied
            and order_side not in cooling.get(symbol, ())
            and fnum(item.get("lastPrice")) > 0
            and low <= fnum(item.get("priceChangePercent"), float("nan")) <= high
            and (quote_volume := fnum(item.get("quoteVolume"), -1)) >= volume_floor
            and (volume_ceiling == 0 or quote_volume <= volume_ceiling)
        ]
        if not candidates:
            return []
        candidates.sort(key=lambda item: (-fnum(item["quoteVolume"]), item["symbol"]))
        limit = max(0, int(self.config.get("max_candidates_per_scan", 18)))
        start = max(0, int(self.state.get("scan_count", 0)) - 1) * limit % len(candidates) if len(candidates) > limit else 0
        rotated = candidates[start:] + candidates[:start]
        if unscanned is not None:
            detail = "已符合 24h 涨幅和成交额筛选，等待轮到该策略检查多空比、账户占比与资金费率"
            for item in rotated[limit:]:
                unscanned.setdefault(item["symbol"], []).append({
                    "symbol": item["symbol"], "signal_mode": mode, "side": signal_side,
                    "price": fnum(item["lastPrice"]), "change_24h_pct": fnum(item["priceChangePercent"]),
                    "scan_deferred": True, "analyzer_direction": "尚未检查",
                    "reject_reason": "符合筛选，本轮未扫描", "analyzer_reason": detail,
                    "decision_steps": [detail],
                })
        if request_cache is None:
            request_cache = {}
        if funding_cache is None:
            funding_cache = {}
        signals = []
        for item in rotated[:limit]:
            symbol = item["symbol"]
            cache_key = (symbol, ratio_limit)
            if cache_key not in request_cache:
                request_cache[cache_key] = self.fetch_top_account_ratio_rows(symbol, ratio_limit)
            rows, error = request_cache[cache_key]
            passed, detail, latest_ratio = ((False, error, 0.0) if error else
                                            self.top_account_ratio_check(
                                                rows, threshold, share_threshold, rising=rising,
                                                long_account_rise_threshold=long_account_rise_threshold,
                                            ))
            funding = None
            if passed:
                if symbol not in funding_cache:
                    funding_cache[symbol] = self.fetch_top_account_funding_rate(symbol)
                funding, funding_error = funding_cache[symbol]
                if funding is None:
                    passed = False
                    detail += f"；第三关：{funding_error}"
                else:
                    passed = abs(funding) <= max_funding
                    result = "达标" if passed else "超出上限"
                    detail += f"；第三关：资金费率 {funding:+}%，绝对值上限 {max_funding}%，{result}"
            reject = "" if passed else detail
            direction = "妖币三项条件达标" if passed else "妖币信号未通过"
            reason = self.decision_summary(reject)
            signals.append(Signal(
                symbol=symbol, side=signal_side, score=0, price=fnum(item["lastPrice"]),
                quote_volume=fnum(item["quoteVolume"]), change_24h_pct=fnum(item["priceChangePercent"]),
                change_4h_pct=0, change_1h_pct=0, short_move_pct=0, volume_ratio=0,
                open_interest_usdt=0, open_interest_24h_pct=0, open_interest_4h_pct=0,
                open_interest_1h_pct=0, funding_rate_pct=funding,
                long_short_ratio=latest_ratio,
                volume_4h_ratio=0, taker_long_short_ratio=0, oi_volume_ratio=0,
                signal_mode=mode, signal_heat_level="normal", market_regime_score=0,
                market_regime_label="", market_regime_reason="", risk_level="注意",
                analyzer_direction=direction, analyzer_confidence_pct=0,
                analyzer_reason=detail, trigger_reason=direction if passed else "",
                reject_reason=reject, decision_summary=reason, decision_steps=[detail, f"最终结论：{reason}"],
                priority="中", signal_model=f"{mode}_v1",
            ))
        return signals

    def build_tradfi_candidate_pool(
        self, tickers: list[dict[str, Any]], open_sides: set[tuple[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Discover stock TradFi contracts; commodities never enter this pool."""
        if not self.config.get("tradfi_enabled", False):
            return []
        try:
            symbols = self.get_market_exchange_symbols()
        except Exception:
            return []
        priority = str(self.config.get("tradfi_priority", "SHORT"))
        modes = [priority, "LONG" if priority == "SHORT" else "SHORT"]
        modes = [side for side in modes if self.config.get(f"tradfi_{side.lower()}_enabled", True)]
        if not modes:
            return []
        cooldown_sides = self.cooldown_sides_by_symbol()
        occupied = self.occupied_entry_sides(open_sides)
        def available_modes(symbol: str) -> list[str]:
            return [side for side in modes
                    if (symbol, side) not in occupied and side not in cooldown_sides.get(symbol, ())]

        blocked = set(self.config.get("blocked_symbols", []))
        candidates = [item for item in tickers
                      if tradfi_strategy.is_equity_contract(symbols.get(item.get("symbol"), {}))
                      and item.get("symbol") not in blocked
                      and available_modes(str(item.get("symbol", "")))
                      and fnum(item.get("lastPrice")) > 0
                      and fnum(item.get("quoteVolume")) >= float(self.config.get("tradfi_min_quote_volume_usdt", 1_000_000))
                      and item.get("priceChangePercent") is not None
                      and fnum(item.get("priceChangePercent"), float("-inf")) >= float(self.config.get("tradfi_min_24h_change_pct", -10.0))]
        candidates.sort(key=lambda item: (-fnum(item.get("quoteVolume")), str(item.get("symbol"))))
        return [{"item": item, "modes": available_modes(str(item.get("symbol", "")))}
                for item in candidates[:int(self.config.get("tradfi_max_candidates", 5))]]

    def build_tradfi_signals(self, tickers: list[dict[str, Any]], open_sides: set[tuple[str, str]]) -> list[Signal]:
        candidates = self.build_tradfi_candidate_pool(tickers, open_sides)
        now = utc_now()
        signals: list[Signal] = []
        for candidate in candidates:
            item = candidate["item"]
            symbol = str(item["symbol"])
            price = fnum(item.get("lastPrice"))
            modes = candidate["modes"]
            change_4h = 0.0
            if not modes:
                continue
            try:
                klines = self.fetch_klines_interval(symbol, "15m", 120)
                change_4h_value = tradfi_strategy.four_hour_change_pct(klines, now)
                if change_4h_value is None or change_4h_value > float(self.config.get("tradfi_max_4h_change_pct", 10.0)):
                    continue
                change_4h = change_4h_value
                attempts = []
                for side in modes:
                    result = tradfi_strategy.evaluate(
                        klines, side, price, now,
                        float(self.config.get("tradfi_min_15m_quote_volume_usdt", 50_000)),
                    )
                    attempts.append((side, result))
                    if result["passed"]:
                        break
            except Exception as exc:
                attempts = [(modes[0], {"passed": False, "score": 0, "reason": f"15m K线不可用：{type(exc).__name__}"})]
            side, result = attempts[-1]
            passed = bool(result["passed"])
            reject = "" if passed else "；".join(f"{s}：{r['reason']}" for s, r in attempts)
            if passed and not self.config.get("tradfi_auto_trade_enabled", False):
                reject = "股票TradFi观察模式：信号达标，不自动开仓"
            decision_steps = [f"股票TradFi：{symbol}，优先{modes[0]}，实际{side}",
                              *[f"{s}：{r['reason']}" for s, r in attempts],
                              f"结论：{reject or '通过候选筛选，待开仓前复核'}"]
            signals.append(Signal(
                symbol=symbol, side=side, score=fnum(result["score"]), price=price,
                quote_volume=fnum(item.get("quoteVolume")), change_24h_pct=fnum(item.get("priceChangePercent")),
                change_4h_pct=change_4h, change_1h_pct=0, short_move_pct=0,
                volume_ratio=fnum(result.get("volume_ratio"), 1.0), open_interest_usdt=0,
                open_interest_24h_pct=0, open_interest_4h_pct=0, open_interest_1h_pct=0,
                funding_rate_pct=0, long_short_ratio=0, volume_4h_ratio=0,
                taker_long_short_ratio=0, oi_volume_ratio=0,
                signal_mode="tradfi_us_equity", signal_heat_level="normal",
                market_regime_score=0, market_regime_label="独立股票模型", market_regime_reason="不使用加密市场环境分",
                risk_level="注意", analyzer_direction="股票结构确认",
                analyzer_confidence_pct=fnum(result["score"]) * 10,
                analyzer_reason=str(result["reason"]), trigger_reason=str(result["reason"]),
                reject_reason=reject, decision_summary=self.decision_summary(reject),
                decision_steps=decision_steps, priority="中",
                signal_model="tradfi_us_v1",
            ))
        return signals

    def is_old_rebound_whitelisted(self, symbol: str) -> bool:
        return (bool(self.config.get("old_rebound_whitelist_enabled", False))
                and symbol in self.config.get("old_rebound_whitelist_symbols", []))

    def update_old_rebound_whitelist(self, action: str, symbol: str) -> None:
        quote = str(self.config.get("quote_asset", "USDT"))
        normalized = normalize_symbol_list(symbol, quote)
        if action not in {"add", "remove"} or len(normalized) != 1:
            raise ValueError("白名单操作或币种无效")
        target = normalized[0]
        if not all(char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" for char in target):
            raise ValueError("白名单币种只能包含英文字母和数字")
        with self.lock:
            symbols = list(self.config.get("old_rebound_whitelist_symbols", []))
            suppressed = set(self.state.get("old_rebound_whitelist_suppressed", []))
            if action == "add":
                if target not in symbols:
                    symbols.append(target)
                suppressed.discard(target)
            else:
                symbols = [item for item in symbols if item != target]
                suppressed.add(target)
            self.config["old_rebound_whitelist_symbols"] = symbols
            self.state["old_rebound_whitelist_suppressed"] = sorted(suppressed)
            save_json(self.config_path, self.config)
            self.persist()

    def refresh_old_rebound_whitelist(
        self, tickers: list[dict[str, Any]], cooldown_sides: dict[str, set[str]] | None = None
    ) -> None:
        if (not self.config.get("old_rebound_whitelist_enabled", False)
                or not self.config.get("old_rebound_short_enabled", False)):
            return
        cooldown_sides = cooldown_sides if cooldown_sides is not None else self.cooldown_sides_by_symbol()
        with self.lock:
            symbols = list(self.config.get("old_rebound_whitelist_symbols", []))
            suppressed = set(self.state.get("old_rebound_whitelist_suppressed", []))
            blocked = set(normalize_symbol_list(self.config.get("blocked_symbols", []),
                                                str(self.config.get("quote_asset", "USDT"))))
            minimum_volume = float(self.config.get("shared_pool_min_quote_volume_usdt", 5_000_000))
            threshold = float(self.config.get("old_rebound_whitelist_min_24h_change_pct", 50.0))
            original_symbols = list(symbols)
            original_suppressed = set(suppressed)
            for item in tickers:
                symbol = str(item.get("symbol", "")).upper()
                change = fnum(item.get("priceChangePercent"), float("nan"))
                if not symbol or not math.isfinite(change):
                    continue
                if change < threshold:
                    suppressed.discard(symbol)
                    continue
                if (change <= threshold or symbol in symbols or symbol in suppressed
                        or item.get("_crypto_candidate_allowed") is False or symbol in blocked
                        or self.execution_side("SHORT", "old_rebound_short") in cooldown_sides.get(symbol, set())
                        or fnum(item.get("quoteVolume")) < minimum_volume):
                    continue
                symbols.append(symbol)
            if symbols != original_symbols:
                self.config["old_rebound_whitelist_symbols"] = symbols
                save_json(self.config_path, self.config)
            if suppressed != original_suppressed:
                self.state["old_rebound_whitelist_suppressed"] = sorted(suppressed)
                self.persist()

    def build_candidate_pool(
        self, tickers: list[dict[str, Any]], open_sides: set[tuple[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """用 24h 滚动行情粗筛三类池，先排除禁开、冷却和非加密合约。"""
        occupied = self.occupied_entry_sides(open_sides)
        cooldown_sides = self.cooldown_sides_by_symbol()
        self.refresh_old_rebound_whitelist(tickers, cooldown_sides)
        watchlist = {str(item).upper() for item in self.config.get("manual_watchlist", [])}
        blocked = set(normalize_symbol_list(self.config.get("blocked_symbols", []), str(self.config.get("quote_asset", "USDT"))))
        min_volume = float(self.config.get("min_quote_volume_usdt", 0))
        min_abs_change = float(self.config.get("min_abs_24h_change_pct", 0))
        strong_long_min_change = float(self.config.get("strong_long_24h_min_change_pct", 0))
        strong_long_enabled = bool(self.config.get("strong_long_enabled", True))
        strong_short_enabled = bool(self.config.get("strong_short_enabled", True))
        max_candidates = int(self.config.get("max_candidates_per_scan", 18))
        shared_limit = int(self.config.get("shared_pool_max_candidates", 8))
        def change_allowed(change: float) -> bool:
            if change > 0:
                return strong_long_enabled and change >= max(min_abs_change, strong_long_min_change)
            return strong_short_enabled and abs(change) >= min_abs_change

        def is_blocked_candidate(item: dict[str, Any]) -> bool:
            return str(item.get("symbol", "")).upper() in blocked

        def is_non_crypto_candidate(item: dict[str, Any]) -> bool:
            return item.get("_crypto_candidate_allowed") is False

        def is_cooldown_candidate(item: dict[str, Any]) -> bool:
            symbol = str(item.get("symbol", "")).upper()
            return cooldown_sides.get(symbol, set()) == {"LONG", "SHORT"}

        # 两个方向策略共用候选名单；每个币只占一个候选名额。
        pool: dict[str, dict[str, Any]] = {}
        modes = []
        if self.config.get("old_rebound_short_enabled", False):
            modes.append("old_rebound_short")
        if self.config.get("pre_start_long_enabled", False):
            modes.append("pre_start_long")
        if modes and shared_limit > 0:
            priority = str(self.config.get("shared_pool_priority", "old_rebound_short"))
            modes.sort(key=lambda mode: mode != priority)
            min_change = float(self.config.get("shared_pool_24h_min_pct", 1.0))
            max_change = float(self.config.get("shared_pool_24h_max_pct", 100.0))
            min_shared_volume = float(self.config.get("shared_pool_min_quote_volume_usdt", 5_000_000))
            shared = []
            for item in tickers:
                if (is_non_crypto_candidate(item) or is_blocked_candidate(item)
                        or is_cooldown_candidate(item) or fnum(item.get("quoteVolume")) < min_shared_volume):
                    continue
                change = fnum(item.get("priceChangePercent"), float("nan"))
                if not math.isfinite(change):
                    continue
                in_range = min_change <= change <= max_change
                symbol = str(item.get("symbol", ""))
                item_modes = [mode for mode in modes
                              if self.execution_side("SHORT" if mode == "old_rebound_short" else "LONG", mode)
                              not in cooldown_sides.get(symbol, set())
                              and not any((symbol, side) in occupied for side in
                                          self.signal_entry_sides("SHORT" if mode == "old_rebound_short" else "LONG", mode))
                              and (in_range or (mode == "old_rebound_short" and self.is_old_rebound_whitelisted(symbol)))]
                if not item_modes:
                    continue
                if (item_modes == ["pre_start_long"]
                        and not self.config.get("pre_start_volume_auto_trade_enabled", False)
                        and (str(item.get("symbol", "")) in watchlist or (
                            fnum(item.get("quoteVolume")) >= min_volume and change_allowed(change)
                        ))):
                    continue
                shared.append((item, item_modes))
            shared.sort(key=lambda row: (fnum(row[0].get("quoteVolume")), str(row[0].get("symbol", ""))))
            if shared:
                start = int(self.state.get("scan_count", 0)) * shared_limit % len(shared)
                for item, item_modes in (shared[start:] + shared[:start])[:shared_limit]:
                    pool[str(item.get("symbol", ""))] = {
                        "item": item, "signal_mode": item_modes[0], "signal_modes": item_modes,
                        "mode_reason": "老币反弹衰竭做空池" if item_modes[0] == "old_rebound_short" else "持续放量启动做多观察池",
                    }

        strong = []
        for item in tickers:
            symbol = str(item.get("symbol", ""))
            if symbol in pool or is_non_crypto_candidate(item) or is_blocked_candidate(item) or is_cooldown_candidate(item):
                continue
            change = fnum(item.get("priceChangePercent"))
            volume = fnum(item.get("quoteVolume"))
            candidate_side = "LONG" if change >= 0 else "SHORT"
            if candidate_side in cooldown_sides.get(symbol, set()):
                continue
            if not any(enabled and (symbol, side) not in occupied and side not in cooldown_sides.get(symbol, ())
                       for side, enabled in (("LONG", strong_long_enabled), ("SHORT", strong_short_enabled))):
                continue
            watchlist_side_enabled = strong_long_enabled if change >= 0 else strong_short_enabled
            if (symbol in watchlist and watchlist_side_enabled) or (volume >= min_volume and change_allowed(change)):
                strong.append(item)
        strong.sort(key=lambda x: (-abs(fnum(x.get("priceChangePercent"))), -fnum(x.get("quoteVolume"))))
        for item in strong[:max_candidates]:
            pool[str(item.get("symbol", ""))] = {"item": item, "signal_mode": "strong_momentum", "mode_reason": "24h强波动池"}

        candidates = list(pool.values())
        candidates.sort(
            key=lambda row: (
                0 if row.get("signal_mode") == "pre_start_long" else 1 if row.get("signal_mode") == "old_rebound_short" else 2,
                -fnum(row["item"].get("quoteVolume")),
                -abs(fnum(row["item"].get("priceChangePercent"))),
            )
        )
        return candidates[: max_candidates + (shared_limit if modes else 0)]

    def build_signals(
        self,
        tickers: list[dict[str, Any]],
        open_sides: set[tuple[str, str]],
        _candidate_override: dict[str, Any] | None = None,
        _market_regimes: tuple[dict[str, Any], dict[str, Any]] | None = None,
    ) -> list[Signal]:
        """共享候选按优先级逐策略验证；强波动池仍先粗分后补 K 线。"""
        signals: list[Signal] = []
        if _market_regimes is None:
            crypto_tickers = [item for item in tickers if item.get("_crypto_candidate_allowed") is not False]
            long_regime = self.market_regime_score("LONG", crypto_tickers)
            short_regime = self.market_regime_score("SHORT", crypto_tickers)
        else:
            long_regime, short_regime = _market_regimes
        candidates = [_candidate_override] if _candidate_override is not None else self.build_candidate_pool(tickers, open_sides)
        occupied = self.occupied_entry_sides(open_sides)
        enrich_limit = int(self.config.get("max_kline_enriched_candidates", 8))
        if enrich_limit <= 0:
            enrich_limit = min(len(candidates), 8)
        enriched_count = 0
        for index, candidate in enumerate(candidates):
            modes = candidate.get("signal_modes", [])
            if len(modes) > 1:
                attempts: list[Signal] = []
                for mode in modes:
                    mode_candidate = {
                        **candidate, "signal_mode": mode,
                        "mode_reason": "老币反弹衰竭做空池" if mode == "old_rebound_short" else "持续放量启动做多观察池",
                    }
                    mode_candidate.pop("signal_modes", None)
                    result = self.build_signals(
                        tickers, open_sides, mode_candidate, (long_regime, short_regime)
                    )[0]
                    attempts.append(result)
                    if not result.reject_reason:
                        break
                selected = attempts[-1]
                if len(attempts) > 1:
                    first = attempts[0]
                    selected.decision_steps.insert(
                        0, f"优先验证{self.signal_mode_label(first.signal_mode)}未通过：{first.reject_reason}；继续验证{self.signal_mode_label(selected.signal_mode)}"
                    )
                    if selected.reject_reason:
                        selected.reject_reason = (
                            f"{self.signal_mode_label(first.signal_mode)}：{first.reject_reason}；"
                            f"{self.signal_mode_label(selected.signal_mode)}：{selected.reject_reason}"
                        )
                        selected.decision_summary = self.decision_summary(selected.reject_reason)
                signals.append(selected)
                enriched_count += len(attempts)
                continue
            item = candidate["item"]
            signal_mode = str(candidate.get("signal_mode", "strong_momentum"))
            is_pre_start_long = signal_mode == "pre_start_long"
            is_old_rebound_short = signal_mode == "old_rebound_short"
            mode_reason = str(candidate.get("mode_reason", self.signal_mode_label(signal_mode)))
            symbol = item["symbol"]
            price = fnum(item.get("lastPrice"))
            change = fnum(item.get("priceChangePercent"))
            volume = fnum(item.get("quoteVolume"))
            metrics = candidate.get("metrics") or self.fallback_short_metrics(change)
            price = fnum(metrics.get("price")) or price
            short_move = fnum(metrics.get("short_move"))
            change_1h = fnum(metrics.get("change_1h"))
            change_4h = fnum(metrics.get("change_4h"))
            volume_ratio = fnum(metrics.get("volume_ratio"), 1.0)
            volume_1h_ratio = fnum(metrics.get("volume_1h_ratio"), 1.0)
            trend = str(metrics.get("trend", "neutral"))
            cooling_sides = self.cooldown_sides_by_symbol().get(symbol, set())
            long_available = (self.config.get("strong_long_enabled", True)
                              and "LONG" not in cooling_sides and (symbol, "LONG") not in occupied)
            short_available = (self.config.get("strong_short_enabled", True)
                               and "SHORT" not in cooling_sides and (symbol, "SHORT") not in occupied)

            long_score, long_reason = self.score_side("LONG", change, short_move, volume_ratio, trend)
            short_score, short_reason = self.score_side("SHORT", change, short_move, volume_ratio, trend)
            if is_pre_start_long:
                side, score, reason = "LONG", long_score, long_reason
            elif is_old_rebound_short:
                side, score, reason = "SHORT", short_score, short_reason
            elif long_available and (not short_available or long_score >= short_score):
                side, score, reason = "LONG", long_score, long_reason
            elif short_available or short_score >= long_score:
                side, score, reason = "SHORT", short_score, short_reason
            else:
                side, score, reason = "LONG", long_score, long_reason

            score_threshold = self.score_threshold_for_mode(signal_mode)
            reject = ""
            if any((symbol, direction) in occupied for direction in self.signal_entry_sides(side, signal_mode)):
                reject = "同方向已有持仓或挂单"
            elif self.blocked_symbol_reject_reason(symbol):
                reject = self.blocked_symbol_reject_reason(symbol)
            elif self.execution_side(side, signal_mode) in cooling_sides:
                reject = self.stop_loss_cooldown_reason(symbol, self.execution_side(side, signal_mode))
            elif score < score_threshold and not (is_pre_start_long or is_old_rebound_short):
                reject = f"分数 {score:.1f} 低于阈值 {score_threshold:.1f}"
            elif side == "LONG" and trend == "down" and not is_pre_start_long:
                reject = "短线趋势反向"
            elif side == "SHORT" and trend == "up" and not is_old_rebound_short:
                reject = "短线趋势反向"
            else:
                reject = self.strategy_direction_reject_reason(signal_mode, side)

            if not reject and (enriched_count < enrich_limit or is_pre_start_long or is_old_rebound_short):
                if is_old_rebound_short:
                    metrics = self.kline_short_metrics(symbol, price, change, old_rebound=True)
                elif is_pre_start_long:
                    metrics = self.kline_short_metrics(symbol, price, change, pre_start=True)
                else:
                    metrics = self.kline_short_metrics(symbol, price, change)
                enriched_count += 1
                price = fnum(metrics.get("price")) or price
                short_move = fnum(metrics.get("short_move"))
                change_1h = fnum(metrics.get("change_1h"))
                change_4h = fnum(metrics.get("change_4h"))
                volume_ratio = fnum(metrics.get("volume_ratio"), 1.0)
                volume_1h_ratio = fnum(metrics.get("volume_1h_ratio"), 1.0)
                trend = str(metrics.get("trend", "neutral"))
                long_score, long_reason = self.score_side("LONG", change, short_move, volume_ratio, trend)
                short_score, short_reason = self.score_side("SHORT", change, short_move, volume_ratio, trend)
                if is_pre_start_long:
                    side, score, reason = "LONG", long_score, long_reason
                elif is_old_rebound_short:
                    side, score, reason = "SHORT", short_score, short_reason
                elif long_available and (not short_available or long_score >= short_score):
                    side, score, reason = "LONG", long_score, long_reason
                elif short_available or short_score >= long_score:
                    side, score, reason = "SHORT", short_score, short_reason
                else:
                    side, score, reason = "LONG", long_score, long_reason
                if self.execution_side(side, signal_mode) in cooling_sides:
                    reject = self.stop_loss_cooldown_reason(symbol, self.execution_side(side, signal_mode))
                elif score < score_threshold and not (is_pre_start_long or is_old_rebound_short):
                    reject = f"分数 {score:.1f} 低于阈值 {score_threshold:.1f}"
                elif side == "LONG" and trend == "down" and not is_pre_start_long:
                    reject = "短线趋势反向"
                elif side == "SHORT" and trend == "up" and not is_old_rebound_short:
                    reject = "短线趋势反向"
                else:
                    reject = self.strategy_direction_reject_reason(signal_mode, side)
                if not reject and is_pre_start_long:
                    pre_start_metrics = metrics.get("pre_start_volume", {})
                    reject = self.pre_start_volume_reject_reason(pre_start_metrics)
                    if not reject:
                        reason = "已收盘15m持续放量、价格推进且主动买入占优"
                        volume_ratio = fnum(pre_start_metrics.get("volume_ratio"), volume_ratio)
                        market_reason = f"15m量能 {volume_ratio:.1f}x，后两根/前两根 {fnum(pre_start_metrics.get('volume_growth')):.1f}x，主动买入 {fnum(pre_start_metrics.get('taker_ratio')):.2f}"
                        mode_reason = f"{mode_reason}；{market_reason}"
                if not reject and is_old_rebound_short:
                    reject = self.old_rebound_short_kline_reject_reason(
                        symbol, short_move, change_1h, volume_ratio, trend, metrics,
                        high_24h=fnum(item.get("highPrice")), low_24h=fnum(item.get("lowPrice")),
                        current_price=fnum(item.get("lastPrice")),
                    )
            priority = "高" if score >= 6 else "中" if score >= 4.5 else "低"
            # 资金面先放占位估算值；后续接口能取到真实数据时再替换。
            market_stats = {
                "open_interest_usdt": volume * 0.22,
                "open_interest_24h_pct": change * 0.55,
                "open_interest_4h_pct": change_4h * 0.75,
                "open_interest_1h_pct": change_1h * 0.75,
                "funding_rate_pct": 0.0,
                "long_short_ratio": 1.0,
                "volume_4h_ratio": max(0.1, min(20.0, volume_ratio * 3.2)),
                "volume_1h_ratio": volume_1h_ratio,
                "taker_long_short_ratio": 1.0,
                "oi_volume_ratio": 0.22,
            }
            market_regime = long_regime if side == "LONG" else short_regime
            heat_level = "normal"
            if not reject:
                try:
                    if index >= 6 and not (is_pre_start_long or is_old_rebound_short):
                        raise RuntimeError("skip slow derivatives enrichment")
                    market_stats = self.fetch_signal_market_stats(symbol, item)
                    market_stats["volume_1h_ratio"] = volume_1h_ratio
                except Exception:
                    pass
                if not reject and is_pre_start_long:
                    reject = self.pre_start_market_stats_reject_reason(market_stats)
                if not reject and is_old_rebound_short:
                    reject = self.old_rebound_short_market_stats_reject_reason(
                        market_stats, early_uptrend=metrics.get("trend_1h") == "up"
                    )
                if not reject and side == "LONG" and self.config.get("long_structure_confirmation_enabled", False):
                    long_structure = self.long_structure_confirmation(change_4h, change_1h, short_move, trend, volume_ratio, market_stats)
                    if not long_structure.get("passed"):
                        reject = f"做多结构确认不足 {fnum(long_structure.get('score')):.1f}/{float(self.config.get('long_structure_min_score', 2.5)):.1f}"
                    mode_reason = f"{mode_reason}；做多结构：{long_structure.get('reason', '-')}"
                if not reject and side == "SHORT" and self.config.get("short_structure_confirmation_enabled", True):
                    short_structure = self.short_structure_confirmation(change_4h, change_1h, short_move, trend, volume_ratio, market_stats)
                    if not short_structure.get("passed"):
                        reject = f"做空结构破坏不足 {fnum(short_structure.get('score')):.1f}/{float(self.config.get('short_structure_min_score', 4.0)):.1f}"
                    mode_reason = f"{mode_reason}；做空结构：{short_structure.get('reason', '-')}"
                if not reject and side == "SHORT":
                    high_24h = fnum(item.get("highPrice"))
                    max_drawdown = float(self.config.get("short_max_24h_high_drawdown_pct", 75.0))
                    if high_24h > 0 and max_drawdown > 0:
                        drawdown_from_high = max(0.0, -pct(price, high_24h))
                        if drawdown_from_high >= max_drawdown:
                            reject = f"24h高点回撤 {drawdown_from_high:.1f}% 超过 {max_drawdown:.1f}%，禁止追空"
                if (
                    not reject
                    and self.config.get("market_regime_filter_enabled", True)
                    and fnum(market_regime.get("score")) < float(self.config.get("market_regime_min_score", 4.5))
                ):
                    reject = f"市场环境逆风 {fnum(market_regime.get('score')):.1f}/10"
            analyzer_direction = "未分析"
            analyzer_confidence = 0.0
            analyzer_reason = ""
            market_confirm = {"score": 0.0, "label": "未计算", "reason": ""}
            if not reject:
                if is_pre_start_long:
                    market_confirm = self.pre_start_volume_confirmation_score(metrics["pre_start_volume"])
                elif is_old_rebound_short:
                    market_confirm = self.old_rebound_short_confirmation_score(
                        change,
                        change_1h,
                        short_move,
                        volume_ratio,
                        trend,
                        market_stats,
                        metrics,
                        symbol,
                    )
                else:
                    market_confirm = self.market_confirmation_score(
                        side,
                        signal_mode,
                        change,
                        change_4h,
                        change_1h,
                        short_move,
                        volume_ratio,
                        trend,
                        market_stats,
                    )
                confirm_score = fnum(market_confirm.get("score"))
                confirm_min = self.market_confirm_min_score_for_mode(signal_mode, side)
                analyzer_direction = "持续放量确认" if is_pre_start_long else "市场确认"
                analyzer_confidence = confirm_score * 10
                if is_old_rebound_short:
                    analyzer_direction = "老币反弹确认"
                analyzer_reason = str(market_confirm.get("reason", ""))
                if confirm_score < confirm_min:
                    reject = f"{analyzer_direction}分 {confirm_score:.1f} 低于 {confirm_min:.1f}"
            if is_pre_start_long and not reject:
                if not self.config.get("pre_start_volume_auto_trade_enabled", False):
                    reject = "持续放量观察模式：信号达标，不自动开仓"
            risk_level = self.classify_signal_risk(
                score,
                market_stats["funding_rate_pct"],
                market_stats["open_interest_24h_pct"],
                volume_ratio,
            )
            decision_steps = self.base_decision_steps(
                symbol,
                side,
                score,
                reason,
                trend,
                change,
                volume,
                reject,
            )
            decision_steps.insert(-1, f"候选模式：{self.signal_mode_label(signal_mode)}，{mode_reason}")
            decision_steps.insert(-1, f"市场环境：{market_regime.get('label')} {fnum(market_regime.get('score')):.1f}/10，{market_regime.get('reason') or '-'}")
            decision_steps.insert(
                -1,
                f"市场确认：{market_confirm.get('label')} {fnum(market_confirm.get('score')):.1f}/10，{market_confirm.get('reason') or '-'}",
            )
            signals.append(
                Signal(
                    symbol=symbol,
                    side=side,
                    score=round(score, 2),
                    price=price,
                    quote_volume=volume,
                    change_24h_pct=change,
                    change_4h_pct=change_4h,
                    change_1h_pct=change_1h,
                    short_move_pct=short_move,
                    volume_ratio=volume_ratio,
                    open_interest_usdt=round(market_stats["open_interest_usdt"], 2),
                    open_interest_24h_pct=round(market_stats["open_interest_24h_pct"], 2),
                    open_interest_4h_pct=round(market_stats["open_interest_4h_pct"], 2),
                    open_interest_1h_pct=round(market_stats["open_interest_1h_pct"], 2),
                    funding_rate_pct=round(market_stats["funding_rate_pct"], 4),
                    long_short_ratio=round(market_stats["long_short_ratio"], 3),
                    volume_4h_ratio=round(market_stats["volume_4h_ratio"], 2),
                    taker_long_short_ratio=round(market_stats["taker_long_short_ratio"], 3),
                    oi_volume_ratio=round(market_stats["oi_volume_ratio"], 2),
                    signal_mode=signal_mode,
                    signal_heat_level=heat_level,
                    signal_model="sustained_volume_v1" if is_pre_start_long else "",
                    market_regime_score=fnum(market_regime.get("score")),
                    market_regime_label=str(market_regime.get("label", "")),
                    market_regime_reason=str(market_regime.get("reason", "")),
                    risk_level=risk_level,
                    analyzer_direction=analyzer_direction,
                    analyzer_confidence_pct=round(analyzer_confidence, 1),
                    analyzer_reason=analyzer_reason,
                    trigger_reason=reason,
                    reject_reason=reject,
                    decision_summary=self.decision_summary(reject),
                    decision_steps=decision_steps,
                    priority=priority,
                )
            )
        return signals

    def score_threshold_for_mode(self, signal_mode: str) -> float:
        return float(self.config.get("signal_score_threshold", 4.0))

    def directional_volume_state(
        self,
        side: str,
        change_1h: float,
        short_move: float,
        volume_ratio: float,
        stats: dict[str, float],
    ) -> dict[str, float | bool]:
        """区分顺势放量与反向放量，避免仅凭总成交量奖励错误方向。"""
        is_long = side == "LONG"
        taker_ratio = fnum(stats.get("taker_long_short_ratio"), 1.0)
        taker_aligned = taker_ratio if is_long else (1.0 / taker_ratio if taker_ratio > 0 else 1.0)
        volume_1h_ratio = fnum(stats.get("volume_1h_ratio"), 1.0)
        directional_1h = change_1h if is_long else -change_1h
        directional_short = short_move if is_long else -short_move
        volume_active = volume_ratio >= 1.2
        one_hour_confirmed = volume_1h_ratio >= 0.8
        price_push = directional_short >= 0.4 and directional_1h >= 0.5
        aligned = volume_active and one_hour_confirmed and price_push and taker_aligned >= 1.05
        counter = volume_active and (taker_aligned < 0.92 or directional_short < -0.4 or directional_1h < -0.6)
        return {
            "aligned": aligned,
            "counter": counter,
            "volume_active": volume_active,
            "one_hour_confirmed": one_hour_confirmed,
            "price_push": price_push,
            "taker_aligned": taker_aligned,
            "volume_1h_ratio": volume_1h_ratio,
        }

    def score_side(self, side: str, change: float, short_move: float, volume_ratio: float, trend: str) -> tuple[float, str]:
        """系统分：24h 涨跌、短线涨跌、均线趋势与放量的粗评分。"""
        score = 0.0
        reasons = []
        if volume_ratio >= float(self.config.get("volume_spike_ratio", 1.5)):
            score += 1.3
            reasons.append(f"放量 {volume_ratio:.2f}x")
        if side == "LONG":
            if change >= float(self.config.get("long_24h_change_pct", 7.0)):
                score += 1.8
                reasons.append("24h强势")
            if short_move >= float(self.config.get("short_term_move_pct", 1.2)):
                score += 1.7
                reasons.append("短线突破")
            if trend == "up":
                score += 1.8
                reasons.append("均线向上")
        else:
            if change <= float(self.config.get("short_24h_change_pct", -7.0)):
                score += 1.8
                reasons.append("24h弱势")
            if short_move <= -float(self.config.get("short_term_move_pct", 1.2)):
                score += 1.7
                reasons.append("短线下破")
            if trend == "down":
                score += 1.8
                reasons.append("均线向下")
        if not reasons:
            reasons.append("波动不足")
        return score, " / ".join(reasons)

    def strategy_direction_reject_reason(self, signal_mode: str, side: str) -> str:
        if signal_mode in TOP_ACCOUNT_MODES:
            signal_side, _ = TOP_ACCOUNT_MODES[signal_mode]
            label = self.signal_mode_label(signal_mode)
            if not self.config[f"{signal_mode}_enabled"]:
                return f"{label}策略已关闭"
            if side != signal_side:
                return f"{label}策略只接受原始{self.side_cn(signal_side)}信号"
        if signal_mode == "strong_momentum":
            if side == "LONG" and not self.config.get("strong_long_enabled", True):
                return "强波动池做多已关闭"
            if side == "SHORT" and not self.config.get("strong_short_enabled", True):
                return "强波动池做空已关闭"
        if signal_mode == "pre_start_long" and not self.config.get("pre_start_long_enabled", False):
            return "持续放量做多池已关闭"
        if signal_mode == "old_rebound_short" and not self.config.get("old_rebound_short_enabled", False):
            return "老币反弹做空池已关闭"
        return ""

    def blocked_symbol_reject_reason(self, symbol: str) -> str:
        blocked = set(normalize_symbol_list(self.config.get("blocked_symbols", []), str(self.config.get("quote_asset", "USDT"))))
        if symbol in blocked:
            return "币种在禁止开仓名单中"
        return ""

    def update_signal_decision(self, signal: Signal, summary: str, step: str | None = None) -> None:
        signal.reject_reason = summary
        signal.decision_summary = self.decision_summary(summary)
        if step:
            signal.decision_steps.append(step)
        if not signal.decision_steps or not signal.decision_steps[-1].startswith("最终结论："):
            signal.decision_steps.append(f"最终结论：{signal.decision_summary}")
        else:
            signal.decision_steps[-1] = f"最终结论：{signal.decision_summary}"

    def decision_summary(self, reject: str) -> str:
        return reject or "通过候选筛选，待开仓风控"

    def base_decision_steps(
        self,
        symbol: str,
        side: str,
        score: float,
        reason: str,
        trend: str,
        change: float,
        volume: float,
        reject: str,
    ) -> list[str]:
        steps = [
            f"候选来源：24h涨跌 {change:+.2f}%，成交额 {volume:.0f} U",
            f"系统方向：{self.side_cn(side)}，系统分 {score:.2f}，依据：{reason}",
            f"短线趋势：{trend}",
        ]
        blocked_reason = self.blocked_symbol_reject_reason(symbol)
        if blocked_reason:
            steps.append(f"禁开名单：{blocked_reason}")
        steps.append(f"最终结论：{self.decision_summary(reject)}")
        return steps

    def refresh_positions(self, price_map: dict[str, float]) -> None:
        positions = []
        for pos in self.state.get("positions", []):
            price = price_map.get(pos["symbol"], fnum(pos.get("last_price"), pos["entry_price"]))
            self.update_position_pnl(pos, price)
            roi = fnum(pos.get("roi_pct"))
            if pos.get("signal_mode") in {"pre_start_long", "tradfi_us_equity", *TOP_ACCOUNT_MODES} and pos.get("take_profit_roi_pct") is not None:
                take_roi_pct = fnum(pos["take_profit_roi_pct"])
                stop_roi_pct = fnum(pos.get("stop_loss_roi_pct"), float(self.config.get("stop_loss_roi_pct", 86.0)))
            else:
                take_roi_pct = float(self.config.get("take_profit_roi_pct", 90.0))
                stop_roi_pct = float(self.config.get("stop_loss_roi_pct", 86.0))
            if roi >= take_roi_pct:
                self.close_position(pos, price, "止盈平仓")
                continue
            if roi <= -stop_roi_pct:
                self.close_position(pos, price, "止损平仓")
                continue
            positions.append(pos)
        self.state["positions"] = positions

    def update_position_pnl(self, pos: dict[str, Any], price: float) -> None:
        entry = fnum(pos.get("entry_price"))
        qty = fnum(pos.get("quantity"))
        margin = max(0.01, fnum(pos.get("margin_usdt")))
        pnl = (price - entry) * qty if pos.get("side") == "LONG" else (entry - price) * qty
        pos["last_price"] = price
        pos["unrealized_pnl_usdt"] = pnl
        pos["roi_pct"] = pnl / margin * 100.0
        pos["updated_at"] = iso_now()

    def close_position(self, pos: dict[str, Any], price: float, reason: str) -> None:
        self.update_position_pnl(pos, price)
        pnl = fnum(pos.get("unrealized_pnl_usdt"))
        self.state["realized_pnl_usdt"] = fnum(self.state.get("realized_pnl_usdt")) + pnl
        if "止盈" in reason:
            self.state["take_profit_count"] = int(self.state.get("take_profit_count", 0)) + 1
        elif "止损" in reason:
            self.state["stop_loss_count"] = int(self.state.get("stop_loss_count", 0)) + 1
        row = {
            "id": pos.get("id"),
            "execution_mode": self.exchange_mode(),
            "symbol": pos.get("symbol"),
            "side": pos.get("side"),
            "entry_price": fnum(pos.get("entry_price")),
            "exit_price": price,
            "quantity": fnum(pos.get("quantity")),
            "margin_usdt": fnum(pos.get("margin_usdt")),
            "pnl_usdt": pnl,
            "roi_pct": fnum(pos.get("roi_pct")),
            "opened_at": pos.get("opened_at"),
            "closed_at": iso_now(),
            "close_reason": reason,
            "trigger_reason": pos.get("trigger_reason"),
        }
        self.state.setdefault("trade_history", []).insert(0, row)
        self.state["trade_history"] = self.state["trade_history"][:200]
        self.event("trade", f"{pos['symbol']} {self.side_cn(pos['side'])} {reason}，PnL {pnl:+.2f} U")

    def stop_loss_cooldown_reason(self, symbol: str, side: str | None = None) -> str:
        """按实际持仓方向检查平仓冷静期；无方向的旧记录同时拦截多空。"""
        rows = [row for row in self.active_stop_loss_cooldowns()
                if row["symbol"] == symbol and (side is None or row["side"] in {side, "BOTH"})]
        if not rows:
            return ""
        remaining_min = max(int(row["remaining_minutes"]) for row in rows)
        direction = f"{self.side_cn(side)}" if side in {"LONG", "SHORT"} else ""
        return f"{direction}平仓冷静期剩余 {remaining_min} 分钟"

    def is_cooldown_trade(self, trade: dict[str, Any]) -> bool:
        reason = str(trade.get("close_reason", ""))
        pnl = fnum(trade.get("pnl_usdt"))
        if "止损" in reason or pnl < 0:
            return True
        if not self.config.get("take_profit_cooldown_enabled", True):
            return False
        return "止盈" in reason or pnl > 0

    def latest_stop_loss_trade_by_symbol(self) -> dict[tuple[str, str], dict[str, Any]]:
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for trade in self.state.get("trade_history", []):
            symbol = str(trade.get("symbol", ""))
            if not symbol:
                continue
            if not self.is_cooldown_trade(trade):
                continue
            side = str(trade.get("side", "")).upper()
            if side not in {"LONG", "SHORT"}:
                side = "BOTH"
            closed_ms = parse_time_ms(trade.get("closed_at"))
            if closed_ms <= 0:
                continue
            key = (symbol, side)
            current = latest.get(key)
            if not current or closed_ms > int(current.get("closed_ms", 0)):
                latest[key] = {"trade": trade, "closed_ms": closed_ms}
        return latest

    def active_stop_loss_cooldowns(self) -> list[dict[str, Any]]:
        if not self.config.get("stop_loss_cooldown_enabled", True):
            return []
        cooldown_sec = max(60, int(float(self.config.get("stop_loss_cooldown_minutes", 60)) * 60))
        now_ms = int(time.time() * 1000)
        overrides = self.state.setdefault("stop_loss_cooldown_overrides", {})
        rows: list[dict[str, Any]] = []
        for (symbol, side), item in self.latest_stop_loss_trade_by_symbol().items():
            closed_ms = int(item.get("closed_ms", 0))
            if max(int(fnum(overrides.get(symbol))),
                   int(fnum(overrides.get(f"{symbol}:{side}")))) >= closed_ms:
                continue
            remaining_sec = cooldown_sec - max(0, (now_ms - closed_ms) / 1000)
            if remaining_sec <= 0:
                continue
            trade = item.get("trade") or {}
            rows.append({
                "symbol": symbol,
                "side": side,
                "closed_ms": closed_ms,
                "remaining_minutes": math.ceil(remaining_sec / 60),
                "remaining_seconds": int(max(0, remaining_sec)),
                "closed_at": trade.get("closed_at", ""),
                "close_reason": trade.get("close_reason", ""),
                "pnl_usdt": fnum(trade.get("pnl_usdt")),
                "roi_pct": fnum(trade.get("roi_pct")),
                "trade_id": trade.get("id") or trade.get("entry_order_id") or "",
            })
        rows.sort(key=lambda row: int(row.get("remaining_seconds", 0)), reverse=True)
        return rows

    def cooldown_sides_by_symbol(self) -> dict[str, set[str]]:
        sides: dict[str, set[str]] = {}
        for row in self.active_stop_loss_cooldowns():
            blocked = {"LONG", "SHORT"} if row["side"] == "BOTH" else {row["side"]}
            sides.setdefault(row["symbol"], set()).update(blocked)
        return sides

    def prune_stop_loss_cooldown_overrides(self, state: dict[str, Any] | None = None) -> None:
        target = state if state is not None else self.state
        overrides = target.setdefault("stop_loss_cooldown_overrides", {})
        if not isinstance(overrides, dict):
            target["stop_loss_cooldown_overrides"] = {}
            return
        if len(overrides) > 200:
            items = sorted(overrides.items(), key=lambda item: fnum(item[1]), reverse=True)[:200]
            target["stop_loss_cooldown_overrides"] = dict(items)

    def clear_stop_loss_cooldown(self, symbol: str, side: str | None = None) -> dict[str, Any]:
        normalized = normalize_symbol_list([symbol], str(self.config.get("quote_asset", "USDT")))
        if not normalized:
            return {"ok": False, "error": "币种不能为空", **self.snapshot()}
        if side is not None and side not in {"LONG", "SHORT", "BOTH"}:
            return {"ok": False, "error": "平仓方向无效", **self.snapshot()}
        target_symbol = normalized[0]
        error = ""
        with self.lock:
            active_rows = [row for row in self.active_stop_loss_cooldowns()
                           if row["symbol"] == target_symbol and (side is None or row["side"] == side)]
            if not active_rows:
                error = f"{target_symbol} 当前没有平仓冷静期记录"
            else:
                overrides = self.state.setdefault("stop_loss_cooldown_overrides", {})
                for row in active_rows:
                    overrides[f"{target_symbol}:{row['side']}"] = row["closed_ms"]
                self.event("risk", f"已手动解除 {target_symbol} {side or '全部方向'}平仓冷静期")
                self.persist()
        if error:
            return {"ok": False, "error": error, **self.snapshot()}
        return {"ok": True, **self.snapshot()}

    def tradfi_open_reject_reason(self, signal: Signal, symbol_info: dict[str, Any]) -> str:
        if not (self.config.get("tradfi_enabled", False) and self.config.get("tradfi_auto_trade_enabled", False)):
            return "股票TradFi自动开仓未启用"
        if signal.signal_model != "tradfi_us_v1":
            return "股票TradFi信号版本无效"
        if signal.side not in {"LONG", "SHORT"}:
            return "股票TradFi交易方向无效"
        if not self.config.get(f"tradfi_{signal.side.lower()}_enabled", True):
            return "股票TradFi该方向未启用"
        if not tradfi_strategy.is_equity_contract(symbol_info):
            return "股票TradFi合约类型不符"
        try:
            book = http_get_json(self.config["market_base_url"], "/fapi/v1/depth",
                                 {"symbol": signal.symbol, "limit": 20},
                                 timeout=min(3.0, float(self.config.get("request_timeout_sec", 6))))
            bids, asks = book.get("bids", []), book.get("asks", [])
            bid, ask = fnum(bids[0][0]), fnum(asks[0][0])
            bid_qty, ask_qty = fnum(bids[0][1]), fnum(asks[0][1])
        except Exception:
            return "股票TradFi实时盘口不可用"
        if bid <= 0 or ask <= bid or bid_qty <= 0 or ask_qty <= 0:
            return "股票TradFi买一或卖一报价无效"
        executable = ask if signal.side == "LONG" else bid
        if signal.price <= 0 or abs(executable / signal.price - 1) > 0.004:
            return "股票TradFi实时价格偏离信号"
        return ""

    def coingecko_historical_low(self, symbol_info: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """Read market ATL by contract base symbol; cache successful data for one day."""
        base_asset = str(symbol_info.get("baseAsset") or "").upper()
        if not base_asset or not base_asset.isalnum():
            return None, "合约基础币种无法识别"
        api_key = os.environ.get("COINGECKO_API_KEY", "").strip()
        if not api_key:
            return None, "未配置CoinGecko密钥"
        now = time.time()
        cached = self.coingecko_low_cache.get(base_asset)
        if cached and now < cached["expires_at"]:
            return cached["data"], cached["reason"]
        headers = {"x-cg-demo-api-key": api_key}
        data: dict[str, Any] | None = None
        reason = ""
        try:
            params: dict[str, Any] = {
                "vs_currency": "usd", "order": "market_cap_desc", "per_page": 250,
                "page": 1, "sparkline": "false", "symbols": base_asset.lower(),
                "include_tokens": "top",
            }
            markets = http_get_json_once(
                "https://api.coingecko.com/api/v3", "/coins/markets", params, headers=headers,
            )
            if not isinstance(markets, list):
                reason = "CoinGecko市场数据无效"
            else:
                matches = [coin for coin in markets if isinstance(coin, dict)
                           and str(coin.get("symbol", "")).upper() == base_asset and coin.get("id")]
                if len(matches) != 1:
                    reason = "CoinGecko币种匹配不唯一" if matches else "CoinGecko没有对应币种"
                else:
                    coin = matches[0]
                    low = fnum(coin.get("atl"))
                    if low <= 0 or not math.isfinite(low):
                        reason = "CoinGecko历史低价缺失"
                    else:
                        data = {
                            "price": low,
                            "id": str(coin["id"]),
                            "date": str(coin.get("atl_date") or ""),
                        }
        except Exception as exc:
            reason = f"CoinGecko接口错误 {type(exc).__name__}"
        self.coingecko_low_cache[base_asset] = {
            "data": data,
            "reason": reason,
            "expires_at": now + (86400 if data is not None else 60),
        }
        return data, reason

    def latest_contract_price(self, symbol: str) -> float:
        ticker = http_get_json_once(
            self.config["market_base_url"], "/fapi/v1/ticker/price", {"symbol": symbol}
        )
        price = fnum(ticker.get("price"))
        if price <= 0 or not math.isfinite(price):
            raise ValueError("合约最新价无效")
        return price

    def historical_low_reject_reason(
        self, signal: Signal, symbol_info: dict[str, Any], threshold: float, strategy_label: str,
    ) -> str:
        if threshold <= 0:
            return ""
        low_data, reason = self.coingecko_historical_low(symbol_info)
        if low_data is None:
            signal.decision_steps.append(f"{strategy_label}历史低价检查跳过：{reason}")
            return ""
        try:
            current_price = self.latest_contract_price(signal.symbol)
        except Exception as exc:
            signal.decision_steps.append(
                f"{strategy_label}历史低价检查跳过：合约最新价请求失败 {type(exc).__name__}"
            )
            return ""
        if current_price is None or current_price <= 0 or not math.isfinite(current_price):
            signal.decision_steps.append(f"{strategy_label}历史低价检查跳过：合约最新价无效")
            return ""
        low = fnum(low_data.get("price"))
        if low <= 0 or not math.isfinite(low):
            signal.decision_steps.append(f"{strategy_label}历史低价检查跳过：CoinGecko历史低价无效")
            return ""
        distance = max(0.0, (current_price - low) / current_price * 100)
        signal.decision_steps.append(
            f"{strategy_label}CoinGecko按代码匹配 {low_data.get('id') or 'ID未知'}，历史低价："
            f"{low:.10g} USD（{low_data.get('date') or '日期未知'}），"
            f"合约最新价 {current_price:.10g} USDT，距低点 {distance:.1f}%/{threshold:.1f}%"
        )
        if distance <= threshold:
            return f"{strategy_label}距CoinGecko历史低点过近 {distance:.1f}%/{threshold:.1f}%，禁止开空"
        return ""

    def old_rebound_historical_low_reject_reason(self, signal: Signal, symbol_info: dict[str, Any]) -> str:
        threshold = float(self.config.get("old_rebound_short_min_historical_low_distance_pct", 25.0))
        return self.historical_low_reject_reason(signal, symbol_info, threshold, "老币")

    def open_pre_start_dual(self, signal: Signal, symbol_info: dict[str, Any]) -> int:
        with self.limit_entry_lock:
            with self.lock:
                if (not self.config["pre_start_dual_orders_enabled"] or self.config["pre_start_long_reverse_orders_enabled"]
                        or not self.config["pre_start_long_enabled"] or not self.config["pre_start_volume_auto_trade_enabled"]):
                    raise RuntimeError("预启动双向配置已变更，未提交订单")
                return self.submit_pre_start_dual(signal, symbol_info)

    def submit_pre_start_dual(self, signal: Signal, symbol_info: dict[str, Any]) -> int:
        if self.position_mode(force=True) != "hedge":
            raise RuntimeError("预启动双向订单要求币安账户为双向持仓模式")
        balance = self.get_available_balance()
        sizing = self.position_plan(signal, balance)
        margin = fnum(sizing["margin_usdt"])
        if margin <= 0 or balance < 2 * self.config["pre_start_margin_per_trade_usdt"]:
            raise RuntimeError("余额不足，无法支付双向订单两边的保证金")
        leverage = float(self.ensure_exchange_settings(signal.symbol, sizing["target_leverage"],
                                                       target_margin_type=sizing["margin_type"]))
        notional = margin * leverage * float(self.exchange_config().get("quantity_safety_factor", 0.98))
        reserved = sum(fnum(row.get("notional_usdt")) for row in self.unrepresented_limit_entries())
        if self.exposure_pct(extra_notional=2 * notional + reserved) > float(self.config["max_exposure_pct"]):
            raise RuntimeError("双向订单总敞口超过上限")
        price = fnum(self.latest_contract_price(signal.symbol))
        if price <= 0:
            raise RuntimeError("合约最新价无效，未提交双向订单")
        mode = self.exchange_mode()
        stop_roi, take_roi = self.config["pre_start_stop_loss_roi_pct"], self.config["pre_start_take_profit_roi_pct"]
        stop_trigger, take_trigger = self.config["stop_loss_trigger_price_type"], self.config["take_profit_trigger_price_type"]
        group = uuid4().hex
        legs = [replace(signal, side=side, price=price, decision_steps=[
            *signal.decision_steps, f"预启动双向订单：提交{self.side_cn(side)}单",
        ]) for side in ("LONG", "SHORT")]
        limit_entries = []
        market = {"leverage": leverage, "exchange_mode": mode, "stop_roi": stop_roi, "take_roi": take_roi,
                  "stop_trigger": stop_trigger, "take_trigger": take_trigger, "prices": {},
                  "review_id": f"{self.signal_review_id(int(self.state.get('scan_count', 0)), signal.symbol, signal.signal_mode)}-dual"}
        if self.config["pre_start_entry_type"] == "LIMIT":
            limit_entries = [
                self.prepare_limit_entry(leg, symbol_info, sizing, notional, leverage, sizing["margin_type"], mode,
                                         leg.side, self.config["pre_start_limit_offset_pct"], stop_roi, take_roi,
                                         stop_trigger, take_trigger, price, hedge_group=group)
                for leg in legs
            ]
        else:
            qty = self.round_quantity(symbol_info, notional / price)
            for leg, direction in zip(legs, (1, -1)):
                stop = self.round_price(symbol_info, price * (1 - direction * stop_roi / leverage / 100))
                take = self.round_price(symbol_info, price * (1 + direction * take_roi / leverage / 100))
                lower, upper = (stop, take) if direction == 1 else (take, stop)
                if not 0 < fnum(lower) < price < fnum(upper) or fnum(qty) <= 0:
                    raise RuntimeError("双向市价单数量或止盈止损价格无效，未提交开仓")
                market["prices"][leg.side] = (stop, take, qty)
        opened = 0
        outcomes = []
        incomplete = False
        for index, leg in enumerate(legs):
            try:
                record = (self.send_limit_entry(limit_entries[index]) if limit_entries
                          else self.exchange_open_position_with_sizing(leg, symbol_info, sizing, prepared_hedge=market))
                if record.get("pending_limit_entry"):
                    outcomes.append(f"{self.side_cn(leg.side)}单：{record['decision_summary']}")
                    if record["reject_reason"] == "挂单状态待确认":
                        incomplete = True
                        if index == 0:
                            break
                else:
                    opened += 1
                    outcomes.append(f"{self.side_cn(leg.side)}单已开仓")
                    self.mark_signal_review_opened(leg, record)
                    self.publish_square_open_position_async(leg, record)
            except Exception as exc:
                outcomes.append(f"{self.side_cn(leg.side)}单未确认：{exc}")
                incomplete = True
                break
        if len(outcomes) < 2:
            outcomes.append("空单未提交")
        summary = ("双向订单未完整确认：" if incomplete else "双向订单：") + "；".join(outcomes)
        if incomplete and limit_entries:
            for entry in limit_entries:
                stored = self.state["old_rebound_limit_entries"].get(entry["client_id"])
                if stored:
                    stored["pair_warning"] = summary
            self.persist()
        self.update_signal_decision(signal, "双向订单未完整确认" if incomplete else ("已挂单" if limit_entries else ""), summary)
        signal.decision_summary = summary
        self.event("warn" if incomplete else "trade", f"{signal.symbol} {summary}")
        return opened

    def open_from_signals(self, signals: list[Signal]) -> int:
        """开仓前再次核对禁开/冷却/方向/交易对，并限制仓位数与每轮新单数。"""
        pending_by_side = self.entries_by_side(self.tracked_limit_entries())
        positions = self.state.get("positions", [])
        positions_by_side = self.entries_by_side(positions)
        open_count = len(positions) + len(self.unrepresented_limit_entries())
        max_open = int(self.config.get("max_open_positions", 8))
        capacity = max(0, max_open - open_count)
        if capacity <= 0:
            return 0
        try:
            exchange_symbols = self.get_exchange_symbols()
            market_exchange_symbols = self.get_market_exchange_symbols()
        except Exception as exc:
            self.event("error", f"读取 {self.exchange_label()} 交易规则失败：{exc}")
            return 0
        opened = 0
        submitted = 0
        uncertain_symbols = set()
        for signal in signals:
            execution_side = self.execution_side(signal.side, signal.signal_mode)
            entry_sides = self.signal_entry_sides(signal.side, signal.signal_mode)
            entry_keys = [(signal.symbol, side) for side in entry_sides]
            if any(key in pending_by_side for key in entry_keys):
                self.update_signal_decision(signal, "已挂单，跳过同方向重复开仓")
                continue
            if submitted >= min(capacity, int(self.config.get("max_new_positions_per_scan", 2))):
                break
            if signal.reject_reason or signal.price <= 0:
                continue
            if any(key in positions_by_side for key in entry_keys):
                self.update_signal_decision(signal, "已有持仓，跳过同方向重复开仓")
                continue
            if signal.symbol in uncertain_symbols:
                self.update_signal_decision(signal, "本轮同合约下单结果待核对，暂不开仓")
                continue
            if signal.signal_mode == "high_pullback_short":
                reason = "高位回落做空策略已移除"
                self.update_signal_decision(signal, reason, f"开仓前复核：{reason}")
                continue
            strategy_reason = self.strategy_direction_reject_reason(signal.signal_mode, signal.side)
            if strategy_reason:
                reason = strategy_reason
                self.update_signal_decision(signal, reason, f"开仓前复核：{reason}")
                continue
            if signal.signal_mode == "pre_start_long":
                if not self.config.get("pre_start_volume_auto_trade_enabled", False):
                    self.update_signal_decision(signal, "持续放量观察模式：禁止开仓", "开仓前复核：持续放量观察模式")
                    continue
                if signal.signal_model != "sustained_volume_v1":
                    self.update_signal_decision(signal, "旧预启动策略信号已失效", "开仓前复核：旧策略信号不允许补开")
                    continue
            if signal.signal_mode == "old_rebound_short":
                min_change = float(self.config.get("shared_pool_24h_min_pct", 1.0))
                max_change = float(self.config.get("shared_pool_24h_max_pct", 100.0))
                if not min_change <= signal.change_24h_pct <= max_change and not self.is_old_rebound_whitelisted(signal.symbol):
                    reason = "老币反弹24h涨幅超出区间且不在白名单"
                    self.update_signal_decision(signal, reason, f"开仓前复核：{reason}")
                    continue
            blocked_reason = self.blocked_symbol_reject_reason(signal.symbol)
            if blocked_reason:
                self.update_signal_decision(signal, blocked_reason, f"开仓前复核：{blocked_reason}")
                self.event("risk", f"{signal.symbol} {blocked_reason}，跳过开仓")
                continue
            cooldown_reason = self.stop_loss_cooldown_reason(signal.symbol, execution_side)
            if cooldown_reason:
                self.update_signal_decision(signal, cooldown_reason, f"开仓前复核：{cooldown_reason}")
                self.event("risk", f"{signal.symbol} {cooldown_reason}，跳过开仓")
                continue
            symbol_info = exchange_symbols.get(signal.symbol)
            if not symbol_info:
                self.update_signal_decision(signal, f"{self.exchange_label()} 无此交易对", f"开仓前复核：不在 {self.exchange_label()} 交易对中")
                self.event("warn", f"{signal.symbol} 不在 {self.exchange_label()} 交易对中，跳过")
                continue
            market_symbol_info = market_exchange_symbols.get(signal.symbol, {})
            if signal.signal_mode == "tradfi_us_equity":
                reason = self.tradfi_open_reject_reason(signal, market_symbol_info)
            elif not self.is_crypto_contract(market_symbol_info):
                reason = "非加密货币合约，禁止新开仓"
            else:
                reason = ""
            if reason:
                self.update_signal_decision(signal, reason, f"开仓前复核：{reason}")
                self.event("risk", f"{signal.symbol} {reason}，跳过")
                continue
            if signal.signal_mode == "old_rebound_short" and execution_side == "SHORT":
                try:
                    reason = self.old_rebound_historical_low_reject_reason(signal, market_symbol_info)
                except Exception as exc:
                    signal.decision_steps.append(f"历史低价检查跳过：检查异常 {type(exc).__name__}")
                    reason = ""
                if reason:
                    self.update_signal_decision(signal, reason)
                    self.event("risk", f"{signal.symbol} {reason}")
                    continue
            if signal.signal_mode == "top_account_short" and execution_side == "SHORT":
                threshold = float(self.config.get("top_account_short_min_historical_low_distance_pct", 60.0))
                try:
                    reason = self.historical_low_reject_reason(signal, market_symbol_info, threshold, "妖币做空")
                except Exception as exc:
                    signal.decision_steps.append(f"妖币做空历史低价检查跳过：检查异常 {type(exc).__name__}")
                    reason = ""
                if reason:
                    self.update_signal_decision(signal, reason)
                    self.event("risk", f"{signal.symbol} {reason}")
                    continue
            pre_start_dual = len(entry_sides) == 2
            if pre_start_dual:
                slots = min(capacity, int(self.config.get("max_new_positions_per_scan", 2))) - submitted
                reason = self.stop_loss_cooldown_reason(signal.symbol, "SHORT")
                if not reason and slots < 2:
                    reason = "双向订单需要两个可用开仓名额"
                if reason:
                    self.update_signal_decision(signal, reason)
                    continue
            if signal.signal_mode == "pre_start_long":
                passed, detail = self.pre_start_top_short_account_check(signal.symbol)
                if not passed:
                    self.update_signal_decision(signal, detail, f"开仓前复核：{detail}")
                    continue
                signal.decision_steps.append(f"开仓前复核：{detail}")
            if pre_start_dual:
                try:
                    opened += self.open_pre_start_dual(signal, symbol_info)
                except Exception as exc:
                    self.update_signal_decision(signal, f"预启动双向订单未提交：{exc}")
                    continue
                submitted += 2
                positions_by_side.update({key: {} for key in entry_keys})
                continue
            opposite_key = (signal.symbol, "SHORT" if execution_side == "LONG" else "LONG")
            opposite = positions_by_side.get(opposite_key) or pending_by_side.get(opposite_key)
            try:
                if opposite is None:
                    record = self.exchange_open_position(signal, symbol_info)
                else:
                    record = self.exchange_open_position(signal, symbol_info, opposite_entry=opposite)
            except Exception as exc:
                uncertain_symbols.add(signal.symbol)
                self.update_signal_decision(signal, f"{self.exchange_label()} 开仓失败：{exc}", f"下单结果：失败，{exc}")
                self.event("error", f"{signal.symbol} {self.exchange_label()} 开仓失败：{exc}")
                continue
            if record:
                submitted += 1
                if record.get("pending_limit_entry"):
                    pending_by_side[(signal.symbol, execution_side)] = record
                    pending_by_side.update(self.entries_by_side(self.tracked_limit_entries()))
                    self.update_signal_decision(signal, record["reject_reason"], record["decision_summary"])
                    signal.decision_summary = record["decision_summary"]
                    continue
                if signal.signal_mode == "old_rebound_short" and signal.symbol in self.config.get("old_rebound_whitelist_symbols", []):
                    try:
                        self.update_old_rebound_whitelist("remove", signal.symbol)
                    except Exception as exc:
                        self.event("error", f"{signal.symbol} 开仓后移出老币白名单失败：{exc}")
                signal.reject_reason = ""
                signal.decision_summary = f"已提交 {self.exchange_label()} 开仓"
                signal.decision_steps.append(f"下单结果：已开仓，订单 {record.get('entry_order_id') or '-'}")
                record["decision_summary"] = signal.decision_summary
                record["decision_steps"] = list(signal.decision_steps)
                self.mark_signal_review_opened(signal, record)
                self.event(
                    "trade",
                    f"{self.exchange_label()} 开仓 {signal.symbol} {self.side_cn(str(record.get('side') or signal.side))}，保证金 {record['margin_usdt']:.2f} U",
                )
                self.publish_square_open_position_async(signal, record)
                positions_by_side[(signal.symbol, execution_side)] = record
                opened += 1
        return opened

    def available_margin(self) -> float:
        if self.state.get("exchange_account_mode") == self.exchange_mode() and "available_balance_usdt" in self.state:
            return max(0.0, fnum(self.state.get("available_balance_usdt")))
        equity = self.equity()
        used = sum(fnum(pos.get("margin_usdt")) for pos in self.state.get("positions", []))
        return max(0.0, equity - used)

    def gross_exposure(self) -> float:
        return sum(fnum(pos.get("notional_usdt")) for pos in self.state.get("positions", []))

    def exposure_pct(self, extra_notional: float = 0.0) -> float:
        equity = max(0.01, self.equity())
        return (self.gross_exposure() + extra_notional) / equity * 100.0

    def refresh_trade_counters(self) -> None:
        closed = self.state.get("trade_history", [])
        self.state["take_profit_count"] = sum(1 for trade in closed if fnum(trade.get("pnl_usdt")) > 0)
        self.state["stop_loss_count"] = sum(1 for trade in closed if fnum(trade.get("pnl_usdt")) < 0)
        self.state["realized_pnl_usdt"] = sum(fnum(trade.get("pnl_usdt")) for trade in closed)

    def equity(self) -> float:
        if self.state.get("exchange_account_mode") == self.exchange_mode():
            if "account_equity_usdt" in self.state:
                return fnum(self.state.get("account_equity_usdt"))
            if "available_balance_usdt" in self.state:
                available = fnum(self.state.get("available_balance_usdt"))
                used = sum(fnum(pos.get("margin_usdt")) for pos in self.state.get("positions", []))
                unrealized = sum(fnum(pos.get("unrealized_pnl_usdt")) for pos in self.state.get("positions", []))
                return available + used + unrealized
        initial = float(self.config.get("initial_equity_usdt", 100.0))
        realized = fnum(self.state.get("realized_pnl_usdt"))
        unrealized = sum(fnum(pos.get("unrealized_pnl_usdt")) for pos in self.state.get("positions", []))
        return initial + realized + unrealized

    def update_risk_state(self) -> None:
        equity = self.equity()
        high = max(fnum(self.state.get("equity_high_watermark_usdt")), equity)
        self.state["equity_high_watermark_usdt"] = high
        drawdown = max(0.0, (high - equity) / max(0.01, high) * 100.0)
        self.state["max_drawdown_pct"] = max(fnum(self.state.get("max_drawdown_pct")), drawdown)

    def trade_stats(self) -> dict[str, float]:
        trades = self.state.get("trade_history", [])
        wins = [fnum(t.get("pnl_usdt")) for t in trades if fnum(t.get("pnl_usdt")) > 0]
        losses = [abs(fnum(t.get("pnl_usdt"))) for t in trades if fnum(t.get("pnl_usdt")) < 0]
        closed = len(trades)
        gross_profit = sum(wins)
        gross_loss = sum(losses)
        return {
            "closed_trades": closed,
            "win_rate_pct": len(wins) / closed * 100.0 if closed else 0.0,
            "profit_factor": gross_profit / gross_loss if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0),
        }

    def snapshot(self) -> dict[str, Any]:
        """整理前端需要的配置、运行状态、仓位与汇总指标。"""
        with self.lock:
            self.refresh_trade_counters()
            positions = self.state.get("positions", [])
            unrealized = sum(fnum(pos.get("unrealized_pnl_usdt")) for pos in positions)
            self.update_risk_state()
            self.prune_stop_loss_cooldown_overrides()
            self.state["stop_loss_cooldowns"] = self.active_stop_loss_cooldowns()
            stats = self.trade_stats()
            pending = [self.limit_entry_candidate(entry) for entry in self.tracked_limit_entries()]
            pending_sides = self.entries_by_side(pending)
            payload = {
                "config": self.config,
                "state": {**self.state, "candidates": pending + [
                    row for row in self.state.get("candidates", [])
                    if not any((row.get("symbol"), side) in pending_sides for side in
                               self.signal_entry_sides(row.get("side") or "", row.get("signal_mode") or ""))
                    and row.get("reject_reason") not in {"已挂单", "挂单状态待确认", "已成交，保护单处理中"}
                ]},
                "metrics": {
                    "equity_usdt": self.equity(),
                    "available_margin_usdt": self.available_margin(),
                    "used_margin_usdt": sum(fnum(pos.get("margin_usdt")) for pos in positions),
                    "unrealized_pnl_usdt": unrealized,
                    "total_pnl_usdt": fnum(self.state.get("realized_pnl_usdt")) + unrealized,
                    "open_positions": len(positions),
                    "gross_exposure_usdt": self.gross_exposure(),
                    "exposure_pct": self.exposure_pct(),
                    "max_drawdown_pct": fnum(self.state.get("max_drawdown_pct")),
                    **stats,
                },
                "server_time": iso_now(),
            }
            return json.loads(json.dumps(payload, ensure_ascii=False))

    @staticmethod
    def side_cn(side: str) -> str:
        return "多" if side == "LONG" else "空"


load_dotenv(ROOT / ".env")
BOT = PaperBot(CONFIG_PATH, STATE_PATH)


class Handler(BaseHTTPRequestHandler):
    """本地仪表盘 HTTP 入口：GET 读取状态/静态页，POST 控制扫描和设置。"""
    server_version = "PaperDashboard/1.0"

    def do_GET(self) -> None:
        if self.path.startswith("/api/state"):
            self.write_json(BOT.snapshot())
            return
        self.serve_static()

    def do_POST(self) -> None:
        try:
            if self.path == "/api/start":
                BOT.start()
                self.write_json(BOT.snapshot())
                return
            if self.path == "/api/stop":
                BOT.stop()
                self.write_json(BOT.snapshot())
                return
            if self.path == "/api/scan":
                threading.Thread(target=BOT.scan_once, daemon=True).start()
                self.write_json({"ok": True})
                return
            if self.path == "/api/sync-exchange":
                self.write_json(BOT.sync_exchange_snapshot())
                return
            if self.path == "/api/close-all":
                self.write_json(BOT.close_all_positions())
                return
            if self.path == "/api/reset-test":
                self.write_json(BOT.reset_test_state())
                return
            if self.path == "/api/settings":
                self.write_json(BOT.update_settings(self.read_json_body()))
                return
            if self.path == "/api/old-rebound-whitelist":
                body = self.read_json_body()
                BOT.update_old_rebound_whitelist(str(body.get("action", "")), str(body.get("symbol", "")))
                self.write_json(BOT.snapshot())
                return
            if self.path == "/api/clear-cooldown":
                body = self.read_json_body()
                self.write_json(BOT.clear_stop_loss_cooldown(
                    str(body.get("symbol", "")), str(body["side"]) if "side" in body else None
                ))
                return
            self.send_error(404)
        except Exception as exc:
            self.write_json({"ok": False, "error": str(exc)}, status=500)

    def read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def serve_static(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            path = "/index.html"
        target = (WEB_ROOT / path.lstrip("/")).resolve()
        if not str(target).startswith(str(WEB_ROOT.resolve())) or not target.exists() or target.is_dir():
            self.send_error(404)
            return
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{mime}; charset=utf-8" if mime.startswith("text/") else mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def write_json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{iso_now()}] {self.address_string()} {fmt % args}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the local paper trading dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    monitor_stop = threading.Event()

    def monitor_limit_entries() -> None:
        while not monitor_stop.is_set():
            BOT.reconcile_limit_entries()
            monitor_stop.wait(2)

    monitor = threading.Thread(target=monitor_limit_entries, name="old-rebound-limit-monitor", daemon=True)
    monitor.start()
    print(f"Paper trading dashboard: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dashboard")
    finally:
        monitor_stop.set()
        BOT.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
