"""设备时钟换算。

校时凭证给出的偏移以秒为单位、加到设备本地时间上，并保留上下界：
真实时刻 ∈ [本地+offset_min, 本地+offset_max]。

选择规则：
1. 只取在截至日已登记、且有效区间覆盖该设备时刻的凭证；
2. 设备专属凭证优先于 ``*`` 组凭证；
3. 同范围（同为专属或同为组）有多个修订时，以 ``recorded`` 最新者为准；
4. 没有覆盖凭证时该时刻不可换算，调用方必须保留“不可换算”结论，
   不允许回退成裸设备时间。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from .intervals import Interval
from .tables import CalibrationRow, Materials


def select_calibration(materials: Materials, device: str,
                       moment: datetime) -> Optional[CalibrationRow]:
    candidates = [
        row for row in materials.calibrations
        if row.device in (device, "*")
        and row.valid_from <= moment < row.valid_to
    ]
    if not candidates:
        return None
    specific = [row for row in candidates if row.device == device]
    pool = specific if specific else candidates
    return max(pool, key=lambda row: (row.recorded, row.calibration))


def convert_device_time(materials: Materials, device: str,
                        moment: datetime) -> tuple[Optional[Interval], Optional[str]]:
    """返回（换算区间, 采用的校时凭证编号）；无覆盖凭证时为 (None, None)。"""
    chosen = select_calibration(materials, device, moment)
    if chosen is None:
        return None, None
    return Interval.point(moment).add_seconds(chosen.offset_min,
                                               chosen.offset_max), chosen.calibration
