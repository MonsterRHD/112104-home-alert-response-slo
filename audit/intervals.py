"""时间区间与基本解析工具。

所有业务时间都是当地时间（UTC+08:00），全程用朴素 ``datetime`` 表达，
不做时区换算。凭证给出的时间上下界用 :class:`Interval` 保留，不压成单点。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterator, Optional


def parse_dt(value: str) -> Optional[datetime]:
    value = (value or "").strip()
    if not value:
        return None
    return datetime.fromisoformat(value)


def parse_day(value: str) -> Optional[date]:
    value = (value or "").strip()
    if not value:
        return None
    return date.fromisoformat(value)


def require_dt(value: str) -> datetime:
    result = parse_dt(value)
    if result is None:
        raise ValueError(f"缺少时间字段: {value!r}")
    return result


def require_day(value: str) -> date:
    result = parse_day(value)
    if result is None:
        raise ValueError(f"缺少日期字段: {value!r}")
    return result


@dataclass(frozen=True)
class Interval:
    """闭区间时间范围 [lo, hi]，上下界都保留。"""

    lo: datetime
    hi: datetime

    def __post_init__(self) -> None:
        if self.lo > self.hi:
            raise ValueError(f"区间上下界颠倒: {self.lo} > {self.hi}")

    @classmethod
    def point(cls, moment: datetime) -> "Interval":
        return cls(moment, moment)

    @classmethod
    def from_row(cls, earliest: str, latest: str) -> "Interval":
        lo = require_dt(earliest)
        hi = parse_dt(latest)
        return cls(lo, hi if hi is not None else lo)

    def add_seconds(self, lower: int, upper: int) -> "Interval":
        return Interval(self.lo + timedelta(seconds=lower),
                        self.hi + timedelta(seconds=upper))

    def width_seconds(self) -> int:
        return int((self.hi - self.lo).total_seconds())

    def is_point(self) -> bool:
        return self.lo == self.hi

    def intersects(self, other: "Interval") -> bool:
        return not (self.hi < other.lo or other.hi < self.lo)

    def contains(self, moment: datetime) -> bool:
        return self.lo <= moment <= self.hi


def subtract_seconds(window: Interval, lower: int, upper: int) -> Interval:
    """两个区间之差（秒）：[lo.lo - up.hi, lo.hi - up.lo]。"""
    return Interval(window.lo - timedelta(seconds=upper),
                    window.hi - timedelta(seconds=lower))


def earliest(intervals: list[Interval]) -> Optional[Interval]:
    if not intervals:
        return None
    return Interval(min(item.lo for item in intervals),
                    min(item.hi for item in intervals))


def latest(intervals: list[Interval]) -> Optional[Interval]:
    if not intervals:
        return None
    return Interval(max(item.lo for item in intervals),
                    max(item.hi for item in intervals))


def cut_at(window: Interval, limit: datetime) -> Optional[Interval]:
    if window.lo >= limit:
        return None
    return Interval(window.lo, min(window.hi, limit))


def iter_splits(points: list[datetime]) -> Iterator[tuple[datetime, datetime]]:
    ordered = sorted(set(points))
    for left, right in zip(ordered, ordered[1:]):
        if left < right:
            yield left, right
