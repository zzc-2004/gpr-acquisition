# -*- coding: utf-8 -*-
"""真实 spawn 子进程 + 假驱动。完全离线，不加载厂商库，不访问网络或串口。"""
from functools import partial
import multiprocessing as mp
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from gprlib.dll_worker import IsolatedRadarDLL, RadarCancelled


class _FakeDLL:
    def __init__(self, log, signal, blocked):
        self.log, self.signal, self.blocked = log, signal, blocked
        if blocked == "factory":
            with log.open("a", encoding="ascii") as out:
                out.write("factory\n")
            raise OSError("DLL missing")

    def __getattr__(self, name):
        def call(*args):
            with self.log.open("a", encoding="ascii") as out:
                out.write(f"{os.getpid()} {name}\n")
            if name == self.blocked:
                self.signal.set()
                time.sleep(30)
            if self.blocked == "slow_" + name:
                self.signal.set()
                time.sleep(.12)
            if name == "GetScanLen":
                return 2048 if args[0] in (0, 1) else 0
            if name == "read":
                if args[0] == 1:
                    return None, 0
                if args[0] == 2:
                    raise ValueError("invalid channel")
                return bytes(range(256)) * 288, 18
            return 1
        return call


class TestDllWorker(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = Path(directory.name) / "trace.txt"
        self.signal = mp.get_context("spawn").Event()
        self.stop = threading.Event()

    def make(self, blocked=None):
        factory = partial(_FakeDLL, self.log, self.signal, blocked)
        radar = IsolatedRadarDLL(factory, stop_event=self.stop, cancel_grace=.15,
                                  cleanup_timeout=.5)
        self.addCleanup(radar.shutdown)
        return radar

    def test_roundtrip_reconnect_and_close(self):
        radar = self.make()
        self.assertEqual(radar.LoadParams(), 1)
        for _ in range(2):
            self.assertEqual(radar.OpenRadar(), 1)
            self.assertEqual(radar.IsConnect(), 1)
            self.assertEqual(radar.GetScanLen(1), 2048)
            self.assertEqual(radar.StartRadar(), 1)
            self.assertEqual(radar.IsWorking(), 1)
            self.assertEqual(radar.read(0), (bytes(range(256)) * 288, 18))
            self.assertEqual(radar.read(1), (None, 0))
            radar.StopRadar()
            radar.CloseRadar()
        radar.shutdown()
        self.assertIsNone(radar._process)
        trace = [line.split() for line in self.log.read_text().splitlines()]
        self.assertEqual(len({pid for pid, _ in trace}), 1)
        self.assertNotEqual(int(trace[0][0]), os.getpid())
        self.assertEqual([name for _, name in trace], ["LoadParams"] + 2 * [
            "OpenRadar", "IsConnect", "GetScanLen", "StartRadar", "IsWorking",
            "read", "read", "StopRadar", "CloseRadar"])
        with self.assertRaises(RuntimeError):
            radar.OpenRadar()

    def test_pre_cancel_does_not_spawn(self):
        radar = self.make()
        self.stop.set()
        with self.assertRaises(RadarCancelled):
            radar.LoadParams()
        radar.StopRadar()
        radar.CloseRadar()
        self.assertFalse(self.log.exists())

    def test_failed_factory_not_retried_on_cleanup(self):
        radar = self.make("factory")
        with self.assertRaisesRegex(RuntimeError, "DLL missing"):
            radar.LoadParams()
        radar.StopRadar()
        radar.CloseRadar()
        radar.shutdown()
        self.assertEqual(self.log.read_text().splitlines(), ["factory"])

    def test_stop_during_short_call_still_closes_normally(self):
        radar = self.make("slow_read")
        radar.cancel_grace = 1
        radar.OpenRadar()

        def cancel():
            self.signal.wait(3)
            self.stop.set()

        trigger = threading.Thread(target=cancel)
        trigger.start()
        with self.assertRaises(RadarCancelled):
            radar.read(0)
        trigger.join(4)
        radar.StopRadar()
        radar.CloseRadar()
        radar.shutdown()
        self.assertEqual([s.split()[1] for s in self.log.read_text().splitlines()],
                         ["OpenRadar", "read", "StopRadar", "CloseRadar"])

    def test_error_forwarding_and_graceful_stop(self):
        radar = self.make()
        radar.OpenRadar()
        with self.assertRaisesRegex(RuntimeError, "invalid channel"):
            radar.read(2)
        self.stop.set()
        with self.assertRaises(RadarCancelled):
            radar.read(0)
        self.assertEqual(radar.StopRadar(), 1)
        self.assertEqual(radar.CloseRadar(), 1)
        radar.shutdown()
        self.assertEqual([s.split()[1] for s in self.log.read_text().splitlines()],
                         ["OpenRadar", "read", "StopRadar", "CloseRadar"])

    def test_stop_interrupts_connect_and_read(self):
        for method in ("OpenRadar", "read"):
            with self.subTest(method=method):
                self.stop.clear()
                self.signal.clear()
                radar = self.make(method)
                radar.LoadParams()

                def cancel():
                    self.signal.wait(3)
                    self.stop.set()

                trigger = threading.Thread(target=cancel)
                trigger.start()
                started = time.monotonic()
                with self.assertLogs("gpr"), self.assertRaises(RadarCancelled):
                    radar.OpenRadar()
                    radar.read(0)
                trigger.join(4)
                self.assertTrue(self.signal.is_set())
                self.assertLess(time.monotonic() - started, 2)
                self.assertIsNone(radar._process)
                radar.StopRadar()
                radar.CloseRadar()

    def test_timeout_is_terminal_and_cleanup_bounded(self):
        for method in ("read", "StopRadar", "CloseRadar"):
            with self.subTest(method=method):
                radar = self.make(method)
                radar.OpenRadar()
                radar.timeout = .15
                started = time.monotonic()
                with self.assertLogs("gpr"), self.assertRaisesRegex(RuntimeError, method):
                    radar.read(0)
                    radar.StopRadar()
                    radar.CloseRadar()
                self.assertLess(time.monotonic() - started, 2)
                self.assertIsNone(radar._process)
                with self.assertRaises(RuntimeError):
                    radar.OpenRadar()

    def test_shutdown_without_explicit_stop(self):
        radar = self.make()
        radar.OpenRadar()
        radar.StartRadar()
        radar.shutdown()
        self.assertEqual([s.split()[1] for s in self.log.read_text().splitlines()],
                         ["OpenRadar", "StartRadar", "StopRadar", "CloseRadar"])


if __name__ == "__main__":
    mp.freeze_support()
    unittest.main()
