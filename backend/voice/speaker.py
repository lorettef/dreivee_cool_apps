"""Opt-in driver voice matching. Only the browser retains the enrolled template."""
import base64
import io
import os
import wave
from functools import lru_cache
from threading import Lock

import numpy as np
import sherpa_onnx
from django.core import signing
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.decorators import api_view, parser_classes, throttle_classes
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from .transcription import TranscriptionError, TranscriptionUnavailable, transcribe
from . import overlap
from .views import VoiceTranscriptionThrottle

RATE = 16000
MODEL_DIR = "/opt/voice-models"
PROFILE_SALT = "voice.campplus.voxceleb.v1"
MATCH = 0.50
# Two halves of a single enrollment phrase have less phonetic coverage than the full template.
ENROLLMENT_AGREEMENT = 0.42
model_lock = Lock()


@lru_cache(maxsize=1)
def extractor():
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=f"{MODEL_DIR}/campplus.onnx", num_threads=1)
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


def utterances(samples):
    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = f"{MODEL_DIR}/silero_vad.onnx"
    config.silero_vad.min_silence_duration = 0.35
    config.silero_vad.min_speech_duration = 0.15
    config.sample_rate = RATE
    vad = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60)
    window = config.silero_vad.window_size
    padded = np.pad(samples, (0, window - len(samples) % window))
    for i in range(0, len(padded), window):
        vad.accept_waveform(padded[i:i + window])
    vad.flush()
    parts = []
    while not vad.empty():
        parts.append(np.asarray(vad.front.samples, dtype=np.float32))
        vad.pop()
    return parts


def embedding(samples):
    model = extractor()
    stream = model.create_stream()
    stream.accept_waveform(RATE, samples)
    stream.input_finished()
    if not model.is_ready(stream):
        return None
    vector = np.asarray(model.compute(stream), dtype=np.float32)
    norm = np.linalg.norm(vector)
    return vector / norm if np.isfinite(norm) and norm > 0 else None


def check_voice(samples, profile):
    parts = utterances(samples)
    minimum = int(RATE * (0.85 if profile else 3.2))
    if sum(map(len, parts)) < minimum:
        return {"decision": "short"}, None
    speech = np.concatenate(parts)
    if not profile:
        first, second = (embedding(part) for part in np.array_split(speech, 2))
        if first is None or second is None or first @ second < ENROLLMENT_AGREEMENT:
            return {"decision": "uncertain"}, None
        vector = first + second
        packed = (vector / np.linalg.norm(vector) * 32767).round().astype("<i2").tobytes()
        token = signing.Signer(salt=PROFILE_SALT).sign(base64.b64encode(packed).decode("ascii"))
        return {"decision": "enrolled", "profile": token}, None

    try:
        raw = signing.Signer(salt=PROFILE_SALT).unsign(profile)
        target = np.frombuffer(base64.b64decode(raw, validate=True), dtype="<i2").astype(np.float32)
        if target.size != extractor().dim or not target.any():
            raise ValueError()
    except (signing.BadSignature, ValueError):
        return {"decision": "invalid_profile"}, None
    target /= np.linalg.norm(target)
    for part in parts:
        # A long turn can contain a second voice. Check successive windows as well as pauses.
        for chunk in np.array_split(part, max(1, int(np.ceil(len(part) / (2.8 * RATE))))):
            if len(chunk) < int(RATE * 0.65):
                return {"decision": "short"}, None
            vector = embedding(chunk)
            if vector is None or vector @ target < MATCH:
                return {"decision": "uncertain"}, None
    return {"decision": "matched"}, parts


def as_wav(parts):
    audio = io.BytesIO()
    with wave.open(audio, "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for part in parts:
            out.writeframes((np.clip(part, -1, 1) * 32767).astype("<i2").tobytes())
            out.writeframes(bytes(2 * RATE // 5))
    audio.seek(0)
    return audio


class SpeakerRequest(serializers.Serializer):
    audio = serializers.FileField()
    profile = serializers.CharField(required=False, max_length=4096)


class SpeakerResult(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["enrolled", "short", "uncertain", "invalid_profile", "matched"])
    profile = serializers.CharField(required=False)
    transcript = serializers.CharField(required=False)
    stt_latency_ms = serializers.FloatField(required=False)
    speech_overlap = serializers.BooleanField(required=False)


@extend_schema(operation_id="checkDriverVoice", request={"multipart/form-data": SpeakerRequest}, responses=SpeakerResult)
@api_view(["POST"])
@parser_classes([MultiPartParser])
@throttle_classes([VoiceTranscriptionThrottle])
def driver_voice(request):
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        return Response({"detail": "Use the controlled transcription endpoint."}, status=403)
    form = SpeakerRequest(data=request.data)
    form.is_valid(raise_exception=True)
    upload = form.validated_data["audio"]
    if upload.size > 2 * RATE * 50 + 4096:
        return Response(status=413)
    try:
        with wave.open(upload, "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
                raise ValueError()
            samples = np.frombuffer(wav.readframes(RATE * 50), dtype="<i2").astype(np.float32) / 32768
    except (EOFError, ValueError, wave.Error):
        return Response({"detail": "Нужен монофонический WAV 16 кГц."}, status=400)
    try:
        with model_lock:
            result, parts = check_voice(samples, form.validated_data.get("profile"))
    except (OSError, RuntimeError):
        return Response({"detail": "Проверка голоса временно недоступна."}, status=503)
    if form.validated_data.get("profile") and result["decision"] != "invalid_profile" and overlap.needs_caution(samples):
        result["speech_overlap"] = True
    if parts:
        try:
            recognized = transcribe(as_wav(parts), "command.wav")
        except TranscriptionUnavailable:
            return Response(status=503)
        except TranscriptionError:
            return Response(status=502)
        result.update(transcript=recognized["transcript"], stt_latency_ms=recognized["stt_latency_ms"])
    return Response(result, headers={"Cache-Control": "no-store"})
