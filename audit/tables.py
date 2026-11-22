"""只读交换资料的载入与截至日过滤。

``recorded`` 是台账可见日：只使用 ``recorded <= as_of`` 的凭证，
模拟月报签发日当时确实能看到的资料，使旧月报与更正在同一套代码上可复算。
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from .intervals import Interval, require_day, require_dt

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data"


@dataclass(frozen=True)
class DeviceRow:
    device: str
    household: str
    valid_from: date
    valid_to: date
    area: str


@dataclass(frozen=True)
class CallRow:
    report: str
    device: str
    device_time: datetime
    receipt_state: str
    recorded: date


@dataclass(frozen=True)
class LinkRow:
    version: str
    left: str
    right: str
    relation: str
    recorded: date


@dataclass(frozen=True)
class SignoffRow:
    evidence: str
    report: str
    action: str
    team: str
    window: Interval
    recorded: date


@dataclass(frozen=True)
class CalibrationRow:
    calibration: str
    device: str
    valid_from: datetime
    valid_to: datetime
    offset_min: int
    offset_max: int
    recorded: date


@dataclass(frozen=True)
class OutageRow:
    device: str
    feed: str
    window: Interval
    recorded: date


@dataclass(frozen=True)
class ClaimRow:
    claim: str
    area: str
    team: str
    starts: datetime
    ends: datetime
    recorded: date


@dataclass(frozen=True)
class WindowRow:
    window: str
    starts: date
    ends: date
    as_of: date
    slo_seconds: int
    min_pass_fraction: float
    min_review_calls: int


@dataclass(frozen=True)
class NoticeRow:
    notice: str
    window: str
    subject: str
    owner: str
    delivered: date
    status: str


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@dataclass
class Materials:
    """某个截至日可见的全部资料。"""

    as_of: date
    devices: list[DeviceRow]
    calls: list[CallRow]
    links: list[LinkRow]
    signoffs: list[SignoffRow]
    calibrations: list[CalibrationRow]
    outages: list[OutageRow]
    claims: list[ClaimRow]
    windows: list[WindowRow]
    notices: list[NoticeRow]
    _call_index: dict[str, CallRow] = field(default_factory=dict)

    def call(self, report: str) -> CallRow:
        return self._call_index[report]

    def window(self, name: str) -> WindowRow:
        for row in self.windows:
            if row.window == name:
                return row
        raise KeyError(name)

    def area_of(self, device: str, moment: datetime) -> Optional[str]:
        """按设备登记期取面积；登记期内别名不复用，命中唯一。"""
        for row in self.devices:
            if row.device != device:
                continue
            if row.valid_from <= moment.date() <= row.valid_to:
                return row.area
        return None


def _visible(rows: Iterable[dict[str, str]], as_of: date,
             key: Callable[[dict[str, str]], str] = lambda r: r["recorded"]
             ) -> list[dict[str, str]]:
    return [row for row in rows if require_day(key(row)) <= as_of]


def load_materials(as_of: date, data_dir: Path | str = DEFAULT_DATA) -> Materials:
    data_dir = Path(data_dir)
    devices = [
        DeviceRow(r["device"], r["household"], require_day(r["valid_from"]),
                  require_day(r["valid_to"]), r["area"])
        for r in _read(data_dir / "device_registry.csv")
    ]
    call_rows = [
        CallRow(r["report"], r["device"], require_dt(r["device_time"]),
                r["receipt_state"], require_day(r["recorded"]))
        for r in _visible(_read(data_dir / "calls.csv"), as_of)
    ]
    links = [
        LinkRow(r["version"], r["left"], r["right"], r["relation"],
                require_day(r["recorded"]))
        for r in _visible(_read(data_dir / "incident_links.csv"), as_of)
    ]
    signoffs = [
        SignoffRow(r["evidence"], r["report"], r["action"], r["team"],
                   Interval.from_row(r["earliest"], r["latest"]),
                   require_day(r["recorded"]))
        for r in _visible(_read(data_dir / "timing_signoffs.csv"), as_of)
    ]
    calibrations = [
        CalibrationRow(r["calibration"], r["device"], require_dt(r["valid_from"]),
                       require_dt(r["valid_to"]), int(r["offset_min"]),
                       int(r["offset_max"]), require_day(r["recorded"]))
        for r in _visible(_read(data_dir / "calibration.csv"), as_of)
    ]
    outages = [
        OutageRow(r["device"], r["feed"],
                  Interval.from_row(r["opened"], r["closed"]),
                  require_day(r["recorded"]))
        for r in _visible(_read(data_dir / "outages.csv"), as_of)
    ]
    claims = [
        ClaimRow(r["claim"], r["area"], r["team"], require_dt(r["starts"]),
                 require_dt(r["ends"]), require_day(r["recorded"]))
        for r in _read(data_dir / "shift_claims.csv")
        if require_day(r["recorded"]) <= as_of
    ]
    windows = [
        WindowRow(r["window"], require_day(r["from"]), require_day(r["to"]),
                  require_day(r["as_of"]), int(r["slo_seconds"]),
                  float(r["min_pass_fraction"]), int(r["min_review_calls"]))
        for r in _read(data_dir / "service_windows.csv")
        if require_day(r["as_of"]) <= as_of
    ]
    notices = [
        NoticeRow(r["notice"], r["window"], r["subject"], r["owner"],
                  require_day(r["delivered"]), r["status"])
        for r in _read(data_dir / "served_notices.csv")
        if require_day(r["delivered"]) <= as_of
    ]
    index = {row.report: row for row in call_rows}
    return Materials(as_of, devices, call_rows, links, signoffs, calibrations,
                     outages, claims, windows, notices, index)
