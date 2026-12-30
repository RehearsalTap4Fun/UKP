"""Research-only annotations on completed reports. No model or player consumes them."""

from hashlib import sha256
from io import BytesIO
from typing import Literal

from PIL import Image, ImageChops, ImageFilter, ImageOps
from pydantic import Field

from .analysis import feedback_event
from .schema import Record
from .store import Conflict, dump
from .vision import FRAME, personal_feedback


class Verdict(Record):
    event: int = Field(strict=True, ge=1)
    review_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    achievement: Literal["met", "unmet", "unknown"]
    causation: Literal["yes", "no", "unknown"]


def capture(folder, event, side, size):
    """Only the bound redacted frame. Never substitute a personal image or a later action."""
    n = event["seq"]
    name = (
        f"{n:04d}-before-{event['id']}.png"
        if side == "before"
        else f"{n:04d}-after.png"
    )
    if name != event[side] or not FRAME.fullmatch(name):
        raise ValueError
    path = folder / name
    if folder.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError
    data = path.read_bytes()
    if sha256(data).hexdigest() != event["frame_record"][side]["digest"]:
        raise ValueError
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        if image.size != size:
            raise ValueError
        return image.convert("RGB")


def window(point, size, masks):
    x, y = point
    if not all(type(v) in (int, float) and 0 <= v <= 1 for v in point) or x == y == 0:
        return None
    w, h = size
    x, y = round(x * w), round(y * h)
    # Use the same local extent as the browser's click freshness comparison.
    box = max(0, x - 32), max(0, y - 16), min(w, x + 32), min(h, y + 16)
    for left, top, right, bottom in masks:
        if left < box[2] and box[0] < right and top < box[3] and box[1] < bottom:
            return None
    return box


# Experimental local-contrast requirements for showing a visual clue. They never
# influence focus, timing, verdicts, scoring or patience.
def signal(image):
    hist = image.histogram()
    return sum(hist[32:]) >= 8


def difference(a, b):
    channels = ImageChops.difference(a, b).split()
    return ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2])


def edges(patch):
    gray = ImageOps.grayscale(patch)
    return ImageChops.subtract(
        gray.filter(ImageFilter.MaxFilter(3)), gray.filter(ImageFilter.MinFilter(3))
    )


def classify(before, current):
    # A disappearing control, uniform flash or blank area isn't a new receipt.
    now = edges(current)
    if not signal(now):
        return "unknown"
    if not signal(difference(before, current)):
        return "existing"
    # A brightness pulse increases all stroke contrasts without adding a shape.
    prior = edges(before)
    added = ImageChops.subtract(now, prior)
    structure = ImageChops.subtract(
        ImageOps.autocontrast(now), ImageOps.autocontrast(prior)
    )
    return "new" if signal(ImageChops.darker(added, structure)) else "unknown"


def inspect(task, folder, original, observation):
    row = {
        "event": original["seq"],
        "observed": observation["seq"],
        "reaction": "unknown",
        "status": "unknown",
        "delayed": False,
        "achievement": "unknown",
        "causation": "unknown",
        "reason": "缺少完整、可核验的脱敏画面",
    }
    try:
        entries = [(original, "before"), (original, "after"), (observation, "before")]
        records = [e["frame_record"][side] for e, side in entries]
        build = task["build"]
        size = w, h = build["width"], build["height"]
        layouts = [r["layout"] for r in records]
        if original["kind"] == "scroll" or any(
            type(v) is not int or v != layouts[0] for v in layouts
        ):
            row["reason"] = "滚动、换页或画面位置无法对齐"
            return row
        before, after, current = [capture(folder, e, side, size) for e, side in entries]
        masks = [(x * w, y * h, u * w, v * h) for x, y, u, v in build.get("masks", ())]
        masks.extend(mask for r in records for mask in r["masks"])
        control = window((original["x"], original["y"]), size, masks)
        if control:
            changed = any(
                signal(difference(before.crop(control), img.crop(control)))
                for img in (after, current)
            )
            row["reaction"] = "changed" if changed else "unchanged"
        point = observation.get("evidence_point")
        evidence = observation["feedback"].get("evidence")
        if (
            not point
            or not isinstance(evidence, str)
            or not evidence.strip()
            or point == [0, 0]
        ):
            row["reason"] = "玩家未指出依据或位置"
            return row
        box = window(point, size, masks)
        if not box:
            row["reason"] = "依据位置无效或被遮罩覆盖"
            return row
        a, b, c = [img.crop(box) for img in (before, after, current)]
        row["point"] = point
        row["status"] = classify(a, c)
        row["delayed"] = row["status"] == "new" and not signal(difference(a, b))
        if row["status"] == "unknown":
            row["reason"] = "该处没有清晰的新图案，可能只是亮度变化或内容消失"
            return row
        row.pop("reason")
        binding = [
            task["id"],
            original["id"],
            observation["id"],
            point,
            original.get("expected"),
            evidence,
            [r["digest"] for r in records],
        ]
        row["review_id"] = sha256(dump(binding).encode()).hexdigest()
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        OverflowError,
        Image.DecompressionBombError,
    ):
        # A missing/invalid frame must never take down the rest of the report.
        pass
    return row


def feedback_checks(db, task, *, event=None):
    if not personal_feedback(task) or not task.get("report") or task["state"] != "done":
        return []
    folder = db.root / "frames" / task["id"]
    rows = []
    start = task.get("prior_steps") or 0
    for i in range(start, len(task["events"])):
        original = task["events"][i]
        if not original.get("input_sent") or (event is not None and i + 1 != event):
            continue
        observation = feedback_event(task, i)
        if not observation:
            continue
        row = inspect(task, folder, original, observation)
        if row.get("review_id"):
            mark = db.find("feedback_review", row["review_id"])
            if mark:
                row.update(achievement=mark["achievement"], causation=mark["causation"])
        rows.append(row)
    return rows


def save_verdict(db, task, verdict):
    rows = feedback_checks(db, task, event=verdict.event)
    if not rows or rows[0].get("review_id") != verdict.review_id:
        raise Conflict("画面或回评已变化，请重新载入报告")
    row = rows[0]
    if row["status"] != "new" and (
        verdict.achievement == "met" or verdict.causation == "yes"
    ):
        raise Conflict("原有内容不能证明这次操作成功或导致了该结果")
    # Never write research conclusions into the task. Continuations, devices
    # and all model requests read only the task journal and its original report.
    with db.tx():
        db.put(
            "feedback_review",
            {
                "id": verdict.review_id,
                "achievement": verdict.achievement,
                "causation": verdict.causation,
            },
        )
    return {**row, "achievement": verdict.achievement, "causation": verdict.causation}
