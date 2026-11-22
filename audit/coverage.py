"""值守面积与交接生效范围。

口径（题面）：
- 同一 claim 的新资料替换旧资料（按 recorded 最新者生效）；
- 同区同时有重叠声明且责任方不同时，不能默认任何一方优先，保留为重叠不确定；
- 值守站交班以交接生效凭证（claim 的起止）为准；坐席先点接单（accepted）
  不转移责任，本模块完全不看接单凭证；
- 没有任何 claim 覆盖的时间段是无归属缺口，同样保留为不确定区间，
  不自动塞给平台——平台只在它自己的 claim 生效时担责。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from .intervals import Interval, iter_splits
from .tables import ClaimRow, Materials

DETERMINISTIC = "deterministic"      # 唯一责任方
OVERLAP = "overlap"                  # 多方同时声明，责任不唯一
UNATTRIBUTED = "unattributed"        # 无有效值守范围


@dataclass(frozen=True)
class CoverageSegment:
    window: Interval
    kind: str
    teams: tuple[str, ...]           # deterministic 时恰有一个；缺口为空

    @property
    def team(self) -> Optional[str]:
        return self.teams[0] if self.kind == DETERMINISTIC else None


class Coverage:
    def __init__(self, materials: Materials):
        # 同一 claim 只保留 recorded 最新的一版。
        latest: dict[str, ClaimRow] = {}
        for row in materials.claims:
            old = latest.get(row.claim)
            if old is None or row.recorded >= old.recorded:
                latest[row.claim] = row
        self._claims = list(latest.values())
        self._by_area: dict[str, list[ClaimRow]] = {}
        for row in self._claims:
            self._by_area.setdefault(row.area, []).append(row)

    def active_claims(self, area: str, moment: datetime) -> list[ClaimRow]:
        return [row for row in self._by_area.get(area, [])
                if row.starts <= moment < row.ends]

    def coverage_at(self, area: str, moment: datetime) -> CoverageSegment:
        teams = tuple(sorted({row.team for row in self.active_claims(area, moment)}))
        return self._segment(moment, moment, teams)

    def partition(self, area: str, window: Interval) -> list[CoverageSegment]:
        """把时间区间切成责任状态一致的小段（含缺口与重叠段）。"""
        bounds = [window.lo, window.hi]
        for row in self._by_area.get(area, []):
            # claim 端点落在待切区间内（含边界）都要成为切点，否则与窗口
            # 端点重合的交接时刻会被漏掉，造成无归属误判。
            if window.lo <= row.starts <= window.hi:
                bounds.append(row.starts)
            if window.lo <= row.ends <= window.hi:
                bounds.append(row.ends)
        segments: list[CoverageSegment] = []
        if window.is_point():
            teams = tuple(sorted({row.team
                                  for row in self.active_claims(area, window.lo)}))
            return [self._segment(window.lo, window.hi, teams)]
        for left, right in iter_splits(bounds):
            mid = left + (right - left) / 2
            teams = tuple(sorted({row.team for row in self.active_claims(area, mid)}))
            segments.append(self._segment(left, right, teams))
        return segments

    def deadline_owner(self, area: str, deadline: datetime) -> CoverageSegment:
        """超时归到截止时刻的责任方；不唯一时返回可能范围而非猜一方。"""
        return self.coverage_at(area, deadline)

    @staticmethod
    def _segment(lo: datetime, hi: datetime, teams: tuple[str, ...]) -> CoverageSegment:
        if len(teams) == 1:
            kind = DETERMINISTIC
        elif len(teams) > 1:
            kind = OVERLAP
        else:
            kind = UNATTRIBUTED
        return CoverageSegment(Interval(lo, hi), kind, teams)
