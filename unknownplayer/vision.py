"""limited-v1 and limited-v2. Only already redacted pixels and this player's receipts enter gaze selection."""

import io
import random
import re
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from math import hypot, log

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from .habits import CAPABILITY as HABITS
from .habits import VERSION as OBSERVED

# These geometry, salience, scene and timing constants are experimental assumptions,
# not estimates of eye movements. Change the version before changing published rules.
VERSION = "limited-v1"
# limited-v2 changes only what lies outside the clear regions. v1 reduces all of it to
# colour fields, so a bright framed button 100 px away is as invisible as one 700 px away.
GRADED = "limited-v2"
VERSIONS = (VERSION, GRADED)
# Blur sigma in page pixels: at the edge of a clear region, then per pixel beyond it.
# A person's acuity alone would blur less. The excess stands in for crowding, which
# stops people reading text beside other text. A text recogniser read nothing even at
# half this blur, but a vision model still could, so the model's own eye set the value.
# Chosen on rendered pages, not fitted to anyone.
EDGE_BLUR, BLUR_RATE, WIDEST = 4.5, 0.002, 5.5
PERSONAL_FEEDBACK = "personal-feedback-v1"
LOOK_SECONDS = 0.33
MAX_LOOKS = 2
CAPABILITIES = frozenset({"web", *VERSIONS, PERSONAL_FEEDBACK, HABITS})
FRAME = re.compile(r"[0-9]{4,}-(?:before|after|(?:before|view)-[0-9a-f]{16})\.png")
PERSONAL = re.compile(r"[0-9]{4,}-view-[0-9a-f]{16}\.png")


def limited(task):
    return task.get("vision_policy", "full") in VERSIONS


def personal_feedback(task):
    return (
        limited(task)
        and task.get("player_policy") == "feedback-v1"
        and task.get("feedback_source") == PERSONAL_FEEDBACK
    )


def compatible(task, capabilities):
    required = set(task.get("required", ["web"]))
    if task.get("feedback_source") is not None and not personal_feedback(task):
        return False
    if personal_feedback(task) != (PERSONAL_FEEDBACK in required):
        return False
    if task.get("habits") not in (None, OBSERVED):
        return False
    if (task.get("habits") == OBSERVED) != (HABITS in required):
        return False
    if limited(task):
        return (
            bool(task.get("vision_seed"))
            and set(VERSIONS) & required == {task["vision_policy"]}
            and required.issubset(capabilities)
        )
    return (
        task.get("vision_policy", "full") == "full"
        and not task.get("allow_look")
        and not set(VERSIONS) & required
        and required.issubset(capabilities)
    )


def views(task):
    """Include attempts which did not lead to a gameplay event."""
    for group in ("events", "rejections"):
        for row in task.get(group, []):
            if row.get("vision"):
                yield row["vision"]
    yield from task.get("unused_views", [])
    if task.get("decision_view"):
        yield task["decision_view"]


def view_files(task):
    return {v[k] for v in views(task) for k in ("before", "file")}


@lru_cache(maxsize=1024)
def _file_digest(path, size, modified, created):
    # The workbench polls the same immutable evidence frequently. Cache only
    # the digest and invalidate on file changes. Outbound checks read afresh.
    return sha256(path.read_bytes()).hexdigest()


def available(folder, record):
    view = record.get("vision") or {}
    name = view.get("file", "")
    if not PERSONAL.fullmatch(name):
        return False
    path = folder / name
    try:
        stat = path.stat()
        return (
            stat.st_size > 0
            and path.is_file()
            and not path.is_symlink()
            and _file_digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            == view.get("digest")
        )
    except OSError:
        return False


def region_limit(reading):
    return 2 + (reading >= 34) + (reading >= 67)


def inside(size, regions, x, y):
    """Use the exact game pixel rounding for input checks and mirrored reports."""
    w, h = size
    px, py = min(w - 1, round(w * x)), min(h - 1, round(h * y))
    return any(
        ((px - cx) / rx) ** 2 + ((py - cy) / ry) ** 2 <= 1 for cx, cy, rx, ry in regions
    )


def ellipse(size, point):
    w, h = size
    short = min(w, h)
    # Keep a short horizontal label readable, including on narrow portrait screens.
    rx = min(round(w * 0.36), max(108, round(short * 0.28)))
    ry = max(29, round(short * 0.08))
    return min(w - 1, round(point[0] * w)), min(h - 1, round(point[1] * h)), rx, ry


def salient_point(tile, stats, col, row):
    # A bar can straddle two cells. Aim towards its coarse colour contrast,
    # without inspecting text, control boundaries or unredacted pixels.
    background = stats.median
    mass = x = y = 0
    for j in range(12):
        for i in range(12):
            pixel = tile.getpixel((i, j))
            weight = max(0, max(abs(a - b) for a, b in zip(pixel, background)) - 16)
            x += (i + 0.5) * weight
            y += (j + 0.5) * weight
            mass += weight
    u, v = (x / mass, y / mass) if mass else (6, 6)
    return (col * 12 + u) / 36, (row * 12 + v) / 48


def peripheral(image):
    # Reduce first, then interpolate the broad colour fields; no readable outline layer.
    low = tuple(max(1, round(s / 18)) for s in image.size)
    return (
        image.resize(low, Image.Resampling.BOX)
        .filter(ImageFilter.GaussianBlur(0.72))
        .resize(image.size, Image.Resampling.BILINEAR)
    )


def graded(image, regions):
    """Text turns illegible at the edge of sight while frames keep their place."""
    w, h = image.size
    cell = 8
    size = (w + cell - 1) // cell, (h + cell - 1) // cell
    steps = 8
    ratio = WIDEST / EDGE_BLUR
    levels = []
    for j in range(size[1]):
        for i in range(size[0]):
            x, y = (i + 0.5) * cell, (j + 0.5) * cell
            beyond = float("inf")
            for cx, cy, rx, ry in regions:
                e = hypot((x - cx) / rx, (y - cy) / ry)
                gap = hypot(x - cx, y - cy) * (1 - 1 / e) if e > 1 else 0
                beyond = min(beyond, gap)
            sigma = min(WIDEST, EDGE_BLUR + BLUR_RATE * beyond)
            levels.append(round(255 * log(sigma / EDGE_BLUR) / log(ratio)))
    depth = Image.new("L", size)
    depth.putdata(levels)
    depth = depth.resize((size[0] * cell, size[1] * cell), Image.Resampling.BILINEAR)
    depth = depth.crop((0, 0, w, h))
    result = image.filter(ImageFilter.GaussianBlur(EDGE_BLUR))
    top = depth.getextrema()[1]
    for n in range(1, steps + 1):
        if top <= 255 * (n - 1) / steps:
            break
        blurred = image.filter(ImageFilter.GaussianBlur(EDGE_BLUR * ratio ** (n / steps)))
        mask = depth.point([min(255, max(0, v * steps - 255 * (n - 1))) for v in range(256)])
        result = Image.composite(blurred, result, mask)
    return result


def composite(image, surround, regions, masks):
    alpha = Image.new("L", image.size)
    # Each independent feather runs outwards. Overlap cannot dim another sharp centre.
    for cx, cy, rx, ry in regions:
        piece = Image.new("L", image.size)
        draw = ImageDraw.Draw(piece)
        for i in range(16, -1, -1):
            dx, dy = round(rx * (1 + i / 90)), round(ry * (1 + i / 90))
            draw.ellipse(
                (cx - dx, cy - dy, cx + dx, cy + dy), fill=255 - round(255 * i / 16)
            )
        alpha = ImageChops.lighter(alpha, piece)
    result = Image.composite(image, surround, alpha)
    draw = ImageDraw.Draw(result)
    for box in masks:
        draw.rectangle(box, fill="#263340")
    return result


@dataclass
class View:
    png: bytes
    size: tuple
    regions: list
    looks: int
    scene: object
    coarse: Image.Image
    changes: list
    continuous: bool

    def contains(self, x, y):
        return inside(self.size, self.regions, x, y)


class Gaze:
    """A private, disposable history. Preparing a candidate never advances the stream."""

    def __init__(self, seed, reading, policy=VERSION):
        self.policy = policy
        self.seed = seed
        self.count = region_limit(reading)
        self.step = 0
        self.last = None
        self.looks = 0
        self.focus = None
        self.inputs = []

    def observe(self, data, masks=(), scene=None):
        with Image.open(io.BytesIO(data)) as source:
            image = source.convert("RGB")
        w, h = image.size
        coarse = image.resize((36, 48), Image.Resampling.BOX)
        prev = self.last
        if prev and (prev.size != image.size or prev.scene != scene):
            prev = None
        diff = ImageChops.difference(coarse, prev.coarse) if prev else None
        # Global changes or a large new central panel invalidate coordinates.
        if diff and (
            max(ImageStat.Stat(diff).mean) > 24
            or max(ImageStat.Stat(diff.crop((8, 12, 28, 36))).mean) > 44
        ):
            prev = diff = None
        rng = random.Random(f"{self.seed}/{self.step}")
        candidates, changes = [], []
        for i in range(12):
            col, row = i % 3, i // 3
            box = (col * 12, row * 12, col * 12 + 12, row * 12 + 12)
            pixels = coarse.crop(box)
            tile = ImageStat.Stat(pixels)
            x, y = salient_point(pixels, tile, col, row)
            changed = max(ImageStat.Stat(diff.crop(box)).mean) > 10 if diff else False
            changes.append(changed)
            contrast = max(tile.stddev) / 90
            colour = (max(tile.mean) - min(tile.mean)) / 255
            score = (
                contrast
                + colour * 0.4
                + rng.random() * 0.48
                - 0.45 * hypot(x - 0.5, y - 0.5)
            )
            if prev:
                if changed:
                    score += -0.35 if prev.changes[i] else 0.55
                elif prev.contains(x, y):
                    score -= 0.65
                # Previously visited controls are location cues, never hidden labels.
                for age, (u, v) in enumerate(reversed(self.inputs)):
                    score += max(0, 1 - hypot(x - u, y - v) * 3) * 0.55 / (age + 1)
            candidates.append((score, (x, y)))
        regions = []
        if prev and self.focus is not None:
            regions.append(ellipse(image.size, self.focus))
        for _, point in sorted(candidates, reverse=True):
            area = ellipse(image.size, point)
            cx, cy, rx, ry = area
            if any(
                hypot((cx - x) / rx, (cy - y) / ry) < 1.05 for x, y, _, _ in regions
            ):
                continue
            regions.append(area)
            if len(regions) == self.count:
                break
        out = io.BytesIO()
        surround = (
            graded(image, regions) if self.policy == GRADED else peripheral(image)
        )
        composite(image, surround, regions, masks).save(out, "PNG")
        return View(
            out.getvalue(),
            (w, h),
            regions,
            self.looks if prev else 0,
            scene,
            coarse,
            changes,
            prev is not None,
        )

    def commit(self, view, event):
        self.step += 1
        self.last = view
        self.focus = None
        self.looks = view.looks
        if not view.continuous:
            self.inputs = []
        if event["kind"] == "look":
            self.focus = (event["x"], event["y"])
            self.looks += 1
        elif event["kind"] == "scroll":
            self.last = None
            self.inputs = []
            self.looks = 0
        elif event.get("input_sent"):
            self.inputs = [*self.inputs[-2:], (event["x"], event["y"])]
            self.looks = 0
