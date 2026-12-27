"""Offline regression for durable capture and copy-only recovery."""
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gprlib import archive, integrity, projects
from gprlib.i18n import get_lang, set_lang

HEADER = "channel,batch_seq,t_wall_s,t_rec_s,segment,scans_in_batch,file_scan_start,file_byte_offset\n"


class CaptureFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gpr_integrity_")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "测线 甲"
        self.path.mkdir()
        self.raw = self.path / "radar_ch0.bin"
        self.other = self.path / "radar_ch1.bin"
        self.pending = self.path / ".gpr-pending.json"
        self.meta = self.path / "meta.json"
        self.index = self.path / "radar_index.csv"

    def start(self, channels=2):
        integrity.begin_capture(self.path, 4, channels, "2.2.0", context={
            "time_window_ns": [12.0, 40.0],
            "calibration": {"a_cu": 6000, "a_cu_ch1": 4200},
        })

    @staticmethod
    def end_meta():
        return {
            "scan_len": 4, "bytes_per_scan": 8, "dtype": "<i2", "status": "complete",
            "scans_written": [2, 1], "scans_received": [180, 192], "bytes_on_disk": [16, 8],
            "bytes_expected": [16, 8], "bytes_written": [16, 8], "time_window_ns": [12, 40],
        }

    def record(self):
        self.start()
        self.raw.write_bytes(b"12345678" * 2)
        self.other.write_bytes(b"abcdefgh")
        self.index.write_text(HEADER + "0,1,1.1,0.3,1,1,0,0\n1,1,1.2,0.4,1,1,0,0\n0,2,3,0.5,2,1,1,8\n",
                              encoding="utf-8")

    def inspect(self):
        return integrity.inspect_capture(self.path)

    def test_batch_length_and_zero_data(self):
        for payload, count in [(None, 0), (b"", 0), (b"12345678", 1)]:
            integrity.check_batch(0, payload, count, 8)
        for payload, count in [(None, 1), (b"123", 0), (b"1234", 1), (b"1"*16, 1),
                               (b"", -1), (b"", False)]:
            with self.subTest(payload=payload, count=count), self.assertRaises(ValueError):
                integrity.check_batch(1, payload, count, 8)

    def test_short_write_and_flush_failures_propagate(self):
        stream = io.BytesIO()
        integrity.write_batch(stream, b"abcdef")
        self.assertEqual(stream.getvalue(), b"abcdef")
        for size in [0, 3, None, 6]:
            stream = Mock()
            stream.write.return_value = size
            if size == 6:
                stream.flush.side_effect = OSError("full")
            with self.subTest(n=size), self.assertRaises(OSError):
                integrity.write_batch(stream, b"abcdef")

    def test_unequal_channels_and_pause_counts_are_valid(self):
        self.record()
        self.assertTrue(self.pending.is_file())
        status = integrity.finish_capture(self.path, self.end_meta())
        self.assertEqual(status, "complete")
        self.assertFalse(self.pending.exists())
        info = self.inspect()
        self.assertTrue(info["ok"], info)
        self.assertTrue(info["index_ok"])
        self.assertFalse(info["recoverable"])
        self.assertEqual([c["traces"] for c in info["channels"]], [2, 1])
        with self.assertRaises(ValueError):
            integrity.recover_capture(self.path)

    def test_metadata_commit_cannot_replace_and_fsync_failure_keeps_journal(self):
        self.record()
        with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            integrity.finish_capture(self.path, self.end_meta())
        self.assertFalse(self.meta.exists())
        self.assertTrue(self.pending.is_file())
        self.assertFalse(list(self.path.glob(".gpr-meta-*")))
        self.meta.write_bytes(b"another session")
        with self.assertRaises(FileExistsError):
            integrity.finish_capture(self.path, self.end_meta())
        self.assertEqual(self.meta.read_bytes(), b"another session")
        self.assertTrue(self.pending.is_file())

    def test_existing_session_cannot_be_reopened_for_writing(self):
        self.raw.write_bytes(b"123")
        with self.assertRaises(FileExistsError):
            self.start()
        self.assertEqual(self.raw.read_bytes(), b"123")
        self.assertFalse(self.pending.exists())

    def test_partial_and_missing_channel_not_reported_complete(self):
        self.record()
        self.other.unlink()
        self.raw.write_bytes(b"0" * 17)
        self.assertEqual(integrity.finish_capture(self.path, self.end_meta()), "partial")
        report = self.inspect()
        self.assertFalse(report["ok"])
        self.assertTrue(report["recoverable"])
        self.assertEqual(report["channels"][0]["tail_bytes"], 1)
        self.assertIn("CH1", str(report["issues"]))
        with self.assertRaises(ValueError):
            integrity.require_readable(self.path)

    def test_explicit_error_preserved_even_with_matching_bytes(self):
        self.record()
        meta = self.end_meta()
        meta["error"] = "index write failed"
        self.assertEqual(integrity.finish_capture(self.path, meta), "error")
        self.assertTrue(self.inspect()["recoverable"])

    def test_no_whole_frames_never_offers_empty_copy(self):
        self.start(1)
        self.raw.write_bytes(b"1234567")
        self.assertFalse(self.inspect()["recoverable"])
        with self.assertRaises(ValueError):
            integrity.recover_capture(self.path)

    def test_interruption_recovers_only_complete_traces_and_keeps_source(self):
        self.record()
        with self.raw.open("ab") as f:
            f.write(b"xyz")
        (self.path / "track.csv").write_text("stale", encoding="ascii")
        before = {f.name: f.read_bytes() for f in self.path.iterdir()}
        original = self.inspect()
        self.assertFalse(original["ok"])
        self.assertTrue(original["index_ok"])
        out = integrity.recover_capture(self.path, expected=original)
        self.assertEqual(before, {f.name: f.read_bytes() for f in self.path.iterdir()})
        self.assertEqual((out / self.raw.name).read_bytes(), before[self.raw.name][:-3])
        self.assertEqual((out / self.other.name).read_bytes(), before[self.other.name])
        self.assertEqual((out / self.index.name).read_bytes(), before[self.index.name])
        self.assertFalse((out / "track.csv").exists())
        meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "recovered")
        self.assertEqual(meta["calibration"]["a_cu_ch1"], 4200)
        self.assertEqual(meta["time_window_ns"], [12, 40])
        self.assertEqual(meta["scans_written"], [2, 1])
        self.assertEqual(meta["recovery"]["source_channels"][0]["tail_bytes"], 3)
        self.assertTrue(integrity.require_readable(out)["ok"])
        again = integrity.recover_capture(self.path)
        self.assertNotEqual(out, again)
        (out / self.raw.name).write_bytes(b"0" * 16)
        self.assertFalse(integrity.inspect_capture(out)["recoverable"])
        with self.assertRaises(ValueError):
            integrity.require_readable(out)

    def test_bad_index_never_relabels_time_or_location(self):
        self.record()
        integrity.finish_capture(self.path, self.end_meta())
        for line in ["0,1,0,0,1,2,0,32", "0,1,0,0,1,1,0,0", "0,1,nan,0,1,2,0,0",
                     "0,1,1,0,1,2,0", "1,1,1,0,1,1,0,0\n1,2,2,0,1,1,0,0"]:
            self.index.write_text(HEADER + line + "\n", encoding="ascii")
            with self.subTest(line=line):
                report = self.inspect()
                self.assertFalse(report["index_ok"])
                self.assertTrue(report["recoverable"])
        out = integrity.recover_capture(self.path)
        self.assertFalse((out / self.index.name).exists())
        self.assertTrue(integrity.inspect_capture(out)["ok"])

    def test_active_changed_or_replaced_sources_are_rejected(self):
        self.record()
        with self.assertRaises(ValueError):
            integrity.recover_capture(self.path, active=self.path)
        confirmed = self.inspect()
        self.raw.write_bytes(b"replaced" * 2)
        os.utime(self.raw, (946684800, 946684800))
        with self.assertRaises(ValueError):
            integrity.recover_capture(self.path, expected=confirmed)
        old_copy = integrity._copy_prefix

        def mutate(*args):
            result = old_copy(*args)
            self.raw.write_bytes(b"other")
            return result

        with patch.object(integrity, "_copy_prefix", side_effect=mutate), self.assertRaises(ValueError):
            integrity.recover_capture(self.path)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_copy_failure_never_publishes_or_leaves_staging_folder(self):
        self.record()
        with patch.object(integrity, "_copy_prefix", side_effect=OSError("full")), self.assertRaises(OSError):
            integrity.recover_capture(self.path)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.raw.read_bytes(), b"12345678" * 2)

    def test_malformed_metadata_rejects_unknown_layout(self):
        self.raw.write_bytes(b"12345678")
        for item in [b"[]", b"{", b'{"scan_len":-5}', b'{"scan_len":true}', b'{"scan_len":4,"dtype":"float32"}',
                     b'{"scan_len":4,"bytes_per_scan":4096}', b'{"scan_len":999999999}']:
            self.meta.write_bytes(item)
            with self.subTest(data=item), self.assertRaises(ValueError):
                self.inspect()
        self.meta.write_bytes(b"{}")
        self.assertFalse(self.inspect()["recoverable"])

    def test_legacy_ch1_and_previous_temporary_metadata(self):
        self.other.write_bytes(b"abcdefgh")
        self.meta.write_text('{"scan_len":4}', encoding="ascii")
        self.assertTrue(self.inspect()["ok"])
        self.assertEqual(archive.resolve_input(self.other), self.path)
        self.meta.rename(self.path / "meta.json.tmp")
        restored = integrity.recover_capture(self.path)
        self.assertEqual(archive.resolve_input(restored), restored)
        self.assertFalse((restored / self.raw.name).exists())
        self.assertEqual((restored / self.other.name).read_bytes(), b"abcdefgh")

    def test_stale_meta_missing_layout_uses_pending_record(self):
        self.record()
        self.meta.write_text("{}", encoding="ascii")
        restored = integrity.recover_capture(self.path)
        self.assertEqual(integrity.require_readable(restored)["scan_len"], 4)

    def test_legacy_numeric_string_scan_length(self):
        self.raw.write_bytes(b"12345678")
        self.meta.write_text('{"scan_len":"4"}', encoding="ascii")
        self.assertTrue(self.inspect()["ok"])
        self.assertEqual(self.inspect()["scan_len"], 4)

    def test_apparently_complete_metadata_with_recorded_track_failure(self):
        self.record()
        meta = self.end_meta()
        meta["track_error"] = "no space"
        self.assertEqual(integrity.finish_capture(self.path, meta), "partial")
        self.assertFalse(self.inspect()["ok"])

    def test_injected_index_copy_corruption_prevents_publish(self):
        self.record()
        original_copy = integrity._copy_prefix

        def corrupt(src, dst, count):
            h = original_copy(src, dst, count)
            if src == self.index:
                dst.write_bytes(b"bad index")
            return h

        with patch.object(integrity, "_copy_prefix", side_effect=corrupt), self.assertRaises(OSError):
            integrity.recover_capture(self.path)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_library_menu_cancel_then_recover_in_file_worker(self):
        self.record()
        app = projects.Projects()
        app.init_projects()
        app.var_dir = SimpleNamespace(get=lambda: str(self.root))
        app.workers_busy = False
        app.session = None
        app.state = "idle"
        app.root = object()
        app.p = {"red": "red"}
        app.flash = app.invalidate = app.menu = Mock()
        self.addCleanup(set_lang, get_lang())
        set_lang("en")

        def settle():
            until = time.monotonic() + 5
            while app.job:
                self.assertLess(time.monotonic(), until, app.job)
                app.poll_task()
                time.sleep(.005)

        with patch.object(projects.messagebox, "askokcancel", side_effect=[False, True]) as confirm, \
                patch.object(projects.messagebox, "showerror", side_effect=AssertionError("unexpected error")), \
                patch.object(projects.messagebox, "showinfo") as saved:
            app.context(self.path, 10, 10)
            action = next(call.kwargs["command"] for call in app.menu().add_command.call_args_list
                          if call.kwargs["label"].startswith("Check and recover"))
            action()
            settle()
            self.assertEqual(confirm.call_args.kwargs["default"], "cancel")
            self.assertEqual(list(self.root.iterdir()), [self.path])
            action()
            settle()
            saved.assert_called_once()
            self.assertEqual(len(app.files), 2)
            app.workers_busy = True
            action()
            self.assertFalse(app.job)
            self.assertEqual(confirm.call_count, 2)


if __name__ == "__main__":
    unittest.main()
