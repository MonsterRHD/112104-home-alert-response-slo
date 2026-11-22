"""呼叫级复核引擎与窗口汇总。

一条呼叫轨迹保留全部不确定性来源：
- 设备时间只按有效校时凭证换算，保留上下界，无校时则不可换算；
- 自动回执 / 接单 / 人工开始处理分开，服务响应只认 started；
- ack 断线使自动回执凭证降级，uplink 断线影响呼叫能否确认收到；
- 待响应时间按值守 claim 切段归责，重叠与无归属段保留为不确定，
  超时归到截止时刻区间的责任方，无法唯一归责时给可能范围。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

from .calibration import convert_device_time
from .coverage import Coverage, CoverageSegment, DETERMINISTIC, OVERLAP, UNATTRIBUTED
from .incidents import Incident, build_incidents
from .intervals import Interval
from .tables import Materials, WindowRow, load_materials
from .timeline import (AUTO, STARTED, effective_signoffs, is_in_ack_outage,
                       started_windows)

CONFIRMED = "confirmed"               # 平台收到已证明，可观察
UNCONFIRMABLE = "unconfirmable"       # 有上报证据但无法确证收到

PASS = "pass"                         # 区间上界也不超时
FAIL = "fail"                         # 区间下界也超时
STRADDLE = "straddle"                 # 时间区间横跨 SLO 门槛
UNMEASURED = "unmeasured"             # 已确认收到但无可用人工处理凭证


@dataclass
class ReportTime:
    report: str
    device: str
    device_time: str
    calibrated: Optional[Interval]
    calibration: Optional[str]
    receipt_state: str
    uplink_outage: Optional[str]
    receipt: str                        # confirmed / unconfirmable
    reasons: list[str] = field(default_factory=list)


@dataclass
class CallTrace:
    window: str
    incident: str
    household: str
    area: Optional[str]
    reports: tuple[str, ...]
    link_versions_same: tuple[str, ...]
    link_versions_distinct: tuple[str, ...]
    members: list[ReportTime]
    receipt: str
    arrival: Optional[Interval]
    arrival_basis: list[str]
    started_evidence: list[dict]
    superseded_evidence: list[dict]
    auto_evidence: list[dict]
    ordering_warnings: list[str]
    response_seconds: Optional[tuple[int, int]]
    slo_seconds: int
    classification: str
    classification_reason: str
    waiting_allocation: list[dict]
    deadline: Optional[Interval]
    deadline_coverage: list[dict]
    responsible: Optional[str]
    possible_teams: list[str]
    responsibility_kind: Optional[str]
    denominator_role: str
    denominator_reason: str


def _uplink_outage(materials: Materials, device: str,
                   device_time: datetime) -> Optional[str]:
    for outage in materials.outages:
        if outage.device == device and outage.feed == "uplink" \
                and outage.window.contains(device_time):
            return f"{outage.device} uplink {outage.window.lo.isoformat()}/" \
                   f"{outage.window.hi.isoformat()}"
    return None


def _member_times(materials: Materials, incident: Incident) -> list[ReportTime]:
    members: list[ReportTime] = []
    for report_id in incident.reports:
        row = materials.call(report_id)
        calibrated, cal_id = convert_device_time(materials, row.device, row.device_time)
        outage = _uplink_outage(materials, row.device, row.device_time)
        reasons: list[str] = []
        receipt = CONFIRMED
        if row.receipt_state != "confirmed":
            receipt = UNCONFIRMABLE
            reasons.append(f"receipt_state={row.receipt_state}，仅封套证据，不能证明平台收到")
        if outage is not None:
            reasons.append(f"设备上报数据源断线 {outage}，上报时刻落在断线窗口内")
            if receipt == CONFIRMED:
                # confirmed 但 uplink 断线：需另有独立凭证才能确认，本资料没有则降级。
                receipt = UNCONFIRMABLE
        if calibrated is None:
            reasons.append("无覆盖该时刻的有效校时凭证，设备时间不可换算")
        members.append(ReportTime(
            report=row.report, device=row.device,
            device_time=row.device_time.isoformat(),
            calibrated=calibrated, calibration=cal_id,
            receipt_state=row.receipt_state, uplink_outage=outage,
            receipt=receipt, reasons=reasons,
        ))
    return members


def _segment_dicts(segments: list[CoverageSegment]) -> list[dict]:
    return [{
        "from": seg.window.lo.isoformat(),
        "to": seg.window.hi.isoformat(),
        "seconds": seg.window.width_seconds(),
        "kind": seg.kind,
        "teams": list(seg.teams),
        "owner": seg.team,
    } for seg in segments]


def _classify(response: Optional[Interval], slo: int) -> tuple[str, str]:
    if response is None:
        return UNMEASURED, "已确认平台收到，但没有可采信的人工开始处理凭证，无法证明达标"
    if response.hi <= timedelta(seconds=slo):
        return PASS, f"响应上界 {response.width_seconds()} 秒内即不晚于 {slo} 秒"
    if response.lo > timedelta(seconds=slo):
        return FAIL, f"响应下界 {int(response.lo.total_seconds())} 秒已超过 {slo} 秒"
    return STRADDLE, f"响应区间 {int(response.lo.total_seconds())}–" \
                     f"{int(response.hi.total_seconds())} 秒横跨 {slo} 秒门槛"


def build_trace(materials: Materials, coverage: Coverage,
                incident: Incident, service_window: WindowRow) -> CallTrace:
    members = _member_times(materials, incident)
    confirmed_members = [m for m in members if m.receipt == CONFIRMED]
    receipt = CONFIRMED if confirmed_members else UNCONFIRMABLE

    converted = [m.calibrated for m in members if m.calibrated is not None]
    arrival: Optional[Interval] = None
    arrival_basis: list[str] = []
    if converted:
        arrival = Interval(min(item.lo for item in converted),
                           min(item.hi for item in converted))
        arrival_basis = [f"{m.report} 经 {m.calibration} 换算"
                         for m in members if m.calibrated is not None]

    area = None
    if converted:
        areas = set()
        for m in members:
            if m.calibrated is not None:
                found = materials.area_of(m.device, m.calibrated.lo)
                if found:
                    areas.add(found)
        area = next(iter(areas)) if len(areas) == 1 else None

    items = effective_signoffs(materials, incident.reports)
    started = started_windows(items)
    started_evidence = [{
        "evidence": item.row.evidence, "report": item.row.report,
        "team": item.row.team,
        "from": win.lo.isoformat(), "to": win.hi.isoformat(),
        "recorded": item.row.recorded.isoformat(),
        "supersedes": [row.evidence for row in item.superseded_rows],
    } for item, win in started]
    superseded_evidence = [{
        "evidence": old.evidence, "report": old.report, "action": old.action,
        "from": old.window.lo.isoformat(), "to": old.window.hi.isoformat(),
        "recorded": old.recorded.isoformat(),
        "replaced_by": item.row.evidence,
    } for item in items.values() for old in item.superseded_rows]
    auto_evidence = [{
        "evidence": item.row.evidence, "report": item.row.report,
        "team": item.row.team,
        "from": item.row.window.lo.isoformat(),
        "to": item.row.window.hi.isoformat(),
        "degraded_by_ack_outage": item.degraded_by_outage,
        "outage": (f"{item.outage.device} ack {item.outage.window.lo.isoformat()}/"
                   f"{item.outage.window.hi.isoformat()}") if item.outage else None,
    } for (_, action), item in items.items() if action == AUTO]

    ordering_warnings: list[str] = []
    for entry in auto_evidence:
        if entry["degraded_by_ack_outage"]:
            ordering_warnings.append(
                f"自动回执 {entry['evidence']} 落在 ack 断线窗口 {entry['outage']}，"
                "不能用于证明已收到或比对动作先后；先后只能靠人工凭证与 confirmed 上报记录")
    for item, win in started:
        degraded, outage = is_in_ack_outage(materials, item.row.report, win)
        if degraded and item.row.action == STARTED:
            ordering_warnings.append(
                f"人工凭证 {item.row.evidence} 与断线窗口相交，先后可查性受限: {outage}")

    response: Optional[Interval] = None
    if arrival is not None and started:
        first_start = Interval(min(win.lo for _, win in started),
                               min(win.hi for _, win in started))
        response = Interval(first_start.lo - arrival.hi,
                            first_start.hi - arrival.lo)

    if receipt == UNCONFIRMABLE:
        # 平台是否收到都无法确证，响应时效无从谈起；不能借分类词暗示已观察。
        classification = UNCONFIRMABLE
        reason = "仅有上报/封套证据且受断线影响，无法确证平台收到，响应时效不可观察"
    else:
        classification, reason = _classify(response, service_window.slo_seconds)

    waiting_allocation: list[dict] = []
    deadline: Optional[Interval] = None
    deadline_segments: list[CoverageSegment] = []
    responsible: Optional[str] = None
    possible_teams: list[str] = []
    responsibility_kind: Optional[str] = None
    if area is not None and arrival is not None and started:
        first_start = Interval(min(win.lo for _, win in started),
                               min(win.hi for _, win in started))
        waiting = Interval(arrival.lo, first_start.hi)
        waiting_allocation = _segment_dicts(coverage.partition(area, waiting))
        deadline = arrival.add_seconds(service_window.slo_seconds,
                                       service_window.slo_seconds)
        deadline_segments = coverage.partition(area, deadline)
        possible = sorted({team for seg in deadline_segments for team in seg.teams})
        possible_teams = possible
        deterministic = [seg for seg in deadline_segments
                         if seg.kind == DETERMINISTIC]
        if len(deadline_segments) == 1 and deterministic:
            responsible = deterministic[0].team
            responsibility_kind = DETERMINISTIC
        elif possible:
            responsibility_kind = OVERLAP if any(seg.kind == OVERLAP
                                                 for seg in deadline_segments) \
                else "boundary_crossing"
        else:
            responsibility_kind = UNATTRIBUTED

    if receipt == UNCONFIRMABLE:
        denominator_role = "reported_unconfirmable"
        denominator_reason = "有上报凭证但无法确证平台收到：计入呼叫上界，不计入确认可观察分母"
    elif classification in (PASS, FAIL, STRADDLE):
        denominator_role = "confirmed_observable"
        denominator_reason = "平台收到已证明，进入确认可观察分母"
    else:
        denominator_role = "confirmed_unmeasured"
        denominator_reason = "收到已证明但处理过程不可测，留在确认分母且不能计为达标"

    return CallTrace(
        window=service_window.window, incident=incident.identity,
        household=incident.household, area=area,
        reports=incident.reports,
        link_versions_same=incident.applied_versions,
        link_versions_distinct=incident.revoked_versions,
        members=members, receipt=receipt, arrival=arrival,
        arrival_basis=arrival_basis, started_evidence=started_evidence,
        superseded_evidence=superseded_evidence, auto_evidence=auto_evidence,
        ordering_warnings=ordering_warnings,
        response_seconds=(int(response.lo.total_seconds()),
                          int(response.hi.total_seconds())) if response else None,
        slo_seconds=service_window.slo_seconds,
        classification=classification, classification_reason=reason,
        waiting_allocation=waiting_allocation,
        deadline=deadline,
        deadline_coverage=_segment_dicts(deadline_segments),
        responsible=responsible, possible_teams=possible_teams,
        responsibility_kind=responsibility_kind,
        denominator_role=denominator_role,
        denominator_reason=denominator_reason,
    )


def _within_window(trace: CallTrace, service_window: WindowRow) -> bool:
    if trace.arrival is None:
        # 不可换算的呼叫按成员上报设备时刻的日期兜底判定。
        dates = [datetime.fromisoformat(m.device_time).date() for m in trace.members]
        return any(service_window.starts <= day < service_window.ends for day in dates)
    return service_window.starts <= trace.arrival.lo.date() < service_window.ends \
        and service_window.starts <= trace.arrival.hi.date() < service_window.ends


def summarize_window(materials: Materials, service_window: WindowRow,
                     traces: list[CallTrace]) -> dict:
    in_window = [t for t in traces if _within_window(t, service_window)]
    confirmed = [t for t in in_window if t.receipt == CONFIRMED]
    unconfirmable = [t for t in in_window if t.receipt == UNCONFIRMABLE]
    passes = [t for t in confirmed if t.classification == PASS]
    fails = [t for t in confirmed if t.classification == FAIL]
    straddles = [t for t in confirmed if t.classification == STRADDLE]
    unmeasured = [t for t in confirmed if t.classification == UNMEASURED]

    n_reported = len(in_window)                 # 呼叫次数上界：已存上报凭证
    n_confirmed = len(confirmed)
    # 最差口径：未确证呼叫与横跨门槛都不达标，未测凭证也不能计达标。
    worst_num = len(passes)
    # 最好口径：未确证呼叫若事后被证实且达标、横跨项若实际未超时，均可计入。
    best_num = len(passes) + len(straddles) + len(unconfirmable)
    worst_fraction = worst_num / n_reported if n_reported else None
    best_fraction = best_num / n_reported if n_reported else None
    confirmed_fraction = (len(passes) / n_confirmed) if n_confirmed else None

    causes = []
    if unconfirmable:
        causes.append({
            "cause": "unconfirmable_receipt",
            "incidents": [t.incident for t in unconfirmable],
            "effect": "拉宽区间下界：无法确证平台收到，最坏不能计入达标",
        })
    if straddles:
        causes.append({
            "cause": "slo_threshold_straddle",
            "incidents": [t.incident for t in straddles],
            "effect": "时间区间横跨 SLO，达标与否不可证实",
        })
    if unmeasured:
        causes.append({
            "cause": "missing_manual_evidence",
            "incidents": [t.incident for t in unmeasured],
            "effect": "收到已证明但无人工开始处理凭证，不能计为达标",
        })

    # 责任方口径：能唯一归责的呼叫只计入其责任方；无法唯一归责的呼叫只进
    # 相关各方的“不确定”清单，绝不向两个站同时算确定责任，也不计入确定数。
    parties: dict[str, dict] = {}
    all_teams = sorted({team for t in confirmed for team in
                        (t.possible_teams or [])} |
                       {t.responsible for t in confirmed if t.responsible})
    for team in all_teams:
        parties[team] = {
            "team": team, "pass": 0, "fail": 0, "straddle": 0,
            "unmeasured": 0, "uncertain_responsibility_incidents": [],
        }
    for trace in confirmed:
        if trace.responsible:
            entry = parties[trace.responsible]
            bucket = trace.classification if trace.classification in \
                ("pass", "fail", "straddle", "unmeasured") else "unmeasured"
            entry[bucket] += 1
        else:
            for team in trace.possible_teams:
                parties[team]["uncertain_responsibility_incidents"].append({
                    "incident": trace.incident,
                    "classification": trace.classification,
                    "possible_teams": trace.possible_teams,
                    "kind": trace.responsibility_kind,
                })

    standard = service_window.min_pass_fraction
    if best_fraction is not None and best_fraction < standard:
        verdict = "below_standard_rectify"
        verdict_reason = "区间最好口径仍低于协议标准，按确定责任发起整改"
    elif worst_fraction is not None and worst_fraction >= standard:
        verdict = "meets_standard"
        verdict_reason = "区间最差口径仍达到协议标准"
    else:
        verdict = "threshold_straddle_credential_review"
        verdict_reason = "达标区间横跨协议门槛且责任无法证实，转凭证复核，不向站点发整改"

    return {
        "window": service_window.window,
        "as_of": materials.as_of.isoformat(),
        "period": {"from": service_window.starts.isoformat(),
                   "to": service_window.ends.isoformat()},
        "slo_seconds": service_window.slo_seconds,
        "min_pass_fraction": standard,
        "min_review_calls": service_window.min_review_calls,
        "counts": {
            "reported_upper_bound": n_reported,
            "confirmed_observable": n_confirmed,
            "unconfirmable": len(unconfirmable),
            "pass": len(passes), "fail": len(fails),
            "straddle": len(straddles), "unmeasured": len(unmeasured),
        },
        "pass_fraction_interval": {
            "worst": worst_fraction, "best": best_fraction,
            "confirmed_only": confirmed_fraction,
        },
        "interval_causes": causes,
        "parties": sorted(parties.values(), key=lambda item: item["team"]),
        "pooling_note": "全区比例为呼叫级归责后合并分母得到，不平均各站比例",
        "verdict": verdict,
        "verdict_reason": verdict_reason,
        "incidents": [t.incident for t in in_window],
    }


def evaluate_window(as_of: date, window_name: str,
                    data_dir=None) -> tuple[dict, list[CallTrace], Materials]:
    materials = load_materials(as_of, data_dir) if data_dir \
        else load_materials(as_of)
    service_window = materials.window(window_name)
    coverage = Coverage(materials)
    incidents = build_incidents(materials)
    traces = [build_trace(materials, coverage, incident, service_window)
              for incident in incidents]
    # 只有呼叫时刻落在该协议周期内的事件才属于这个窗口；其余事件不贴窗口标签。
    traces = [trace for trace in traces if _within_window(trace, service_window)]
    summary = summarize_window(materials, service_window, traces)
    return summary, traces, materials
