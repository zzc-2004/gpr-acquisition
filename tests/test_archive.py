# -*- coding: utf-8 -*-
"""项目库仅使用临时目录，测试真实的磁盘复制、改名和数据源识别。"""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gprlib.archive import add_file, import_item, rename_item, resolve_input


class TestArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "项目库"
        self.src = self.base / "测线 A.1.csv"
        self.src.write_bytes(b"A,A_cu\n1,2\n")

    def test_import_and_add_keep_originals(self):
        project = import_item(str(self.root), str(self.src))
        self.assertEqual(project, self.root / "测线 A.1")
        self.assertEqual(resolve_input(project).read_bytes(), self.src.read_bytes())
        duplicate = import_item(self.root, self.src)
        self.assertEqual(duplicate.name, "测线 A.1 (2)")
        self.src.write_bytes(b"new")
        added = add_file(project, self.src)
        self.assertEqual(added.name, "测线 A.1 (2).csv")
        self.assertEqual(added.read_bytes(), b"new")
        self.assertEqual((project / self.src.name).read_bytes(), b"A,A_cu\n1,2\n")
        self.assertTrue(self.src.exists())

    def test_import_folder_preserves_contents(self):
        source = self.base / "里程.2"
        nested = source / "路面"
        nested.mkdir(parents=True)
        (nested / "meta.json").write_text("{}")
        (nested / "radar_ch0.bin").write_bytes(b"\x01\x00")
        target = import_item(self.root, source)
        self.assertEqual(target.name, source.name)
        self.assertEqual(resolve_input(target), target / nested.name)
        self.assertEqual((target / nested.name / "radar_ch0.bin").read_bytes(), b"\x01\x00")
        self.assertTrue((nested / "radar_ch0.bin").is_file())
        with self.assertRaises(ValueError):
            import_item(target / "子目录", target)
        self.assertFalse((target / "子目录").exists())
        with self.assertRaises(ValueError):
            import_item(target, target)
        with self.assertRaises(ValueError):
            add_file(target, source)

    def test_failed_copy_does_not_publish(self):
        with patch("gprlib.archive.shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                import_item(self.root, self.src)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(self.src.is_file())

    def test_rename_confined_to_library(self):
        first = import_item(self.root, self.src)
        second = import_item(self.root, self.src)
        for name in (
            "..",
            ".",
            "",
            "文档.",
            "文件 ",
            "NUL.txt",
            "LPT1",
            "com².abc",
            "x:y",
            "foo/bar",
            r"..\hello",
            "bad\x00name",
            "a" * 256,
            second.name,
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rename_item(self.root, first, name)
        self.assertTrue(second.exists())
        with self.assertRaises(ValueError):
            rename_item(self.root, self.root, "outside")
        with self.assertRaises(ValueError):
            rename_item(self.root, first / self.src.name, "new")
        nested = first / "child"
        nested.mkdir()
        with self.assertRaises(ValueError):
            rename_item(self.root, nested, "new")
        target = rename_item(self.root, first, "新名称")
        self.assertEqual(target, self.root / "新名称")
        self.assertEqual(rename_item(self.root, target, target.name), target)
        self.assertFalse(first.exists())
        self.assertEqual((target / self.src.name).read_bytes(), self.src.read_bytes())

    def test_active_project_protected(self):
        live = import_item(self.root, self.src)
        offline = self.root / "offline"
        offline.mkdir()
        with self.assertRaises(ValueError):
            rename_item(self.root, live, "其他", active=live)
        with self.assertRaises(ValueError):
            add_file(live, self.src, active=live)
        with self.assertRaises(ValueError):
            add_file(offline, live / self.src.name, active=live)
        with self.assertRaises(ValueError):
            import_item(self.base / "other", self.root, active=live)
        with self.assertRaises(ValueError):
            import_item(live, self.src, active=live)
        self.assertTrue(add_file(offline, self.src, active=live).exists())

    def test_no_follow_links(self):
        nested = self.base / "to-copy"
        nested.mkdir()
        link = nested / "redirect.csv"
        try:
            link.symlink_to(self.src)
        except (NotImplementedError, OSError):
            # 普通 Windows 账号没有创建符号链接的权限，模拟 lstat；下个用例实测目录联接。
            link.touch()
            original = Path.lstat

            def symlink_stat(path):
                if path == link:
                    return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
                return original(path)

            self.enterContext(patch.object(Path, "lstat", symlink_stat))
        with self.assertRaises(ValueError):
            import_item(self.root, nested)
        with self.assertRaises(ValueError):
            resolve_input(link)
        with self.assertRaises(ValueError):
            add_file(self.root, link)
        self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "需要 Windows 目录联接")
    def test_junction(self):
        # Python 3.12 测试套件用相同的接口创建目录联接，无需管理员权限。
        import _winapi

        folder = self.base / "folder"
        folder.mkdir()
        self.root.mkdir()
        link = self.root / "junction"
        _winapi.CreateJunction(str(folder), str(link))
        with self.assertRaises(ValueError):
            add_file(link, self.src)
        with self.assertRaises(ValueError):
            rename_item(self.root, link, "new")
        with self.assertRaises(ValueError):
            import_item(self.base / "target", self.root)
        self.assertEqual(list(folder.iterdir()), [])

    def test_missing_and_sidecars(self):
        self.root.mkdir()
        sidecar = self.root / "track.csv"
        sidecar.touch()
        for path in (self.root, sidecar):
            with self.assertRaisesRegex(ValueError, r"meta\.json.*radar_ch0\.bin"):
                resolve_input(path)
        (self.root / "meta.json").touch()
        with self.assertRaisesRegex(ValueError, "radar_ch0.bin"):
            resolve_input(self.root)
        (self.root / "radar_ch0.bin").touch()
        (self.root / "measurements.xlsx").touch()
        self.assertEqual(resolve_input(self.root), self.root)
        self.assertEqual(resolve_input(sidecar), self.root)
        (self.root / "meta.json").rename(self.root / "other.json")
        with self.assertRaisesRegex(ValueError, "meta.json"):
            resolve_input(self.root)

    def test_table_identity_and_ambiguity(self):
        self.root.mkdir()
        (self.root / "~$book.xlsx").touch()
        book = self.root / "Book.XLSM"
        book.touch()
        self.assertEqual(resolve_input(self.root), book)
        extra = self.root / "more.tsv"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "(?s)Book.XLSM.*more.tsv"):
            resolve_input(self.root)
        self.assertEqual(resolve_input(extra), extra)
        legacy = self.root / "old.xls"
        legacy.touch()
        self.assertEqual(resolve_input(legacy), legacy)

    def test_ambiguous_projects(self):
        for name in ("A", "B"):
            folder = self.root / name
            folder.mkdir(parents=True)
            (folder / "meta.json").touch()
            (folder / "radar_ch0.bin").touch()
        with self.assertRaisesRegex(ValueError, "(?s)A.*B"):
            resolve_input(self.root)

    def test_legacy_excel_folder_and_traversal(self):
        self.root.mkdir()
        (self.root / "测量.xls").touch()
        self.assertEqual(resolve_input(self.root), self.root / "测量.xls")
        with self.assertRaises(ValueError):
            import_item(self.root, self.root / ".." / self.src.name)
        with self.assertRaises(ValueError):
            import_item(self.root, "//?/C:/file.txt")


if __name__ == "__main__":
    unittest.main()
