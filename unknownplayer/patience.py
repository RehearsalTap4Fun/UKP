"""A patience ledger kept by code, derived from recorded events. It never ends a run.

Because it is derived, one run can be replayed for any patience value.
Every number here is an assumption, not yet fitted to real players. The time
constants follow DXTS (Apache-2.0): five glances of 0.33 s, then 1.35 s to decide,
and one point for every 15 s.
"""

THINK_SECONDS = 3.0
SECONDS_PER_POINT = 15
NO_RESPONSE = 1
NO_RESPONSE_AGAIN = 2
BLOCKED = 2
INPUTS = {"click", "drag", "scroll", "nickname"}
GAINS = {"小进展": 1, "大进展": 3}
TYPES = {"急性子": 20, "普通": 50, "有耐心": 80}


def budget(patience):
    """Persona patience 0-100 to 4-20 points. The default 50 gives 12."""
    return round(4 + patience * 0.16)


def unanswered(before, event):
    """The player's own reading comes first. Unchanged pixels settle what it left open."""
    verdict = event.get("last_result")
    if verdict in {None, "不确定"}:
        return before["kind"] in INPUTS and not before["changed"]
    return verdict == "没反应"


def step_changes(events, start=0):
    """Yield (event, [(points, reason)]). Judgements made at a step concern the one before."""
    played = 0.0
    charged = 0
    silent = blocked = False
    before = pending = None
    for e in events[start:]:
        changes = []
        # Runs recorded before play time was separated have no usable time of their own.
        played += e.get("played", THINK_SECONDS + 1)
        due = int(played // SECONDS_PER_POINT)
        if due > charged:
            changes.append((charged - due, "时间"))
            charged = due
        if e.get("vision"):
            # Never settle a player's uncertainty using a different (full) picture.
            settled = (
                pending is not None
                and e.get("response_to") == pending["id"]
                and e.get("player") == pending.get("player")
                and e.get("attempt") == pending.get("attempt")
            )
            if settled:
                now = e.get("last_result") == "没反应"
                if now:
                    changes.append(
                        (
                            -(NO_RESPONSE_AGAIN if silent else NO_RESPONSE),
                            f"第 {pending['seq']} 步没反应",
                        )
                    )
                silent = now
                pending = None
            if e.get("input_sent"):
                pending = e
            if e["kind"] == "look" and not settled:
                # A look only accounts for a gain or obstacle when it first
                # settles the pending input. Time is always charged above.
                yield e, changes
                continue
        elif before:
            now = unanswered(before, e)
            if now:
                changes.append(
                    (-(NO_RESPONSE_AGAIN if silent else NO_RESPONSE), "上一步没反应")
                )
            silent = now
        now = e.get("issue") == "游戏阻碍"
        if now and not blocked:
            changes.append((-BLOCKED, "觉得被卡住"))
        blocked = now
        gain = GAINS.get(e.get("gain"))
        # One reward often takes several screens, like the heroes of a ten-pull.
        if gain and not (before and before.get("gain") == e["gain"]):
            changes.append((gain, e["gain"]))
        before = e
        yield e, changes


def replay(events, points, start=0):
    """Return (left after each step, first step where it ran out or None)."""
    left, leave, rows = points, None, []
    for e, changes in step_changes(events, start):
        for change, _ in changes:
            left = min(points, left + change)
        # What follows running out is kept for comparison, but patience doesn't revive.
        if left <= 0 and leave is None:
            leave = e["seq"]
        left = max(0, left) if leave is None else 0
        rows.append(
            dict(
                seq=e["seq"],
                left=left,
                changes=[dict(points=p, reason=r) for p, r in changes],
            )
        )
    return rows, leave


def ledger(task):
    events, start = task["events"], task.get("prior_steps") or 0
    points = budget(task["player"]["patience"])
    rows, leave = replay(events, points, start)
    return dict(
        max=points,
        left=rows[-1]["left"] if rows else points,
        leave=leave,
        steps=rows,
        others=[
            dict(name=name, leave=replay(events, budget(value), start)[1])
            for name, value in TYPES.items()
        ],
    )
