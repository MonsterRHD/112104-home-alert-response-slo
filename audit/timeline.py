"""坐席凭证的取舍与断线影响。

- 人工开始处理（started）与自动回执（auto）、接单（accepted）严格分开；
  服务响应只认 started，auto 再快也不算人工处理。
- 纠正凭证替换同一 (report, action) 的旧凭证（按 recorded 最新者生效），
  被替换凭证保留在轨迹里以便复核。
- ack 断线窗口内的自动回执数据源不可信：该 auto 凭证不能用于证明已收到，
  也不能用于动作先后比对；uplink 断线影响的是呼叫本身能否确认收到（在
  引擎里按 calls.receipt_state 与断线区间共同判定）。
"""
from __future__ import annotations

from dataclasses import dataclass

from .intervals import Interval
from .tables import Materials, OutageRow, SignoffRow

AUTO = "auto"
ACCEPTED = "accepted"
STARTED = "started"
ACK_FEED = "ack"
UPLINK_FEED = "uplink"


@dataclass(frozen=True)
class EffectiveSignoff:
    row: SignoffRow
    superseded_rows: tuple[SignoffRow, ...]
    degraded_by_outage: bool
    outage: OutageRow | None


def outages_for(materials: Materials, device: str, feed: str) -> list[OutageRow]:
    return [row for row in materials.outages
            if row.device == device and row.feed == feed]


def is_in_ack_outage(materials: Materials, device: str,
                     window: Interval) -> tuple[bool, OutageRow | None]:
    for outage in outages_for(materials, device, ACK_FEED):
        if window.intersects(outage.window):
            return True, outage
    return False, None


def effective_signoffs(materials: Materials, reports: tuple[str, ...]
                       ) -> dict[tuple[str, str], EffectiveSignoff]:
    """对同案涉及的每个 (report, action) 只保留截至日最新一版凭证。"""
    rows = [row for row in materials.signoffs if row.report in reports]
    grouped: dict[tuple[str, str], list[SignoffRow]] = {}
    for row in rows:
        grouped.setdefault((row.report, row.action), []).append(row)

    result: dict[tuple[str, str], EffectiveSignoff] = {}
    for key, versions in grouped.items():
        versions = sorted(versions, key=lambda r: (r.recorded, r.evidence))
        winner = versions[-1]
        device = materials.call(key[0]).device
        degraded, outage = is_in_ack_outage(materials, device, winner.window)
        result[key] = EffectiveSignoff(
            row=winner,
            superseded_rows=tuple(versions[:-1]),
            degraded_by_outage=degraded,
            outage=outage,
        )
    return result


def started_windows(items: dict[tuple[str, str], EffectiveSignoff]
                    ) -> list[tuple[EffectiveSignoff, Interval]]:
    return [(item, item.row.window)
            for (_, action), item in items.items() if action == STARTED]


def auto_windows(items: dict[tuple[str, str], EffectiveSignoff]
                 ) -> list[tuple[EffectiveSignoff, Interval]]:
    return [(item, item.row.window)
            for (_, action), item in items.items() if action == AUTO]
