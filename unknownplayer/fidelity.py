"""human-v2 diagnostics for two cohorts, computed entirely from supplied records.

compare() takes Store's human rows and natural-play task snapshots, not reports.
Give it both human groups to check for reuse. The caller must verify a common
starting state (or supply a matching "start" identifier on every record).
No control text, person code, model judgement or image leaves this module.
"""

import re
from collections import Counter
from dataclasses import dataclass
from itertools import accumulate, combinations, pairwise
from math import ceil, isfinite

from ._fidelity_stats import Draws, classify, estimate

INPUTS = ("click", "drag", "scroll", "nickname")
METRICS = ("leaving", "pace", "choice", "order", "breadth", "unresponsive", "miss")
# Exploratory information checks, not evidence for equivalence.
MIN_EXITS = 3
MAX_MISSING = 0.5


@dataclass(frozen=True)
class _Input:
    at: float
    kind: str
    control: tuple | None
    clickable: bool | None
    changed: bool | None


@dataclass(frozen=True)
class _Session:
    seconds: float
    left: bool
    inputs: tuple


def _number(value):
    if type(value) not in (float, int) or not isfinite(value) or value < 0:
        raise ValueError("invalid time")
    return value


def _input(event, at):
    kind = event["kind"]
    target = event.get("target") or {}
    role = str(target.get("role") or "").strip().lower()
    name = " ".join(re.sub(r"\d+", "#", target.get("text") or "").split())
    clickable = target.get("clickable")
    changed = event.get("changed")
    if (
        not isinstance(clickable, bool)
        or role in ("canvas", "iframe")
        or kind == "scroll"
    ):
        clickable = None
    if not isinstance(changed, bool):
        changed = None
    # Never use an input's contents, even if an old record provided them.
    if role in ("input", "textarea") or kind == "nickname":
        name = ""
    control = None
    if clickable and role and (name or role in ("input", "textarea")):
        control = (role, name)
    return _Input(at, kind, control, clickable, changed)


def _timeline(row, human):
    """Count every decision's time, but emit only actions actually sent."""
    last = 0
    previous = 0
    rejected = {r["decision"] for r in row.get("rejections", ()) if "decision" in r}
    for e in row["events"]:
        if human:
            at = _number(e.get("at"))
        else:
            decision = e.get("decision", previous + 1)
            if "decision" not in e:
                while decision in rejected:
                    decision += 1
            if type(decision) is not int or decision <= previous:
                raise ValueError("inconsistent decision order")
            if e.get("elapsed") is not None:
                at = _number(e["elapsed"])
            else:
                # A skipped decision consumes 3 s in Worker.skip_action, with
                # no event of its own. Its time is already in elapsed if present.
                skipped = decision - previous - 1
                if "decision" not in e and row.get("skipped_count", 0) > len(rejected):
                    raise ValueError("cannot place rejected inputs")
                at = round(last + 3 * skipped + _number(e.get("played")), 8)
            previous = decision
        if at < last or at > row["seconds"] + 1e-6:
            raise ValueError("input outside session")
        last = at
        if e.get("kind") in INPUTS and (human or e.get("input_sent", True) is True):
            yield _input(e, at)


def _end(row, human):
    if row.get("state") != "done":
        return "interrupted"
    if human:
        return row["end"] if row.get("end") in ("left", "limit") else "interrupted"
    return {
        "玩家主动结束": "left",
        "主动弃游": "left",
        "达到计划时长": "limit",
        "达到步数上限": "steps",
    }.get(row.get("finish"), "interrupted")


def _select(rows, human, group, blocked):
    excluded = Counter()
    first = {}
    groups = {}
    insiders = {r.get("person") for r in rows if human and r.get("insider")}
    for row in rows:
        if human:
            person = row.get("person")
            if person:
                groups.setdefault(person, set()).add(row.get("group"))
            if row.get("group") != group:
                excluded["group"] += 1
                continue
            if person in insiders:
                excluded["insider"] += 1
                continue
        else:
            person = (row.get("player") or {}).get("id")
            if (
                row.get("parent")
                or row.get("prior_steps")
                or row.get("source") not in (None, "sim")
            ):
                excluded["continuation"] += 1
                continue
            if row.get("mode") != "natural":
                excluded["targeted"] += 1
                continue
        if not isinstance(person, str) or not person.strip():
            excluded["missing_identity"] += 1
            continue
        when = "started" if human else "created"
        if person in first:
            excluded["duplicate"] += 1
            # Never replace an interrupted first attempt with a successful one.
            if (row.get(when, 0), row.get("id", "")) >= (
                first[person].get(when, 0),
                first[person].get("id", ""),
            ):
                continue
        first[person] = row
    if any({"tune", "check"} <= g for g in groups.values()):
        blocked.append("group_overlap")

    chosen = []
    # Stabilize the seed-to-person mapping across storage/query orderings.
    for person in sorted(first):
        row = first[person]
        end = _end(row, human)
        if end not in ("left", "limit"):
            excluded[end] += 1
            continue
        try:
            seconds = _number(row.get("seconds"))
            minutes = row.get("minutes")
            if minutes is not None and _number(minutes) == 0:
                raise ValueError("zero duration")
            inputs = tuple(_timeline(row, human))
        except (KeyError, TypeError, ValueError):
            excluded["invalid_time"] += 1
            continue
        chosen.append((row, _Session(seconds, end == "left", inputs)))
    return chosen, dict(excluded)


def _window(human_rows, sim_rows, horizon, same_start, blocked):
    builds = set()
    starts = set()
    limits = [horizon] if horizon is not None else []
    if not human_rows or not sim_rows:
        blocked.append("empty_group")
    for human, rows in ((True, human_rows), (False, sim_rows)):
        for row, _ in rows:
            build = row if human else row.get("build", {})
            if not human and build.get("id", row.get("project")) != row.get("project"):
                blocked.append("different_build")
            key = (row.get("project"), build.get("version"), build.get("revision"))
            if not all(key):
                blocked.append("unknown_build")
            builds.add(key)
            starts.add(row.get("start"))
            if row.get("minutes") is not None:
                limits.append(60 * row["minutes"])
    if len(builds) > 1:
        blocked.append("different_build")
    if not same_start and (not starts or not all(starts)):
        blocked.append("unconfirmed_start")
    if len(starts - {None}) > 1:
        blocked.append("different_start")
    if not limits:
        blocked.append("no_horizon")
        return None
    return min(limits)


def _cohort(selected, horizon, excluded):
    people = []
    unknown_target = unknown_change = total = 0
    for _, row in selected:
        stop = min(row.seconds, horizon) if horizon is not None else row.seconds
        actions = tuple(a for a in row.inputs if a.at <= stop)
        people.append(_Session(stop, row.left and row.seconds <= stop, actions))
        total += len(actions)
        unknown_target += sum(
            a.clickable is None for a in actions if a.kind != "scroll"
        )
        unknown_change += sum(a.changed is None for a in actions if a.kind == "click")
    return people, {
        "people": len(people),
        "inputs": total,
        "excluded": excluded,
        "unknown": {"target": unknown_target, "changed": unknown_change},
    }


def _profile(person, ticks):
    actions = person.inputs
    intervals = [round(y.at - x.at, 8) for x, y in pairwise(actions)]
    controls = [e.control for e in actions if e.control]
    targets = [e for e in actions if e.kind != "scroll"]
    clicks = [e for e in actions if e.kind == "click"]
    known = [e for e in clicks if e.clickable is not None]
    possible = [e for e in clicks if e.clickable is not False]
    settled = [e for e in possible if e.clickable and e.changed is not None]
    breadth = []
    seen = set()
    i = 0
    for at in ticks:
        while i < len(actions) and actions[i].at <= at:
            if actions[i].control:
                seen.add(actions[i].control)
            i += 1
        breadth.append(len(seen) if person.left or person.seconds >= at else None)
    order = tuple(dict.fromkeys(controls))
    # A known miss isn't an unknown control; an anonymous button, however,
    # cannot be matched to any other button just because its role is the same.
    missing = sum(
        e.clickable is None or (e.clickable and not e.control) for e in targets
    )
    unknown = missing / len(targets) if targets else 0
    features = {
        "leaving": (person.seconds, person.left),
        "pace": _frequencies(intervals),
        "choice": _frequencies(controls),
        "order": order if len(order) >= 3 else None,
        "breadth": tuple(breadth)
        if (not unknown or controls) and breadth[0] is not None
        else None,
        "unresponsive": sum(not e.changed for e in settled) / len(settled)
        if settled
        else None,
        "miss": sum(not e.clickable for e in known) / len(known) if known else None,
    }
    missing_rates = {
        "choice": unknown,
        "order": unknown,
        "breadth": unknown,
        "unresponsive": 1 - len(settled) / len(possible) if possible else 0,
        "miss": 1 - len(known) / len(clicks) if clicks else 0,
    }
    return features, missing_rates


def _frequencies(values):
    return {v: count / len(values) for v, count in Counter(values).items()} or None


def _mean(rows):
    return sum(rows) / len(rows)


def _columns(rows):
    return (sum(col) / len(rows) for col in zip(*rows))


def _maximum(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def _total_variation(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / 2


def _absolute(a, b):
    return abs(a - b)


def _group_mean_gap(distance):
    return lambda a, b: distance(_columns(a), _columns(b))


def _distributions(a, b, pace):
    # Work in per-person proportions; a hundred taps weigh as much as two.
    support = sorted({k for dist in a + b for k in dist})
    distance = _maximum if pace else _total_variation

    def vector(row):
        values = (row.get(k, 0) for k in support)
        return tuple(accumulate(values) if pace else values)

    return (
        list(map(vector, a)),
        list(map(vector, b)),
        _group_mean_gap(distance),
        distance,
    )


def _survival(group, times):
    """Kaplan-Meier estimates and risk sets just before each requested instant."""
    samples = sorted(group)
    remaining = len(samples)
    survival, i = 1.0, 0
    for at in times:
        while i < len(samples) and samples[i][0] <= at:
            t = samples[i][0]
            before = remaining
            exits = 0
            while i < len(samples) and samples[i][0] == t:
                exits += samples[i][1]
                remaining -= 1
                i += 1
            survival *= 1 - exits / before
        risk = before if i and samples[i - 1][0] == at else remaining
        # Once all survivors are censored we know no more about the tail.
        yield (survival if risk or not survival else None), risk


def _known_difference(a, b):
    return abs(a - b) if a is not None and b is not None else None


def _leaving(a, b, ticks, metric):
    times = sorted({0, *ticks, *(s[0] for s in a + b)})
    curve = []
    for t, (x, nx), (y, ny) in zip(times, _survival(a, times), _survival(b, times)):
        curve.append(
            {
                "at": t,
                "human": x,
                "sim": y,
                "gap": _known_difference(x, y),
                "human_risk": nx,
                "sim_risk": ny,
            }
        )
    metric["curve"] = curve
    metric["points"] = [p for p in curve if p["at"] in ticks]
    metric["events"] = [sum(left for _, left in g) for g in (a, b)]
    if min(metric["events"]) < MIN_EXITS:
        metric["reasons"].append("few_exits")

    if all(left or seconds == ticks[-1] for seconds, left in a + b):
        # With only administrative censoring, KM is the mean of the
        # individual survival indicators. No repeated life tables needed.
        exits = sorted({0, *(t for t, left in a + b if left)})

        def indicators(person):
            end, left = person
            return tuple(int(not left or end > t) for t in exits)

        return (
            list(map(indicators, a)),
            list(map(indicators, b)),
            _group_mean_gap(_maximum),
            _maximum,
        )

    def gap(h, s):
        return max(
            abs(x - y)
            for (x, _), (y, _) in zip(_survival(h, times), _survival(s, times))
            if x is not None and y is not None
        )

    def distance(x, y):
        stop = min(x[0], y[0])
        return int((x[1] and x[0] <= stop) != (y[1] and y[0] <= stop))

    return a, b, gap, distance


def _breadth(a, b, ticks, metric):
    def curve(rows):
        if not rows:
            yield from (None for _ in ticks)
            return
        for col in zip(*rows):
            known = [v for v in col if v is not None]
            yield _mean(known) if known else None

    def gap(x, y):
        diffs = [abs(i - j) for i, j in zip(x, y) if i is not None and j is not None]
        return _mean(diffs) if diffs else None

    metric["points"] = [
        {"at": t, "human": x, "sim": y, "gap": _known_difference(x, y)}
        for t, x, y in zip(ticks, curve(a), curve(b))
    ]
    if all(None not in row for row in a + b):
        return a, b, _group_mean_gap(gap), gap
    return a, b, lambda x, y: gap(curve(x), curve(y)), gap


def _inversions(a, b):
    positions = {key: i for i, key in enumerate(a)}
    common = [positions[k] for k in b if k in positions]
    size = len(common)
    if size < 3:
        return None
    seen = inversions = 0
    for pos in common:
        inversions += (seen >> (pos + 1)).bit_count()
        seen |= 1 << pos
    return inversions * 2 / (size * (size - 1))


def _order(a, b, result):
    # When everyone touched the same controls, averaging across player pairs
    # is equivalent to comparing the two probabilities of each ordering.
    if a and b and len(a[0]) <= 32 and all(set(x) == set(a[0]) for x in a + b):
        pairs = list(combinations(a[0], 2))

        def vector(row):
            positions = {key: i for i, key in enumerate(row)}
            return tuple(int(positions[x] < positions[y]) for x, y in pairs)

        def inverse(x, y):
            return sum(i * (1 - j) + j * (1 - i) for i, j in zip(x, y)) / len(pairs)

        return (
            list(map(vector, a)),
            list(map(vector, b)),
            _group_mean_gap(inverse),
            inverse,
        )

    # Sparse overlap: average over comparable partners, then over players.
    # Index by the distinct orders once, not by the number of taps.
    orders = list(dict.fromkeys(a + b))
    index = {row: i for i, row in enumerate(orders)}
    table = [[_inversions(x, y) for y in orders] for x in orders]

    def side(x, y):
        scores = []
        for i in x:
            row = table[i]
            valid = [row[j] for j in y if row[j] is not None]
            if valid:
                scores.append(_mean(valid))
        return _mean(scores) if scores else None

    def gap(x, y):
        first = side(x, y)
        return (first + side(y, x)) / 2 if first is not None else None

    h, s = [index[x] for x in a], [index[y] for y in b]
    # Eligibility depends on the OTHER group. Recompute overlap for each
    # permutation; only count actual cross-group partners for the report.
    result["comparable"] = [
        sum(any(table[i][j] is not None for j in others) for i in group)
        for group, others in ((h, s), (s, h))
    ]
    return h, s, gap, lambda i, j: table[i][j]


def _metric(name, cohorts, ticks, draws):
    result = {"reasons": []}
    a, b = [[f[name] for f, _ in people if f[name] is not None] for people in cohorts]
    result["missing"] = [
        _mean([rates.get(name, 0) for _, rates in people]) for people in cohorts
    ]
    if max(result["missing"]) > MAX_MISSING:
        result["reasons"].append("missing_majority")

    if name == "leaving":
        args = _leaving(a, b, ticks, result)
    elif name in ("pace", "choice"):
        args = _distributions(a, b, name == "pace")
    elif name == "order":
        args = _order(a, b, result)
    elif name == "breadth":
        args = _breadth(a, b, ticks, result)
    else:
        args = (a, b, lambda x, y: abs(_mean(x) - _mean(y)), _absolute)
    result.update(estimate(*args, draws))
    if "comparable" in result:
        result["people"] = result.pop("comparable")
    if name == "order" and result["gap"] is None:
        result["reasons"].append("common_controls")
    return result


def compare(
    humans,
    tasks,
    *,
    group="tune",
    same_start=False,
    horizon=None,
    seed=20261231,
    permutations=999,
    bootstrap=399,
    splits=99,
):
    """Compare one cohort with fresh natural runs. Times are in seconds.

    Result rows use [human, simulated] for pair-valued counts and missing
    fractions. The split is a reference only. '看不出不同' never establishes
    equivalence. The two p-values test a large gap and differing dispersion
    under exchangeability, with a fixed 14-test Holm adjustment.
    """
    if group not in ("tune", "check"):
        raise ValueError("group must be tune or check")
    if not isinstance(same_start, bool):
        raise TypeError("same_start must be a boolean")
    if type(seed) is not int:
        raise TypeError("seed must be an integer")
    if horizon is not None and not _number(horizon):
        raise ValueError("horizon must be positive")
    if any(type(v) is not int or v < 1 for v in (permutations, bootstrap, splits)):
        raise ValueError("draw counts must be positive integers")
    blocked = []
    h, hx = _select(list(humans), True, group, blocked)
    s, sx = _select(list(tasks), False, group, blocked)
    stop = _window(h, s, horizon, same_start, blocked)
    human, h_info = _cohort(h, stop, hx)
    sim, s_info = _cohort(s, stop, sx)
    metrics = {}
    blocked = list(dict.fromkeys(blocked))
    result = {
        "standard": "human-v2",
        "group": group,
        "horizon": stop,
        "human": h_info,
        "sim": s_info,
        "sampling": {
            "seed": seed,
            "permutations": permutations,
            "bootstrap": bootstrap,
            "splits": splits,
        },
        "blocked": blocked,
        "metrics": metrics,
    }
    draws = Draws(seed, permutations, bootstrap, splits)
    if blocked:
        for name in METRICS:
            metrics[name] = dict(
                **estimate([], [], None, None, draws),
                status="证据不足",
                reasons=blocked.copy(),
            )
        return result
    ticks = [*range(30, ceil(stop), 30), stop]
    cohorts = [[_profile(p, ticks) for p in players] for players in (human, sim)]
    for name in METRICS:
        metrics[name] = _metric(name, cohorts, ticks, draws)
    classify(metrics)
    return result
