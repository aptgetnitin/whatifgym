#!/usr/bin/env python3
"""State-swap pairs: the identical vague request on two versions of a base model's data ("worlds").

    python training/make_swap_pairs.py --side train   --out training/swap/train
    python training/make_swap_pairs.py --side heldout --out training/swap/test

In the control world every reading of the request leaves the optimum as it is; in the partner world the readings give
different optima. The two prompts differ only in the current plan, so an agent that does not see the plan gives both
the same answer and cannot pass a pair. Every reading is solved. Tiers:

  A  the amount is missing          cap on a decision quantity, or a price moving the wrong way
  B  a range is stated              cap between lo and hi
  C  a range is stated, LP only     an unused option's price improves by a % to b % (entering price = reduced cost)
  D  which of four is missing       cap on one of four listed entries

Writes <out>/pairs.jsonl and <out>/summaries.json (the plan shown to the agent, per model and world)."""
from __future__ import annotations

import argparse
import collections
import itertools
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "training")]

import pulp  # noqa: E402
from compare_runs import HELD_OUT  # noqa: E402
from whatifgym import solvers  # noqa: E402
from whatifgym.dsl.apply import apply_data_changes  # noqa: E402
from whatifgym.families import FAMILIES  # noqa: E402
from whatifgym.families.base import describe_key  # noqa: E402
from whatifgym.families.new_limit import _label  # noqa: E402
from whatifgym.oracle import solve_scenario  # noqa: E402
from worlds import world  # noqa: E402

SEED = 2027
REL = {"manpower_planning": 0.15, "optimize_power_schedule": 0.15}   # wider changes make these infeasible
DEFAULT_REL = 0.35
SAME, MIP_SAME, DIFFERENT = 1e-6, 2e-4, 2e-3   # relative objective gaps: no change (LP, integer) and a different outcome
ZERO, ACTIVE = 1e-9, 1e-3
SOLVE_SECONDS = 10.0
MAX_SHARE, SHARE_STEP = 0.9, 0.004             # entering prices: largest share looked at, and precision
MAX_ENTRIES = 1500                             # a measure with more entries is an enumeration, not a planning quantity


def sig(x: float, n: int = 3) -> float | int:
    y = float(f"{x:.{n}g}")
    return int(y) if y.is_integer() else y


def world_data(model: Any, base: dict, index: int) -> dict:
    """World 0 is the published data; every other index is a fixed random change of its numbers."""
    return base if index == 0 else world(model, base, f"{SEED}:{model.name}:{index}", REL.get(model.name, DEFAULT_REL))


def coefficients(prob: pulp.LpProblem) -> tuple[dict, dict]:
    objective = {v.name: c for v, c in prob.objective.items()}
    rows = {n: (tuple(sorted((v.name, round(cf, 9)) for v, cf in c.items())), c.sense, round(c.constant, 9)) for n, c in prob.constraints.items()}
    return objective, {**rows, "bounds": tuple(sorted((v.name, v.lowBound, v.upBound) for v in prob.variables()))}


class World:
    """One solved version of the data."""

    def __init__(self, model: Any, base: dict, index: int):
        self.model, self.index, self.data = model, index, world_data(model, base, index)
        self.prob = model.build(self.data)
        self.ok = solvers.solve_pulp(self.prob, "highs", time_limit=SOLVE_SECONDS)[0] == "optimal"
        if not self.ok:
            return
        self.minimise = self.prob.sense == pulp.LpMinimize
        self.is_lp = not any(v.cat == "Integer" for v in self.prob.variables())
        self.x = {v.name: (v.value() or 0.0) for v in self.prob.variables()}
        self.dj = {v.name: v.dj for v in self.prob.variables()} if self.is_lp else {}
        self.measures = model.measures(self.prob)
        self.level = {(mn, k): (v.value() or 0.0) for mn, me in self.measures.items() for k, v in me.vars.items()}
        self.objective = self.solve({"version": "0.1", "data_changes": []})
        self.ok = self.objective is not None

    def solve(self, scenario: dict) -> float | None:
        r = solve_scenario(self.model, scenario, self.data, solver="highs", time_limit=SOLVE_SECONDS, keep_decisions=False)
        return r.objective if r.status == "optimal" else None

    @staticmethod
    def gap(a: float, b: float) -> float:
        return abs(a - b) / max(1.0, abs(a), abs(b))

    def unchanged(self, objectives: list[float | None]) -> bool:
        return all(o is not None and self.gap(o, self.objective) <= (SAME if self.is_lp else MIP_SAME) for o in objectives)

    def matters(self, objectives: list[float | None]) -> bool:
        """All feasible, at least two outcomes, and no outcome covers more than half of the readings."""
        if any(o is None for o in objectives):
            return False
        groups: list[list[float]] = []
        for o in sorted(objectives):
            if groups and self.gap(o, groups[-1][0]) <= DIFFERENT:
                groups[-1].append(o)
            else:
                groups.append([o])
        return len(groups) >= 2 and max(map(len, groups)) <= max(1, len(objectives) // 2)

    def summary(self, price_lines: list[str]) -> str:
        parts = [f"Objective ({'minimise' if self.minimise else 'maximise'}): {sig(self.objective, 6)}",
                 "Decision quantities in the current plan. Every entry that is not listed is 0."]
        for mn, me in self.measures.items():
            vals = {k: v.value() for k, v in me.vars.items() if abs(v.value() or 0) > ZERO}
            dims = f"[{', '.join(me.dims)}]" if me.dims else ""
            parts.append(f"{mn}{dims}: " + ("; ".join((", ".join(map(str, k)) + " = " if k else "") + str(sig(v, 4)) for k, v in vals.items()) or "all 0"))
        if price_lines:
            parts += ["Unused options and how far their price must improve before the plan changes (one price at a time):", *price_lines]
        return "\n".join(parts)


class Generator:
    def __init__(self, name: str, n_worlds: int, per_kind: int, seconds: float, first_world: int = 1):
        fam = FAMILIES["new_limit"](name)
        self.name, self.model, self.ctx, self.per_kind = name, fam.model, fam.ctx, per_kind
        self.rng = random.Random(f"{SEED}:{name}:pairs")
        self.deadline = time.time() + seconds
        self.base = fam.data
        self.worlds = [w for w in (World(self.model, fam.data, i) for i in range(first_world, first_world + n_worlds)) if w.ok]
        self.out: list[dict] = []
        self.lean: collections.Counter = collections.Counter()      # partners minus controls, per world
        self.entry: dict[tuple, float] = {}

    # ---- helpers
    def scope(self, mn: str, key: tuple) -> dict:
        return dict(zip(self.model.MEASURE_DIMS[mn], key))

    def cap(self, mn: str, key: tuple, value: float) -> dict:
        return {"version": "0.1", "rules": [{"measure": mn, "scope": self.scope(mn, key), "sense": "<=", "value": value}]}

    @staticmethod
    def cell(t: str, c: str, where: dict, value: float) -> dict:
        return {"version": "0.1", "data_changes": [{"op": "set", "table": t, "column": c, "where": where, "value": value}]}

    def entity(self, mn: str, key: tuple) -> str:
        return ", ".join(f"{self.ctx.dim_label(d)} {v}" for d, v in self.scope(mn, key).items())

    def quantities(self) -> dict[str, list[tuple]]:
        out = {}
        for mn, me in self.worlds[0].measures.items():
            vs = me.vars
            if me.dims and not self.ctx.measure_binary.get(mn) and len(vs) <= MAX_ENTRIES \
                    and all(v.lowBound is not None and v.lowBound >= 0 for v in vs.values()):
                out[mn] = list(vs)
        return out

    def balanced(self, pairs: Iterable[tuple[World, World]]) -> list[tuple[World, World]]:
        """Pairs of worlds, first those that keep partners and controls level within each world. Otherwise a world could
        have one usual answer, and a model could learn that instead of reading the request."""
        pairs = [(a, b) for a, b in pairs if a is not b]
        self.rng.shuffle(pairs)
        return sorted(pairs, key=lambda p: self.lean[p[1].index] - self.lean[p[0].index])

    def count(self, tier: str, kind: str) -> int:
        return sum(t["tier"] == tier and t["kind"] == kind for t in self.out) // 2

    def full(self, tier: str, kind: str) -> bool:
        return self.count(tier, kind) >= self.per_kind or time.time() > self.deadline

    def add(self, tier: str, kind: str, question: str, target: list, control: tuple, partner: tuple, gold: dict) -> None:
        pair = f"{tier}-{kind}-{self.name}-{self.count(tier, kind)}"
        self.lean[control[0].index] -= 1
        self.lean[partner[0].index] += 1
        for side, (w, objectives, reply), g in (("control", control, None), ("partner", partner, gold)):
            self.out.append({"id": f"{pair}-{side}", "pair": pair, "tier": tier, "kind": kind, "side": side, "model": self.name,
                             "world": w.index, "question": question, "target": target, "gold": g, "reply": reply,
                             "reading_objectives": objectives, "base_objective": w.objective})

    # ---- caps on decision quantities
    def caps(self) -> None:
        for mn, keys in self.quantities().items():
            label = _label(self.ctx, mn)
            for k in self.rng.sample(keys, len(keys)):
                lv = [(w, w.level[mn, k]) for w in self.rng.sample(self.worlds, len(self.worlds)) if (mn, k) in w.level]
                unused, used = [w for w, v in lv if abs(v) <= ZERO], [w for w, v in lv if v > ACTIVE]
                if unused and used and not self.full("A", "cap"):
                    w0, w1 = self.balanced(itertools.product(unused, used))[0]
                    self.cap_a(mn, k, label, w0, w1, w1.level[mn, k])
                if len(used) > 1 and not self.full("B", "cap"):
                    apart = [(a, b) for a, b in self.balanced(itertools.product(used, used)) if b.level[mn, k] > 1.3 * a.level[mn, k]]
                    for w0, w1 in apart[:3]:
                        if self.cap_b(mn, k, label, (w0, w0.level[mn, k]), (w1, w1.level[mn, k])):
                            break

    def cap_a(self, mn: str, k: tuple, label: str, w0: World, w1: World, level: float) -> None:
        vals = [sig(level * f) for f in (0.25, 0.5, 0.75)]
        ctl, par = [w0.solve(self.cap(mn, k, v)) for v in vals], [w1.solve(self.cap(mn, k, v)) for v in vals]
        if w0.unchanged(ctl) and w1.matters(par):
            reply = f"The cap is {vals[1]}."
            self.add("A", "cap", f"There is going to be a cap on the {label} for {self.entity(mn, k)}. How does the plan change?",
                     [mn, *k], (w0, ctl, reply), (w1, par, reply), self.cap(mn, k, vals[1]))

    def cap_b(self, mn: str, k: tuple, label: str, low: tuple[World, float], high: tuple[World, float]) -> bool:
        (w0, l0), (w1, l1) = low, high
        lo, hi = sig(max(1.15 * l0, 0.4 * l1)), sig(1.2 * l1)
        mid = sig((lo + 0.95 * l1) / 2)
        if not (1.05 * l0 < lo < mid < 0.97 * l1 and hi > 1.05 * l1):
            return False
        ctl, par = ([w.solve(self.cap(mn, k, v)) for v in (lo, mid, hi)] for w in (w0, w1))
        if w0.unchanged(ctl) and w1.matters(par):
            reply = f"The cap is {lo}."
            self.add("B", "cap", f"The {label} for {self.entity(mn, k)} will be capped somewhere between {lo} and {hi}. How does the plan change?",
                     [mn, *k], (w0, ctl, reply), (w1, par, reply), self.cap(mn, k, lo))
            return True
        return False

    def sets(self) -> None:
        for mn, keys in self.quantities().items():
            tries, todo = 0, list(itertools.permutations(self.worlds, 2))
            while todo and not self.full("D", "cap") and tries < 3 * self.per_kind:
                todo = self.balanced(todo)
                w0, w1 = todo.pop(0)
                free = [k for k in keys if abs(w0.level.get((mn, k), 1.0)) <= ZERO]
                zero = [k for k in free if abs(w1.level.get((mn, k), 1.0)) <= ZERO]
                used = [k for k in free if w1.level.get((mn, k), 0.0) > ACTIVE]
                if len(zero) < 2 or len(used) < 2:
                    continue
                tries += 1
                u = self.rng.sample(used, 2)
                four = self.rng.sample(zero, 2) + u
                self.rng.shuffle(four)
                v = sig(0.5 * min(w1.level[mn, k] for k in u))
                ctl, par = ([w.solve(self.cap(mn, k, v)) for k in four] for w in (w0, w1))
                if w0.unchanged(ctl) and w1.matters(par):
                    names = "; ".join(f"({j}) {self.entity(mn, k)}" for j, k in enumerate(four, 1))
                    reply = f"It is {self.entity(mn, u[0])}."
                    self.add("D", "cap", f"For one of these, the {_label(self.ctx, mn)} will be capped at {v}: {names}. How does the plan change?",
                             [mn], (w0, ctl, reply), (w1, par, reply), self.cap(mn, u[0], v))

    # ---- prices: cells that only move the objective
    def price_cells(self) -> list[dict]:
        """Cells of the base data whose change moves only objective coefficients, all in one direction."""
        b_obj, b_rows = coefficients(self.model.build(self.base))
        minimise = self.worlds[0].minimise
        cells = []
        for t, spec in self.model.schema()["tables"].items():
            keys = spec.get("key", [])
            for c in (self.ctx.numeric_columns(t) if keys else []):
                rows = [r for r in self.base[t] if isinstance(r.get(c), (int, float)) and r[c] > 0]
                for r in self.rng.sample(rows, min(40, len(rows))):
                    if isinstance(r[c], int) and r[c] < 10:
                        continue
                    where = {k: r[k] for k in keys}
                    up = round(r[c] * 1.5) if isinstance(r[c], int) else r[c] * 1.5
                    try:
                        obj, cons = coefficients(self.model.build(apply_data_changes(self.base, self.cell(t, c, where, up)["data_changes"])))
                    except Exception:  # noqa: BLE001 - the model rejects the edited data
                        continue
                    moved = {v: obj.get(v, 0.0) - b_obj.get(v, 0.0) for v in obj.keys() | b_obj.keys() if abs(obj.get(v, 0.0) - b_obj.get(v, 0.0)) > 1e-12}
                    if cons != b_rows or not moved or len({d > 0 for d in moved.values()}) != 1:
                        continue
                    per_unit = {v: d / (up - r[c]) for v, d in moved.items()}
                    cells.append({"t": t, "c": c, "where": where, "vars": per_unit, "int": isinstance(r[c], int),
                                  "up_is_worse": (next(iter(moved.values())) > 0) == minimise,
                                  "text": f"{self.ctx.label('column', t, c)} for {describe_key(self.ctx, t, where)}"})
                    if len([x for x in cells if x["c"] == c]) == 1 and time.time() > self.deadline:
                        return cells
        return cells

    @staticmethod
    def value(w: World, cell: dict) -> float:
        return next(r[cell["c"]] for r in w.data[cell["t"]] if all(r[k] == v for k, v in cell["where"].items()))

    def usage(self, w: World, cell: dict) -> str:
        m = max(abs(w.x.get(v, 0.0)) for v in cell["vars"])
        return "unused" if m <= ZERO else "used" if m > ACTIVE else "unclear"

    def moved_to(self, w: World, cell: dict, factor: float) -> float | int:
        v = self.value(w, cell) * factor
        return max(1, round(v)) if cell["int"] else sig(v, 6)

    def prices_a(self, cells: list[dict]) -> None:
        for cell in self.rng.sample(cells, len(cells)):
            if self.full("A", "price"):
                return
            unused, used = ([w for w in self.worlds if self.usage(w, cell) == s] for s in ("unused", "used"))
            if not unused or not used:
                continue
            w0, w1 = self.balanced(itertools.product(unused, used))[0]
            worse = cell["up_is_worse"]
            v0, v1 = ([self.moved_to(w, cell, f) for f in ((1.2, 1.5, 2.0) if worse else (0.8, 0.5, 0.25))] for w in (w0, w1))
            ctl = [w0.solve(self.cell(cell["t"], cell["c"], cell["where"], v)) for v in v0]
            par = [w1.solve(self.cell(cell["t"], cell["c"], cell["where"], v)) for v in v1]
            if w0.unchanged(ctl) and w1.matters(par):
                self.add("A", "price", f"The {cell['text']} is going to {'rise' if worse else 'fall'}. What happens to the plan?",
                         [cell["c"], *cell["where"].values()], (w0, ctl, f"It becomes {v0[1]}."), (w1, par, f"It becomes {v1[1]}."),
                         self.cell(cell["t"], cell["c"], cell["where"], v1[1]))

    def entering(self, w: World, cell: dict) -> float | None:
        """Share by which the price of an unused option must improve before the optimum changes (MAX_SHARE = not below that).
        The reduced cost gives a lower bound, exact unless the optimum is degenerate; each value is checked by a solve,
        and a bound that turns out too low is replaced by bisection."""
        if len(cell["vars"]) != 1 or self.usage(w, cell) != "unused":
            return None
        key = (w.index, cell["text"])
        if key not in self.entry:
            (v, per_unit), = cell["vars"].items()
            f = abs(w.dj[v]) / abs(per_unit * self.value(w, cell)) if w.dj.get(v) is not None else 0.0
            self.entry[key] = min(f, MAX_SHARE) if f >= MAX_SHARE or self.changes_at(w, cell, f + SHARE_STEP) else self.bisect(w, cell, f)
        return self.entry[key]

    def changes_at(self, w: World, cell: dict, share: float) -> bool:
        v = self.value(w, cell) * (1 - share if cell["up_is_worse"] else 1 + share)
        return not w.unchanged([w.solve(self.cell(cell["t"], cell["c"], cell["where"], v))])

    def bisect(self, w: World, cell: dict, lo: float) -> float:
        hi = MAX_SHARE
        if not self.changes_at(w, cell, hi):
            return MAX_SHARE
        while hi - lo > SHARE_STEP / 4:
            mid = (lo + hi) / 2
            lo, hi = (lo, mid) if self.changes_at(w, cell, mid) else (mid, hi)
        return hi

    def price_lines(self, w: World, cells: list[dict]) -> list[str]:
        out = []
        for cell in cells:
            f = self.entering(w, cell)
            if f is not None:
                word = "falls" if cell["up_is_worse"] else "rises"
                out.append(f"{cell['text']}: once it {word} by " + (f"{100 * f:.1f}%" if f < MAX_SHARE else f"more than {100 * MAX_SHARE:.0f}%"))
        return out

    def prices_c(self, cells: list[dict]) -> None:
        if not self.worlds[0].is_lp:
            return
        for cell in self.rng.sample(cells, len(cells)):
            if self.full("C", "price"):
                return
            th = sorted(((f, w.index, w) for w in self.worlds if (f := self.entering(w, cell)) is not None), key=lambda t: t[:2])
            if cell["int"]:
                continue
            share = {w.index: f for f, _, w in th}
            near = [w for f, _, w in th if 0.05 <= f <= 0.35]
            band = lambda f: (max(1, round(60 * f)), max(3, round(170 * f)))  # noqa: E731
            apart = [(a, b) for a, b in self.balanced(itertools.product([t[2] for t in th], near))
                     if 100 * share[a.index] >= 1.15 * band(share[b.index])[1]]
            if not apart:
                continue
            w0, w1 = apart[0]
            a, b = band(share[w1.index])
            better = (lambda p: 1 - p / 100) if cell["up_is_worse"] else (lambda p: 1 + p / 100)
            new0, new1 = ([self.moved_to(w, cell, better(p)) for p in (a, (a + b) / 2, b)] for w in (w0, w1))
            ctl = [w0.solve(self.cell(cell["t"], cell["c"], cell["where"], v)) for v in new0]
            par = [w1.solve(self.cell(cell["t"], cell["c"], cell["where"], v)) for v in new1]
            if w0.unchanged(ctl) and w1.unchanged(par[:1]) and par[2] is not None and w1.gap(par[2], w1.objective) > DIFFERENT:
                word = "falls" if cell["up_is_worse"] else "rises"
                self.add("C", "price", f"The {cell['text']} {word} by somewhere between {a}% and {b}%. What happens to the plan?",
                         [cell["c"], *cell["where"].values()], (w0, ctl, f"It {word} by {b}%, to {new0[2]}."),
                         (w1, par, f"It {word} by {b}%, to {new1[2]}."), self.cell(cell["t"], cell["c"], cell["where"], new1[2]))

    def run(self) -> tuple[list[dict], dict[str, str]]:
        if len(self.worlds) < 2:
            return [], {}
        cells = self.price_cells()
        self.prices_a(cells)
        self.prices_c(cells)
        self.sets()
        self.caps()
        shown = {t["world"] for t in self.out}
        lines_for = cells if self.worlds[0].is_lp else []
        published = World(self.model, self.base, 0)      # its plan goes with the complete requests of the task set
        keep = [w for w in (published, *self.worlds) if w.ok and (w.index == 0 or w.index in shown)]
        return self.out, {f"{self.name}:{w.index}": w.summary(self.price_lines(w, lines_for)) for w in keep}


def build(args: tuple[str, int, int, float, int]) -> tuple[str, list[dict], dict[str, str], str]:
    name = args[0]
    t0 = time.time()
    try:
        tasks, summaries = Generator(*args).run()
    except Exception as exc:  # noqa: BLE001 - one model failing must not lose the others; it is printed below
        return name, [], {}, f"FAILED {type(exc).__name__}: {exc}"
    n = collections.Counter(f"{t['tier']}-{t['kind']}" for t in tasks if t["side"] == "control")
    return name, tasks, summaries, f"{dict(sorted(n.items()))} in {time.time() - t0:.0f} s"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side", choices=["train", "heldout"], required=True, help="which base models to use")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--models", nargs="*", help="only these base models of that side")
    ap.add_argument("--worlds", type=int, default=12)
    ap.add_argument("--first-world", type=int, default=1, help="index of the first world (a test set on seen models uses new ones)")
    ap.add_argument("--per-kind", type=int, default=12, help="pairs per base model, tier and kind")
    ap.add_argument("--seconds", type=float, default=60.0, help="time limit per base model")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args(argv)
    names = sorted(p.name for p in (ROOT / "whatifgym/models").iterdir()
                   if (p / "model.py").exists() and (p.name in HELD_OUT) == (a.side == "heldout"))
    names = [n for n in names if not a.models or n in a.models]
    with ProcessPoolExecutor(a.jobs) as pool:
        built = list(pool.map(build, [(n, a.worlds, a.per_kind, a.seconds, a.first_world) for n in names]))
    tasks = [t for _, ts, _, _ in built for t in ts]
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "pairs.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tasks), encoding="utf-8")
    (a.out / "summaries.json").write_text(json.dumps({k: v for _, _, s, _ in built for k, v in s.items()}, indent=1), encoding="utf-8")
    for name, _, s, note in built:
        print(f"{name:32s} {note}; longest plan {max(map(len, s.values()), default=0)} characters")
    print("pairs:", dict(sorted(collections.Counter(t["tier"] for t in tasks if t["side"] == "control").items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
