from __future__ import annotations

from mediadedup.ui.progress_eta import ProgressEta, format_eta


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


def test_eta_is_estimated_from_completed_items() -> None:
    clock = FakeClock()
    eta = ProgressEta(clock)
    assert eta.update(1, 10, "盘点 a.jpg") == "正在估算…"
    clock.value = 2
    assert eta.update(2, 10, "盘点 b.jpg") == "约 16 秒"


def test_eta_resets_between_inventory_and_feature_phases() -> None:
    clock = FakeClock()
    eta = ProgressEta(clock)
    eta.update(1, 10, "盘点 a.jpg")
    clock.value = 1
    eta.update(2, 10, "盘点 b.jpg")
    clock.value = 2
    assert eta.update(1, 4, "提取特征 a.jpg") == "正在估算…"
    clock.value = 7
    assert eta.update(2, 4, "提取特征 b.jpg") == "约 10 秒"


def test_paused_time_is_not_counted() -> None:
    clock = FakeClock()
    eta = ProgressEta(clock)
    eta.update(1, 5, "提取特征 a.mp4")
    clock.value = 2
    eta.update(2, 5, "提取特征 b.mp4")
    eta.pause()
    clock.value = 102
    eta.resume()
    clock.value = 104
    assert eta.update(3, 5, "提取特征 c.mp4") == "约 4 秒"


def test_eta_duration_formatting() -> None:
    assert format_eta(0.2) == "少于 1 秒"
    assert format_eta(90) == "约 2 分钟"
    assert format_eta(3700) == "约 1 小时 2 分钟"

