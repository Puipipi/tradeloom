"""Isolated offline SenseVoiceSmall worker. Only stdin, never a supplied path."""
from io import BytesIO
import json
from pathlib import Path
import sys
import wave


MAX_BYTES = 32 * 1024 * 1024
MAX_SECONDS = 900
RATE = 16000
ROOT = Path(sys.executable).resolve().parent.parent / "inquiry-asr"


def read_wav(raw, *, header_only=False):
    if (len(raw) > MAX_BYTES or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE"
            or int.from_bytes(raw[4:8], "little") != len(raw) - 8):
        raise ValueError
    with wave.open(BytesIO(raw), "rb") as source:
        n = source.getnframes()
        hz = source.getframerate()
        channels = source.getnchannels()
        if (hz not in (8000, RATE, 44100, 48000) or channels not in (1, 2) or source.getsampwidth() != 2
                or source.getcomptype() != "NONE" or not hz <= n <= MAX_SECONDS * hz
                or n * 2 * channels > len(raw)):
            raise ValueError
        if header_only:
            return (n * RATE) // hz
        frames = source.readframes(n)
        if len(frames) != n * 2 * channels:
            raise ValueError
        return hz, channels, frames


def resample(hz, channels, frames, np):
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels == 2:
        samples = samples.reshape(-1, 2).mean(axis=1)
    samples -= samples.mean()
    if hz == RATE:
        return samples
    if hz > RATE:
        # Low-pass before decimation. A short symmetric window keeps sample alignment.
        cutoff = 7200 / hz
        taps = 2 * cutoff * np.sinc(2 * cutoff * np.arange(-48, 49)) * np.hamming(97)
        samples = np.convolve(samples, (taps / taps.sum()).astype(np.float32), mode="same")
    result = np.empty(len(samples) * RATE // hz, dtype=np.float32)
    for start in range(0, len(result), RATE):
        end = min(start + RATE, len(result))
        pos = np.arange(start, end, dtype=np.float64) * hz / RATE
        index = pos.astype(np.int64)
        right = np.minimum(index + 1, len(samples) - 1)
        result[start:end] = samples[index] + (samples[right] - samples[index]) * (pos - index)
    return result


def windows(samples, np):
    # 20 ms RMS blocks. Prefer the quietest cut in the last six seconds.
    size = RATE // 50
    blocks = samples[:len(samples) // size * size].reshape(-1, size)
    energy = np.sqrt(np.mean(blocks ** 2, axis=1))
    start = 0
    while start < len(samples):
        end = len(samples)
        if end - start > 24 * RATE:
            lo, hi = start // size + 17 * 50, start // size + 23 * 50
            end = (lo + int(np.argmin(energy[lo:hi]))) * size
        if np.count_nonzero(energy[start // size:end // size] >= 0.001) >= 5:
            yield start, end
        start = end


def decode(hz, channels, frames):
    model = ROOT / "model"
    sys.path.insert(0, str(ROOT / "packages"))
    import numpy as np
    import sherpa_onnx

    samples = resample(hz, channels, frames, np)
    recognizer = None
    segments = []
    for start, end in windows(samples, np):
        if recognizer is None:
            recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model / "sensevoice.onnx"), tokens=str(model / "tokens.txt"),
                num_threads=3, provider="cpu", language="auto", use_itn=True)
        stream = recognizer.create_stream()
        stream.accept_waveform(RATE, samples[start:end])
        recognizer.decode_stream(stream)
        text = " ".join(stream.result.text.split())
        if text:
            segments.append({"start": start, "end": end, "text": text})
    return {"frames": len(samples), "segments": segments}


if __name__ == "__main__":
    try:
        answer = decode(*read_wav(sys.stdin.buffer.read(MAX_BYTES + 1)))
        result = json.dumps(answer, ensure_ascii=False).encode("utf-8")
        if len(result) > 49152:
            raise ValueError
        sys.stdout.buffer.write(result)
    except Exception:
        # Neither raw audio nor diagnostics belong in the server response.
        sys.exit(1)
