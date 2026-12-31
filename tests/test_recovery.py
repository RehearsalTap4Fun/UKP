"""Coming back after an interruption: a half-typed name, and a model that fails once."""

import asyncio

import pytest
from test_gaze import card
from test_runtime import Fake, action, page_server, start
from test_vision import plan
from test_vision_runtime import Screen

from unknownplayer.gateway import Unavailable
from unknownplayer.store import Store
from unknownplayer.worker import Worker

IDENTITY = "原存档身份尚未确认"
NAME_BOX = "<input style='position:fixed;top:0;left:0;width:200px;height:40px'>"


class Script(Fake):
    """Each row is an action, or a failure to raise; afterwards it stops."""

    def __init__(self, *rows):
        self.rows, self.asked, self.messages = list(rows), 0, []

    async def decide(self, t, image):
        self.asked += 1
        self.messages.append(t["message"])
        row = self.rows.pop(0) if self.rows else dict(kind="stop")
        if isinstance(row, str):
            raise Unavailable(row, "模型不可用")
        return action(**row)


class Screens:
    """Counts how often the browser is opened. The name never shows on the page."""

    capabilities = Screen.capabilities

    def __init__(self):
        self.opened, self.sent, self.image = 0, [], card()

    def __call__(self, db, task):
        outer = self

        class Tab(Screen):
            async def __aenter__(self):
                outer.opened += 1
                self.image, self.sent = outer.image, outer.sent
                return self

            async def same_player(self):
                return False

        return Tab(db, task)


def play(folder, *visits, vision="full"):
    """Run one visit per script. Each `(rows, picture)` reopens the same task."""
    db, screens = Store(folder), Screens()
    db.publish(plan(steps=9, vision_policy=vision), "p")
    models = []
    for rows, picture in visits:
        screens.image = picture
        models.append(Script(*rows))
        task = db.tasks()[0]
        if task["state"] in ("waiting", "blocked"):
            task.update(state="queued", next=0)
            with db.tx():
                db.put("task", task)
        assert asyncio.run(Worker(db, models[-1], adapter=screens).tick())
    task = db.tasks()[0]
    db.db.close()
    return task, screens, models


NAME = dict(kind="nickname")
LOST = ("retry", "retry")
OPENING, INSIDE = card(), card(bg="#f0f0e0")


def kinds(task):
    return [e["kind"] for e in task["events"]]


@pytest.mark.parametrize("before", [[], [dict(kind="click")]])
@pytest.mark.parametrize("after", [[], [dict(kind="wait")]])
def test_a_name_typed_but_never_submitted_does_not_block_coming_back(
    tmp_path, before, after
):
    rows = [*before, NAME, *after, *LOST]
    task, screens, _ = play(tmp_path, (rows, OPENING), ([], OPENING))
    assert task["state"] == "done", task["message"]
    assert kinds(task) == [r["kind"] for r in [*before, NAME, *after]] + ["stop"]
    assert screens.opened == 2


def test_typing_it_again_and_losing_it_again_is_still_not_a_save(tmp_path):
    visit = ([NAME, *LOST], OPENING)
    task, screens, _ = play(tmp_path, visit, visit, ([], OPENING))
    assert task["state"] == "done", task["message"]
    assert kinds(task) == ["nickname", "nickname", "stop"] and screens.opened == 3


@pytest.mark.parametrize(
    "rows, picture",
    [
        ([NAME, dict(kind="click")], OPENING),  # perhaps submitted
        ([NAME, dict(kind="click"), NAME], OPENING),
        ([NAME], INSIDE),
    ],
)
def test_a_possible_save_still_needs_its_owner_confirmed(tmp_path, rows, picture):
    task, _, models = play(tmp_path, ([*rows, *LOST], OPENING), ([], picture))
    assert task["state"] == "blocked" and IDENTITY in task["message"]
    assert models[-1].asked == 0 and len(task["events"]) == len(rows)


def test_a_missing_picture_is_not_taken_as_the_same_page(tmp_path):
    play(tmp_path, ([NAME, *LOST], OPENING))
    for picture in tmp_path.glob("frames/*/0001-before*.png"):
        picture.unlink()
    db = Store(tmp_path)
    task = db.tasks()[0]
    task.update(state="queued", next=0)
    with db.tx():
        db.put("task", task)
    asyncio.run(Worker(db, Script(), adapter=Screens()).tick())
    assert IDENTITY in db.tasks()[0]["message"]
    db.db.close()


@pytest.mark.parametrize("vision", ["full", "limited-v1"])
def test_one_failed_answer_keeps_the_browser_open_and_costs_no_step(tmp_path, vision):
    rows = [dict(kind="click"), "retry", dict(kind="click"), "retry"]
    task, screens, (model,) = play(tmp_path, (rows, OPENING), vision=vision)
    assert task["state"] == "done", task["message"]
    # Failures apart from each other each get their own second chance.
    assert screens.opened == 1 and model.asked == 5
    assert kinds(task) == ["click", "click", "stop"] and len(screens.sent) == 3
    assert [e["seq"] for e in task["events"]] == [1, 2, 3]
    assert task["seconds"] == pytest.approx(sum(e["played"] for e in task["events"]))
    assert not task.get("skipped_count") and not task.get("rejections")
    assert "没有回应" in model.messages[2] and "没有回应" not in model.messages[1]


@pytest.mark.parametrize(
    "rows, asked, state",
    [
        (["retry", "retry"], 2, "waiting"),
        (["quota"], 1, "waiting"),
        (["retry", "quota"], 2, "waiting"),
        (["auth"], 1, "blocked"),
        (["blocked"], 1, "blocked"),
    ],
)
def test_a_lasting_failure_is_put_aside_as_before(tmp_path, rows, asked, state):
    task, screens, (model,) = play(tmp_path, (rows, OPENING))
    assert model.asked == asked and screens.opened == 1
    assert (task["state"], task["cause"]) == (state, rows[-1])
    assert task["events"] == [] and screens.sent == []
    if state == "waiting":
        wait = task["next"] - task["updated"]
        assert wait == pytest.approx(300 if rows[-1] == "quota" else 45, abs=5)


def test_a_real_page_that_forgot_the_typed_name_can_be_played_on(tmp_path):
    with page_server(NAME_BOX) as url:
        db, _ = start(tmp_path, url, steps=5)
        with db.tx():  # one player is enough
            for extra in db.tasks()[1:]:
                db.put("task", {**extra, "state": "cancelled"})
        name = dict(kind="nickname", x=0.2, y=0.02)
        asyncio.run(Worker(db, Script(name, *LOST)).tick())
        task = db.tasks()[0]
        assert task["state"] == "waiting" and kinds(task) == ["nickname"]
        task.update(state="queued", next=0)
        with db.tx():
            db.put("task", task)
        asyncio.run(Worker(db, Script()).tick())
        task = db.tasks()[0]
        db.db.close()
    assert task["state"] == "done", task["message"]
    assert kinds(task) == ["nickname", "stop"]
