import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import paper_dashboard_server as server
import test_equity_take_profit


class OldReboundLimitEntryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.bot = server.PaperBot(root / "config.json", root / "state.json")
        self.bot.update_settings({"old_rebound_short_entry_type": "LIMIT",
                                  "old_rebound_short_limit_offset_pct": "5"})
        self.bot.latest_contract_price = Mock(return_value=0.5)
        self.bot.get_available_balance = Mock(return_value=100)
        self.bot.ensure_exchange_settings = Mock(return_value=5)
        self.bot.exposure_pct = Mock(return_value=5)
        self.bot.config.update({"take_profit_roi_pct": 50, "stop_loss_roi_pct": 50})
        self.bot.signed_exchange_request_position_aware = Mock(return_value={
            "orderId": 10, "status": "NEW", "executedQty": "0"})
        self.bot.mark_signal_review_opened = Mock()
        self.bot.publish_square_open_position_async = Mock()
        self.signal = test_equity_take_profit.ReverseOrdersTest().make_signal()
        self.signal.side = "SHORT"
        self.signal.price = 0.5
        self.signal.signal_mode = "old_rebound_short"
        self.info = {"filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.001"},
                                 {"filterType": "LOT_SIZE", "stepSize": "1"}]}
        self.sizing = {"margin_usdt": 3, "target_leverage": 5}

    def submit(self):
        return self.bot.exchange_open_position_with_sizing(self.signal, self.info, self.sizing)

    def test_gtc_entry_is_not_opened_or_expired_while_unfilled(self):
        self.submit()
        request = self.bot.signed_exchange_request_position_aware
        method, path, params, side = request.call_args.args
        self.assertEqual((method, path, side), ("POST", "/fapi/v1/order", "SHORT"))
        self.assertEqual((params["type"], params["price"], params["timeInForce"]), ("LIMIT", "0.525", "GTC"))
        self.assertEqual(request.call_count, 1)
        self.assertFalse(self.bot.state["open_order_history"])
        self.bot.signed_exchange_request = Mock(return_value={"orderId": 10, "status": "NEW", "executedQty": "0"})
        self.bot.reconcile_limit_entries()
        self.assertEqual(self.bot.signed_exchange_request.call_args.args[0], "GET")
        self.assertIn("已挂单", self.bot.snapshot()["state"]["candidates"][0]["decision_summary"])
        self.assertEqual(request.call_count, 1)

    def test_partial_fill_cancels_remainder_and_protects_at_limit_price_after_restart(self):
        self.submit()
        restarted = server.PaperBot(self.bot.config_path, self.bot.state_path)
        restarted.signed_exchange_request = Mock(side_effect=[
            {"orderId": 10, "status": "PARTIALLY_FILLED", "executedQty": "2", "avgPrice": "0.54"},
            {"orderId": 10, "status": "CANCELED", "executedQty": "3", "avgPrice": "0.54"},
            [{"symbol": self.signal.symbol, "positionAmt": "-3"}],
        ])
        restarted.signed_exchange_request_position_aware = Mock(side_effect=[{"algoId": 31}, {"algoId": 32}])
        restarted.mark_signal_review_opened = Mock()
        restarted.publish_square_open_position_async = Mock()
        restarted.reconcile_limit_entries()
        self.assertEqual([call.args[0] for call in restarted.signed_exchange_request.call_args_list], ["GET", "DELETE", "GET"])
        protection = [call.args[2]["triggerPrice"] for call in restarted.signed_exchange_request_position_aware.call_args_list]
        self.assertEqual(protection, ["0.577", "0.472"])
        record = restarted.state["open_order_history"][0]
        self.assertEqual((record["quantity"], record["entry_price"]), ("3", 0.54))

    def test_other_strategies_keep_market_entry(self):
        self.signal.signal_mode = "strong_momentum"
        self.bot.config["old_rebound_short_reverse_orders_enabled"] = True
        self.submit()
        params = self.bot.signed_exchange_request_position_aware.call_args_list[0].args[2]
        self.assertEqual((params["type"], params["side"]), ("MARKET", "SELL"))
        self.bot.latest_contract_price.assert_not_called()

    def test_reversed_old_rebound_stays_limit_and_uses_long_protection(self):
        self.bot.update_settings({"old_rebound_short_reverse_orders_enabled": "true"})
        record = self.submit()
        self.assertEqual(record["side"], "LONG")
        request = self.bot.signed_exchange_request_position_aware
        _, _, params, side = request.call_args.args
        self.assertEqual((params["type"], params["side"], params["price"], side),
                         ("LIMIT", "BUY", "0.475", "LONG"))
        entry = self.bot.tracked_limit_entries()[0]
        self.assertEqual((entry["original_side"], entry["reverse_order"]), ("SHORT", True))
        self.assertEqual((entry["stop_price"], entry["take_profit"]), ("0.427", "0.522"))

    def test_pre_start_reverse_posts_sell_limit_and_uses_limit_price_after_fill(self):
        self.signal.signal_mode = "pre_start_long"
        self.signal.signal_model = "sustained_volume_v1"
        self.signal.side = "LONG"
        self.signal.price = 0.98
        self.bot.latest_contract_price.return_value = 1.0
        self.bot.update_settings({"pre_start_long_reverse_orders_enabled": "true",
                                  "pre_start_entry_type": "LIMIT",
                                  "pre_start_stop_loss_roi_pct": 25, "pre_start_take_profit_roi_pct": 50,
                                  "old_rebound_short_entry_type": "MARKET"})

        record = self.submit()
        request = self.bot.signed_exchange_request_position_aware
        self.assertTrue(record.get("pending_limit_entry"))
        request.assert_called_once()
        method, path, params, side = request.call_args.args
        self.assertEqual((method, path, side), ("POST", "/fapi/v1/order", "SHORT"))
        self.assertEqual((params["type"], params["side"], params["price"], params["timeInForce"]),
                         ("LIMIT", "SELL", "1.05", "GTC"))
        self.assertIn("已挂单", self.bot.snapshot()["state"]["candidates"][0]["decision_summary"])
        self.assertFalse(self.bot.state["open_order_history"])

        self.bot.signed_exchange_request = Mock(side_effect=[
            {"orderId": 10, "status": "FILLED", "executedQty": "14", "avgPrice": "1.06"},
            [{"symbol": self.signal.symbol, "positionAmt": "-14"}],
        ])
        request.reset_mock()
        request.side_effect = [{"algoId": 31}, {"algoId": 32}]
        self.bot.reconcile_limit_entries()
        self.assertEqual([(args[2]["type"], args[2]["triggerPrice"], args[2]["side"], args[3])
                          for args, _ in request.call_args_list],
                         [("STOP_MARKET", "1.102", "BUY", "SHORT"),
                          ("TAKE_PROFIT_MARKET", "0.945", "BUY", "SHORT")])
        fill = self.bot.state["open_order_history"][0]
        self.assertEqual((fill["signal_mode"], fill["original_side"], fill["side"], fill["entry_price"], fill["limit_price"]),
                         ("pre_start_long", "LONG", "SHORT", 1.06, "1.05"))
        self.assertTrue(fill["reverse_order"])

    def test_pre_start_normal_limit_buys_below_latest_price(self):
        self.signal.signal_mode = "pre_start_long"
        self.signal.side = "LONG"
        self.bot.latest_contract_price.return_value = 1
        self.bot.update_settings({"pre_start_entry_type": "limit", "pre_start_limit_offset_pct": "7.25",
                                  "pre_start_stop_loss_roi_pct": 25, "pre_start_take_profit_roi_pct": 50})
        self.bot.config = self.bot.load_config()
        record = self.submit()
        request = self.bot.signed_exchange_request_position_aware
        request.assert_called_once()
        params, side = request.call_args.args[2:]
        self.assertEqual((params["type"], params["side"], params["price"], side),
                         ("LIMIT", "BUY", "0.927", "LONG"))
        entry = self.bot.tracked_limit_entries()[0]
        self.assertEqual((record["side"], entry["stop_price"], entry["take_profit"]), ("LONG", "0.88", "1.019"))

    def test_pre_start_reverse_can_open_market_short(self):
        self.signal.signal_mode = "pre_start_long"
        self.signal.side = "LONG"
        self.bot.update_settings({"pre_start_entry_type": "MARKET",
                                  "pre_start_long_reverse_orders_enabled": "true"})
        record = self.submit()
        request = self.bot.signed_exchange_request_position_aware
        params, side = request.call_args_list[0].args[2:]
        self.assertEqual((params["type"], params["side"], side), ("MARKET", "SELL", "SHORT"))
        self.assertLess(float(record["take_profit"]), self.signal.price)
        self.assertGreater(float(record["stop_price"]), self.signal.price)
        self.bot.latest_contract_price.assert_not_called()

    def test_pre_start_legacy_config_keeps_previous_entry_type_and_offset(self):
        for reverse, expected in ((True, "LIMIT"), (False, "MARKET")):
            with self.subTest(reverse=reverse):
                server.save_json(self.bot.config_path, {
                    "pre_start_long_reverse_orders_enabled": reverse,
                    "pre_start_reverse_limit_offset_pct": 7.25,
                })
                config = self.bot.load_config()
                self.assertEqual(config.get("pre_start_entry_type"), expected)
                self.assertEqual(config.get("pre_start_limit_offset_pct"), 7.25)
                self.assertNotIn("pre_start_reverse_limit_offset_pct", config)

    def test_pre_start_rejects_invalid_entry_settings(self):
        with self.assertRaisesRegex(ValueError, "预启动"):
            self.bot.update_settings({"pre_start_entry_type": "STOP"})
        for value in ("-1", "nan", "inf"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "预启动"):
                self.bot.update_settings({"pre_start_limit_offset_pct": value})

    def test_pending_side_does_not_reach_order_checks_again(self):
        self.submit()
        self.bot.update_settings({"strong_long_enabled": False, "old_rebound_short_enabled": True})
        ticker = {"symbol": self.signal.symbol, "lastPrice": "0.5",
                  "priceChangePercent": "-15", "quoteVolume": "50000000"}
        self.assertEqual(self.bot.build_candidate_pool([ticker]), [])
        self.bot.get_exchange_symbols = Mock(return_value={self.signal.symbol: self.info})
        self.bot.get_market_exchange_symbols = Mock(return_value={})
        self.bot.exchange_open_position = Mock()
        self.assertEqual(self.bot.open_from_signals([self.signal]), 0)
        self.bot.exchange_open_position.assert_not_called()
        self.assertIn("已挂单", self.signal.reject_reason)

    def test_exchange_cancellation_releases_unfilled_symbol(self):
        self.submit()
        self.bot.signed_exchange_request = Mock(return_value={
            "orderId": 10, "status": "CANCELED", "executedQty": "0"})
        self.bot.reconcile_limit_entries()
        self.assertEqual(self.bot.tracked_limit_entries(), [])
        self.assertEqual(self.bot.snapshot()["state"]["candidates"], [])
        self.assertFalse(self.bot.state["open_order_history"])
        self.assertEqual(self.bot.signed_exchange_request_position_aware.call_count, 1)

    def test_limit_price_rounds_up_to_exchange_tick(self):
        self.bot.update_settings({"old_rebound_short_limit_offset_pct": "5.01"})
        self.submit()
        params = self.bot.signed_exchange_request_position_aware.call_args.args[2]
        self.assertEqual(params["price"], "0.526")

    def test_protection_timeout_is_looked_up_before_retry(self):
        self.submit()
        filled = {"orderId": 10, "status": "FILLED", "executedQty": "3", "avgPrice": "0.54"}
        position = [{"symbol": self.signal.symbol, "positionAmt": "-3"}]
        self.bot.signed_exchange_request = Mock(side_effect=[filled, position, filled, position, {"algoId": 31}])
        requests = self.bot.signed_exchange_request_position_aware
        requests.reset_mock()
        requests.side_effect = [RuntimeError("timed out"), {"algoId": 32}]
        self.bot.reconcile_limit_entries()
        self.assertFalse(self.bot.state["open_order_history"])
        self.bot.reconcile_limit_entries()
        self.assertEqual(self.bot.signed_exchange_request.call_args.args[:2], ("GET", "/fapi/v1/algoOrder"))
        self.assertEqual([call.args[2]["type"] for call in requests.call_args_list],
                         ["STOP_MARKET", "TAKE_PROFIT_MARKET"])
        self.assertEqual(self.bot.state["open_order_history"][0]["stop_algo_id"], 31)

    def test_already_closed_fill_does_not_send_orphan_protection(self):
        self.submit()
        self.bot.signed_exchange_request = Mock(side_effect=[
            {"orderId": 10, "status": "FILLED", "executedQty": "3", "avgPrice": "0.54",
             "updateTime": int(server.time.time() * 1000) - 30_000},
            [{"symbol": self.signal.symbol, "positionAmt": "0"}],
        ])
        self.bot.reconcile_limit_entries()
        self.assertEqual(self.bot.signed_exchange_request_position_aware.call_count, 1)
        self.assertEqual(self.bot.state["open_order_history"][0]["quantity"], "3")

    def test_immediate_trigger_attempts_reduce_only_exit_for_filled_quantity(self):
        self.submit()
        self.bot.position_mode = Mock(return_value="one_way")
        self.bot.signed_exchange_request = Mock(side_effect=[
            {"orderId": 10, "status": "FILLED", "executedQty": "3", "avgPrice": "0.54"},
            [{"symbol": self.signal.symbol, "positionAmt": "-5"}],
        ])
        requests = self.bot.signed_exchange_request_position_aware
        requests.reset_mock()
        requests.side_effect = [RuntimeError("-2021 Order would immediately trigger"), {"orderId": 11}]
        self.bot.reconcile_limit_entries()
        self.assertEqual([call.args[2]["type"] for call in requests.call_args_list], ["STOP_MARKET", "MARKET"])
        params = requests.call_args.args[2]
        self.assertEqual((params["side"], params["reduceOnly"], params["quantity"]), ("BUY", "true", "3"))
        self.assertFalse(self.bot.state["open_order_history"])

    def use_top_account_signal(self):
        self.signal.signal_mode = "top_account_long"
        self.signal.side = "LONG"
        self.signal.price = 1.02
        self.bot.latest_contract_price.return_value = 1.0
        self.bot.update_settings({"top_account_long_enabled": "true",
                                  "top_account_long_take_profit_roi_pct": "50",
                                  "top_account_long_stop_loss_roi_pct": "25"})

    def test_top_account_market_is_default_and_uses_existing_protection(self):
        self.use_top_account_signal()
        request = self.bot.signed_exchange_request_position_aware
        request.side_effect = [{"orderId": 10}, {"algoId": 31}, {"algoId": 32}]
        record = self.submit()
        self.assertEqual(request.call_args_list[0].args[2]["type"], "MARKET")
        self.assertEqual((record["entry_price"], record["stop_price"], record["take_profit"]),
                         (1.02, "0.969", "1.122"))
        self.bot.latest_contract_price.assert_not_called()

    def test_top_account_limit_settings_are_saved_and_validated(self):
        self.assertEqual(self.bot.config.get("top_account_long_limit_offset_pct"), 5)
        self.bot.update_settings({"top_account_long_entry_type": "limit",
                                  "top_account_long_limit_offset_pct": "5.01"})
        self.bot.config = self.bot.load_config()
        self.assertEqual(self.bot.config["top_account_long_entry_type"], "LIMIT")
        self.assertEqual(self.bot.config["top_account_long_limit_offset_pct"], 5.01)
        self.assertEqual(self.bot.config["old_rebound_short_limit_offset_pct"], 5)
        for key, value in (("entry_type", "STOP"), ("limit_offset_pct", "-1"),
                           ("limit_offset_pct", "100"), ("limit_offset_pct", "nan")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.bot.update_settings({f"top_account_long_{key}": value})
        self.use_top_account_signal()
        self.submit()
        self.assertEqual(self.bot.signed_exchange_request_position_aware.call_args.args[2]["price"], "0.949")

    def test_top_account_buy_limit_protects_at_order_price_after_restart(self):
        self.use_top_account_signal()
        self.bot.update_settings({"old_rebound_short_entry_type": "MARKET",
                                  "top_account_long_entry_type": "LIMIT",
                                  "old_rebound_short_reverse_orders_enabled": "true",
                                  "pre_start_long_reverse_orders_enabled": "true"})
        record = self.submit()
        self.assertTrue(record.get("pending_limit_entry"))
        request = self.bot.signed_exchange_request_position_aware
        (method, path, params, side), = [call.args for call in request.call_args_list]
        self.assertEqual((method, path, side), ("POST", "/fapi/v1/order", "LONG"))
        self.assertEqual((params["side"], params["price"], params["quantity"], params["timeInForce"]),
                         ("BUY", "0.95", "15", "GTC"))
        self.assertIn("已挂单", self.bot.snapshot()["state"]["candidates"][0]["decision_summary"])
        self.assertFalse(self.bot.state["open_order_history"])

        self.bot.crypto_symbols = {self.signal.symbol}
        ticker = {"symbol": self.signal.symbol, "lastPrice": "1", "priceChangePercent": "15",
                  "quoteVolume": "50000000"}
        self.assertEqual(self.bot.build_top_account_signals([ticker], set(), "top_account_long"), [])

        restarted = server.PaperBot(self.bot.config_path, self.bot.state_path)
        restarted.update_settings({"top_account_long_stop_loss_roi_pct": "40"})
        restarted.signed_exchange_request = Mock(side_effect=[
            {"orderId": 10, "status": "FILLED", "executedQty": "15", "avgPrice": "0.94"},
            [{"symbol": self.signal.symbol, "positionAmt": "-2", "positionSide": "SHORT"},
             {"symbol": self.signal.symbol, "positionAmt": "15", "positionSide": "LONG"}],
        ])
        restarted.signed_exchange_request_position_aware = Mock(side_effect=[{"algoId": 31}, {"algoId": 32}])
        restarted.mark_signal_review_opened = Mock()
        restarted.publish_square_open_position_async = Mock()
        restarted.reconcile_limit_entries()
        protection = [call.args for call in restarted.signed_exchange_request_position_aware.call_args_list]
        self.assertEqual([(args[2]["type"], args[2]["triggerPrice"], args[2]["side"], args[3]) for args in protection],
                         [("STOP_MARKET", "0.902", "SELL", "LONG"),
                          ("TAKE_PROFIT_MARKET", "1.045", "SELL", "LONG")])
        record = restarted.state["open_order_history"][0]
        self.assertEqual((record["signal_mode"], record["entry_price"], record["limit_price"]),
                         ("top_account_long", 0.94, "0.95"))
        self.assertTrue(record["signal_review_id"].endswith("-top-account-long"))

    def test_top_account_protection_already_triggered_attempts_long_exit(self):
        self.use_top_account_signal()
        self.bot.update_settings({"top_account_long_entry_type": "LIMIT"})
        self.submit()
        self.bot.position_mode = Mock(return_value="one_way")
        self.bot.signed_exchange_request = Mock(side_effect=[
            {"orderId": 10, "status": "FILLED", "executedQty": "15", "avgPrice": "0.94"},
            [{"symbol": self.signal.symbol, "positionAmt": "15"}],
        ])
        request = self.bot.signed_exchange_request_position_aware
        request.reset_mock()
        request.side_effect = [RuntimeError("-2021 Order would immediately trigger"), {"orderId": 11}]
        self.bot.reconcile_limit_entries()

        self.assertEqual([call.args[2]["type"] for call in request.call_args_list], ["STOP_MARKET", "MARKET"])
        params, side = request.call_args.args[2:]
        self.assertEqual((params["side"], params["reduceOnly"], params["quantity"], side),
                         ("SELL", "true", "15", "LONG"))
