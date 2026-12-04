import wave

import av
import numpy as np
import pytest

from podtok_ingest.publish.transcode import (
    TARGET_LUFS,
    TranscodeError,
    measure,
    samples,
    transcode_segment,
)


def speechlike(seconds, rate=44_100, seed=0):
    """A voiced, speech-like signal: harmonics of a wobbling ~140 Hz pitch in ~3.5 Hz
    syllables with a pause every 2 s. Its peak-to-loudness ratio (~16 dB) is in the range
    of real speech."""
    t = np.arange(int(seconds * rate)) / rate
    f0 = 140 + 20 * np.sin(2 * np.pi * (0.5 + 0.1 * seed) * t)
    phase = 2 * np.pi * np.cumsum(f0) / rate
    voiced = sum(np.sin(k * phase) / k for k in range(1, 12))
    envelope = (0.6 + 0.4 * np.sin(2 * np.pi * 0.7 * t)) * np.clip(
        np.sin(2 * np.pi * 3.5 * t), 0, None
    ) ** 0.5
    x = voiced * envelope * ((t % 2.0) < 1.6)
    return x / np.abs(x).max()


def noise_bursts(seconds, rate=44_100):
    """Noisy, peaky audio: Opus overshoots the limiter on this, so the peak control has to
    re-render."""
    rng = np.random.default_rng(0)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    x = np.convolve(rng.standard_normal(n), np.ones(8) / 8, mode="same")
    x *= np.clip(np.sin(2 * np.pi * 4 * t), 0, None) ** 2
    return x / np.abs(x).max()


def write_wav(path, channels, rate=44_100):
    """channels: array of shape (n,) or (2, n), floats in [-1, 1]."""
    data = np.atleast_2d(channels)
    pcm = (np.clip(data, -1, 1) * 32767).astype("<i2").T.copy()
    with wave.open(str(path), "wb") as f:
        f.setnchannels(data.shape[0])
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm.tobytes())
    return path


def write_mp3(path, mono, rate=44_100):
    with av.open(str(path), "w") as c:
        st = c.add_stream("libmp3lame", rate=rate)
        st.layout = "mono"
        frame = av.AudioFrame.from_ndarray(
            mono.astype(np.float32).reshape(1, -1), format="flt", layout="mono"
        )
        frame.sample_rate = rate
        fifo = av.AudioFifo()
        resampler = av.AudioResampler(format=st.codec_context.format.name, layout="mono", rate=rate)
        for f in resampler.resample(frame) + resampler.resample(None):
            fifo.write(f)
        size = st.codec_context.frame_size
        while fifo.samples:
            for packet in st.encode(fifo.read(size) if fifo.samples >= size else fifo.read()):
                c.mux(packet)
        for packet in st.encode(None):
            c.mux(packet)
    return path


def check(result, out, duration_ms, bitrate=48_000):
    assert abs(result.output.integrated_lufs - TARGET_LUFS) <= 1.0
    assert result.output.true_peak_dbtp <= -1.5 + 0.2  # measurement granularity
    assert result.output.duration_ms == duration_ms
    with av.open(str(out)) as c:
        stream = c.streams.audio[0]
        assert c.format.name == "ogg" and stream.codec_context.name == "opus"
        assert stream.rate == 48_000 and stream.channels == 1
    kbps = result.bytes * 8 / (duration_ms / 1000) / 1000
    # Constrained VBR: never much above nominal; simple or pause-heavy audio needs less.
    assert bitrate / 1000 * 0.5 < kbps < bitrate / 1000 * 1.15


@pytest.mark.parametrize(
    ("name", "make", "src_range"),
    [
        ("quiet.wav", lambda p: write_wav(p, 0.01 * speechlike(30)), (-60, -35)),
        (
            "loud-stereo.wav",
            lambda p: write_wav(
                p, np.clip(3 * np.stack([speechlike(30), speechlike(30, seed=1)]), -1, 1)
            ),
            (-12, 0),
        ),
        ("normal.mp3", lambda p: write_mp3(p, 0.3 * speechlike(30)), (-28, -15)),
    ],
)
def test_normalizes_to_target(tmp_path, name, make, src_range):
    src = make(tmp_path / name)
    out = tmp_path / "out.opus"
    result = transcode_segment(src, 5_000, 25_000, out)
    assert src_range[0] < result.source.integrated_lufs < src_range[1], name
    check(result, out, 20_000)
    # The verdict comes from re-measuring the encoded file, not from the arithmetic.
    assert measure(out).integrated_lufs == result.output.integrated_lufs


def test_opus_overshoot_is_brought_under_the_ceiling(tmp_path):
    src = write_wav(tmp_path / "noise.wav", 0.3 * noise_bursts(30))
    result = transcode_segment(src, 0, 30_000, tmp_path / "out.opus")
    assert result.passes > 1 and result.limiter_dbfs < -2.0  # the limiter was lowered
    assert result.output.true_peak_dbtp <= -1.5 + 0.2
    # Holding the peaks costs some loudness on audio this peaky; it's reported, not failed.
    assert result.output.integrated_lufs > -19.0


def test_only_the_segment_range_is_kept(tmp_path):
    rate = 44_100
    quiet, loud = 0.02 * speechlike(10), 0.5 * speechlike(10, seed=3)
    src = write_wav(tmp_path / "src.wav", np.concatenate([quiet, loud]), rate)
    a = transcode_segment(src, 1_000, 9_000, tmp_path / "a.opus")
    b = transcode_segment(src, 11_000, 19_000, tmp_path / "b.opus")
    assert a.source.integrated_lufs < b.source.integrated_lufs - 20  # measured per range
    for r in (a, b):
        assert r.output.duration_ms == 8_000 and abs(r.output.integrated_lufs + 16) <= 1


def test_lower_bitrate(tmp_path):
    src = write_wav(tmp_path / "src.wav", 0.3 * speechlike(20))
    out = tmp_path / "out.opus"
    check(transcode_segment(src, 0, 20_000, out, bitrate=32_000), out, 20_000, bitrate=32_000)


def test_samples_round_trip(tmp_path):
    src = write_wav(tmp_path / "src.wav", 0.3 * speechlike(4))
    out = tmp_path / "out.opus"
    transcode_segment(src, 0, 4_000, out)
    assert len(samples(out)) == 4 * 48_000


def test_errors(tmp_path):
    silent = write_wav(tmp_path / "silent.wav", np.zeros(44_100 * 5))
    with pytest.raises(TranscodeError, match="silent"):
        transcode_segment(silent, 0, 5_000, tmp_path / "o.opus")
    short = write_wav(tmp_path / "short.wav", 0.3 * speechlike(5))
    with pytest.raises(TranscodeError, match="no audio"):
        transcode_segment(short, 60_000, 70_000, tmp_path / "o.opus")
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"not audio" * 500)
    with pytest.raises(TranscodeError) as info:
        transcode_segment(junk, 0, 5_000, tmp_path / "o.opus")
    assert info.value.retryable is False
