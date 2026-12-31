"""observed-v1: how long a player takes over an action, and how binding a guide feels.

The medians and spread are rounded from the intervals of two people, about 300 gaps,
both of whom already knew the game a little. They set a rhythm; they don't prove that
these players are like people. Waiting is unchanged: a person watching a fight pauses
far longer than one step, and the records don't yet say how that should be modelled.
This is the player's clock only. The page's own timers keep running at their real speed
while the model decides, so an interval here can be shorter than the page needed.
Change the version before changing published numbers.
"""

from math import exp, hypot
from random import Random

VERSION = "observed-v1"
CAPABILITY = "habits-observed-v1"
# Median seconds from one input to the next, the game's response included.
AGAIN, KNOWN, NEW, SCROLL = 0.7, 1.5, 1.65, 2.0
SPREAD = 0.5
SHORTEST, LONGEST = 0.3, 8.0
NEARBY = 0.06
PLACED = ("click", "drag", "nickname")

NOTE = """游戏里的引导、提示和高亮只是建议，不是命令。照着做、先点别处看看、还是跳过引导，由本人的性格、耐心和此刻的兴趣决定。看懂了就不必逐字读完，已经见过的弹窗可以很快点掉。对没见过的图标、标签或红点好奇时，可以先点开看看再回来。没有兴趣就不必为了多样而乱点。
"""


def observed(task):
    return task.get("habits") == VERSION


def _near(action, event):
    return hypot(action.x - event["x"], action.y - event["y"]) < NEARBY


def seconds(task, action):
    """Drawn once per step from the task's own seed, so a replay costs the same.

    Uses only where this player has tapped. What the page calls the control isn't
    something they can always see, so it must not change how long they take.
    """
    if not observed(task) or action.kind not in ("click", "drag", "scroll"):
        return None
    events = task["events"]
    # Looking again is part of the same moment. Waiting, scrolling or coming back
    # to a save is not: the next tap is a fresh decision. A tap that was held back
    # never becomes an event, so it doesn't break a run of taps either.
    now = [e for e in events[task.get("prior_steps") or 0 :] if e["kind"] != "look"]
    last = now[-1] if now else None
    if action.kind == "scroll":
        middle = SCROLL
    elif (
        action.kind == "click"
        and last
        and last["kind"] == "click"
        and _near(action, last)
    ):
        middle = AGAIN
    elif any(e["kind"] in PLACED and _near(action, e) for e in events):
        middle = KNOWN
    else:
        # Careful readers linger on something new. The size of this is an assumption.
        middle = NEW * (0.8 + 0.4 * task["player"]["reading"] / 100)
    draw = Random(f"{task['id']}:{len(events)}").gauss(0, SPREAD)
    return round(min(LONGEST, max(SHORTEST, middle * exp(draw))), 2)
