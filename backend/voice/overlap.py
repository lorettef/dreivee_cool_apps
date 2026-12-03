"""Detect multiple speakers in the original microphone signal before acting on STT."""
import logging
from functools import lru_cache

import av
import numpy as np
import onnxruntime as ort

RATE = 16000
WINDOW = 10 * RATE
REPEAT = "Слышу несколько голосов. Повторите команду, пожалуйста."


@lru_cache(maxsize=1)
def segmentation():
    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    return ort.InferenceSession("/opt/voice-models/model.onnx", options, providers=["CPUExecutionProvider"])


def multiple_speakers(samples):
    model = segmentation()
    for start in range(0, len(samples), WINDOW // 2):
        clip = samples[start:start + WINDOW]
        # Keep short utterances at their original loudness and occupancy in the
        # fixed window. Score only original frames, never the repeated padding.
        padded = np.resize(clip, WINDOW).reshape(1, 1, WINDOW)
        scores, = model.run(None, {model.get_inputs()[0].name: padded})
        meta = model.get_modelmeta().custom_metadata_map
        frames = max(0, 1 + (len(clip) - int(meta["receptive_field_size"])) // int(meta["receptive_field_shift"]))
        log_probs = scores[0, :frames]
        if len(log_probs) >= 5:
            probs = np.exp(log_probs)
            # Powerset classes 4–6 contain pairs. Also catch a brief handover
            # where the passenger finishes the command after the driver stops.
            pairs = probs[:, 4:].sum(axis=1)
            activities = probs[:, 1:4]
            if np.convolve(pairs, np.ones(5) / 5, "valid").max() >= 0.35:
                return True
            if np.count_nonzero((activities >= 0.55).sum(axis=0) >= 5) >= 2:
                return True
        if start + WINDOW >= len(samples):
            break
    return False


def needs_caution(samples):
    try:
        return multiple_speakers(samples)
    except Exception:
        logging.getLogger(__name__).exception("Speech segmentation unavailable")
        return True


def decoded_mono(audio, sample_format):
    # Browser recordings may be Opus, AAC or partial WebM from early STT.
    with av.open(audio, options={"format_whitelist": "matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,ogg,wav,mp3,flac,mpeg", "protocol_whitelist": "pipe"}) as media:
        resample = av.AudioResampler(format=sample_format, layout="mono", rate=RATE)
        length = 0
        for frame in media.decode(audio=0):
            for mono in resample.resample(frame):
                length += mono.samples
                if length > 50 * RATE:
                    raise ValueError("Decoded audio exceeds 50 seconds")
                yield mono.to_ndarray().ravel()
        yield from (frame.to_ndarray().ravel() for frame in resample.resample(None))


def upload_needs_caution(audio):
    try:
        chunks = list(decoded_mono(audio, "flt"))
        return not chunks or needs_caution(np.concatenate(chunks))
    except (av.FFmpegError, ValueError, IndexError):
        return True
    finally:
        audio.seek(0)
