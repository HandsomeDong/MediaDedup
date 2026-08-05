from __future__ import annotations

import time
from collections.abc import Callable


def format_eta(seconds: float) -> str:
    """Format an approximate remaining duration without implying false precision."""
    seconds = max(0, int(round(seconds)))
    if seconds < 1:
        return "少于 1 秒"
    if seconds < 60:
        return f"约 {seconds} 秒"
    minutes = (seconds + 30) // 60
    if minutes < 60:
        return f"约 {minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    if minutes == 0:
        return f"约 {hours} 小时"
    return f"约 {hours} 小时 {minutes} 分钟"


class ProgressEta:
    """Small EWMA estimator that resets when a scan changes phase or total."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._phase: str | None = None
        self._total = 0
        self._last_done = 0
        self._last_time = clock()
        self._seconds_per_item: float | None = None
        self._paused = False
        self.last_text = "正在估算…"

    def update(self, done: int, total: int, description: str) -> str:
        now = self._clock()
        phase = description.split(maxsplit=1)[0] if description.strip() else ""
        if phase != self._phase or total != self._total or done < self._last_done:
            self._phase = phase
            self._total = total
            self._last_done = done
            self._last_time = now
            self._seconds_per_item = None
        elif not self._paused and done > self._last_done:
            sample = max(0.0, now - self._last_time) / (done - self._last_done)
            self._seconds_per_item = (sample if self._seconds_per_item is None
                                      else self._seconds_per_item * 0.75 + sample * 0.25)
            self._last_done = done
            self._last_time = now

        if total > 0 and done >= total:
            self.last_text = "即将完成"
        elif self._seconds_per_item is None:
            self.last_text = "正在估算…"
        else:
            self.last_text = format_eta(self._seconds_per_item * max(0, total - done))
        return self.last_text

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False
        self._last_time = self._clock()
