"""How the rows of a child table are spread over the rows of its parent table.

A ``foreign_key`` column draws its values from the keys of the referenced table. By
default every parent is equally likely. ``ParentPicker`` adds what real data looks like:

- ``distribution``: ``uniform``, ``zipf`` (the n-th busiest parent gets ``1 / n**skew``
  of the weight) or ``pareto`` (heavy tailed weights, about 80/20 with ``skew = 1``).
- ``parents_pct``: only this share of the parents gets rows (some machines never report).
- ``min_per_parent``: every parent that gets rows gets at least this many, as soon as
  there are enough rows for it. Rows already in the table count.
- ``max_per_parent``: no parent gets more than this, rows already in the table included.

Which parents are busy is drawn from the seed, not taken from the key order, so the same
seed gives the same busy parents run after run.
"""

from __future__ import annotations

import bisect
import itertools
import math
import random
from collections.abc import Hashable, Sequence
from typing import Any

# Pareto shape that gives the classic 80/20 split; ``skew`` divides it.
PARETO_80_20 = 1.16


class ParentsFullError(ValueError):
    """Every parent already has ``max_per_parent`` rows."""


class ParentPicker:
    def __init__(
        self,
        values: Sequence[Any],
        params: dict[str, object],
        *,
        draw: random.Random,
        setup: random.Random,
        cap: int = 0,
        counts: dict[Any, int] | None = None,
    ) -> None:
        """``draw`` picks the parent of each row; ``setup`` decides once which parents are busy.

        ``cap`` overrides ``max_per_parent`` when lower (1 for a unique column), and
        ``counts`` are the rows each parent already has.
        """
        self.draw = draw
        distribution = str(params.get("distribution") or "uniform")
        skew = float(params.get("skew") or 1.0)  # type: ignore[arg-type]
        pct = float(params.get("parents_pct") or 100.0)  # type: ignore[arg-type]
        minimum = int(params.get("min_per_parent") or 0)  # type: ignore[call-overload]
        maximum = int(params.get("max_per_parent") or 0)  # type: ignore[call-overload]
        if cap:
            maximum = min(maximum, cap) if maximum else cap
        self.maximum = maximum
        self.counts: dict[Any, int] = {}
        for value, n in (counts or {}).items():
            self.counts[_key(value)] = n

        # The plain case keeps the exact draws of earlier versions: same seed, same data.
        self.simple = distribution == "uniform" and pct >= 100 and not minimum and not maximum
        self.values = list(values)
        if self.simple:
            return

        order = list(values)
        setup.shuffle(order)
        covered = order[: max(1, math.ceil(len(order) * pct / 100))]
        if distribution == "zipf":
            weights = [1 / (rank + 1) ** skew for rank in range(len(covered))]
        elif distribution == "pareto":
            weights = [setup.paretovariate(PARETO_80_20 / skew) for _ in covered]
        else:
            weights = [1.0] * len(covered)
        self.parents = covered
        self.weights = weights
        self._full: set[int] = set()
        self._rebuild()

        # Parents below the minimum come first, in random order, then the weighted draws.
        queue = [
            i
            for i, value in enumerate(covered)
            for _ in range(max(minimum - self.counts.get(_key(value), 0), 0))
        ]
        setup.shuffle(queue)
        self.queue = queue

    def pick(self) -> Any:
        if self.simple:
            return self.draw.choice(self.values)
        while self.queue:
            i = self.queue.pop()
            if self._take(i):
                return self.parents[i]
        while True:
            if not self._total:
                raise ParentsFullError(
                    f"every parent already has {self.maximum} rows (max per parent)"
                )
            i = bisect.bisect_right(self._cumulative, self.draw.random() * self._total)
            i = self._index[min(i, len(self._index) - 1)]
            if self._take(i):
                return self.parents[i]
            self._rebuild()  # that parent just became full

    def _take(self, i: int) -> bool:
        key = _key(self.parents[i])
        n = self.counts.get(key, 0)
        if self.maximum and n >= self.maximum:
            self._full.add(i)
            return False
        self.counts[key] = n + 1
        return True

    def _rebuild(self) -> None:
        if self.maximum:
            for i, value in enumerate(self.parents):
                if self.counts.get(_key(value), 0) >= self.maximum:
                    self._full.add(i)
        self._index = [i for i in range(len(self.parents)) if i not in self._full]
        self._cumulative = list(itertools.accumulate(self.weights[i] for i in self._index))
        self._total = self._cumulative[-1] if self._cumulative else 0.0


def _key(value: Any) -> Hashable:
    """Keys from the database and from the generator compare alike (e.g. 7 and Decimal(7))."""
    try:
        hash(value)
    except TypeError:
        return repr(value)
    return value
