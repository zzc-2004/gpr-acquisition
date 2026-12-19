# -*- coding: utf-8 -*-
"""自动设备监测测试，只使用模拟的 ping 结果、端口列表和采集快照。"""

import subprocess
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gprlib import devices


class TestIdleChecks(unittest.TestCase):
    @patch("gprlib.devices.subprocess.run")
    def test_ping_checks_ttl_and_hides_window(self, run):
        run.return_value = SimpleNamespace(returncode=0, stdout=b"Reply: bytes=32 time=1ms TTL=64")
        self.assertEqual(devices._ping("192.0.2.1"), "reachable")
        self.assertEqual(run.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(run.call_args.args[0][-1], "192.0.2.1")
        run.return_value.stdout = b"Reply from gateway: Destination host unreachable."
        self.assertEqual(devices._ping("192.0.2.1"), "offline")
        run.side_effect = subprocess.TimeoutExpired("ping", 3)
        self.assertEqual(devices._ping("192.0.2.1"), "offline")
        self.assertEqual(devices._ping("-t"), "error")
        self.assertEqual(run.call_count, 3)

    @patch("serial.Serial", side_effect=AssertionError("must not open a serial port"))
    @patch("serial.tools.list_ports.comports")
    def test_port_is_enumerated_only(self, comports, serial):
        comports.return_value = [SimpleNamespace(device="COM7")]
        self.assertEqual(devices._port_status("com7"), "present")
        self.assertEqual(devices._port_status("COM8"), "offline")
        comports.side_effect = OSError()
        self.assertEqual(devices._port_status("COM7"), "error")
        serial.assert_not_called()

    @patch("gprlib.devices._scan")
    def test_disabled_by_default(self, scan):
        self.assertEqual(devices.DeviceMonitor().poll("idle"), ("unknown", "unknown", []))
        scan.assert_not_called()

    @patch("gprlib.devices._port_status", return_value="present")
    @patch("gprlib.devices._ping")
    def test_no_gui_blocking_or_overlapping_jobs(self, ping, port):
        gate = threading.Event()
        ping.side_effect = lambda host: "reachable" if gate.wait(2) else "offline"
        m = devices.DeviceMonitor(enabled=True)
        try:
            self.assertEqual(m.poll("idle"), ("checking", "checking", []))
            job = m._thread
            m.refresh()
            self.assertEqual(m.poll("idle")[0], "checking")
            self.assertIs(job, m._thread)
            self.assertTrue(job.daemon)
        finally:
            gate.set()
            m._thread.join(2)
        # 切换到采集模式后忽略迟到的空闲探测结果。
        self.assertEqual(m.poll("connecting")[0], "connecting")
        ping.assert_called_once()
        port.assert_called_once()

    @patch("gprlib.devices.time.monotonic", return_value=10)
    @patch("gprlib.devices._port_status")
    @patch("gprlib.devices._ping")
    def test_drop_and_recovery_once_per_transition(self, ping, port, clock):
        m = devices.DeviceMonitor(enabled=True)

        def check(radar, encoder):
            ping.return_value = radar
            port.return_value = encoder
            m.refresh()
            m.poll("idle")
            m._thread.join(2)
            return m.poll("idle")

        self.assertEqual(check("reachable", "present"), ("reachable", "present", []))
        radar, encoder, notices = check("offline", "offline")
        self.assertEqual((radar, encoder), ("reachable", "offline"))
        self.assertIn("编码器", notices[0][0])
        self.assertIn("雷达", check("offline", "offline")[2][0][0])
        self.assertEqual(check("offline", "offline")[2], [])
        restored = check("reachable", "present")[2]
        self.assertEqual(len(restored), 2)
        self.assertTrue(all("恢复" in zh and "restored" in en for zh, en in restored))
        self.assertEqual(m.poll("calibrating"), ("calibrating", "present", []))


@patch("gprlib.devices._scan")
class TestActiveChecks(unittest.TestCase):
    def setUp(self):
        self.radar = Mock(state="running")
        self.radar.snapshot.return_value = {"received": [37, 41], "written": [0, 0]}
        self.enc = Mock(error=None)
        self.enc.snapshot.return_value = {"port_open": True, "fresh": True, "age": 0.1}
        self.m = devices.DeviceMonitor(enabled=True)

    def poll(self, state="running"):
        return self.m.poll(state, self.radar, self.enc)

    @patch("gprlib.devices.time.monotonic", return_value=10)
    def test_paused_session_stall_and_restart(self, clock, scan):
        self.assertEqual(self.poll(), ("connected", "connected", []))
        clock.return_value = 13.5
        self.assertEqual(self.poll("paused")[0], "stalled")
        self.assertEqual(self.poll("paused")[2], [])
        self.radar.snapshot.return_value["received"] = [38, 42]
        radar, encoder, notices = self.poll("paused")
        self.assertEqual(radar, "connected")
        self.assertIn("恢复", notices[0][0])
        self.radar.state = "error"
        self.assertEqual(self.poll()[0], "error")
        scan.assert_not_called()

    def test_encoder_unplug_and_recovery(self, scan):
        self.poll()
        self.enc.snapshot.return_value["fresh"] = False
        self.assertEqual(self.poll()[1], "stalled")
        self.enc.snapshot.return_value["port_open"] = False
        self.enc.error = "port vanished"
        self.assertEqual(self.poll(), ("connected", "offline", []))
        self.enc.snapshot.return_value = {"port_open": True, "fresh": True, "age": 0.02}
        self.assertIn("编码器", self.poll()[2][0][0])
        self.assertEqual(self.poll()[2], [])
        scan.assert_not_called()

    @patch("gprlib.devices.time.monotonic", return_value=10)
    def test_startup_requires_real_samples(self, clock, scan):
        self.radar.state = "connecting"
        self.assertEqual(self.poll("connecting")[0], "connecting")
        clock.return_value = 25
        self.radar.state = "running"
        self.radar.snapshot.return_value["received"] = [0, 0]
        self.enc.snapshot.return_value = {"port_open": True, "fresh": False, "age": None}
        self.assertEqual(self.poll()[0], "connecting")
        clock.return_value = 29
        self.assertEqual(self.poll(), ("stalled", "stalled", []))
        scan.assert_not_called()

    def test_encoder_reset_is_not_already_a_disconnect(self, scan):
        self.enc.snapshot.return_value = {"port_open": True, "fresh": False, "age": None}
        self.assertEqual(self.poll(), ("connected", "connecting", []))
        scan.assert_not_called()


if __name__ == "__main__":
    unittest.main()
