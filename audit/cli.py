"""督导命令行：在项目里直接查询呼叫口径、签发/更正月报、整改与复验。"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .engine import evaluate_window
from .intervals import parse_day
from .ledger import Ledger
from .tables import DEFAULT_DATA, load_materials

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = ROOT / "ledger"


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _day(value: str) -> date:
    result = parse_day(value)
    if result is None:
        raise argparse.ArgumentTypeError(f"日期格式应为 YYYY-MM-DD: {value}")
    return result


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data", default=str(DEFAULT_DATA),
                        help="交换资料目录（默认 data/，只读）")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER),
                        help="督导台账目录（默认 ledger/）")


def cmd_evaluate(args) -> None:
    summary, traces, _ = evaluate_window(args.as_of, args.window,
                                         Path(args.data))
    payload = {"summary": summary,
               "traces": [asdict(t) for t in traces if t.window == args.window]}
    if args.incident:
        payload["traces"] = [item for item in payload["traces"]
                             if item["incident"] == args.incident]
    _print(payload)


def cmd_call(args) -> None:
    summary, traces, _ = evaluate_window(args.as_of, args.window,
                                         Path(args.data))
    target = None
    for trace in traces:
        if args.report in trace.reports:
            target = asdict(trace)
            break
    if target is None:
        raise SystemExit(f"截至 {args.as_of} 在窗口 {args.window} 查不到上报 {args.report}")
    _print(target)


def cmd_issue(args) -> None:
    ledger = Ledger(args.ledger)
    ledger.seed_served_notices(args.as_of, Path(args.data))
    document = ledger.issue_report(args.window, args.as_of, Path(args.data),
                                   args.created_on)
    _print({"issued": document["document_id"],
            "verdict": document["summary"]["verdict"],
            "counts": document["summary"]["counts"],
            "pass_fraction_interval":
                document["summary"]["pass_fraction_interval"],
            "notice_candidates": document["notice_candidates"]})


def cmd_correct(args) -> None:
    ledger = Ledger(args.ledger)
    document = ledger.correct_report(args.window, args.as_of, Path(args.data),
                                     args.created_on, args.reason)
    _print({"issued": document["document_id"],
            "supersedes": document["supersedes"],
            "verdict": document["summary"]["verdict"],
            "changes": document["changes"],
            "notice_candidates": document["notice_candidates"]})


def cmd_rereview(args) -> None:
    ledger = Ledger(args.ledger)
    document = ledger.re_review(args.window, args.as_of, Path(args.data),
                                args.created_on)
    _print({"document": document["document_id"],
            "eligible": document["eligible"],
            "observable_calls": document["observable_calls"],
            "decisions": document["decisions"]})


def cmd_notices(args) -> None:
    ledger = Ledger(args.ledger)
    state = ledger.notice_state()
    notices = list(state["notices"].values())
    if args.open_only:
        notices = [n for n in notices if n["status"] == "open"]
    _print(notices)


def cmd_documents(args) -> None:
    ledger = Ledger(args.ledger)
    _print(ledger.list_documents())


def cmd_document(args) -> None:
    ledger = Ledger(args.ledger)
    _print(ledger.get_document(args.document_id))


def cmd_raw(args) -> None:
    materials = load_materials(args.as_of, Path(args.data))
    payload = getattr(materials, args.table)
    if isinstance(payload, list):
        payload = [asdict(row) for row in payload]
    else:
        payload = asdict(payload)
    _print(payload)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="audit",
        description="家庭养老床位值守响应复核：口径查询、月报签发/更正、整改与复验")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("evaluate", help="按截至日复算一个服务窗口的汇总与全部呼叫轨迹")
    p.add_argument("--window", required=True)
    p.add_argument("--as-of", type=_day, required=True)
    p.add_argument("--incident", help="只看某次呼叫（事件身份，如 R01+R02）")
    add_common(p)
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("call", help="按上报号追某次呼叫如何进分母、归责与超时范围")
    p.add_argument("--window", required=True)
    p.add_argument("--report", required=True)
    p.add_argument("--as-of", type=_day, required=True)
    add_common(p)
    p.set_defaults(func=cmd_call)

    p = sub.add_parser("issue", help="在截止日签发不可变月报快照")
    p.add_argument("--window", required=True)
    p.add_argument("--as-of", type=_day, required=True)
    p.add_argument("--created-on", type=_day, required=True)
    add_common(p)
    p.set_defaults(func=cmd_issue)

    p = sub.add_parser("correct", help="补交凭证后追加更正文档（旧月报保留）")
    p.add_argument("--window", required=True)
    p.add_argument("--as-of", type=_day, required=True)
    p.add_argument("--created-on", type=_day, required=True)
    p.add_argument("--reason", required=True)
    add_common(p)
    p.set_defaults(func=cmd_correct)

    p = sub.add_parser("rereview", help="用新一段同承诺值守做整改复验")
    p.add_argument("--window", required=True)
    p.add_argument("--as-of", type=_day, required=True)
    p.add_argument("--created-on", type=_day, required=True)
    add_common(p)
    p.set_defaults(func=cmd_rereview)

    p = sub.add_parser("notices", help="查整改要求台账与事件流")
    p.add_argument("--open-only", action="store_true")
    add_common(p)
    p.set_defaults(func=cmd_notices)

    p = sub.add_parser("documents", help="列出台账中的月报、更正与复验文档")
    add_common(p)
    p.set_defaults(func=cmd_documents)

    p = sub.add_parser("document", help="按文档编号取完整快照（含全部呼叫轨迹）")
    p.add_argument("--document-id", required=True)
    add_common(p)
    p.set_defaults(func=cmd_document)

    p = sub.add_parser("raw", help="查看截至日可见的某张原始资料")
    p.add_argument("--table", required=True,
                   choices=["calls", "links", "signoffs", "calibrations",
                            "outages", "claims", "notices", "windows"])
    p.add_argument("--as-of", type=_day, required=True)
    add_common(p)
    p.set_defaults(func=cmd_raw)
    return parser


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
