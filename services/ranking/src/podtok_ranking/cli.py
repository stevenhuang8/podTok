"""podtok-ranking: ranking jobs and checks."""

import argparse


def _cmd_ann_bench(args: argparse.Namespace) -> int:
    from podtok_core.db import new_session
    from podtok_ranking.bench import run

    session = new_session()
    try:
        for n in args.segments:
            result = run(session, segments=n, queries=args.queries, k=args.k, uniform=args.uniform)
            print(result.report())
            session.rollback()  # nothing is kept
    finally:
        session.rollback()
        session.close()
    return 0


def _cmd_reindex(args: argparse.Namespace) -> int:
    import time

    from podtok_core.db import get_engine
    from podtok_ranking.retrieval import reindex

    started = time.perf_counter()
    reindex(get_engine())
    print(f"rebuilt ix_segments_embedding_servable_hnsw in {time.perf_counter() - started:.1f} s")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="podtok-ranking", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    bench = commands.add_parser(
        "ann-bench",
        help="ANN latency, recall and index build time on synthetic segments (rolled back)",
    )
    bench.add_argument("--segments", type=int, nargs="+", default=[1_000, 10_000])
    bench.add_argument("--queries", type=int, default=100)
    bench.add_argument("--k", type=int, default=50)
    bench.add_argument("--uniform", action="store_true", help="uniform random vectors (worst case)")
    bench.set_defaults(func=_cmd_ann_bench)
    commands.add_parser(
        "reindex", help="rebuild the segment ANN index (after bulk loads; doesn't block)"
    ).set_defaults(func=_cmd_reindex)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
