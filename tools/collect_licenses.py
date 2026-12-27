"""Copy notices for a new GPR PyInstaller onedir bundle, without network access.

Run in the same interpreter that built the application, before packaging:
    python -B tools/collect_licenses.py --source . --internal app/_internal
"""

from __future__ import annotations

import argparse
import platform
import re
import sys
from importlib.metadata import distribution
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def frozen_modules(internal: Path) -> set[str]:
    app = CArchiveReader(str(internal.parent / "GPR采集助手.exe"))
    pyz, = (name for name in app.toc if name.lower().endswith(".pyz"))
    return {name.split(".")[0] for name in app.open_embedded_archive(pyz).toc}


def wheel_notices(name: str, output: Path) -> str:
    dist = distribution(name)
    # Do not export package metadata, RECORD or direct_url.json. They can
    # contain build paths. Select only license texts inside .dist-info.
    files = sorted(
        path for path in dist.files or ()
        if path.parts[0].endswith(".dist-info") and ".." not in path.parts
        and re.fullmatch(r"(?:.*_)?(?:LICEN[SC]ES?|COPYING|NOTICE)(?:[.\-_][\w.-]+)?",
                         path.name, re.IGNORECASE)
    )
    if not files:
        # The official pyserial 3.5 wheel omits the sdist's LICENSE.txt.
        if (name, dist.version) != ("pyserial", "3.5"):
            raise ValueError(f"No distribution license found for {name} {dist.version}")
        copy_text(Path(__file__).with_name("licenses") / "pyserial-3.5.txt",
                  output / name / "LICENSE.txt")
    for index, path in enumerate(files, start=1):
        # Keep nested NumPy notice names distinct while limiting Windows path length.
        dest = f"{index:02}-{path.name}" if len(files) > 1 else path.name
        copy_text(Path(dist.locate_file(path)), output / name / dest)
    return f"{name} {dist.version}"


def copy_text(source: Path, dest: Path) -> None:
    data = source.read_bytes()
    if not data.strip() or b"\0" in data:
        raise ValueError(f"Invalid license text: {source.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as file:
        file.write(data)


def collect(source: Path, internal: Path) -> None:
    if internal.name != "_internal" or not internal.is_dir():
        raise ValueError("Expected an existing PyInstaller _internal directory")
    modules = frozen_modules(internal)
    output = internal / "licenses"
    output.mkdir()  # Require a fresh build. Never overwrite existing notices.
    for relative in ("LICENSE", "NOTICE.md", "docs/third_party.md"):
        copy_text(source / relative, output / relative)
    copy_text(Path(sys.base_prefix) / "LICENSE.txt", output / "Python.txt")
    for library in ("tcl", "tk"):
        terms = internal / f"_{library}_data" / "license.terms"
        if terms.is_file():
            copy_text(terms, output / f"{library}.txt")

    notices = Path(__file__).with_name("licenses")
    names = ["expat", "libffi", "openssl", "zlib", "NSIS-3.13"]
    if "lxml" in modules:
        names.extend(["libxml2", "libxslt", "lxml-elementtree"])
    for name in names:
        copy_text(notices / f"{name}.txt", output / f"{name}.txt")
    copy_text(notices / "README.md", output / "README.md")

    packages = ["numpy", "Pillow", "pyserial", "openpyxl", "et_xmlfile", "xlrd",
                "PyInstaller"]
    for module, package in (("yaml", "PyYAML"), ("psutil", "psutil"),
                            ("lxml", "lxml"), ("typing_extensions", "typing_extensions")):
        if module in modules:
            packages.append(package)
    versions = [f"Python {platform.python_version()}"]
    versions.extend(wheel_notices(name, output) for name in packages)
    (output / "versions.txt").write_text("\n".join(versions) + "\n", encoding="utf-8")
    print(f"Collected license notices for {len(versions)} Python components")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="GPR source root")
    parser.add_argument("--internal", required=True, type=Path,
                        help="new PyInstaller _internal directory")
    args = parser.parse_args()
    collect(args.source.resolve(), args.internal.resolve())
