"""Rebuild the portable capture installer from this checkout's explicit source list."""
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from install_capture import FILES, SHARED


def build():
    archive = ROOT / "capture-helper.zip"
    if archive.is_symlink() or (archive.exists() and archive.stat().st_nlink != 1):
        raise ValueError("Refusing linked output")
    sources = {}
    for name in ("install_capture.py", *FILES, *SHARED):
        path = ROOT / name
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"Expected a regular source file for {name}")
        sources["__main__.py" if name == "install_capture.py" else name] = path.read_bytes()
    with ZipFile(archive, "w") as output:
        for name, data in sources.items():
            output.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    with ZipFile(archive) as result:
        if result.testzip() is not None or set(result.namelist()) != set(sources):
            raise RuntimeError("Archive verification failed")
    print(f"Built {archive.name} with {len(sources)} files")


if __name__ == "__main__":
    build()
