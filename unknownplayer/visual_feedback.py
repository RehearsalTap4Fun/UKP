"""Check positive feedback against two personal images, never a full frame.

Tile sizes, margins and contrast thresholds are experimental assumptions. A
broad transition can be visible in the periphery even with disjoint fixations.
"""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

from .vision import inside

GRID = 8
CONTRAST = 32


@dataclass(frozen=True)
class Change:
    transition: tuple[int, ...] = ()
    detail: bool = False
    # A cell can corroborate a previous transition, never establish one alone.
    continued_cell: int | None = None

    @property
    def visible(self):
        return bool(self.transition) or self.detail


def _scene_change(before, now, old, new):
    # Compare only the periphery common to both player views. Leave a margin
    # around each ellipse for the feather in vision.composite.
    change = ImageChops.difference(before, now)
    draw = ImageDraw.Draw(change)
    for view in (old, new):
        for x, y, rx, ry in view["regions"]:
            dx, dy = round(rx * 1.2), round(ry * 1.2)
            draw.ellipse((x - dx, y - dy, x + dx, y + dy), fill="black")
    coarse = change.resize((GRID, GRID), Image.Resampling.BOX)
    cells = tuple(
        i for i, rgb in enumerate(coarse.get_flattened_data()) if max(rgb) >= CONTRAST
    )
    return cells if len(cells) >= 16 else ()


def _continued_cell(before, now, new, point):
    if point == (0, 0) or not inside(new["size"], new["regions"], *point):
        return None
    # Refocusing can mask a previously changed tile. Require its broad colour
    # to still differ from the input, even when the label is now legible.
    x, y = (min(GRID - 1, int(v * GRID)) for v in point)
    a, b = (
        im.resize((GRID, GRID), Image.Resampling.BOX).getpixel((x, y))
        for im in (before, now)
    )
    if max(abs(u - v) for u, v in zip(a, b)) >= CONTRAST:
        return y * GRID + x
    return None


def _clear_patch(view, box):
    left, top, right, bottom = box
    mask = Image.new("L", (right - left, bottom - top))
    draw = ImageDraw.Draw(mask)
    for x, y, rx, ry in view["regions"]:
        x, y = x - left, y - top
        draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=255)
    return mask


def _pattern(patch, mask):
    # Measure strokes relative to the local background. The same label pulsing
    # brighter or darker keeps its pattern, even if the contrast reverses.
    background = ImageStat.Stat(patch, mask).median
    distance = patch.point([abs(x - c) for c in background for x in range(256)])
    return background, ImageOps.autocontrast(distance, mask=mask)


def _detail_change(before, now, old, new, point):
    # Local detail must be comparable at the reported evidence location.
    # Mask away refocused pixels even when the point is near an ellipse edge.
    if not all(inside(v["size"], v["regions"], *point) for v in (old, new)):
        return False
    w, h = before.size
    x, y = min(w - 1, round(w * point[0])), min(h - 1, round(h * point[1]))
    left, top = min(max(0, x - 16), w - 32), min(max(0, y - 16), h - 32)
    box = (left, top, left + 32, top + 32)
    common = ImageChops.darker(_clear_patch(old, box), _clear_patch(new, box))
    if common.histogram()[255] < 16:
        return False
    a, b = before.crop(box), now.crop(box)
    old_colour, old_pattern = _pattern(a, common)
    new_colour, new_pattern = _pattern(b, common)
    # A solid status indicator can switch colour without changing shape.
    shift = [y - x for x, y in zip(old_colour, new_colour)]
    if max(shift) - min(shift) >= 64:
        return True
    raw = ImageChops.difference(a, b)
    pattern = ImageChops.difference(old_pattern, new_pattern)
    # Require both a real colour difference and a change of structure in
    # the same pixels. Small tiles retain a changed digit but suppress noise.
    signal = ImageChops.darker(raw, pattern.point(lambda value: value // 4))
    signal.paste((0, 0, 0), mask=ImageChops.invert(common))
    return any(high >= 16 for _, high in signal.reduce(4).getextrema())


def compare_views(old, new, prior_png, current_png, point=None, *, revisit=False):
    """Compare verified personal views. Without a claim, only record transitions."""
    if not old or not new or not prior_png or not current_png:
        return Change()
    if (
        tuple(old["size"]) != tuple(new["size"])
        or sha256(prior_png).hexdigest() != old["digest"]
        or sha256(current_png).hexdigest() != new["digest"]
    ):
        return Change()

    with (
        Image.open(BytesIO(prior_png)) as before,
        Image.open(BytesIO(current_png)) as now,
    ):
        if before.size != now.size or before.size != tuple(old["size"]):
            return Change()
        cells = _scene_change(before, now, old, new)
        if cells or point is None:
            return Change(transition=cells)
        if _detail_change(before, now, old, new, point):
            return Change(detail=True)
        if revisit:
            return Change(continued_cell=_continued_cell(before, now, new, point))
        return Change()


def visible_change(old, new, prior_png, current_png, point):
    """A change can support a player's claim. It cannot establish success by itself."""
    return compare_views(old, new, prior_png, current_png, point).visible
