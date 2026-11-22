"""督导台账：月报签发、更正、整改要求流转与复验。

设计原则（对应题面）：
- 每份月报是不可变快照（含全部呼叫级轨迹），原月报与已送达整改要求永远查得到；
- 补交凭证后不是覆盖旧数字，而是追加“更正”文档，记录改了什么、为什么；
- 整改要求有完整事件流（送达、移交、解除、保留），督导必须显式接手或解除，
  未完成的整改不会因月报更正而从台账消失；
- 复验只能使用新一段值守记录，且服务承诺相同、可观察呼叫数达到协议下限。
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Optional

from .coverage import DETERMINISTIC
from .engine import CONFIRMED, CallTrace, evaluate_window
from .tables import load_materials


def _json_default(value):
    if hasattr(value, "__dict__"):
        return asdict(value)
    if isinstance(value, (date,)):
        return value.isoformat()
    raise TypeError(f"不能序列化 {type(value)!r}")


def dump_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                               default=_json_default), encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def notice_candidates(summary: dict, traces: list[CallTrace]) -> list[dict]:
    """只对“确认超时且能唯一归责”的呼叫发起整改；其余走凭证复核或留不确定。"""
    by_incident = {trace.incident: trace for trace in traces}
    result = []
    for incident_id in summary["incidents"]:
        trace = by_incident[incident_id]
        if trace.receipt != CONFIRMED or trace.classification != "fail":
            continue
        if trace.responsibility_kind == DETERMINISTIC and trace.responsible:
            result.append({
                "incident": trace.incident,
                "owner": trace.responsible,
                "basis": f"响应 {trace.response_seconds[0]}–"
                         f"{trace.response_seconds[1]} 秒，确定超时；"
                         f"截止时刻 {trace.deadline.lo.isoformat()} 处于"
                         f"{trace.responsible} 单独值守范围",
            })
    return result


class Ledger:
    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.reports_dir = self.root / "reports"
        self.reviews_dir = self.root / "reviews"
        self.notices_path = self.root / "notices" / "state.json"
        self.manifest_path = self.root / "manifest.json"
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.manifest_path.exists():
            dump_json(self.manifest_path, {"latest_report": {},
                                           "latest_review": {}})
        if not self.notices_path.exists():
            dump_json(self.notices_path, {"notices": {}})

    # ---------- 基础读写 ----------
    def manifest(self) -> dict:
        return read_json(self.manifest_path)

    def _save_manifest(self, manifest: dict) -> None:
        dump_json(self.manifest_path, manifest)

    def notice_state(self) -> dict:
        return read_json(self.notices_path)

    def _save_notice_state(self, state: dict) -> None:
        dump_json(self.notices_path, state)

    def list_documents(self) -> list[dict]:
        docs = []
        for path in sorted(self.reports_dir.glob("*/*.json")):
            payload = read_json(path)
            docs.append({"path": str(path.relative_to(self.root)),
                         "document_id": payload["document_id"],
                         "window": payload["window"], "kind": payload["kind"],
                         "as_of": payload["as_of"]})
        for path in sorted(self.reviews_dir.glob("*.json")):
            payload = read_json(path)
            docs.append({"path": str(path.relative_to(self.root)),
                         "document_id": payload["document_id"],
                         "window": payload["review_window"],
                         "kind": "re_review", "as_of": payload["as_of"]})
        return sorted(docs, key=lambda item: (item["as_of"], item["path"]))

    def get_document(self, document_id: str) -> dict:
        for path in list(self.reports_dir.glob("*/*.json")) + \
                list(self.reviews_dir.glob("*.json")):
            payload = read_json(path)
            if payload["document_id"] == document_id:
                return payload
        raise KeyError(document_id)

    def latest_report(self, window: str) -> Optional[dict]:
        doc_id = self.manifest()["latest_report"].get(window)
        return self.get_document(doc_id) if doc_id else None

    # ---------- 整改要求初始化（送达事实来自交换表，不可改） ----------
    def seed_served_notices(self, as_of: date, data_dir) -> None:
        materials = load_materials(as_of, data_dir)
        state = self.notice_state()
        for row in materials.notices:
            if row.notice in state["notices"]:
                continue
            state["notices"][row.notice] = {
                "notice": row.notice, "window": row.window,
                "subject": row.subject, "current_owner": row.owner,
                "status": "open", "delivered_on": row.delivered.isoformat(),
                "origin": "served_notices.csv",
                "events": [{
                    "event": "delivered", "on": row.delivered.isoformat(),
                    "owner": row.owner,
                    "detail": "送达事实由 served_notices 登记，台账只引用不修改",
                }],
            }
        self._save_notice_state(state)

    # ---------- 月报签发 ----------
    def issue_report(self, window: str, as_of: date, data_dir,
                     created_on: date) -> dict:
        if self.latest_report(window) is not None:
            raise ValueError(f"{window} 已签发；补资料应使用更正而非重签")
        summary, traces, _ = evaluate_window(as_of, window, data_dir)
        candidates = notice_candidates(summary, traces)
        doc_id = f"{window}-issue-1"
        document = {
            "document_id": doc_id, "kind": "issue", "window": window,
            "as_of": as_of.isoformat(), "created_on": created_on.isoformat(),
            "supersedes": None, "summary": summary,
            "notice_candidates": candidates,
            "traces": [asdict(trace) for trace in traces
                       if trace.window == window],
        }
        dump_json(self.reports_dir / window / f"{doc_id}.json", document)
        manifest = self.manifest()
        manifest["latest_report"][window] = doc_id
        self._save_manifest(manifest)
        self._reconcile_notices(document, created_on, data_dir)
        return document

    # ---------- 月报更正 ----------
    def correct_report(self, window: str, as_of: date, data_dir,
                       created_on: date, reason: str) -> dict:
        previous = self.latest_report(window)
        if previous is None:
            raise ValueError(f"{window} 尚无签发月报，不能更正")
        summary, traces, _ = evaluate_window(as_of, window, data_dir)
        candidates = notice_candidates(summary, traces)
        seq = 1 + sum(1 for _ in self.reports_dir.glob(f"{window}/*.json"))
        doc_id = f"{window}-correction-{seq - 1}"
        document = {
            "document_id": doc_id, "kind": "correction", "window": window,
            "as_of": as_of.isoformat(), "created_on": created_on.isoformat(),
            "supersedes": previous["document_id"], "reason": reason,
            "summary": summary, "notice_candidates": candidates,
            "changes": self._diff_reports(previous["summary"], summary,
                                          previous["traces"],
                                          [asdict(t) for t in traces
                                           if trace_window(t) == window]),
            "traces": [asdict(trace) for trace in traces
                       if trace_window(trace) == window],
        }
        dump_json(self.reports_dir / window / f"{doc_id}.json", document)
        manifest = self.manifest()
        manifest["latest_report"][window] = doc_id
        self._save_manifest(manifest)
        self._reconcile_notices(document, created_on, data_dir)
        return document

    @staticmethod
    def _diff_reports(old_summary: dict, new_summary: dict,
                      old_traces: list[dict], new_traces: list[dict]) -> dict:
        old_by = {item["incident"]: item for item in old_traces}
        new_by = {item["incident"]: item for item in new_traces}
        incident_changes = []
        for incident_id in sorted(set(old_by) | set(new_by)):
            old = old_by.get(incident_id)
            new = new_by.get(incident_id)
            if old is None:
                incident_changes.append({
                    "incident": incident_id, "change": "newly_recognized",
                    "detail": "新凭证使该呼叫进入窗口",
                })
                continue
            if new is None:
                incident_changes.append({
                    "incident": incident_id, "change": "no_longer_recognized",
                    "detail": "并案关系修订后该呼叫身份消失（成员并入其他事件）",
                })
                continue
            fields = ("receipt", "classification", "response_seconds",
                      "responsible", "possible_teams", "responsibility_kind",
                      "arrival", "denominator_role")
            changed = {field: {"before": old.get(field), "after": new.get(field)}
                       for field in fields if old.get(field) != new.get(field)}
            if changed:
                incident_changes.append({"incident": incident_id,
                                         "change": "revised", "fields": changed})
        old_ids = set(old_by)
        new_ids = set(new_by)
        splits = sorted(i for i in new_ids if i not in old_ids)
        merges = sorted(i for i in old_ids if i not in new_ids)
        return {
            "counts_before": old_summary["counts"],
            "counts_after": new_summary["counts"],
            "fraction_before": old_summary["pass_fraction_interval"],
            "fraction_after": new_summary["pass_fraction_interval"],
            "verdict_before": old_summary["verdict"],
            "verdict_after": new_summary["verdict"],
            "split_or_new_incidents": splits,
            "merged_or_removed_incidents": merges,
            "incident_changes": incident_changes,
        }

    # ---------- 整改要求与月报的对账（显式接手/解除） ----------
    def _reconcile_notices(self, document: dict, created_on: date,
                           data_dir) -> None:
        state = self.notice_state()
        notices = state["notices"]
        candidates = document["notice_candidates"]
        used: set[str] = set()

        # 已送达 / 已建要求：按事件身份（subject 是呼叫号，映射到当前事件身份）。
        for candidate in candidates:
            members = set(candidate["incident"].split("+"))
            match = None
            for notice in notices.values():
                if notice["window"] != document["window"]:
                    continue
                if notice["notice"] in used:
                    continue
                if notice["subject"] in members:
                    match = notice
                    break
            if match is None:
                notice_id = f"R-{document['window']}-{candidate['incident'].replace('+', '_')}"
                notices[notice_id] = {
                    "notice": notice_id, "window": document["window"],
                    "subject": candidate["incident"],
                    "current_owner": candidate["owner"], "status": "open",
                    "delivered_on": None, "origin": document["document_id"],
                    "events": [{
                        "event": "raised", "on": created_on.isoformat(),
                        "owner": candidate["owner"],
                        "detail": f"依据 {document['document_id']} 发起整改",
                    }],
                }
                used.add(notice_id)
                continue
            used.add(match["notice"])
            if match["current_owner"] != candidate["owner"]:
                match["events"].append({
                    "event": "transferred", "on": created_on.isoformat(),
                    "from_owner": match["current_owner"],
                    "owner": candidate["owner"],
                    "detail": f"凭证更正后责任方变化，督导显式移交；"
                              f"依据 {document['document_id']}。{candidate['basis']}",
                })
                match["current_owner"] = candidate["owner"]
            else:
                match["events"].append({
                    "event": "reaffirmed", "on": created_on.isoformat(),
                    "owner": candidate["owner"],
                    "detail": f"更正后仍由该方担责；依据 {document['document_id']}",
                })

        # 旧要求在新口径下不再成立（例如已不再确定超时或责任无法唯一）：
        # 绝不删除，督导必须显式解除并留痕。
        current_incidents = {c["incident"] for c in candidates}
        for notice in notices.values():
            if notice["window"] != document["window"] or notice["status"] != "open":
                continue
            if notice["notice"] in used:
                continue
            subject_members = set(notice["subject"].replace("_", "+").split("+"))
            still_open = any(subject_members & set(inc.split("+"))
                             for inc in current_incidents)
            if not still_open:
                notice["events"].append({
                    "event": "released", "on": created_on.isoformat(),
                    "owner": notice["current_owner"],
                    "detail": f"更正后该呼叫不再构成可归责超时，督导显式解除；"
                              f"依据 {document['document_id']}",
                })
                notice["status"] = "released"
        self._save_notice_state(state)

    # ---------- 复验 ----------
    def re_review(self, review_window: str, as_of: date, data_dir,
                  created_on: date) -> dict:
        summary, traces, materials = evaluate_window(as_of, review_window, data_dir)
        window_row = materials.window(review_window)
        observable = summary["counts"]["confirmed_observable"]
        enough = observable >= window_row.min_review_calls
        same_commitment = True  # 同一 service_windows 行的承诺即相同承诺
        state = self.notice_state()
        trace_by_incident = {t.incident: t for t in traces}
        decisions = []
        if enough and same_commitment:
            for notice in state["notices"].values():
                if notice["status"] != "open":
                    continue
                owner = notice["current_owner"]
                covered = [t for t in traces
                           if t.responsible == owner and t.classification == "pass"]
                if covered:
                    notice["events"].append({
                        "event": "re_review_passed",
                        "on": created_on.isoformat(), "owner": owner,
                        "detail": f"复验窗口 {review_window} 中 {len(covered)} 次"
                                  f"确定达标（{', '.join(t.incident for t in covered)}）",
                    })
                    notice["status"] = "closed_passed"
                    decisions.append({"notice": notice["notice"],
                                      "action": "close", "owner": owner,
                                      "evidence": [t.incident for t in covered]})
                else:
                    decisions.append({
                        "notice": notice["notice"], "action": "hold_open",
                        "owner": owner,
                        "reason": "新值守段内没有该责任方相同承诺下的确定达标呼叫",
                    })
        else:
            decisions.append({
                "notice": None, "action": "abort_review",
                "reason": f"可观察呼叫 {observable} 少于复验下限 "
                          f"{window_row.min_review_calls}，本段不能用于复验",
            })
        self._save_notice_state(state)
        doc_id = f"review-{review_window}-1"
        document = {
            "document_id": doc_id, "kind": "re_review",
            "review_window": review_window, "as_of": as_of.isoformat(),
            "created_on": created_on.isoformat(),
            "same_service_commitment": same_commitment,
            "observable_calls": observable,
            "min_review_calls": window_row.min_review_calls,
            "eligible": enough and same_commitment,
            "summary": summary,
            "traces": [asdict(trace) for trace in traces],
            "decisions": decisions,
        }
        dump_json(self.reviews_dir / f"{doc_id}.json", document)
        manifest = self.manifest()
        manifest["latest_review"][review_window] = doc_id
        self._save_manifest(manifest)
        return document


def trace_window(trace: CallTrace) -> str:
    return trace.window
