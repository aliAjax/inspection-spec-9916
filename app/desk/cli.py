"""命令行入口：生成并落盘更正后的换页单与清点报告。

示例：

    python3 -m app.desk.cli run \\
        --ledger examples/cabinet-96.json \\
        --outdir output --interrupt-after 2

不带 ``--ledger`` 时使用内置的当天 96 张场景（与 examples/cabinet-96.json 同源）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.desk.counting import run_counting_with_recovery
from app.desk.ledger import (
    PAGE_BUDGET_MS,
    PAGE_SIZE,
    WORKER_COUNT,
    default_scenario,
    load_ledger,
)
from app.desk.render import render_form_json, render_form_markdown, render_report_json
from app.jsoncodec import dump


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m app.desk.cli",
        description="按柜册版次更正换页单勾选：并发清点 96 张、24 条/翻、100ms 预算、中断恢复。",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="执行清点+对账并写出换页单/报告")
    run.add_argument("--ledger", help="柜册底稿 JSON；缺省使用内置 96 张场景")
    run.add_argument("--outdir", default="output", help="产物目录（默认 output）")
    run.add_argument("--workers", type=int, default=WORKER_COUNT, help="并发文控数（默认 6）")
    run.add_argument("--page-size", type=int, default=PAGE_SIZE, help="每翻条数（默认 24）")
    run.add_argument("--budget-ms", type=float, default=PAGE_BUDGET_MS, help="单页耗时预算毫秒（默认 100）")
    run.add_argument("--interrupt-after", type=int, default=2,
                    help="在第几翻后模拟中断并从断点恢复（0 表示不演练中断）")
    run.add_argument("--shift-date", default=None, help="班次日期 YYYY-MM-DD（默认今天）")
    run.add_argument("--keep-checkpoint", action="store_true", help="保留断点文件")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "run":  # pragma: no cover - argparse 已限定
        return 2

    ledger = load_ledger(args.ledger) if args.ledger else default_scenario()
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    checkpoint = outdir / ".desk-counting-checkpoint.json"

    bundle = run_counting_with_recovery(
        ledger,
        checkpoint_path=checkpoint,
        interrupt_after_batches=args.interrupt_after,
        workers=args.workers,
        page_size=args.page_size,
        budget_ms=args.budget_ms,
        shift_date=args.shift_date,
    )
    form = bundle["form"]
    report = bundle["report"]

    form_json_path = outdir / "换页单.json"
    form_md_path = outdir / "换页单.md"
    report_path = outdir / "清点报告.json"
    form_json_path.write_text(render_form_json(form), encoding="utf-8")
    form_md_path.write_text(render_form_markdown(form), encoding="utf-8")
    report_path.write_text(render_report_json(report), encoding="utf-8")

    if not args.keep_checkpoint and checkpoint.exists():
        checkpoint.unlink()

    summary = {
        "ok": True,
        "form_id": form["form_id"],
        "signed_edition": form["edition"]["id"],
        "sign_decision": form["decision"]["choose"],
        "reprint_pages": form["marks"]["reprint_pages"],
        "remove_pages": form["marks"]["remove_pages"],
        "unchecked_count": form["marks"]["unchecked_count"],
        "paper_sheets_required": form["marks"]["paper_sheets_required"],
        "within_page_budget": form["counting"]["within_page_budget"],
        "max_page_elapsed_ms": form["counting"]["max_page_elapsed_ms"],
        "recovery": report["recovery"],
        "files": {
            "form_json": str(form_json_path),
            "form_markdown": str(form_md_path),
            "report_json": str(report_path),
        },
    }
    print(dump(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
