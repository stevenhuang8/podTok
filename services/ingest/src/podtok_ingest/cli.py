"""Entry point for ingestion jobs."""

import argparse
import logging
import time
import uuid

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


def _cmd_segment(args: argparse.Namespace) -> int:
    from podtok_ingest.embeddings import get_embedder
    from podtok_ingest.segment import get_checker

    try:
        checker = get_checker(args.checker)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    embedder = get_embedder()
    embedder.embed(["warm up"])  # load (and on first use download) the model up front
    if args.dry_run:
        return _segment_dry_run(args.episode, embedder, checker)

    from podtok_ingest.segment.worker import run_batch

    while True:
        summary = run_batch(
            session_scope, embedder, checker, limit=args.limit, episode_id=args.episode
        )
        log.info(
            "segmented %d episodes into %d segments (%d candidates rejected); "
            "retrying %d, failed %d",
            len(summary.done),
            summary.segments,
            summary.rejected,
            len(summary.retrying),
            len(summary.failed),
        )
        idle = not (summary.done or summary.retrying or summary.failed)
        if not args.loop:
            return 1 if summary.failed and not summary.done else 0
        if idle:
            time.sleep(args.interval)


def _segment_dry_run(episode_id, embedder, checker) -> int:
    from podtok_core.db import Transcript
    from podtok_ingest.segment import segment_words

    if episode_id is None:
        log.error("--dry-run needs --episode")
        return 2
    with session_scope() as session:
        words = session.scalar(select(Transcript.words).where(Transcript.episode_id == episode_id))
    if words is None:
        log.error("episode %s has no transcript", episode_id)
        return 1
    result = segment_words(words, embedder, checker)

    def clock(ms: int) -> str:
        s = ms // 1000
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"

    print(f"{result.sentences} sentences")
    for s in result.segments:
        shift = f" (start moved {s.shifted_by} sentence(s))" if s.shifted_by else ""
        print(
            f"KEEP   {clock(s.start_ms)}-{clock(s.end_ms)} {s.duration_ms / 60000:4.1f} min "
            f"score {s.boundary_score:.2f}  {s.title}{shift}"
        )
    for r in result.rejected:
        print(f"REJECT {clock(r.start_ms)}-{clock(r.end_ms)}  {r.reason}")
    return 0


def _cmd_enrich(args: argparse.Namespace) -> int:
    from podtok_ingest.embeddings import get_embedder
    from podtok_ingest.enrich import get_analyzer
    from podtok_ingest.enrich.worker import run_batch

    try:
        analyzer = get_analyzer(session_scope)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    embedder = get_embedder()
    embedder.embed(["warm up"])
    with httpx.Client(timeout=120.0) as client:
        while True:
            summary = run_batch(session_scope, embedder, analyzer, client, limit=args.limit)
            log.info(
                "enriched %d segments, retrying %d, failed %d",
                len(summary.done),
                len(summary.retrying),
                len(summary.failed),
            )
            idle = not (summary.done or summary.retrying or summary.failed)
            if not args.loop:
                return 1 if summary.failed and not summary.done else 0
            if idle:
                time.sleep(args.interval)


def _cmd_moderate(args: argparse.Namespace) -> int:
    from podtok_core import get_settings
    from podtok_ingest.moderate import get_moderator
    from podtok_ingest.moderate.worker import run_batch

    try:
        moderator = get_moderator(session_scope)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    threshold = get_settings().moderation_threshold
    while True:
        summary = run_batch(session_scope, moderator, threshold, limit=args.limit)
        log.info(
            "approved %d segments, sent %d to review; retrying %d, failed %d (also to review)",
            len(summary.approved),
            len(summary.flagged),
            len(summary.retrying),
            len(summary.failed),
        )
        idle = not (summary.approved or summary.flagged or summary.retrying or summary.failed)
        if not args.loop:
            return 0
        if idle:
            time.sleep(args.interval)


def _cmd_intros(args: argparse.Namespace) -> int:
    from podtok_core import get_settings
    from podtok_ingest.intro import get_synthesizer, get_topic_writer
    from podtok_ingest.intro.worker import run_batch
    from podtok_ingest.storage import S3Store

    settings = get_settings()
    try:
        synth = get_synthesizer(args.backend, settings)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    writer = get_topic_writer(session_scope, settings)
    store = S3Store.from_settings(settings)
    while True:
        summary = run_batch(
            session_scope,
            writer,
            synth,
            store,
            max_ms=settings.intro_max_ms,
            limit=args.limit,
        )
        mean = sum(summary.seconds) / len(summary.seconds) if summary.seconds else 0.0
        log.info(
            "made %d intros (%.1f s each on average), retrying %d, failed %d",
            len(summary.done),
            mean,
            len(summary.retrying),
            len(summary.failed),
        )
        idle = not (summary.done or summary.retrying or summary.failed)
        if not args.loop:
            return 1 if summary.failed and not summary.done else 0
        if idle:
            time.sleep(args.interval)


def _cmd_publish(args: argparse.Namespace) -> int:
    from podtok_core import get_settings
    from podtok_ingest.publish.worker import run_batch
    from podtok_ingest.storage import S3Store

    settings = get_settings()
    store = S3Store.from_settings(settings)
    with httpx.Client(timeout=120.0) as client:
        while True:
            summary = run_batch(
                session_scope,
                client,
                store,
                bitrate=settings.segment_audio_bitrate,
                limit=args.limit,
            )
            rtf = summary.realtime_factor
            log.info(
                "published %d segments (%.1f min of audio%s; %d off the loudness target), "
                "retrying %d, failed %d",
                len(summary.done),
                summary.audio_seconds / 60,
                f", {rtf:.3f}x real time" if rtf is not None else "",
                len(summary.off_target),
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

    segment = stages.add_parser("segment", help="cut transcribed episodes into segments")
    segment.add_argument(
        "--checker",
        choices=["claude", "heuristic"],
        help="context-dependence check (default: claude if ANTHROPIC_API_KEY is set)",
    )
    segment.add_argument("--limit", type=int, default=10, help="episodes per batch")
    segment.add_argument("--episode", type=uuid.UUID, help="only this episode")
    segment.add_argument(
        "--dry-run", action="store_true", help="print the segments for --episode; save nothing"
    )
    segment.add_argument(
        "--loop", action="store_true", help="keep going; sleep --interval when idle"
    )
    segment.add_argument("--interval", type=int, default=300)
    segment.set_defaults(func=_cmd_segment)

    enrich = stages.add_parser("enrich", help="enrich new segments (topics, audio, flags)")
    enrich.add_argument("--limit", type=int, default=50, help="segments per batch")
    enrich.add_argument(
        "--loop", action="store_true", help="keep going; sleep --interval when idle"
    )
    enrich.add_argument("--interval", type=int, default=300)
    enrich.set_defaults(func=_cmd_enrich)

    moderate = stages.add_parser(
        "moderate", help="safety-check enriched segments; approve or send to human review"
    )
    moderate.add_argument("--limit", type=int, default=50, help="segments per batch")
    moderate.add_argument(
        "--loop", action="store_true", help="keep going; sleep --interval when idle"
    )
    moderate.add_argument("--interval", type=int, default=300)
    moderate.set_defaults(func=_cmd_moderate)

    intros = stages.add_parser("intros", help="spoken intros for approved segments")
    intros.add_argument(
        "--backend",
        choices=["openai", "piper"],
        help="text-to-speech engine (default: TTS_BACKEND, else openai)",
    )
    intros.add_argument("--limit", type=int, default=20, help="segments per batch")
    intros.add_argument(
        "--loop", action="store_true", help="keep going; sleep --interval when idle"
    )
    intros.add_argument("--interval", type=int, default=300)
    intros.set_defaults(func=_cmd_intros)

    publish = stages.add_parser(
        "publish", help="cut, loudness-normalize and upload approved segments' audio"
    )
    publish.add_argument("--limit", type=int, default=20, help="segments per batch")
    publish.add_argument(
        "--loop", action="store_true", help="keep going; sleep --interval when idle"
    )
    publish.add_argument("--interval", type=int, default=300)
    publish.set_defaults(func=_cmd_publish)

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
