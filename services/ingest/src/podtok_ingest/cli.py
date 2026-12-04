"""Entry point for ingestion jobs."""

import argparse
import contextlib
import logging
import time
import uuid
from pathlib import Path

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


# --- seed (task 11) ------------------------------------------------------------------------


def _seed_scope(session, manifest: Path | None) -> list[uuid.UUID] | None:
    """Show ids from --manifest (must be loaded), or every rights-cleared show."""
    from podtok_ingest.seed import ManifestError, read_manifest, show_ids_for

    urls = None
    if manifest is not None:
        try:
            urls = [s.rss_url for s in read_manifest(manifest)]
        except ManifestError as exc:
            log.error("%s:\n  %s", manifest, "\n  ".join(exc.problems))
            return None
    ids = show_ids_for(session, urls)
    if urls is not None and len(ids) < len(urls):
        missing = len(urls) - len(ids)
        log.warning("%d of %d manifest shows aren't loaded (run `seed load`)", missing, len(urls))
    return ids


def _cmd_seed_load(args: argparse.Namespace) -> int:
    from podtok_ingest.seed import ManifestError, load_shows, manifest_warnings, read_manifest

    try:
        shows = read_manifest(args.manifest)
        for warning in manifest_warnings(shows):
            log.warning("manifest: %s", warning)
        with session_scope() as session:
            result = load_shows(session, shows)
            if args.dry_run:
                session.rollback()
    except ManifestError as exc:
        log.error("%s: nothing loaded:\n  %s", args.manifest, "\n  ".join(exc.problems))
        return 2
    verb = "would add" if args.dry_run else "added"
    print(f"{verb} {result.added} shows, updated {result.updated}")
    return 0


def _cmd_seed_cap(args: argparse.Namespace) -> int:
    from podtok_ingest.seed import cap_episodes

    with session_scope() as session:
        ids = _seed_scope(session, args.manifest)
        if ids is None:
            return 2
        result = cap_episodes(
            session, ids, args.episodes_per_show, min_duration_ms=args.min_minutes * 60_000
        )
    print(f"queued {result.queued} episodes, skipped {result.skipped}")
    if result.short_of_target:
        print(f"{len(result.short_of_target)} shows have fewer than {args.episodes_per_show}")
    return 0


def _print_seed_status(manifest: Path | None, *, by_show=False, failures=False) -> int:
    from podtok_ingest.seed import (
        collect_status,
        failure_groups,
        render_show_progress,
        render_status,
        show_progress,
    )

    with session_scope() as session:
        ids = _seed_scope(session, manifest)
        if ids is None:
            return 2
        print(render_status(collect_status(session, ids)))
        if by_show:
            print()
            print(render_show_progress(show_progress(session, ids)))
        if failures:
            groups = failure_groups(session, ids)
            print()
            print("Failures" if groups else "No failures")
            for g in groups:
                print(f"  {g.stage:<11}{g.count:>5}  {g.error}")
    return 0


def _cmd_seed_status(args: argparse.Namespace) -> int:
    return _print_seed_status(args.manifest, by_show=args.by_show, failures=args.failures)


def _cmd_seed_retry(args: argparse.Namespace) -> int:
    from podtok_ingest.seed import retry_failed

    with session_scope() as session:
        ids = _seed_scope(session, args.manifest)
        if ids is None:
            return 2
        n = retry_failed(session, ids, args.stage)
    print(f"{n} failed {args.stage} rows back to pending")
    return 0


def _seed_steps(args: argparse.Namespace, stages: list[str], clients: contextlib.ExitStack):
    """One (name, step) per stage, built up front so a missing key fails before any work."""
    from podtok_core import get_settings
    from podtok_ingest.seed import StepOutcome

    settings = get_settings()
    steps = []
    embedder = None

    def http(timeout: float) -> httpx.Client:
        return clients.enter_context(httpx.Client(timeout=timeout))

    def shared_embedder():
        nonlocal embedder
        if embedder is None:
            from podtok_ingest.embeddings import get_embedder

            embedder = get_embedder()
            embedder.embed(["warm up"])
        return embedder

    def outcome(summary, *ok_lists: str) -> StepOutcome:
        ok = sum(len(getattr(summary, name)) for name in ok_lists)
        return StepOutcome(ok + len(summary.retrying) + len(summary.failed), ok)

    limit = args.batch
    if "transcribe" in stages:
        from podtok_ingest.transcribe import get_transcriber
        from podtok_ingest.transcribe.worker import run_batch as transcribe

        transcriber = get_transcriber(args.stt)
        stt_client = http(120.0)
        steps.append(
            (
                "transcribe",
                lambda: outcome(
                    transcribe(session_scope, transcriber, stt_client, limit=limit), "done"
                ),
            )
        )
    if "segment" in stages:
        from podtok_ingest.segment import get_checker
        from podtok_ingest.segment.worker import run_batch as segment

        checker = get_checker(args.checker)
        steps.append(
            (
                "segment",
                lambda: outcome(
                    segment(session_scope, shared_embedder(), checker, limit=limit), "done"
                ),
            )
        )
    if "enrich" in stages:
        from podtok_ingest.enrich import get_analyzer
        from podtok_ingest.enrich.worker import run_batch as enrich

        analyzer = get_analyzer(session_scope)
        enrich_client = http(120.0)
        steps.append(
            (
                "enrich",
                lambda: outcome(
                    enrich(
                        session_scope, shared_embedder(), analyzer, enrich_client, limit=limit * 5
                    ),
                    "done",
                ),
            )
        )
    if "moderate" in stages:
        from podtok_ingest.moderate import get_moderator
        from podtok_ingest.moderate.worker import run_batch as moderate

        moderator = get_moderator(session_scope)
        threshold = settings.moderation_threshold
        steps.append(
            (
                "moderate",
                lambda: outcome(
                    moderate(session_scope, moderator, threshold, limit=limit * 5),
                    "approved",
                    "flagged",
                ),
            )
        )
    store = None
    if "intros" in stages or "publish" in stages:
        from podtok_ingest.storage import S3Store

        store = S3Store.from_settings(settings)
    if "intros" in stages:
        from podtok_ingest.intro import get_synthesizer, get_topic_writer
        from podtok_ingest.intro.worker import run_batch as intros

        synth = get_synthesizer(args.tts, settings)
        writer = get_topic_writer(session_scope, settings)
        steps.append(
            (
                "intros",
                lambda: outcome(
                    intros(
                        session_scope,
                        writer,
                        synth,
                        store,
                        max_ms=settings.intro_max_ms,
                        limit=limit * 2,
                    ),
                    "done",
                ),
            )
        )
    if "publish" in stages:
        from podtok_ingest.publish.worker import run_batch as publish

        publish_client = http(120.0)
        steps.append(
            (
                "publish",
                lambda: outcome(
                    publish(
                        session_scope,
                        publish_client,
                        store,
                        bitrate=settings.segment_audio_bitrate,
                        limit=limit * 2,
                    ),
                    "done",
                ),
            )
        )
    return steps


def _cmd_seed_run(args: argparse.Namespace) -> int:
    from podtok_ingest.rss import poll_all
    from podtok_ingest.seed import STAGE_NAMES, cap_episodes, drive

    stages = [s.strip() for s in args.stages.split(",")] if args.stages else list(STAGE_NAMES)
    if unknown := sorted(set(stages) - set(STAGE_NAMES)):
        log.error("unknown stages: %s (choose from %s)", unknown, ", ".join(STAGE_NAMES))
        return 2
    with contextlib.ExitStack() as clients:
        try:
            steps = _seed_steps(args, stages, clients)
        except ValueError as exc:  # a backend without its key or package
            log.error("%s", exc)
            return 2
        with session_scope() as session:
            ids = _seed_scope(session, args.manifest)
            if ids is None:
                return 2
            if not ids:
                log.error("no rights-cleared shows to seed; run `seed load` first")
                return 2
        if not args.no_poll:
            with httpx.Client(timeout=30.0) as client, session_scope() as session:
                poll_all(session, client)
        with session_scope() as session:
            cap = cap_episodes(
                session, ids, args.episodes_per_show, min_duration_ms=args.min_minutes * 60_000
            )
        log.info("episode cap: queued %d, skipped %d", cap.queued, cap.skipped)

        def report(n: int) -> None:
            if n % args.report_every == 0:
                _print_seed_status(args.manifest)

        passes = drive(
            steps, idle_sleep=args.idle_sleep, max_passes=args.max_passes, after_pass=report
        )
    log.info("stopped after %d passes", passes)
    _print_seed_status(args.manifest, failures=True)
    print(
        "\nNext: review flagged segments at /admin/review (approved ones then need "
        "`seed run --stages intros,publish`), and run `make reindex` once the catalog is loaded."
    )
    return 0


def _add_seed_parser(stages) -> None:
    from podtok_ingest.seed import (
        DEFAULT_EPISODES_PER_SHOW,
        DEFAULT_MIN_EPISODE_MINUTES,
        STAGE_NAMES,
    )

    seed = stages.add_parser("seed", help="seed catalog backfill (task 11)")
    cmds = seed.add_subparsers(dest="seed_command", required=True)

    def manifest_arg(p, required=False):
        p.add_argument(
            "--manifest",
            type=Path,
            required=required,
            help="TOML show list; default: every rights-cleared show",
        )

    def cap_args(p):
        p.add_argument(
            "--episodes-per-show",
            type=int,
            default=DEFAULT_EPISODES_PER_SHOW,
            help="newest episodes per show to process (default %(default)s)",
        )
        p.add_argument(
            "--min-minutes",
            type=int,
            default=DEFAULT_MIN_EPISODE_MINUTES,
            help="skip episodes known to be shorter (default %(default)s)",
        )

    load = cmds.add_parser("load", help="add/update the manifest's shows (rights-cleared)")
    load.add_argument("manifest", type=Path)
    load.add_argument("--dry-run", action="store_true", help="check the manifest; save nothing")
    load.set_defaults(func=_cmd_seed_load)

    cap = cmds.add_parser("cap", help="queue each show's newest episodes, skip the rest")
    manifest_arg(cap)
    cap_args(cap)
    cap.set_defaults(func=_cmd_seed_cap)

    run = cmds.add_parser(
        "run", help="poll RSS, cap episodes, then run every stage until nothing is left"
    )
    manifest_arg(run)
    cap_args(run)
    run.add_argument(
        "--stages",
        help=f"comma-separated subset of {','.join(STAGE_NAMES)} (default: all), e.g. to "
        "leave transcription to separate `transcribe --loop` workers",
    )
    run.add_argument(
        "--stt", choices=["deepgram", "local"], help="speech-to-text (default: STT_BACKEND)"
    )
    run.add_argument(
        "--tts",
        choices=["openai", "piper"],
        default="piper",
        help="intro voice (default: %(default)s)",
    )
    run.add_argument(
        "--checker", choices=["claude", "heuristic"], help="segmentation context check"
    )
    run.add_argument(
        "--batch", type=int, default=10, help="episodes per batch (segments: 2-5x this)"
    )
    run.add_argument("--no-poll", action="store_true", help="don't poll RSS first")
    run.add_argument("--max-passes", type=int, help="stop after this many passes")
    run.add_argument(
        "--idle-sleep",
        type=float,
        default=30.0,
        help="seconds to wait after a pass where everything failed or is retrying",
    )
    run.add_argument("--report-every", type=int, default=5, help="print progress every N passes")
    run.set_defaults(func=_cmd_seed_run)

    status = cmds.add_parser("status", help="progress through every pipeline stage")
    manifest_arg(status)
    status.add_argument("--by-show", action="store_true", help="also one line per show")
    status.add_argument("--failures", action="store_true", help="also the commonest errors")
    status.set_defaults(func=_cmd_seed_status)

    retry = cmds.add_parser("retry", help="failed rows of a stage back to pending")
    retry.add_argument("stage", choices=STAGE_NAMES)
    manifest_arg(retry)
    retry.set_defaults(func=_cmd_seed_retry)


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

    _add_seed_parser(stages)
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
