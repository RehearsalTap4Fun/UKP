"""Offline paired fixtures, independent of a game, credentials or model service."""

import io

import pytest
from PIL import Image, ImageChops, ImageDraw


def card(size=(440, 820), bg="#182641", color="#c06030"):
    image = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 70, 128, 100), color)
    draw.rectangle((100, 135, 123, 160), "#263340")
    for x in range(20, size[0] - 20, 4):
        draw.line((x, 208, x, 223), "white", 2)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def test_composite_preserves_center_masks_and_fine_detail_only_in_clear_area():
    from unknownplayer.vision import composite, ellipse, peripheral

    original = Image.open(io.BytesIO(card()))
    area = ellipse(original.size, (0.5, 0.265))
    result = composite(original, peripheral(original), [area], [(100, 135, 123, 160)])
    assert result.size == original.size
    assert (
        result.crop((128, 207, 312, 224)).tobytes()
        == original.crop((128, 207, 312, 224)).tobytes()
    )
    assert result.crop((100, 135, 124, 161)).getcolors() == [(624, (38, 51, 64))]
    outer = result.crop((21, 210, 56, 221))
    assert max(hi - lo for lo, hi in outer.getextrema()) < 30
    # Fixed peripheral input: changing a distant label cannot change one output pixel.
    changed = original.copy()
    ImageDraw.Draw(changed).text((10, 600), "299", fill="white")
    masked = composite(changed, peripheral(original), [area], [(100, 135, 123, 160)])
    assert ImageChops.difference(result, masked).getbbox() is None


@pytest.mark.parametrize(
    "reading, count", [(0, 2), (33, 2), (34, 3), (66, 3), (67, 4), (100, 4)]
)
def test_same_person_same_history_same_view_and_no_other_player_state(reading, count):
    from unknownplayer.vision import Gaze

    a, b = Gaze("seed-a", reading), Gaze("seed-a", reading)
    other = Gaze("seed-b", reading)
    frame = card()
    first = a.observe(frame)
    assert len(first.regions) == count
    assert first.png == a.observe(frame).png
    other.commit(other.observe(frame), {"kind": "look", "x": 0.9, "y": 0.9})
    assert first.png == b.observe(frame).png
    for eye in (a, b):
        eye.commit(first, {"kind": "look", "x": 0.04, "y": 0.92})
    second = a.observe(frame)
    assert len(second.regions) == count and second.contains(0.04, 0.92)
    assert second.regions == b.observe(frame).regions
    assert second.png == b.observe(frame).png


def test_scene_break_scroll_and_resize_discard_requested_points_and_reset_streak():
    from unknownplayer.vision import Gaze

    f = card()
    eye = Gaze("reader", 20)
    for i in range(2):
        v = eye.observe(f)
        assert v.looks == i
        eye.commit(v, {"kind": "look", "x": 1, "y": 1})
    v = eye.observe(f)
    assert v.contains(1, 1) and v.looks == 2
    assert eye.observe(card(bg="white")).looks == 0
    assert eye.observe(card((820, 440))).looks == 0
    assert eye.observe(f, scene=1).looks == 0
    eye.commit(v, {"kind": "wait"})
    assert eye.observe(f).looks == 2
    eye.commit(eye.observe(f), {"kind": "scroll", "x": 0.5, "y": 0.7})
    assert eye.observe(f).looks == 0


def test_edges_and_fine_input_use_the_exact_sent_ellipses():
    from unknownplayer.vision import Gaze

    eye = Gaze("reader", 0)
    v = eye.observe(card())
    x, y, _, _ = v.regions[0]
    assert v.contains(x / 440, y / 820)
    for px in range(0, 440, 20):
        for py in range(0, 820, 20):
            inside = any(
                ((px - cx) / w) ** 2 + ((py - cy) / h) ** 2 <= 1
                for cx, cy, w, h in v.regions
            )
            assert v.contains(px / 440, py / 820) == inside


@pytest.mark.parametrize("size", [(440, 820), (820, 440)])
def test_contrast_band_between_cells_gets_a_useful_center(size):
    from unknownplayer.vision import Gaze

    w, h = size
    image = Image.new("RGB", size, "#142235")
    draw = ImageDraw.Draw(image)
    draw.rectangle((w // 2 - 90, h // 2 - 21, w // 2 + 90, h // 2 + 21), "#ffb621")
    buf = io.BytesIO()
    image.save(buf, "PNG")
    view = Gaze("band", 0).observe(buf.getvalue())
    assert view.contains(0.5, 0.5)
    assert all(view.contains(0.5 + offset / w, 0.5) for offset in (-75, 75))


def test_continuously_flashing_tile_has_less_weight_than_a_single_change():
    from unknownplayer.vision import Gaze

    def frame(value):
        image = Image.new("RGB", (360, 480))
        ImageDraw.Draw(image).rectangle((0, 0, 119, 119), value)
        output = io.BytesIO()
        image.save(output, "PNG")
        return output.getvalue()

    dark, light = frame("#000000"), frame("#565656")

    def selected(seed, first):
        gaze = Gaze(seed, 0)
        for data in (first, dark):
            gaze.commit(gaze.observe(data), {"kind": "wait"})
        v = gaze.observe(light)
        assert v.continuous
        return v.contains(1 / 6, 1 / 8)

    assert sum(selected(i, light) for i in range(8)) < sum(
        selected(i, dark) for i in range(8)
    )


def contrast(image, box):
    from PIL import ImageStat

    return ImageStat.Stat(image.convert("L").crop(box)).stddev[0]


def test_graded_view_keeps_a_far_frame_and_shares_v1_gaze_exactly():
    from unknownplayer.vision import GRADED, Gaze, composite, graded, peripheral

    page = Image.new("RGB", (440, 820), "#15100e")
    draw = ImageDraw.Draw(page)
    draw.rectangle((361, 6, 431, 34), "#1d1613", "#c8b890", 2)
    draw.rectangle((372, 14, 420, 26), "#c8b890")
    draw.rectangle((80, 760, 186, 819), "#3a2a20", "#e0a840", 3)
    regions = [(130, 700, 123, 35)]
    box = (355, 0, 437, 40)
    assert contrast(graded(page, regions), box) > 2 * contrast(peripheral(page), box)
    # Nothing outside is left as sharp as it was, even right beside the clear edge.
    near = (80, 750, 186, 775)
    assert contrast(graded(page, regions), near) < 0.95 * contrast(page, near)
    mask = (361, 6, 431, 34)
    covered = composite(page, graded(page, regions), regions, [mask])
    assert covered.crop((361, 6, 432, 35)).getcolors() == [(71 * 29, (38, 51, 64))]

    data = card()
    old, new = Gaze("seed", 80), Gaze("seed", 80, GRADED)
    for kind in ("look", "click", "scroll"):
        a, b = old.observe(data), new.observe(data)
        assert a.regions == b.regions and a.png != b.png
        event = dict(kind=kind, x=0.5, y=0.3, input_sent=kind != "look")
        old.commit(a, event)
        new.commit(b, event)


def test_graded_blur_never_sharpens_with_distance_and_ignores_far_regions():
    from unknownplayer.vision import graded

    page = Image.new("RGB", (440, 820), "black")
    draw = ImageDraw.Draw(page)
    for y in range(0, 820, 40):
        draw.rectangle((0, y, 440, y + 11), "white")
    seen = graded(page, [(220, 100, 123, 35)])
    bands = [contrast(seen, (200, y, 240, y + 40)) for y in range(140, 780, 80)]
    assert all(b <= a + 0.5 for a, b in zip(bands, bands[1:])) and bands[0] > bands[-1]
