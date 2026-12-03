"""Entry point for ingestion jobs."""

import argparse
import logging
import time

import httpx
from sqlalchemy import select

from podtok_core.db import Show, session_scope

log = logging.getLogger("podtok_ingest")


def _cmd_rss_poll(args: argparse.Namespace) -> int:
    from podtok_ingest.rss import poll_all

    while True:
        with httpx.Client(timeout=30.0) as client, session_scope() as session:
            summary = poll_all(session, client)
        if not args.loop:
            return 1 if summary.errors and not summary.added else 0
        log.info("sleeping %ss until next poll", args.interval)
        time.sleep(args.interval)


def _cmd_transcribe(args: argparse.Namespace) -> int:
    from podtok_ingest.transcribe import get_transcriber
    from podtok_ingest.transcribe.worker import run_batch

    try:
        transcriber = get_transcriber(args.backend)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    with httpx.Client(timeout=120.0) as client:
        while True:
            summary = run_batch(session_scope, transcriber, client, limit=args.limit)
            log.info(
                "transcribed %d, retrying %d, failed %d",
                len(summary.done),
                len(summary.retrying),
                len(summary.failed),
            )
            idle = not (summary.done or summary.retrying or summary.failed)
            if not args.loop:
                return 1 if summary.failed and not summary.done else 0
            if idle:
                time.sleep(args.interval)


def _cmd_shows_add(args: argparse.Namespace) -> int:
    with session_scope() as session:
        show = session.scalar(select(Show).where(Show.rss_url == args.rss_url))
        if show is None:
            show = Show(rss_url=args.rss_url, title=args.title or args.rss_url)
            session.add(show)
        show.rights_allows_segmentation = args.allow_segmentation
        show.top_show = args.top_show
        session.flush()
        print(
            f"{show.id}  {show.rss_url}  segmentation={'yes' if args.allow_segmentation else 'no'}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="podtok-ingest", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    stages = parser.add_subparsers(dest="command", metavar="<command>")

    rss = stages.add_parser("rss", help="RSS feed ingestion")
    rss_cmds = rss.add_subparsers(dest="rss_command", required=True)
    poll = rss_cmds.add_parser("poll", help="poll all rights-cleared shows once (or --loop)")
    poll.add_argument("--loop", action="store_true", help="keep polling every --interval seconds")
    poll.add_argument("--interval", type=int, default=1800)
    poll.set_defaults(func=_cmd_rss_poll)

    transcribe = stages.add_parser("transcribe", help="transcribe pending episodes")
    transcribe.add_argument(
        "--backend",
        choices=["deepgram", "local"],
        help="speech-to-text engine (default: STT_BACKEND, else deepgram)",
    )
    transcribe.add_argument("--limit", type=int, default=10, help="episodes per batch")
    transcribe.add_argument(
        "--loop", action="store_true", help="keep going; sleep --interval when idle"
    )
    transcribe.add_argument("--interval", type=int, default=300)
    transcribe.set_defaults(func=_cmd_transcribe)

    shows = stages.add_parser("shows", help="manage the show catalog")
    shows_cmds = shows.add_subparsers(dest="shows_command", required=True)
    add = shows_cmds.add_parser("add", help="add or update a show by RSS URL")
    add.add_argument("rss_url")
    add.add_argument("--title")
    add.add_argument(
        "--allow-segmentation",
        action="store_true",
        help="rights cleared: episodes of this show may be segmented",
    )
    add.add_argument("--top-show", action="store_true", help="human-review every segment")
    add.set_defaults(func=_cmd_shows_add)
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
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
