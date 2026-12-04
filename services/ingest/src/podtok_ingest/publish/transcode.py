"""Cut a segment out of its episode, normalize loudness, and encode it as Opus.

All in-process with PyAV (FFmpeg's libraries, bundled), so no ffmpeg binary is needed:

1. measure: decode the segment's range, downmix to 48 kHz mono, and read its integrated
   loudness and true peak with FFmpeg's ebur128 filter;
2. render: the same range through `volume` (the exact gain to reach the target) and
   `alimiter` (a peak limiter, so the gain can't push peaks past the ceiling), encoded as
   Ogg Opus;
3. verify: measure the encoded file and render again (up to MAX_PASSES in all) if its true
   peak is over the ceiling (Opus overshoot: lower the limiter) or its loudness misses the
   target by more than CORRECTION_LU (correct the gain by the difference).

A single linear gain keeps the speech's dynamics untouched, unlike one-pass `loudnorm`,
which rides the gain continuously and only approximates the target.
"""

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

TARGET_LUFS = -16.0
TRUE_PEAK_DBTP = -1.5
# alimiter limits sample peaks; leave room for inter-sample peaks and Opus's own overshoot.
LIMITER_DBFS = -2.0
MAX_GAIN_DB = 40.0  # past this the "speech" is almost certainly noise or a broken file
MIN_LIMITER_DBFS = -6.0
CORRECTION_LU = 0.5
TOLERANCE_LU = 1.0
MAX_PASSES = 3
OUT_RATE = 48_000


class TranscodeError(Exception):
    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Loudness:
    integrated_lufs: float | None  # None when there's nothing above the gate (silence)
    true_peak_dbtp: float | None
    duration_ms: int


@dataclass(frozen=True)
class TranscodeResult:
    source: Loudness
    output: Loudness
    gain_db: float
    limiter_dbfs: float
    passes: int
    bytes: int

    @property
    def on_target(self) -> bool:
        return abs(TARGET_LUFS - (self.output.integrated_lufs or -99.0)) <= TOLERANCE_LU


def _db(linear: float | None) -> float | None:
    if linear is None or linear <= 0:
        return None
    return round(20 * math.log10(linear), 2)


def _decode_range(path: Path, start_ms: int | None, end_ms: int | None):
    """(stream, frame iterator) for the frames covering [start_ms, end_ms)."""
    try:
        container = av.open(str(path))
    except av.FFmpegError as exc:
        raise TranscodeError(f"could not open audio: {exc}") from exc
    if not container.streams.audio:
        container.close()
        raise TranscodeError("file has no audio stream")
    stream = container.streams.audio[0]

    def frames() -> Iterator[av.AudioFrame]:
        with container:
            try:
                if start_ms:
                    # Seek a little early (seeks land on earlier packets); atrim cuts exactly.
                    container.seek(max(0, start_ms - 1_000) * 1_000)
                for frame in container.decode(stream):
                    if end_ms is not None and frame.time is not None and frame.time * 1000 > end_ms:
                        break
                    yield frame
            except av.FFmpegError as exc:
                raise TranscodeError(f"could not decode audio: {exc}") from exc

    return stream, frames()


def _run(
    path: Path,
    start_ms: int | None,
    end_ms: int | None,
    filters: list[tuple[str, str]],
    sink: Callable[[av.AudioFrame], None],
) -> None:
    stream, frames = _decode_range(path, start_ms, end_ms)
    graph = av.filter.Graph()
    nodes = [graph.add_abuffer(template=stream)]
    if start_ms is not None and end_ms is not None:
        nodes += [
            graph.add("atrim", f"start={start_ms / 1000}:end={end_ms / 1000}"),
            graph.add("asetpts", "PTS-STARTPTS"),
        ]
    nodes += [
        graph.add("aformat", f"sample_fmts=flt:channel_layouts=mono:sample_rates={OUT_RATE}"),
        *(graph.add(name, args) for name, args in filters),
        graph.add("abuffersink"),
    ]
    for a, b in zip(nodes, nodes[1:], strict=False):
        a.link_to(b)
    graph.configure()

    def drain() -> None:
        while True:
            try:
                sink(graph.pull())
            except (av.BlockingIOError, av.EOFError):
                return

    for frame in frames:
        graph.push(frame)
        drain()
    graph.push(None)
    drain()


def measure(path: Path, start_ms: int | None = None, end_ms: int | None = None) -> Loudness:
    """Integrated loudness and true peak (mono downmix, as it will be encoded)."""
    state: dict = {"I": None, "TP": None, "samples": 0}

    def sink(frame: av.AudioFrame) -> None:
        state["samples"] += frame.samples
        if (value := frame.metadata.get("lavfi.r128.I")) is not None:
            state["I"] = float(value)
        if (value := frame.metadata.get("lavfi.r128.true_peak")) is not None:
            state["TP"] = float(value)

    _run(path, start_ms, end_ms, [("ebur128", "metadata=1:peak=true")], sink)
    if state["samples"] == 0:
        raise TranscodeError("no audio in the segment's time range")
    integrated = state["I"]
    if integrated is not None and integrated <= -69.9:  # ebur128's "nothing gated yet"
        integrated = None
    return Loudness(
        integrated_lufs=None if integrated is None else round(integrated, 2),
        true_peak_dbtp=_db(state["TP"]),
        duration_ms=round(state["samples"] * 1000 / OUT_RATE),
    )


def render(
    path: Path,
    start_ms: int,
    end_ms: int,
    gain_db: float,
    out: Path,
    bitrate: int,
    limiter_dbfs: float = LIMITER_DBFS,
) -> None:
    """The segment with `gain_db` applied and peaks limited, as Ogg Opus at `bitrate`."""
    limit = 10 ** (limiter_dbfs / 20)
    with av.open(str(out), mode="w", format="ogg") as container:
        # Constrained VBR keeps the file size close to the nominal bitrate (predictable
        # storage and data use) while still letting Opus spend bits where speech needs them.
        stream = container.add_stream(
            "libopus", rate=OUT_RATE, options={"vbr": "constrained", "application": "audio"}
        )
        stream.layout = "mono"
        stream.bit_rate = bitrate
        fifo = av.AudioFifo()
        size = stream.codec_context.frame_size or 960

        def sink(frame: av.AudioFrame) -> None:
            frame.pts = None
            fifo.write(frame)
            while fifo.samples >= size:
                for packet in stream.encode(fifo.read(size)):
                    container.mux(packet)

        _run(
            path,
            start_ms,
            end_ms,
            [
                ("volume", f"volume={gain_db:.3f}dB"),
                # level=0: don't let the limiter re-normalize the output on its own.
                ("alimiter", f"limit={limit:.4f}:attack=5:release=50:level=0"),
            ],
            sink,
        )
        if fifo.samples:
            for packet in stream.encode(fifo.read()):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


def transcode_segment(
    source: Path, start_ms: int, end_ms: int, out: Path, *, bitrate: int = 48_000
) -> TranscodeResult:
    """Render until the peaks are under the ceiling and the loudness is on target.

    The peak ceiling wins: Opus can overshoot the limiter on noisy or very dynamic audio,
    so if the encoded file's true peak is over TRUE_PEAK_DBTP the limiter is lowered and
    the segment rendered again. Holding the ceiling can cost loudness on very peaky audio;
    then the file is still published, a little under target, and `on_target` says so.
    """
    src = measure(source, start_ms, end_ms)
    if src.integrated_lufs is None:
        raise TranscodeError("segment audio is silent (no loudness above the gate)")
    gain = min(TARGET_LUFS - src.integrated_lufs, MAX_GAIN_DB)
    ceiling = LIMITER_DBFS
    passes = 0
    while True:
        passes += 1
        render(source, start_ms, end_ms, gain, out, bitrate, ceiling)
        result = measure(out)
        if result.integrated_lufs is None:
            raise TranscodeError("encoded audio is silent")
        if passes == MAX_PASSES:
            break
        over = (result.true_peak_dbtp or -99.0) - TRUE_PEAK_DBTP
        miss = TARGET_LUFS - result.integrated_lufs
        if over > 0 and ceiling > MIN_LIMITER_DBFS:
            ceiling = max(ceiling - over - 0.2, MIN_LIMITER_DBFS)
        elif abs(miss) > CORRECTION_LU and gain + miss <= MAX_GAIN_DB:
            gain += miss
        else:
            break
    return TranscodeResult(
        source=src,
        output=result,
        gain_db=round(gain, 2),
        limiter_dbfs=round(ceiling, 2),
        passes=passes,
        bytes=out.stat().st_size,
    )


def samples(path: Path) -> np.ndarray:
    """Decoded mono 48 kHz samples (for tests and checks)."""
    chunks: list[np.ndarray] = []
    _run(path, None, None, [], lambda f: chunks.append(f.to_ndarray().reshape(-1)))
    return np.concatenate(chunks) if chunks else np.zeros(0, np.float32)
