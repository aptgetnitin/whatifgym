#!/usr/bin/env python3
"""Zip the committed repository for double-blind review, with everything that names the author removed.

    python scripts/make_anonymous_bundle.py out/whatifgym_anonymous.zip

Left out: the git history, LICENSE (it carries a name; venues ask to remove it), training/RUNPOD.md (the log of a
personal account) and the employer sentence of ATTRIBUTION.md. The GitHub handle becomes "anonymous", in
dsl/schema.json too, so the prompt differs from the one used in the runs by that one word and the test that pins the
prompt's hash fails inside the bundle. The script stops, writing nothing, if an identity string is left.
"""
from __future__ import annotations

import io
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DROP = {"LICENSE", "training/RUNPOD.md", "scripts/make_anonymous_bundle.py", "tests/test_make_anonymous_bundle.py"}
HANDLE = "aptget" + "nitin"
EMPLOYERS = re.compile(r"\n+Not used, by design:.*\Z", re.S)
IDENTITY = re.compile(rb"nitin|jotwani|umich|c3[ -.]?ai|/Users/|github\.com/aptget", re.I)


def anonymise(name: str, blob: bytes) -> bytes | None:
    """The file as it goes into the bundle; None = left out."""
    if name in DROP:
        return None
    blob = blob.replace(HANDLE.encode(), b"anonymous")
    if name == "pyproject.toml":
        blob = blob.replace(b'"LICENSE", ', b"")     # a pattern without a file breaks the build
    if name == "ATTRIBUTION.md":
        blob = EMPLOYERS.sub("\n", blob.decode()).encode()
    return blob


def leaks(files: dict[str, bytes]) -> list[str]:
    return [f"{n}: {m.group().decode()}" for n, b in files.items() if (m := IDENTITY.search(n.encode() + b"\n" + b))]


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.exit(__doc__)
    tar = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        raw = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
    files = {n: b for n, blob in raw.items() if (b := anonymise(n, blob)) is not None}
    if found := leaks(files):
        sys.exit("identity strings left, nothing written:\n" + "\n".join(found))
    out = Path(argv[0])
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, b in files.items():
            zf.writestr(f"whatifgym/{n}", b)
    print(f"{out}: {len(files)} files, {out.stat().st_size / 1e6:.1f} MB; no identity string found")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
