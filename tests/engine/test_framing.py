from scriptcut.engine import framing


def test_same_shape_is_kept_as_recorded():
    assert framing.crop_rect(1920, 1080, 16, 9) is None
    assert framing.export_filters([{"width": 1920, "height": 1080}], (1920, 1080)) == [None]


def test_crop_follows_the_position_and_stays_inside():
    assert framing.crop_rect(1920, 1080, 9, 16, 0) == (0, 0, 606, 1080)
    assert framing.crop_rect(1920, 1080, 9, 16, 1) == (1314, 0, 606, 1080)
    x, y, w, h = framing.crop_rect(1080, 1920, 16, 9, 0.5)
    assert (x, w, h) == (0, 1080, 606) and y == 656


def test_a_crop_is_never_enlarged():
    assert framing.output_size(3840, 2160, 9, 16) == (1080, 1920)
    assert framing.output_size(1920, 1080, 9, 16) == (606, 1080)
    assert framing.output_size(1920, 1080, 1, 1) == (1080, 1080)


def test_clips_of_other_sizes_end_at_one_size():
    clips = [{"width": 1920, "height": 1080}, {"width": 1080, "height": 1920}, {"width": 3840, "height": 2160}]
    filters = framing.export_filters(clips, (1920, 1080))
    assert filters[0] is None
    assert filters[1].startswith("crop=1080:606:0:656,scale=1920:1080")
    assert filters[2].startswith("scale=1920:1080")


def test_preview_crop_skips_the_black_bars():
    # An upright clip inside a landscape preview takes the middle 31.6 percent of the width.
    x, y, w, h = framing.preview_crop({"width": 1080, "height": 1920}, (1280, 720), (1080, 1920))
    assert (y, h) == (0, 1) and abs(w - 405 / 1280) < 1e-4 and abs(x - (1 - w) / 2) < 1e-4
