"""Person-level resampling for human-v2. The unit of every draw is a player."""

from itertools import combinations
from math import ceil, comb
from random import Random
from statistics import median

# Exploratory assumptions, not estimates fitted to human records.
ALPHA = 0.05
MIN_PEOPLE = 8
TESTS = ("gap", "within")


class Draws:
    """Reuse assignments, never the data or results, across metrics of like size."""

    def __init__(self, seed, permutations, bootstrap, splits):
        self.random = Random(seed)
        self.permutations = permutations
        self.bootstrap = bootstrap
        self.splits = splits
        self.cache = {}

    def for_sizes(self, n, m):
        if (n, m) not in self.cache:
            self.cache[n, m] = self._make(n, m)
        return self.cache[n, m]

    def _make(self, n, m):
        rng = self.random
        people = list(range(n + m))
        exact = comb(n + m, n) <= self.permutations
        assignments = []
        if exact:
            for a in combinations(people, n):
                chosen = set(a)
                assignments.append((a, [i for i in people if i not in chosen]))
        else:
            for _ in range(self.permutations):
                rng.shuffle(people)
                assignments.append((people[:n], people[n:]))
        resamples = [
            (rng.choices(range(n), k=n), rng.choices(range(n, n + m), k=m))
            for _ in range(self.bootstrap)
        ]
        halves = []
        if n >= 2:
            human = list(range(n))
            for _ in range(self.splits):
                rng.shuffle(human)
                halves.append((human[: n // 2], human[n // 2 :]))
        return assignments, exact, resamples, halves


def _interval(values):
    if not values:
        return None
    values.sort()
    return [values[ceil(p * len(values)) - 1] for p in (0.05, 0.95)]


def _spread(people, distance, n):
    """Within-group mean distance and the absolute difference under relabelling."""
    size = len(people)
    pairs = [[None] * size for _ in people]
    complete = True
    for i, x in enumerate(people):
        for j in range(i):
            d = distance(x, people[j])
            pairs[i][j] = pairs[j][i] = d
            if d is None:
                complete = False

    def mean(group):
        if len(group) < 2:
            return None
        # A player with many comparable partners mustn't count extra.
        scores = []
        for i in group:
            row = pairs[i]
            known = [row[j] for j in group if row[j] is not None]
            if known:
                scores.append(sum(known) / len(known))
        return sum(scores) / len(scores) if scores else None

    human, sim = mean(range(n)), mean(range(n, size))
    within = {
        "human": human,
        "sim": sim,
        "ratio": sim / human if human and sim is not None else None,
    }

    def difference(a, b):
        x, y = mean(a), mean(b)
        return abs(x - y) if x is not None and y is not None else None

    if complete and size == 2 * n and n > 1:
        # In equal-sized groups the cross-group pairs cancel in the difference
        # of the row sums. This reduces each permutation from quadratic to linear.
        sums = [sum(x for x in row if x is not None) for row in pairs]
        total = sum(sums)

        def difference(a, b):
            return abs(2 * sum(map(sums.__getitem__, a)) - total) / (n * (n - 1))

    return within, difference


def estimate(human, sim, gap, distance, draws):
    """Report a descriptive interval separately from the two permutation tests."""
    n, m = len(human), len(sim)
    people = human + sim
    observed = gap(human, sim) if n and m else None
    within, difference = _spread(people, distance, n)
    result = {
        "gap": observed,
        "people": [n, m],
        "within": within,
        "split": {"median": None, "interval90": None, "count": 0},
        "bootstrap": {"interval90": None, "count": 0},
        "p": dict.fromkeys(TESTS),
        "adjusted": dict.fromkeys(TESTS),
    }
    if not n:
        return result
    assignments, exact, resamples, halves = draws.for_sizes(n, m)

    def sample(a, b):
        return gap(list(map(people.__getitem__, a)), list(map(people.__getitem__, b)))

    splits = [v for a, b in halves if (v := sample(a, b)) is not None]
    if splits:
        result["split"].update(
            median=median(splits), interval90=_interval(splits), count=len(splits)
        )
    if observed is None:
        return result
    values = [v for a, b in resamples if (v := sample(a, b)) is not None]
    result["bootstrap"].update(interval90=_interval(values), count=len(values))
    delta = difference(range(n), range(n, n + m))
    # Count an incomparable partition against rejection. Include the observed
    # labelling once for Monte Carlo draws; exact enumeration includes it already.
    gap_hits = spread_hits = int(not exact)
    for a, b in assignments:
        d = sample(a, b)
        if d is None or d >= observed - 1e-12:
            gap_hits += 1
        if delta is not None:
            diff = difference(a, b)
            if diff is None or diff >= delta - 1e-12:
                spread_hits += 1
    denominator = len(assignments) + int(not exact)
    result["p"]["gap"] = gap_hits / denominator
    if delta is not None:
        result["p"]["within"] = spread_hits / denominator
    return result


def classify(metrics):
    """Holm step-down adjustment with all seven pairs of hypotheses reserved."""
    tests = sorted(
        (p, name, key)
        for name, metric in metrics.items()
        for key, p in metric["p"].items()
        if p is not None
    )
    previous = 0.0
    family = len(TESTS) * len(metrics)
    for rank, (p, name, key) in enumerate(tests):
        previous = min(1.0, max(previous, (family - rank) * p))
        metrics[name]["adjusted"][key] = previous
    for m in metrics.values():
        reasons = m["reasons"]
        if min(m["people"]) < MIN_PEOPLE:
            reasons.append("few_people")
        if m["within"]["human"] == 0:
            reasons.append("zero_reference")
        if None in (m["gap"], m["within"]["human"], m["within"]["sim"]):
            reasons.append("not_estimable")
        if any(p is not None and p <= ALPHA for p in m["adjusted"].values()):
            m["status"] = "明显不同"
        elif reasons:
            m["status"] = "证据不足"
        else:
            m["status"] = "看不出不同"
