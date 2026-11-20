"""Repack the packages installed in the local venv into wheel files, for an OFFLINE image build.

    .venv/bin/python scripts/venv_wheels.py wheels/      (from ai-infra-manager/; wheels/ is git-ignored)

The venv was built with uv from requirements.txt, so it holds exactly the pinned versions (torch = the CPU wheel
2.15.0+cpu). Each installed distribution's files (its RECORD) plus its .dist-info are zipped into
<name>-<version>-<tag>.whl, with the tag from the distribution's own WHEEL file. Files outside site-packages
(console scripts in bin/) and byte-code caches are left out; pip regenerates the scripts from entry_points.txt.
The Dockerfile installs from these with `pip install --no-index --find-links` through a BuildKit bind mount, so
the wheels never become an image layer. Same files as the venv that all tests run against.
"""
import base64
import csv
import hashlib
import io
import re
import sys
import zipfile
from importlib import metadata
from pathlib import Path


def tag_of(dist) -> str:
    wheel = dist.read_text("WHEEL") or ""
    tags = [line.split(":", 1)[1].strip() for line in wheel.splitlines() if line.startswith("Tag:")]
    if not tags:
        return "py3-none-any"
    py = ".".join(sorted({t.split("-")[0] for t in tags}))
    abi = ".".join(sorted({t.split("-")[1] for t in tags}))
    plat = ".".join(sorted({t.split("-")[2] for t in tags}))
    return f"{py}-{abi}-{plat}"


def main(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    site = Path(metadata.distribution("pip" if any(d.metadata["Name"] == "pip" for d in metadata.distributions())
                                      else "requests").locate_file(""))
    n = 0
    for dist in metadata.distributions():
        name = re.sub(r"[-_.]+", "_", dist.metadata["Name"])
        files = [f for f in (dist.files or []) if not str(f).startswith("..") and "__pycache__" not in str(f)
                 and not str(f).endswith(".pyc")]
        info = next((f for f in files if str(f).endswith(".dist-info/RECORD")), None)
        if info is None:
            print("skip (no RECORD):", name)
            continue
        info_dir = str(info).rsplit("/", 1)[0]
        whl = out / f"{name}-{dist.version}-{tag_of(dist)}.whl"
        record, buf = [], io.StringIO()
        with zipfile.ZipFile(whl, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                p = Path(dist.locate_file(f))
                if str(f) == str(info) or not p.is_file():
                    continue
                data = p.read_bytes()
                z.writestr(str(f), data)
                digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                record.append((str(f), f"sha256={digest}", str(len(data))))
            record.append((str(info), "", ""))
            csv.writer(buf, lineterminator="\n").writerows(record)
            z.writestr(str(info), buf.getvalue())
        n += 1
    print(f"{n} wheels in {out} (from {site})")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "wheels"))
