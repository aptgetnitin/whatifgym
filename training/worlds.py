"""Alternative data for a base model ("worlds"): every editable number moved by up to +-REL, so that the published
solution no longer applies and the same request can matter in one world and not in another."""
from __future__ import annotations

import copy
import random
from typing import Any

SHARE_WORDS = ("share", "fraction", "probability", "proportion")   # columns that must sum to one, or stay in [0, 1]
MIN_COUNT = 5                                                      # smaller whole numbers may be structural


def world(model: Any, data: dict, seed: str, rel: float) -> dict:
    rng = random.Random(seed)
    out = copy.deepcopy(data)

    def move(v: Any, spec: dict) -> Any:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v == 0:
            return v
        if isinstance(v, int):
            new: float = round(v * (1 + rng.uniform(-rel, rel))) if abs(v) >= MIN_COUNT else v
        else:
            new = float(f"{v * (1 + rng.uniform(-rel, rel)):.4g}")
        lo, hi = spec.get("min"), spec.get("max")
        return v if (lo is not None and new < lo) or (hi is not None and new > hi) else new

    schema = model.schema()
    for table, spec in schema["tables"].items():
        keys = set(spec.get("key", []))
        for c, cs in spec["columns"].items():
            text = f"{c} {cs.get('label', '')} {cs.get('description', '')}".lower()
            if c in keys or cs.get("editable") is False or cs.get("type") not in ("number", "int", "integer", "float") \
                    or any(w in text for w in SHARE_WORDS):
                continue
            for row in out.get(table, []):
                if c in row:
                    row[c] = move(row[c], cs)
    return out
