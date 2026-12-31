"""The measured pace is an option. Without it every plan keeps its former timing."""

import statistics
from types import SimpleNamespace

import pytest
from test_continuation import setup
from test_vision import plan
from test_vision_runtime import Screen, run

from unknownplayer import habits
from unknownplayer.habits import CAPABILITY, NOTE, VERSION
from unknownplayer.store import Conflict, Store
from unknownplayer.vision import CAPABILITIES, compatible

def task(*events, key="t", reading=50):
    return dict(id=key, habits=VERSION, events=list(events), player={"reading": reading})


def tap(x=0.5, y=0.5, kind="click"):
    return SimpleNamespace(kind=kind, x=x, y=y)


def did(x, y, kind="click", name=""):
    target = {"text": name, "role": "button", "clickable": True}
    return dict(kind=kind, x=x, y=y, target=target, input_sent=kind != "wait")


def middle(events, action, **who):
    extra = {"prior_steps": who.pop("prior_steps", 0)}
    return statistics.median(
        habits.seconds({**task(*events, key=str(i), **who), **extra}, action)
        for i in range(400)
    )


HERE, THERE = did(0.5, 0.52), did(0.1, 0.1)
AGAIN, KNOWN, NEW = (pytest.approx(v, rel=0.12) for v in (0.7, 1.5, 1.65))


def test_pace_depends_on_the_place_and_varies_between_steps():
    assert middle([HERE], tap()) == AGAIN
    assert middle([HERE, did(0.9, 0.9, "look")], tap()) == AGAIN
    assert middle([HERE, THERE], tap()) == KNOWN
    assert middle([THERE], tap()) == NEW
    assert middle([], tap(), reading=100) > middle([], tap(), reading=0)
    draws = [habits.seconds(task(key=str(i)), tap()) for i in range(400)]
    assert min(draws) >= 0.3 and max(draws) <= 8
    assert statistics.stdev(draws) > 0.5
    assert draws[0] == habits.seconds(task(key="0"), tap())


def test_only_consecutive_taps_of_one_sitting_are_quick():
    assert middle([HERE, did(0.5, 0.5, "wait")], tap()) == KNOWN
    assert middle([did(0.5, 0.5, "scroll")], tap()) == NEW
    assert middle([HERE], tap(), prior_steps=1) == KNOWN
    assert middle([HERE], tap(kind="drag")) == KNOWN


def test_a_name_the_player_cannot_see_does_not_change_the_pace():
    for name in ("", "升 1 级", "工会"):
        row = [did(0.1, 0.1, name=name)]
        assert habits.seconds(task(*row), tap()) == habits.seconds(
            task(THERE), tap()
        )


def test_waiting_looking_naming_and_old_tasks_keep_their_timing():
    for kind in ("wait", "look", "nickname", "stop"):
        assert habits.seconds(task(), tap(kind=kind)) is None
    assert habits.seconds({**task(), "habits": None}, tap()) is None


@pytest.mark.parametrize("chosen", [None, VERSION])
def test_only_a_plan_that_asks_for_it_is_paced(tmp_path, chosen):
    class Slow(Screen):
        capabilities = CAPABILITIES

    rows = [dict(kind="click"), dict(kind="click"), dict(kind="wait")]
    options = {"habits": chosen} if chosen else {}
    done, _, _ = run(tmp_path, rows, adapter=Slow, **options)
    played = [e["played"] for e in done["events"]]
    assert done.get("habits") == chosen
    assert (CAPABILITY in done["required"]) is bool(chosen)
    assert played[2] >= 3
    if chosen:
        first = {**done, "events": []}
        assert played[0] == habits.seconds(first, tap())
    else:
        assert min(played) >= 3
    assert done["seconds"] == pytest.approx(sum(played))
    assert [e["elapsed"] for e in done["events"]][-1] == done["seconds"]


def test_a_device_without_it_never_takes_such_a_task(tmp_path):
    db = Store(tmp_path)
    db.publish(plan(habits=VERSION), "p")
    made = db.tasks()[0]
    assert compatible(made, CAPABILITIES)
    assert not compatible(made, CAPABILITIES - {CAPABILITY})
    assert not compatible({**made, "habits": None}, CAPABILITIES)
    assert not compatible({**made, "habits": "observed-v9"}, CAPABILITIES)
    db.db.close()


def test_a_continued_save_cannot_change_its_pace(tmp_path):
    db, following = setup(tmp_path)
    with pytest.raises(Conflict, match="节奏"):
        db.publish(following.model_copy(update={"habits": VERSION}), "next")
    db.publish(following, "next")
    assert all("habits" not in t for t in db.tasks("next"))
    db.db.close()


def test_an_old_request_keeps_its_signature():
    assert "habits" not in plan().model_dump()
    assert "建议" in NOTE
