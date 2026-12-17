from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import paper_dashboard_server as server
from test_equity_take_profit import ReverseOrdersTest


class PreStartDualOrdersTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.bot = server.PaperBot(root / "config.json", root / "state.json")
        self.signal = ReverseOrdersTest().make_signal()
        self.signal.signal_mode = "pre_start_long"
        self.signal.signal_model = "sustained_volume_v1"
        self.signal.price = 1
        self.info = {"symbol": self.signal.symbol, "underlyingType": "COIN", "contractType": "PERPETUAL",
                     "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.001"},
                                 {"filterType": "LOT_SIZE", "stepSize": "0.001"}]}
        self.bot.get_exchange_symbols = Mock(return_value={self.signal.symbol: self.info})
        self.bot.get_market_exchange_symbols = self.bot.get_exchange_symbols
        self.bot.latest_contract_price = Mock(return_value=1)
        self.bot.get_available_balance = Mock(return_value=20)
        self.bot.ensure_exchange_settings = Mock(return_value=5)
        self.bot.position_mode = Mock(return_value="hedge")
        self.bot.exposure_pct = Mock(return_value=5)
        self.bot.mark_signal_review_opened = Mock()
        self.bot.publish_square_open_position_async = Mock()
        self.calls = []
        self.bot.signed_exchange_request = self.exchange
        self.bot.update_settings({"pre_start_long_enabled": True, "pre_start_volume_auto_trade_enabled": True,
                                  "pre_start_margin_per_trade_usdt": 10, "pre_start_stop_loss_roi_pct": 25,
                                  "pre_start_take_profit_roi_pct": 50, "pre_start_leverage": 5})
        self.rows = [{"shortAccount": "0.5500", "timestamp": int(server.utc_now().timestamp() * 1000)}]
        fetch = patch.object(server, "http_get_json_once", return_value=self.rows)
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)

    def exchange(self, method, path, params):
        self.calls.append((method, path, params))
        if path == "/fapi/v1/order" and params.get("type") == "MARKET":
            return {"orderId": len(self.calls), "status": "FILLED", "executedQty": params["quantity"], "avgPrice": "1"}
        return {"algoId": len(self.calls)} if path.endswith("algoOrder") else {"orderId": len(self.calls), "status": "NEW"}

    def enable(self, entry_type="LIMIT"):
        self.bot.update_settings({"pre_start_dual_orders_enabled": True, "pre_start_entry_type": entry_type})

    def entries(self):
        return [params for method, path, params in self.calls if method == "POST" and path == "/fapi/v1/order"]

    def test_dual_and_reverse_are_mutually_exclusive_on_save(self):
        self.assertFalse(self.bot.config.get("pre_start_dual_orders_enabled", True))
        self.enable()
        with self.assertRaisesRegex(ValueError, "双向"):
            self.bot.update_settings({"pre_start_long_reverse_orders_enabled": True})
        self.bot.update_settings({"pre_start_dual_orders_enabled": False,
                                  "pre_start_long_reverse_orders_enabled": True})
        with self.assertRaisesRegex(ValueError, "双向"):
            self.enable()

    def test_limit_pair_shares_quote_and_preserves_separate_protection_prices(self):
        self.enable()
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.bot.latest_contract_price.assert_called_once_with(self.signal.symbol)
        self.assertEqual([(p["type"], p["side"], p["positionSide"], p["price"]) for p in self.entries()],
                         [("LIMIT", "BUY", "LONG", "0.95"), ("LIMIT", "SELL", "SHORT", "1.05")])
        pending = self.bot.tracked_limit_entries()
        self.assertEqual([(p["side"], p["stop_price"], p["take_profit"]) for p in pending],
                         [("LONG", "0.902", "1.045"), ("SHORT", "1.102", "0.945")])
        self.assertEqual(len({p["signal_review_id"] for p in pending}), 2)
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.assertEqual(len(self.entries()), 2)

    def test_market_pair_submits_two_hedge_entries_and_protects_both(self):
        self.enable("MARKET")
        self.assertEqual(self.bot.open_from_signals([self.signal]), 2)
        self.fetch.assert_called_once_with(
            self.bot.config["market_base_url"], "/futures/data/topLongShortAccountRatio",
            {"symbol": self.signal.symbol, "period": "5m", "limit": 1}, timeout=2.5,
        )
        self.assertEqual([(p["type"], p["side"], p["positionSide"]) for p in self.entries()],
                         [("MARKET", "BUY", "LONG"), ("MARKET", "SELL", "SHORT")])
        self.assertEqual(len({p["newClientOrderId"] for p in self.entries()}), 2)
        protect = [p for _, path, p in self.calls if path.endswith("algoOrder")]
        self.assertEqual([(p["side"], p["positionSide"]) for p in protect],
                         [("SELL", "LONG"), ("SELL", "LONG"), ("BUY", "SHORT"), ("BUY", "SHORT")])
        self.assertEqual([row["margin_usdt"] for row in self.bot.state["open_order_history"]], [10, 10])

    def test_top_short_account_limit_can_be_saved_and_adjusted(self):
        key = "pre_start_top_short_account_max_pct"
        self.assertEqual(self.bot.config[key], 55)
        self.rows[0]["shortAccount"] = "0.5501"
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.assertIn("55.01%", self.signal.reject_reason)
        self.assertIn("55%", self.signal.reject_reason)
        self.assertFalse(self.entries())
        self.bot.update_settings({key: "60.25"})
        self.assertEqual(self.bot.load_config()[key], 60.25)
        self.signal.reject_reason = ""
        self.assertEqual(self.bot.open_from_signals([self.signal]), 1)
        self.bot.update_settings({key: 0})
        self.assertEqual(self.bot.load_config()[key], 0)

    def test_unavailable_or_stale_top_short_account_data_prevents_entry(self):
        now = self.rows[0]["timestamp"]
        for rows, error, hint in (
            ([], TimeoutError(), "请求超时"),
            ([], None, "条数"),
            ([{"timestamp": now, "longShortRatio": "0.5"}], None, "shortAccount"),
            ([{"timestamp": now, "shortAccount": "NaN"}], None, "shortAccount"),
            ([{"timestamp": now - 300_000, "shortAccount": "0.40"}], None, "已过期"),
        ):
            with self.subTest(hint=hint):
                self.fetch.return_value = rows
                self.fetch.side_effect = error
                self.signal.reject_reason = ""
                self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
                self.assertIn(hint, self.signal.reject_reason)
                self.assertFalse(self.entries())

    def test_top_short_account_query_is_not_used_for_other_strategies_or_observation(self):
        self.bot.update_settings({"pre_start_volume_auto_trade_enabled": False, "strong_long_enabled": True})
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.assertIn("观察", self.signal.reject_reason)
        other = replace(self.signal, signal_mode="strong_momentum", reject_reason="")
        self.assertEqual(self.bot.open_from_signals([other]), 1)
        self.fetch.assert_not_called()

    def test_second_market_error_keeps_first_protected_without_retry(self):
        self.enable("MARKET")

        def exchange(method, path, params):
            result = self.exchange(method, path, params)
            if path == "/fapi/v1/order" and params.get("positionSide") == "SHORT":
                raise TimeoutError("timeout")
            return result

        self.bot.signed_exchange_request = exchange
        self.assertEqual(self.bot.open_from_signals([self.signal]), 1)
        self.assertIn("多单已开仓", self.signal.decision_summary)
        self.assertIn("空单未确认", self.signal.decision_summary)
        self.assertEqual(len(self.entries()), 2)
        self.assertEqual([row["side"] for row in self.bot.state["open_order_history"]], ["LONG"])

    def test_pair_rejects_insufficient_balance_slots_exposure_or_wrong_position_mode(self):
        self.enable()
        for setting, reason in (
            ("balance", "保证金"), ("slots", "名额"), ("budget", "名额"),
            ("exposure", "敞口"), ("mode", "双向持仓"), ("cooldown", "冷静期"),
        ):
            with self.subTest(setting=setting):
                self.bot.config.update({"max_open_positions": 8, "max_new_positions_per_scan": 2, "max_exposure_pct": 65})
                self.bot.get_available_balance.return_value = 19 if setting == "balance" else 20
                self.bot.exposure_pct.side_effect = (
                    lambda *, extra_notional: extra_notional if setting == "exposure" else 5
                )
                self.bot.position_mode.return_value = "one_way" if setting == "mode" else "hedge"
                self.bot.stop_loss_cooldown_reason = Mock(
                    side_effect=lambda _, side: "空单冷静期" if side == "SHORT" and setting == "cooldown" else "")
                if setting == "slots":
                    self.bot.config["max_open_positions"] = 1
                if setting == "budget":
                    self.bot.config["max_new_positions_per_scan"] = 1
                self.signal.reject_reason = ""
                self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
                self.assertIn(reason, self.signal.reject_reason)
                self.assertFalse(self.entries())

    def test_pending_opposite_side_uses_another_slot(self):
        self.enable()
        self.bot.open_from_signals([self.signal])
        self.bot.state["positions"] = [{"symbol": self.signal.symbol, "side": "LONG"}]
        self.bot.config["max_open_positions"] = 2
        other = replace(self.signal, symbol="ETHUSDT", signal_mode="strong_momentum", reject_reason="")
        self.bot.get_exchange_symbols.return_value = {other.symbol: self.info}
        self.assertEqual(self.bot.open_from_signals([other]), 0)
        self.assertEqual(len(self.entries()), 2)

    def test_closed_long_is_reconciled_while_short_remains(self):
        long = {"symbol": self.signal.symbol, "side": "LONG"}
        short = {"symbol": self.signal.symbol, "side": "SHORT"}
        self.bot.summarize_exit_trades = Mock(return_value={"qty": 1})
        closed = self.bot.reconcile_exchange_closed_positions([long, short], [short], set())
        self.assertEqual([row["position"] for row in closed], [long])

    def test_long_exit_ignores_same_symbol_short_entry_sell(self):
        now = int(server.time.time() * 1000)
        self.bot.fetch_recent_user_trades = Mock(return_value=[
            {"side": "SELL", "positionSide": "SHORT", "qty": "1", "price": "1.05", "time": now, "realizedPnl": "0"},
            {"side": "SELL", "positionSide": "LONG", "qty": "1", "price": "1.10", "time": now + 1, "realizedPnl": "0.15"},
        ])
        summary = self.bot.summarize_exit_trades({"symbol": self.signal.symbol, "side": "LONG", "quantity": 1})
        self.assertAlmostEqual(summary["pnl"], 0.15)
        self.assertAlmostEqual(summary["exit_price"], 1.10)

    def test_second_limit_error_is_reported_without_resubmission(self):
        self.enable()

        def exchange(method, path, params):
            result = self.exchange(method, path, params)
            if params.get("positionSide") == "SHORT":
                raise TimeoutError("timeout")
            return result

        self.bot.signed_exchange_request = exchange
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.assertIn("双向订单未完整确认", self.signal.decision_summary)
        self.assertIn("空单：挂单状态待确认", self.signal.decision_summary)
        rows = self.bot.snapshot()["state"]["candidates"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("双向订单未完整确认" in row["decision_summary"] for row in rows))
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.assertEqual(len(self.entries()), 2)
