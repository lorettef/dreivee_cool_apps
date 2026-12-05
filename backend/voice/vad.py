"""Silero speech detection shared by speaker verification and optional STT gating."""
import av
import numpy as np
import sherpa_onnx

from .overlap import RATE, decoded_mono, needs_caution


def utterances(samples):
    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = "/opt/voice-models/silero_vad.onnx"
    config.silero_vad.min_silence_duration = 0.35
    config.silero_vad.min_speech_duration = 0.15
    config.sample_rate = RATE
    vad = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60)
    window = config.silero_vad.window_size
    padded = np.pad(samples, (0, window - len(samples) % window))
    for offset in range(0, len(padded), window):
        vad.accept_waveform(padded[offset:offset + window])
    vad.flush()
    parts = []
    while not vad.empty():
        parts.append(np.asarray(vad.front.samples, dtype=np.float32))
        vad.pop()
    return parts


def inspect_upload(audio):
    try:
        chunks = list(decoded_mono(audio, "flt"))
    except (av.FFmpegError, ValueError, IndexError) as error:
        raise ValueError("Could not decode audio for Silero VAD.") from error
    finally:
        audio.seek(0)
    if not chunks:
        raise ValueError("Empty audio for Silero VAD.")
    samples = np.concatenate(chunks)
    has_speech = bool(utterances(samples))
    return has_speech, has_speech and needs_caution(samples)
