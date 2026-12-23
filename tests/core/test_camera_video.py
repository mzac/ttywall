"""#283: smooth video is an opt-in page option; without it the 0.5 s floor stays."""
import pytest

from ttywall.core.camentry import parse_camera_page, parse_entry


def page(**kw):
    return {"scene": "cameras", "cameras": ["cam/a"], **kw}


def test_default_floor_unchanged():
    with pytest.raises(ValueError, match="video"):
        parse_camera_page(page(interval=0.2))
    with pytest.raises(ValueError, match="0.5"):
        parse_entry({"camera": "cam/a", "interval": 0.2})
    parse_camera_page(page(interval=0.5))


def test_video_allows_ten_pictures_a_second_for_one_camera():
    entries, _ = parse_camera_page(page(video=True, interval=0.1))
    assert len(entries) == 1
    entries, _ = parse_camera_page(page(video=True, cameras=[{"camera": "cam/a", "interval": 0.1}]))
    assert entries[0].interval == 0.1
    with pytest.raises(ValueError, match="0.1"):
        parse_camera_page(page(video=True, cameras=[{"camera": "cam/a", "interval": 0.05}]))


def test_video_is_for_at_most_four_cameras_and_a_boolean():
    assert len(parse_camera_page(page(video=True, interval=0.1, cameras=[f"cam/{i}" for i in range(4)]))[0]) == 4
    with pytest.raises(ValueError, match="1 to 4 cameras"):
        parse_camera_page(page(video=True, cameras=[f"cam/{i}" for i in range(5)]))
    with pytest.raises(ValueError, match="true or false"):
        parse_camera_page(page(video="yes"))
