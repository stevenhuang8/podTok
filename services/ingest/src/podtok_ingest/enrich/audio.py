"""Audio features for one segment, read from the episode file with PyAV (FFmpeg libraries
bundled in the wheel, so no system ffmpeg is needed).

- Loudness: integrated loudness (EBU R128 / ITU BS.1770) from FFmpeg's ebur128 filter.
- Quality: an SNR estimate. Speech energy (95th percentile of 20 ms frame levels) over the
  noise floor heard in the pauses (10th percentile), mapped to 0-1, with a penalty for
  clipping. Crude next to a learned model like NISQA, but needs no PyTorch and catches
  the usual problems: hiss, room noise, music beds, distortion.
"""

from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

ANALYSIS_RATE = 16_000
FRAME = ANALYSIS_RATE // 50  # 20 ms


class AudioAnalysisError(Exception):
    pass


@dataclass(frozen=True)
class AudioStats:
    loudness_lufs: float | None
    snr_db: float
    clipped_fraction: float
    quality_score: float


def quality_from(snr_db: float, clipped_fraction: float) -> float:
    score = min(max((snr_db - 10.0) / 30.0, 0.0), 1.0)  # 10 dB -> 0, 40 dB -> 1
    score *= 1.0 - min(clipped_fraction / 0.01, 1.0)  # 1% clipped samples -> 0
    return round(score, 3)


def snr_estimate(samples: np.ndarray) -> tuple[float, float]:
    """(snr_db, clipped_fraction) for mono float samples in [-1, 1]."""
    n = len(samples) // FRAME
    if n < 10:
        raise AudioAnalysisError("segment audio is too short to analyse")
    frames = samples[: n * FRAME].reshape(n, FRAME).astype(np.float64)
    rms = np.sqrt((frames**2).mean(axis=1))
    level = 20 * np.log10(np.maximum(rms, 1e-5))  # floor at -100 dBFS (digital silence)
    snr = float(np.percentile(level, 95) - np.percentile(level, 10))
    clipped = float((np.abs(samples) >= 0.999).mean())
    return round(snr, 2), clipped


def analyze_segment_audio(path: Path, start_ms: int, end_ms: int) -> AudioStats:
    try:
        container = av.open(str(path))
    except av.FFmpegError as exc:
        raise AudioAnalysisError(f"could not open audio: {exc}") from exc
    with container:
        if not container.streams.audio:
            raise AudioAnalysisError("file has no audio stream")
        stream = container.streams.audio[0]
        graph = av.filter.Graph()
        nodes = [
            graph.add_abuffer(template=stream),
            graph.add("atrim", f"start={start_ms / 1000}:end={end_ms / 1000}"),
            graph.add("asetpts", "PTS-STARTPTS"),
            graph.add("ebur128", "metadata=1"),
            graph.add(
                "aformat", f"sample_fmts=flt:channel_layouts=mono:sample_rates={ANALYSIS_RATE}"
            ),
            graph.add("abuffersink"),
        ]
        for a, b in zip(nodes, nodes[1:], strict=False):
            a.link_to(b)
        graph.configure()

        chunks: list[np.ndarray] = []
        loudness: float | None = None

        def drain() -> None:
            nonlocal loudness
            while True:
                try:
                    out = graph.pull()
                except (av.BlockingIOError, av.EOFError):
                    return
                chunks.append(out.to_ndarray().reshape(-1))
                value = out.metadata.get("lavfi.r128.I")
                if value is not None:
                    loudness = float(value)

        try:
            # Seek a little before the start (seeks land on earlier packets); atrim cuts exactly.
            container.seek(max(0, start_ms - 1_000) * 1_000)
            for frame in container.decode(stream):
                if frame.time is not None and frame.time * 1000 > end_ms:
                    break
                graph.push(frame)
                drain()
            graph.push(None)
            drain()
        except av.FFmpegError as exc:
            raise AudioAnalysisError(f"could not decode audio: {exc}") from exc

    if not chunks:
        raise AudioAnalysisError("no audio in the segment's time range")
    samples = np.concatenate(chunks)
    snr, clipped = snr_estimate(samples)
    # ebur128 reports -70 LUFS until it has gated audio; treat that as unknown.
    if loudness is not None and loudness <= -69.9:
        loudness = None
    return AudioStats(
        loudness_lufs=None if loudness is None else round(loudness, 2),
        snr_db=snr,
        clipped_fraction=round(clipped, 5),
        quality_score=quality_from(snr, clipped),
    )
