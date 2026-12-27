"""Offline SEG-Y export acceptance tests. All files belong to the temporary project."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from gprlib import segy, segy_quality


class TestBatchExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "实验项目"
        self.project.mkdir()
        self.out = Path(temp.name) / "副本"
        self.out.mkdir()
        self.data = [
            np.arange(4 * 2048, dtype="<i2").reshape(4, 2048),
            -np.arange(3 * 2048, dtype="<i2").reshape(3, 2048),
        ]
        for ch, traces in enumerate(self.data):
            traces.tofile(self.project / f"radar_ch{ch}.bin")
        self.meta = {
            "status": "complete",
            "time_window_ns": [12.0, 40.0],
            "scan_len": 2048,
            "bytes_per_scan": 4096,
            "scans_written": [4, 3],
            "bytes_written": [16384, 12288],
        }
        self.save()
        (self.project / "track.csv").write_text(
            "written_ch0,written_ch1,distance_mm,enc_valid\n"
            "1,1,-100,1\n2,1,400,0\n2,2,10,1\n3,2,NaN,1\n4,3,50,1\n",
            encoding="utf-8-sig",
        )

    def save(self):
        (self.project / "meta.json").write_text(json.dumps(self.meta), encoding="utf8")

    def export(self, **kwargs):
        return segy.export_folder(self.project, self.out, **kwargs)

    def test_untrimmed_roundtrip_and_channel_specific_tracks(self):
        result = self.export()
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)
        self.assertTrue(result.warnings)
        report = segy.verify_manifest(result.manifest_path, source_dir=self.project)
        for ch, path, count in result:
            source = self.data[ch]
            record = report["channels"][ch]
            self.assertEqual(count, source.shape[0])
            self.assertEqual(record["source_slice"], [0, 2048])
            self.assertEqual(record["source_sha256"], hashlib.sha256(source.tobytes()).hexdigest())
            self.assertEqual(record["verified_samples"], source.size)
            self.assertEqual(record["track_rejected"], 2)
            head, traces = segy.read_segy(path)
            self.assertEqual(head["dt_field"], [6, 20][ch])
            self.assertEqual(head["dt_field_unit"], "PICOSECONDS")
            self.assertEqual(head["sample_interval_ns"], [12 / 2048, 40 / 2048][ch])
            np.testing.assert_array_equal(traces, source)
            np.testing.assert_array_equal(head["distances_mm"], [[-100, 10, 30, 50], [-100, 10, 50]][ch])

    def test_raw_and_trimmed_exports_share_clock_and_preserve_sources(self):
        raw = self.export()
        trimmed = self.export(trim=True)
        self.assertTrue(trimmed.manifest_path.endswith("gpr_export_2.json"))
        segy.verify_manifest(raw.manifest_path, source_dir=self.project)
        report = segy.verify_manifest(trimmed.manifest_path, source_dir=self.project)
        for ch, path, _ in trimmed:
            entry = report["channels"][ch]
            self.assertEqual(entry["file"], f"gpr_ch{ch}_2.segy")
            self.assertEqual(entry["source_slice"], [4, 2040])
            head, data = segy.read_segy(path)
            self.assertIn("TIME ORIGIN:", head["text"])
            self.assertEqual(head["nsamples"], 2036)
            self.assertEqual(head["time_origin_ns"], entry["time_origin_ns"])
            self.assertEqual(head["sample_interval_ns"], self.meta["time_window_ns"][ch] / 2048)
            self.assertEqual(entry["time_origin_ns"], 4 * head["sample_interval_ns"])
            self.assertEqual(entry["output_window_ns"], 2036 * head["sample_interval_ns"])
            np.testing.assert_array_equal(data, self.data[ch][:, 4:2040])

    def test_manual_header_preserves_exact_time_axis(self):
        result = self.export(dt_field=1, channels=[1])
        self.assertEqual(len(result), 1)
        head, _ = segy.read_segy(result[0][1])
        self.assertEqual(head["dt_field"], 1)
        self.assertEqual(head["dt_field_unit"], "MANUAL")
        self.assertEqual(head["sample_interval_ns"], 40 / 2048)

    def test_reject_unknown_layout_when_trimming(self):
        self.meta = {"scan_len": 1024, "time_window_ns": 10}
        self.save()
        with self.assertRaises(ValueError):
            self.export(trim=True)
        self.assertFalse(list(self.out.iterdir()))

    def test_empty_and_missing_tracks_are_explicit(self):
        (self.project / "track.csv").write_text("written_ch0,distance_mm\n1,5\n", encoding="utf8")
        result = self.export()
        report = segy.verify_manifest(result.manifest_path)
        self.assertEqual(report["channels"][1]["track_mode"], "zero_unknown")
        head, _ = segy.read_segy(result[1][1])
        np.testing.assert_array_equal(head["distances_mm"], np.zeros(3))

    def test_partial_trace_in_last_channel_blocks_first(self):
        with (self.project / "radar_ch1.bin").open("ab") as handle:
            handle.write(b"x")
        with self.assertRaisesRegex(ValueError, "radar_ch1"):
            self.export()
        self.assertFalse(list(self.out.iterdir()))

    def test_missing_declared_channel_blocks_complete_batch(self):
        (self.project / "radar_ch1.bin").unlink()
        with self.assertRaisesRegex(ValueError, "radar_ch1"):
            self.export()
        self.assertFalse(list(self.out.iterdir()))

    def test_validation_blocks_bad_metadata_without_writing(self):
        for key, value in (
            ("status", "partial"),
            ("status", "error"),
            ("status", "recording"),
            ("dtype", ">i2"),
            ("scan_len", 0),
            ("scan_len", 3.9),
            ("bytes_per_scan", 8192),
            ("scans_written", [3, 4]),
            ("bytes_written", [1, 2]),
            ("time_window_ns", [12, -40]),
            ("time_window_ns", [12, float("nan")]),
            ("time_window_ns", [12]),
        ):
            with self.subTest(key=key, value=value):
                old = dict(self.meta)
                self.meta[key] = value
                self.save()
                with self.assertRaises(ValueError):
                    self.export()
                self.assertFalse(list(self.out.iterdir()))
                self.meta = old

    def test_recovered_copy_requires_matching_digest(self):
        self.meta["status"] = "recovered"
        self.meta["recovery"] = {
            "sha256": {
                f"radar_ch{ch}.bin": hashlib.sha256(arr.tobytes()).hexdigest()
                for ch, arr in enumerate(self.data)
            }
        }
        self.save()
        self.export()
        with (self.project / "radar_ch1.bin").open("r+b") as f:
            f.write(b"bad")
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual(len(list(self.out.iterdir())), 3)

    def test_invalid_parameters_and_low_disk_space(self):
        for args in (
            {"channels": [0, 0]},
            {"channels": [2]},
            {"channels": []},
            {"dt_field": -1},
            {"dt_field": 32768},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.export(**args)
        with patch("gprlib.segy_quality.shutil.disk_usage") as usage:
            usage.return_value.free = 0
            with self.assertRaises(OSError):
                self.export()
        self.assertFalse(list(self.out.iterdir()))

    def test_second_write_failure_is_rolled_back(self):
        write = segy.write_segy

        def fail(path, *args, **options):
            if options["channel"] == 1:
                raise OSError("disk full")
            return write(path, *args, **options)

        with patch.object(segy, "write_segy", side_effect=fail), self.assertRaises(OSError):
            self.export()
        self.assertFalse(list(self.out.iterdir()))

    def test_readback_detects_sample_and_header_corruption(self):
        write = segy.write_segy
        for offset in (3216, 3600 + 116, 3600 + 242):

            def corrupt(path, *args, offset=offset, **options):
                write(path, *args, **options)
                with path.open("r+b") as f:
                    f.seek(offset)
                    f.write(b"\x7f\xff")

            with (
                self.subTest(offset=offset),
                patch.object(segy, "write_segy", side_effect=corrupt),
                self.assertRaises(ValueError),
            ):
                self.export()
            self.assertFalse(list(self.out.iterdir()))

    def test_commit_race_never_replaces_files(self):
        publish = segy_quality._publish

        def race(source, target):
            if target.name == "gpr_ch1.segy":
                target.write_bytes(b"external")
            publish(source, target)

        with patch.object(segy_quality, "_publish", side_effect=race), self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual([f.name for f in self.out.iterdir()], ["gpr_ch1.segy"])
        self.assertEqual((self.out / "gpr_ch1.segy").read_bytes(), b"external")
        result = self.export()
        self.assertTrue(result.manifest_path.endswith("gpr_export_2.json"))
        self.assertTrue(all(file.endswith("_2.segy") for _, file, _ in result))

    def test_manifest_commit_failure_is_rolled_back(self):
        publish = segy_quality._publish

        def fail(source, target):
            if target.suffix == ".json":
                raise OSError("manifest publish failed")
            publish(source, target)

        with patch.object(segy_quality, "_publish", side_effect=fail), self.assertRaises(OSError):
            self.export()
        self.assertFalse(list(self.out.iterdir()))

    def test_source_modified_in_flight(self):
        write = segy.write_segy

        def change_meta(path, *args, **options):
            write(path, *args, **options)
            self.meta["other"] = True
            self.save()

        with patch.object(segy, "write_segy", side_effect=change_meta), self.assertRaises(ValueError):
            self.export()
        self.assertFalse(list(self.out.iterdir()))

    def test_verify_detects_source_and_output_edits(self):
        result = self.export()
        self.meta["status"] = "partial"
        self.save()
        segy.verify_manifest(result.manifest_path)
        with self.assertRaisesRegex(ValueError, "meta.json"):
            segy.verify_manifest(result.manifest_path, source_dir=self.project)
        with open(result[0][1], "r+b") as handle:
            handle.seek(-2, os.SEEK_END)
            handle.write(b"\xff\xff")
        with self.assertRaisesRegex(ValueError, "gpr_ch0"):
            segy.verify_manifest(result.manifest_path)

    def test_verify_rejects_changed_timing_or_path_in_manifest(self):
        path = Path(self.export(trim=True).manifest_path)
        original = path.read_text(encoding="utf8")
        for key, bad_value in (
            ("time_origin_ns", 0),
            ("source_samples", 512),
            ("sample_interval_ns", 6),
            ("file", "../gpr_ch0.segy"),
        ):
            with self.subTest(key=key):
                report = json.loads(original)
                report["channels"][0][key] = bad_value
                path.write_text(json.dumps(report), encoding="utf8")
                with self.assertRaises(ValueError):
                    segy.verify_manifest(path)

    def test_single_file_existing_output_survives_error(self):
        path = self.out / "saved.segy"
        path.write_bytes(b"original")
        with (
            patch.object(segy, "_emit_records", side_effect=OSError("write failed")),
            self.assertRaises(OSError),
        ):
            segy.write_segy(path, self.data[0], dt_ns=1)
        self.assertEqual(path.read_bytes(), b"original")
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_direct_write_real_nanoseconds(self):
        path = self.out / "saved.segy"
        segy.write_segy(path, self.data[0], dt_ns=0.25)
        head, data = segy.read_segy(path)
        self.assertEqual(head["sample_interval_ns"], 0.25)
        np.testing.assert_array_equal(data, self.data[0])


if __name__ == "__main__":
    unittest.main()
