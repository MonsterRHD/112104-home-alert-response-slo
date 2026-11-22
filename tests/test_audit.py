"""审计口径测试：校时、并案、断线、凭证替换、归责、区间、台账生命周期。

合成的临时资料写在系统临时目录，测试脚本不放进资料目录。
"""
from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from audit.calibration import convert_device_time, select_calibration
from audit.coverage import (Coverage, DETERMINISTIC, OVERLAP, UNATTRIBUTED)
from audit.engine import (CONFIRMED, FAIL, PASS, STRADDLE, UNCONFIRMABLE,
                          UNMEASURED, evaluate_window)
from audit.incidents import build_incidents
from audit.intervals import Interval
from audit.ledger import Ledger
from audit.tables import load_materials

DATA = Path(__file__).resolve().parents[1] / "data"
OCT1 = date(2026, 10, 1)
OCT3 = date(2026, 10, 3)
OCT7 = date(2026, 10, 7)

SCHEMAS = {
    "device_registry": ["device", "household", "valid_from", "valid_to", "area"],
    "calls": ["report", "device", "device_time", "receipt_state", "recorded"],
    "incident_links": ["version", "left", "right", "relation", "recorded"],
    "timing_signoffs": ["evidence", "report", "action", "team",
                        "earliest", "latest", "recorded"],
    "calibration": ["calibration", "device", "valid_from", "valid_to",
                    "offset_min", "offset_max", "recorded"],
    "outages": ["device", "feed", "opened", "closed", "recorded"],
    "shift_claims": ["claim", "area", "team", "starts", "ends", "recorded"],
    "service_windows": ["window", "from", "to", "as_of", "slo_seconds",
                        "min_pass_fraction", "min_review_calls"],
    "served_notices": ["notice", "window", "subject", "owner",
                       "delivered", "status"],
}


def write_dataset(root: Path, tables: dict[str, list[dict]]) -> Path:
    for name, columns in SCHEMAS.items():
        with (root / f"{name}.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns)
            writer.writeheader()
            for row in tables.get(name, []):
                writer.writerow(row)
    return root


class CalibrationTest(unittest.TestCase):
    def test_specific_beats_group_and_latest_revision_wins(self):
        materials = load_materials(OCT3, DATA)
        moment = datetime(2026, 9, 28, 21, 57, 50)
        chosen = select_calibration(materials, "D01", moment)
        self.assertEqual(chosen.calibration, "K03")          # 专属且 recorded 最新
        converted, cal_id = convert_device_time(materials, "D01", moment)
        self.assertEqual(cal_id, "K03")
        self.assertEqual(converted, Interval(
            datetime(2026, 9, 28, 21, 57, 55),
            datetime(2026, 9, 28, 21, 57, 55)))

    def test_revision_invisible_before_recorded_day(self):
        materials = load_materials(OCT1, DATA)
        moment = datetime(2026, 9, 28, 21, 57, 50)
        chosen = select_calibration(materials, "D01", moment)
        self.assertEqual(chosen.calibration, "K02")          # K03 10-03 才可见
        converted, _ = convert_device_time(materials, "D01", moment)
        self.assertEqual(converted.width_seconds(), 50)      # [-25,+25] 上下界保留

    def test_group_fallback_and_no_coverage(self):
        materials = load_materials(OCT1, DATA)
        moment = datetime(2026, 10, 5, 21, 56)
        chosen = select_calibration(materials, "D01", moment)
        self.assertEqual(chosen.calibration, "K01")          # 无专属，回落组凭证
        outside = datetime(2026, 11, 2)
        self.assertIsNone(select_calibration(materials, "D01", outside))
        self.assertEqual(convert_device_time(materials, "D01", outside),
                         (None, None))                        # 不裸用设备时间


class IncidentTest(unittest.TestCase):
    def test_same_link_groups_only_with_signed_relation(self):
        materials = load_materials(OCT1, DATA)
        incidents = {i.identity: i for i in build_incidents(materials)}
        self.assertIn("R01+R02", incidents)                   # I01 签认
        self.assertIn("R04+R06", incidents)                   # I02 签认
        # 时间很近但没有关系凭证的上报各自独立，绝不按号码/时间猜。
        self.assertNotIn("R07", incidents["R01+R02"].reports)

    def test_distinct_revokes_same_after_correction(self):
        incidents = {i.identity: i for i in
                     build_incidents(load_materials(OCT3, DATA))}
        self.assertIn("R04", incidents)
        self.assertIn("R06", incidents)
        self.assertNotIn("R04+R06", incidents)
        # 拆案依据 I03 仍挂在两个成员事件上，呼叫级轨迹可复核
        self.assertEqual(incidents["R04"].revoked_versions, ("I03",))
        self.assertEqual(incidents["R06"].revoked_versions, ("I03",))
        grouped = {i.identity: i for i in
                   build_incidents(load_materials(OCT1, DATA))}
        self.assertEqual(grouped["R04+R06"].applied_versions, ("I02",))

    def test_cross_household_link_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_dataset(Path(tmp), {
                "device_registry": [
                    {"device": "D01", "household": "H01", "valid_from": "2026-09-01",
                     "valid_to": "2026-12-01", "area": "西路"},
                    {"device": "D02", "household": "H02", "valid_from": "2026-09-01",
                     "valid_to": "2026-12-01", "area": "西路"}],
                "calls": [
                    {"report": "R01", "device": "D01",
                     "device_time": "2026-09-28T21:57:50",
                     "receipt_state": "confirmed", "recorded": "2026-09-28"},
                    {"report": "R02", "device": "D02",
                     "device_time": "2026-09-28T21:58:20",
                     "receipt_state": "confirmed", "recorded": "2026-09-28"}],
                "incident_links": [
                    {"version": "I01", "left": "R01", "right": "R02",
                     "relation": "same", "recorded": "2026-09-29"}]})
            with self.assertRaises(ValueError):
                build_incidents(load_materials(OCT3, root))


class OutageAndSignoffTest(unittest.TestCase):
    def test_envelope_plus_uplink_outage_is_unconfirmable(self):
        _, traces, _ = evaluate_window(OCT1, "sept", DATA)
        trace = next(t for t in traces if t.incident == "R03")
        self.assertEqual(trace.receipt, UNCONFIRMABLE)
        self.assertEqual(trace.denominator_role, "reported_unconfirmable")
        self.assertTrue(any("断线" in r for r in trace.members[0].reasons))

    def test_ack_outage_degrades_auto_receipt_only(self):
        _, traces, _ = evaluate_window(OCT1, "sept", DATA)
        trace = next(t for t in traces if t.incident == "R01+R02")
        self.assertEqual(trace.receipt, CONFIRMED)             # confirmed 上报仍成立
        self.assertTrue(trace.auto_evidence[0]["degraded_by_ack_outage"])
        self.assertTrue(any("ack 断线" in w for w in trace.ordering_warnings))

    def test_correction_replaces_started_signoff(self):
        before = next(t for t in evaluate_window(OCT1, "sept", DATA)[1]
                      if t.incident == "R01+R02")
        after = next(t for t in evaluate_window(OCT3, "sept", DATA)[1]
                     if t.incident == "R01+R02")
        self.assertEqual([e["evidence"] for e in before.started_evidence], ["E03"])
        self.assertEqual([e["evidence"] for e in after.started_evidence], ["E06"])
        self.assertEqual(after.started_evidence[0]["supersedes"], ["E03"])
        self.assertIn("E03", {e["evidence"] for e in after.superseded_evidence})

    def test_accepted_and_auto_never_count_as_manual_response(self):
        _, traces, _ = evaluate_window(OCT1, "sept", DATA)
        trace = next(t for t in traces if t.incident == "R01+R02")
        # E01 auto 21:58、E02 accepted 21:59 都不使响应提前，人工只认 E03。
        self.assertEqual(trace.response_seconds, (225, 335))


class CoverageTest(unittest.TestCase):
    def test_claim_revision_and_point_deadline(self):
        coverage = Coverage(load_materials(OCT3, DATA))
        # L2 修订后 22:03 才接班；22:01 落在平台 L3 单独值守段。
        seg = coverage.coverage_at("西路", datetime(2026, 9, 28, 22, 1))
        self.assertEqual((seg.kind, seg.teams), (DETERMINISTIC, ("平台",)))
        seg = coverage.coverage_at("西路", datetime(2026, 9, 28, 22, 4))
        self.assertEqual((seg.kind, seg.teams), (DETERMINISTIC, ("B站",)))

    def test_overlap_is_kept_uncertain_and_gap_unattributed(self):
        coverage = Coverage(load_materials(OCT3, DATA))
        seg = coverage.coverage_at("西路", datetime(2026, 9, 28, 21, 50))
        self.assertEqual(seg.kind, OVERLAP)                    # L10 与 L1 重叠
        self.assertEqual(set(seg.teams), {"A站", "平台"})
        seg = coverage.coverage_at("西路", datetime(2026, 9, 29, 7, 0))
        self.assertEqual(seg.kind, UNATTRIBUTED)

    def test_accept_click_does_not_transfer_responsibility(self):
        # 十月 R07 坐席凭证写 B站，但值守 claim 是 A站，责任以 claim 为准。
        _, traces, _ = evaluate_window(OCT7, "oct_review", DATA)
        r07 = next(t for t in traces if t.incident == "R07")
        self.assertEqual(r07.started_evidence[0]["team"], "B站")
        self.assertEqual(r07.responsible, "A站")
        r09 = next(t for t in traces if t.incident == "R09")
        self.assertEqual(r09.started_evidence[0]["team"], "A站")
        self.assertEqual(r09.responsible, "B站")


class EngineNumbersTest(unittest.TestCase):
    def trace(self, as_of, incident):
        return next(t for t in evaluate_window(as_of, "sept", DATA)[1]
                    if t.incident == incident)

    def test_response_intervals_at_issuance(self):
        self.assertEqual(self.trace(OCT1, "R01+R02").response_seconds, (225, 335))
        r05 = self.trace(OCT1, "R05")
        self.assertEqual(r05.response_seconds, (530, 540))
        self.assertEqual(r05.classification, FAIL)
        self.assertEqual(r05.responsible, "C站")

    def test_response_after_correction(self):
        self.assertEqual(self.trace(OCT3, "R01+R02").response_seconds, (375, 375))
        self.assertEqual(self.trace(OCT3, "R04").response_seconds, (40, 60))
        self.assertEqual(self.trace(OCT3, "R04").classification, PASS)
        r06 = self.trace(OCT3, "R06")
        self.assertEqual(r06.response_seconds, (390, 400))
        self.assertEqual((r06.classification, r06.responsible), (FAIL, "A站"))

    def test_deadline_owner_moves_to_platform_after_correction(self):
        before = self.trace(OCT1, "R01+R02")
        after = self.trace(OCT3, "R01+R02")
        self.assertEqual(before.responsible, "B站")
        self.assertEqual(after.responsible, "平台")
        self.assertEqual(after.responsibility_kind, DETERMINISTIC)

    def test_overlap_deadline_keeps_possible_range_not_double_counting(self):
        r04 = self.trace(OCT3, "R04")
        self.assertIsNone(r04.responsible)
        self.assertEqual(set(r04.possible_teams), {"A站", "平台"})
        summary = evaluate_window(OCT3, "sept", DATA)[0]
        # 同一次呼叫不能在两个站都算确定责任：R04 只进双方的 uncertain 列表；
        # 平台的确定失败只来自 R01+R02，A站的确定失败只来自 R06，
        # 任何一方都不把 R04 计入确定计数。
        for party in summary["parties"]:
            uncertain = {item["incident"]
                         for item in party["uncertain_responsibility_incidents"]}
            self.assertNotIn("R06", uncertain)
            if party["team"] in ("A站", "平台"):
                self.assertIn("R04", uncertain)
        a_station = next(p for p in summary["parties"] if p["team"] == "A站")
        platform = next(p for p in summary["parties"] if p["team"] == "平台")
        self.assertEqual(a_station["fail"], 1)      # 仅 R06
        self.assertEqual(platform["fail"], 1)       # 仅 R01+R02
        self.assertEqual(a_station["pass"], 0)      # R04 不重复计达标
        self.assertEqual(platform["pass"], 0)

    def test_window_fraction_interval_and_pooling(self):
        summary = evaluate_window(OCT1, "sept", DATA)[0]
        self.assertEqual(summary["counts"], {
            "reported_upper_bound": 4, "confirmed_observable": 3,
            "unconfirmable": 1, "pass": 1, "fail": 2,
            "straddle": 0, "unmeasured": 0})
        self.assertEqual(
            (summary["pass_fraction_interval"]["worst"],
             summary["pass_fraction_interval"]["best"]), (0.25, 0.5))
        corrected = evaluate_window(OCT3, "sept", DATA)[0]
        self.assertEqual(
            (corrected["pass_fraction_interval"]["worst"],
             corrected["pass_fraction_interval"]["best"]), (0.2, 0.4))
        # 合并分母：1/4 与 2/5，不是站点比例平均。
        self.assertIn("不平均", corrected["pooling_note"])

    def test_october_window_excludes_september_incidents(self):
        summary, traces, _ = evaluate_window(OCT7, "oct_review", DATA)
        self.assertEqual({t.incident for t in traces},
                         {"R07", "R08", "R09", "R10", "R11"})
        self.assertEqual(summary["counts"]["confirmed_observable"], 5)
        self.assertEqual(summary["verdict"], "meets_standard")


class SyntheticWindowTest(unittest.TestCase):
    """用临时资料构造横跨门槛、无校时与复验下限不足场景。"""

    def _build(self, tmp: Path, *, slo=180, min_calls=3,
               start="2026-11-10T22:00:00", started="2026-11-10T22:02:55",
               calibration_rows=None, receipt_state="confirmed",
               n_calls=1):
        calls, signoffs, claims = [], [], []
        for idx in range(n_calls):
            report = f"R{idx + 1}"
            calls.append({"report": report, "device": "D01",
                          "device_time": start, "receipt_state": receipt_state,
                          "recorded": "2026-11-10"})
            signoffs.append({"evidence": f"E{idx + 1}", "report": report,
                             "action": "started", "team": "A站",
                             "earliest": started, "latest": started,
                             "recorded": "2026-11-10"})
            claims.append({"claim": f"L{idx + 1}", "area": "西路", "team": "A站",
                           "starts": "2026-11-10T21:00:00",
                           "ends": "2026-11-11T06:00:00",
                           "recorded": "2026-11-10"})
        tables = {
            "device_registry": [
                {"device": "D01", "household": "H01", "valid_from": "2026-11-01",
                 "valid_to": "2026-12-01", "area": "西路"}],
            "calls": calls, "timing_signoffs": signoffs, "shift_claims": claims,
            "calibration": [{
                "calibration": "K1", "device": "*",
                "valid_from": "2026-11-01T00:00:00",
                "valid_to": "2026-12-01T00:00:00",
                "offset_min": "0", "offset_max": "10",
                "recorded": "2026-11-01"}]
            if calibration_rows is None else calibration_rows,
            "service_windows": [{
                "window": "nov", "from": "2026-11-01", "to": "2026-12-01",
                "as_of": "2026-11-11", "slo_seconds": str(slo),
                "min_pass_fraction": "0.85", "min_review_calls": str(min_calls)}],
        }
        return write_dataset(tmp, tables)

    def test_straddle_goes_to_credential_review_not_station_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 到达 [22:00:00, 22:00:10]，处理 22:03:05 -> 响应 175..185 秒，
            # 横跨 180 秒门槛。
            root = self._build(Path(tmp), slo=180,
                               started="2026-11-10T22:03:05")
            summary, traces, _ = evaluate_window(date(2026, 11, 11), "nov", root)
            self.assertEqual(traces[0].classification, STRADDLE)
            self.assertEqual(summary["verdict"],
                             "threshold_straddle_credential_review")
            # 横跨且责任无法唯一证实时不向站点发整改
            ledger = Ledger(Path(tmp) / "ledger")
            doc = ledger.issue_report("nov", date(2026, 11, 11), root,
                                      date(2026, 11, 11))
            self.assertEqual(doc["notice_candidates"], [])

    def test_unmeasured_confirmed_call_stays_in_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build(Path(tmp), calibration_rows=[])
            summary, traces, _ = evaluate_window(date(2026, 11, 11), "nov", root)
            self.assertEqual(traces[0].classification, UNMEASURED)
            self.assertEqual(traces[0].denominator_role,
                             "confirmed_unmeasured")
            self.assertIsNone(traces[0].arrival)
            self.assertEqual(summary["counts"]["confirmed_observable"], 1)
            self.assertEqual(summary["counts"]["pass"], 0)
            self.assertEqual(summary["pass_fraction_interval"]["worst"], 0.0)

    def test_review_below_minimum_observable_is_ineligible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build(Path(tmp), min_calls=3, n_calls=2)
            ledger = Ledger(Path(tmp) / "ledger")
            doc = ledger.re_review("nov", date(2026, 11, 11), root,
                                   date(2026, 11, 11))
            self.assertFalse(doc["eligible"])
            self.assertEqual(doc["observable_calls"], 2)


class LedgerLifecycleTest(unittest.TestCase):
    def test_full_issue_correction_rereview_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger_root = Path(tmp) / "ledger"
            ledger = Ledger(ledger_root)
            ledger.seed_served_notices(OCT1, DATA)
            issue = ledger.issue_report("sept", OCT1, DATA, OCT1)
            self.assertEqual(issue["document_id"], "sept-issue-1")
            with self.assertRaises(ValueError):
                ledger.issue_report("sept", OCT1, DATA, OCT1)  # 不能重签

            correction = ledger.correct_report(
                "sept", OCT3, DATA, OCT3, "补交校时、拆案与交接凭证")
            self.assertEqual(correction["supersedes"], "sept-issue-1")
            # 原月报仍然可查
            self.assertEqual(
                ledger.get_document("sept-issue-1")["summary"]["counts"]
                ["confirmed_observable"], 3)
            self.assertEqual(
                ledger.latest_report("sept")["document_id"],
                "sept-correction-1")

            state = ledger.notice_state()["notices"]
            n01 = state["N01"]
            self.assertEqual(n01["current_owner"], "平台")
            self.assertTrue(any(e["event"] == "transferred"
                                and e["from_owner"] == "B站"
                                for e in n01["events"]))
            self.assertIn("R-sept-R06", state)                 # 拆案产生的新整改
            self.assertEqual(state["R-sept-R06"]["current_owner"], "A站")

            review = ledger.re_review("oct_review", OCT7, DATA, OCT7)
            self.assertTrue(review["eligible"])
            decisions = {d["notice"]: d["action"] for d in review["decisions"]}
            self.assertEqual(decisions["R-sept-R05"], "close")
            self.assertEqual(decisions["R-sept-R06"], "close")
            self.assertEqual(decisions["N01"], "hold_open")   # 平台新段无值守证据
            state = ledger.notice_state()["notices"]
            self.assertEqual(state["N01"]["status"], "open")  # 未完成不消失
            self.assertEqual(state["R-sept-R05"]["status"], "closed_passed")

    def test_released_notice_is_kept_with_event_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_dataset(root, {
                "device_registry": [
                    {"device": "D01", "household": "H01",
                     "valid_from": "2026-11-01", "valid_to": "2026-12-01",
                     "area": "西路"}],
                "calls": [
                    {"report": "R01", "device": "D01",
                     "device_time": "2026-11-10T22:00:00",
                     "receipt_state": "confirmed", "recorded": "2026-11-10"}],
                "timing_signoffs": [
                    {"evidence": "E01", "report": "R01", "action": "started",
                     "team": "A站", "earliest": "2026-11-10T22:10:00",
                     "latest": "2026-11-10T22:10:00",
                     "recorded": "2026-11-10"}],
                "calibration": [
                    {"calibration": "K1", "device": "*",
                     "valid_from": "2026-11-01T00:00:00",
                     "valid_to": "2026-12-01T00:00:00",
                     "offset_min": "0", "offset_max": "0",
                     "recorded": "2026-11-01"}],
                "shift_claims": [
                    {"claim": "L1", "area": "西路", "team": "A站",
                     "starts": "2026-11-10T21:00:00",
                     "ends": "2026-11-11T06:00:00",
                     "recorded": "2026-11-10"}],
                "service_windows": [
                    {"window": "nov", "from": "2026-11-01",
                     "to": "2026-12-01", "as_of": "2026-11-11",
                     "slo_seconds": "180", "min_pass_fraction": "0.85",
                     "min_review_calls": "1"}],
                "served_notices": [
                    {"notice": "N99", "window": "nov", "subject": "R01",
                     "owner": "A站", "delivered": "2026-11-11",
                     "status": "open"}]})
            ledger = Ledger(root / "ledger")
            ledger.seed_served_notices(date(2026, 11, 11), root)
            ledger.issue_report("nov", date(2026, 11, 11), root,
                                date(2026, 11, 11))
            # 补交凭证：处理实际在 60 秒内，不再超时
            with (root / "timing_signoffs.csv").open("a", encoding="utf-8",
                                                      newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["E02", "R01", "started", "A站",
                                 "2026-11-10T22:01:00",
                                 "2026-11-10T22:01:00", "2026-11-12"])
            ledger.correct_report("nov", date(2026, 11, 12), root,
                                  date(2026, 11, 12), "补交到场凭证")
            notice = next(n for n in ledger.notice_state()["notices"].values()
                          if n["notice"] == "N99")
            self.assertEqual(notice["status"], "released")
            self.assertTrue(any(e["event"] == "released"
                                for e in notice["events"]))
            self.assertEqual(len(ledger.list_documents()), 2)


if __name__ == "__main__":
    unittest.main()
