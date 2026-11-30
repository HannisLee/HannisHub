"""用模拟时钟验证断网恢复逻辑，避免触发真实网络动作。"""

import unittest
from unittest import mock

from core import network_recovery as recovery

HOUR = 3600


class NetworkRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.config = recovery.normalize_config({})

    def check(self, second, status="missing_ipv4", boot="first", wall=None, **config):
        merged = {**self.config, **config}
        return recovery.decide(self.state, status, second, boot, merged, second if wall is None else wall)

    def reboot_now(self, wall):
        """模拟 main() 发起重启后的记账。"""
        self.state["reboot_history"].append(wall)
        self.state["reboot_streak"] = self.state.get("reboot_streak", 0) + 1
        self.state["reboot_queued"] = True

    def test_reconnect_then_reboot_only_after_five_hours(self):
        for minute in range(301):
            action = self.check(minute * 60)
            if minute == 300:
                self.assertEqual(action, "reboot")
            elif minute >= 5 and (minute - 5) % 15 == 0:
                self.assertEqual(action, "reconnect")
                self.state["reconnect_time"] = minute * 60
            else:
                self.assertIsNone(action)

        self.reboot_now(300 * 60)
        self.assertIsNone(self.check(301 * 60))
        self.assertIsNone(self.check(30, boot="next", wall=301 * 60))
        self.assertEqual(self.state["outage_start"], 30)

    def test_no_carrier_skips_reconnect_but_can_reboot(self):
        for minute in range(300):
            self.assertIsNone(self.check(minute * 60, status="no_carrier"))
        self.assertEqual(self.check(300 * 60, status="no_carrier"), "reboot")

    def test_wan_down_reboots_unless_disabled(self):
        for minute in range(300):
            action = self.check(minute * 60, status="wan_down")
            if action == "reconnect":
                self.state["reconnect_time"] = minute * 60
        self.assertEqual(self.check(300 * 60, status="wan_down"), "reboot")

        self.setUp()
        for minute in range(0, 600):
            self.assertNotEqual(self.check(minute * 60, status="wan_down", reboot_on_wan_down=False), "reboot")
        self.assertEqual(self.state["reboot_blocked"], "wan_disabled")

    def run_minutes(self, first, last, boot="first", wall_offset=0, **config):
        """逐分钟采样（模拟 timer），记录重连时间，返回最后一次采样的动作。"""
        action = None
        for minute in range(first, last + 1):
            second = minute * 60
            action = self.check(second, boot=boot, wall=wall_offset + second, **config)
            if action == "reconnect":
                self.state["reconnect_time"] = second
        return action

    def test_failed_reboot_doubles_delay_and_online_resets(self):
        self.assertEqual(self.run_minutes(0, 300), "reboot")
        self.reboot_now(5 * HOUR)
        # 重启后仍断网：需要 10 小时才再次重启。
        base = 5 * HOUR + 60
        self.assertIsNone(self.run_minutes(0, 540, boot="second", wall_offset=base))
        self.assertEqual(self.state["next_reboot_seconds"], HOUR)
        self.assertEqual(self.run_minutes(541, 600, boot="second", wall_offset=base), "reboot")
        self.reboot_now(base + 10 * HOUR)
        self.assertEqual(self.state["reboot_streak"], 2)
        # 网络恢复后计数归零，下次断网重新按 5 小时计算。
        self.check(60, status="online", boot="third", wall=base + 11 * HOUR)
        self.assertEqual(self.state["reboot_streak"], 0)
        self.assertNotIn("outage_start", self.state)

    def test_reboot_rate_limited_within_a_day(self):
        self.state["reboot_history"] = [0, 100, 200]
        self.assertIsNone(self.run_minutes(0, 60, wall_offset=300, reboot_hours=1))
        self.assertEqual(self.state["reboot_blocked"], "rate_limited")
        # 超过 24 小时后旧记录过期，可以再次重启。
        self.assertEqual(self.check(61 * 60, wall=25 * HOUR, reboot_hours=1), "reboot")

    def test_recovery_unconfirmed_samples_and_sample_gaps_reset_outage(self):
        for status in ("online", "unknown"):
            self.check(0)
            self.check(60, status=status)
            self.assertNotIn("outage_start", self.state)
        self.check(120)
        self.assertIsNone(self.check(6 * HOUR))
        self.assertEqual(self.state["outage_start"], 6 * HOUR)

    def test_pausing_and_setting_changes_start_a_new_window(self):
        self.check(0)
        self.check(60, enabled=False)
        self.assertNotIn("outage_start", self.state)
        self.check(120, revision="enabled")
        self.check(180, revision="enabled-again")
        self.assertEqual(self.state["outage_start"], 180)


class ConfigAndProbeTest(unittest.TestCase):
    def test_normalize_config_falls_back_on_invalid_values(self):
        config = recovery.normalize_config({
            "enabled": "yes", "reboot_hours": 0, "reconnect_minutes": 10,
            "probe_targets": ["bad target"], "reboot_on_wan_down": False,
        })
        self.assertTrue(config["enabled"])
        self.assertEqual(config["reboot_hours"], 5)
        self.assertEqual(config["reconnect_minutes"], 10)
        self.assertFalse(config["reboot_on_wan_down"])
        self.assertEqual(config["probe_targets"], recovery.DEFAULT_PROBE_TARGETS)

    def test_parse_target(self):
        self.assertEqual(recovery.parse_target("1.1.1.1:443"), ("tcp", ("1.1.1.1", 443)))
        self.assertEqual(recovery.parse_target("[2606:4700::1111]:443"), ("tcp", ("2606:4700::1111", 443)))
        self.assertEqual(recovery.parse_target("https://example.com/"), ("http", "https://example.com/"))
        for bad in ("example.com", "host:0", "a b:80", ""):
            with self.assertRaises(ValueError):
                recovery.parse_target(bad)

    def test_inspect_classifies_wan_down_and_skips_probe_on_lan_failure(self):
        lan = {"link": True, "address": "10.0.0.2", "gateway": "10.0.0.1", "connectivity": "none"}
        with mock.patch.object(recovery, "inspect_link", return_value={**lan, "status": "online"}), \
                mock.patch.object(recovery, "probe_wan", return_value=0):
            self.assertEqual(recovery.inspect("eth0", ["1.1.1.1:443"])["status"], "wan_down")
        with mock.patch.object(recovery, "inspect_link", return_value={**lan, "status": "unknown"}), \
                mock.patch.object(recovery, "probe_wan", return_value=1):
            self.assertEqual(recovery.inspect("eth0", ["1.1.1.1:443"])["status"], "online")
        with mock.patch.object(recovery, "inspect_link", return_value={**lan, "status": "missing_route"}), \
                mock.patch.object(recovery, "probe_wan") as probe:
            sample = recovery.inspect("eth0", ["1.1.1.1:443"])
            self.assertEqual(sample["status"], "missing_route")
            probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
