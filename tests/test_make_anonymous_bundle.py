"""The anonymous bundle drops the named files, rewrites the handle and refuses to leak."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import make_anonymous_bundle as b  # noqa: E402


def test_named_files_are_dropped_or_rewritten_and_leaks_are_found():
    names = ("LICENSE", "ATTRIBUTION.md", "README.md", "pyproject.toml", "whatifgym/dsl/schema.json")
    out = {n: b.anonymise(n, (ROOT / n).read_bytes()) for n in names}
    assert out.pop("LICENSE") is None
    assert b.leaks(out) == [] and b"employer" not in out["ATTRIBUTION.md"] and b"CBC (EPL-2.0)" in out["ATTRIBUTION.md"]
    assert b'"LICENSE"' not in out["pyproject.toml"]
    assert b.leaks({"x.md": (ROOT / "LICENSE").read_bytes()})
