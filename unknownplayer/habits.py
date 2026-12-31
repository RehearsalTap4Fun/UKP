"""observed-v1: how long a player takes over an action, and how binding a guide feels.

The medians and spread are rounded from the intervals of two people, about 300 gaps,
both of whom already knew the game a little. They set a rhythm; they don't prove that
these players are like people. Waiting is unchanged: a person watching a fight pauses
far longer than one step, and the records don't yet say how that should be modelled.
Change the version before changing published numbers.
"""

import re
from math import exp, hypot
from random import Random

VERSION = "observed-v1"
CAPABILITY = "habits-observed-v1"
# Median seconds from one input to the next, the game's response included.
AGAIN, KNOWN, NEW, SCROLL = 0.75, 1.45, 1.8, 2.0
SPREAD = 0.5
SHORTEST, LONGEST = 0.3, 8.0
NEARBY = 0.06
SENT = ("click", "drag", "scroll", "nickname")

NOTE = """游戏里的引导、提示和高亮只是建议，不是命令。照着做、先点别处看看、还是跳过引导，由本人的性格、耐心和此刻的兴趣决定。看懂了就不必逐字读完，已经见过的弹窗可以很快点掉。对没见过的图标、标签或红点好奇时，可以先点开看看再回来。没有兴趣就不必为了多样而乱点。
"""


def observed(task):
    return task.get("habits") == VERSION


def _control(target):
    target = target or {}
    name = " ".join(re.sub(r"\d+", "#", target.get("text") or "").split())
    return (target.get("role"), name) if name else None


def seconds(task, action, target):
    """Drawn once per step from the task's own seed, so a replay costs the same."""
    if not observed(task) or action.kind not in ("click", "drag", "scroll"):
        return None
    sent = [e for e in task["events"] if e["kind"] in SENT and e.get("input_sent")]
    last = sent[-1] if sent else None
    control = _control(target)
    if action.kind == "scroll":
        middle = SCROLL
    elif last and hypot(action.x - last["x"], action.y - last["y"]) < NEARBY:
        middle = AGAIN
    elif control and any(_control(e.get("target")) == control for e in sent):
        middle = KNOWN
    else:
        # Careful readers linger on something new. The size of this is an assumption.
        middle = NEW * (0.8 + 0.4 * task["player"]["reading"] / 100)
    draw = Random(f"{task['id']}:{len(task['events'])}").gauss(0, SPREAD)
    return round(min(LONGEST, max(SHORTEST, middle * exp(draw))), 2)
