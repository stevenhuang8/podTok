"""Compute and show pod_tok's daily v1 success metrics."""

import argparse
import logging
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from podtok_analytics.job import run
from podtok_core.db import DailyMetric, session_scope

log = logging.getLogger("podtok_analytics")


def _yesterday() -> date:
    return datetime.now(UTC).date() - timedelta(days=1)


def _days(args: argparse.Namespace) -> list[date]:
    last = args.date or _yesterday()
    return [last - timedelta(days=i) for i in reversed(range(args.days))]


def _cmd_compute(args: argparse.Namespace) -> int:
    with session_scope() as db:
        results = run(db, _days(args))
    for day, metrics in results.items():
        drives = metrics["drives"].sample_size
        print(f"{day}  {len(metrics)} metrics  ({drives} drives)")
    return 0


def _fmt(value: float | None, metric: str) -> str:
    if value is None:
        return "-"
    if metric.endswith("_rate") or metric.endswith("_retention"):
        return f"{value:.1%}"
    if metric == "drives":
        return f"{value:.0f}"
    return f"{value:.2f}"


def _cmd_report(args: argparse.Namespace) -> int:
    days = _days(args)
    with session_scope() as db:
        rows = db.scalars(
            select(DailyMetric)
            .where(DailyMetric.day >= days[0], DailyMetric.day <= days[-1])
            .order_by(DailyMetric.metric, DailyMetric.day)
        ).all()
    if not rows:
        print("No metrics stored for that range; run `podtok-analytics compute` first.")
        return 1
    table: dict[str, dict[date, DailyMetric]] = {}
    for r in rows:
        table.setdefault(r.metric, {})[r.day] = r
    width = max(len(m) for m in table)
    print(" " * width + "".join(f"{d:%m-%d}".rjust(9) for d in days))
    for metric, by_day in table.items():
        cells = [_fmt(by_day[d].value, metric) if d in by_day else "" for d in days]
        print(metric.ljust(width) + "".join(c.rjust(9) for c in cells))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="podtok-analytics", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    cmds = parser.add_subparsers(dest="command", metavar="<command>")

    for name, func, help_text, default_days in (
        ("compute", _cmd_compute, "compute and store metrics (default: yesterday, UTC)", 1),
        ("report", _cmd_report, "print stored metrics as a table", 14),
    ):
        cmd = cmds.add_parser(name, help=help_text)
        cmd.add_argument(
            "--date", type=date.fromisoformat, help="last day, YYYY-MM-DD (default: yesterday)"
        )
        cmd.add_argument(
            "--days", type=int, default=default_days, help="number of days ending at --date"
        )
        cmd.set_defaults(func=func)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command is None:
        parser.print_help()
        return 0
    if args.days < 1:
        parser.error("--days must be at least 1")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
