import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.http import StreamingHttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import api_view, parser_classes, renderer_classes, throttle_classes
from rest_framework.exceptions import APIException, UnsupportedMediaType, ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from . import ai_budget
from .demo_api import DemoContext, DemoLogDetails, DemoSnapshot, HistoryMessage, authorized_demo, demo_events, run_demo
from .demo_intent import can_confirm_early
from .overlap import upload_needs_caution
from .llm_service import AssistantUnavailable, generate_answer, generate_answer_async, warm_openai
from .models import DemoRide
from .session_access import browser_owner
from .synthesis import SpeechSynthesisError, SpeechSynthesisUnavailable, synthesize, warm_synthesis
from .transcription import TranscriptionError, TranscriptionUnavailable, transcribe, transcribe_async, warm_transcription
from .vad import inspect_upload as inspect_vad_upload


MAX_AUDIO_BYTES = 10 * 1024 * 1024
AUDIO_EXTENSIONS = {".flac", ".m4a", ".mp3", ".mp4", ".mpeg", ".mpga", ".ogg", ".wav", ".webm"}


class VoiceTranscriptionThrottle(AnonRateThrottle):
    scope = "voice_transcription"

    def get_rate(self):
        return "10/min" if settings.VOICE_RATE_LIMITS_ENABLED else None

    def throttle_failure(self):
        logging.getLogger("voice.timing").warning(
            "voice_throttle http_status=429 scope=%s retry_after_s=%s", self.scope, self.wait()
        )
        return super().throttle_failure()


_warmup_lock = Lock()
_last_warmup = float("-inf")


@extend_schema(exclude=True)
@api_view(["POST"])
def warm_voice(request):
    global _last_warmup
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        return Response(status=status.HTTP_204_NO_CONTENT)
    with _warmup_lock:
        should_warm = monotonic() - _last_warmup >= 60
        if should_warm:
            _last_warmup = monotonic()
    if should_warm:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for warm in (warm_transcription, warm_openai, warm_synthesis):
                pool.submit(warm)
    return Response(status=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})


class VoiceAnswerThrottle(VoiceTranscriptionThrottle):
    scope = "voice_answer"

    def allow_request(self, request, view):
        if self.rate is not None and isinstance(request.data, dict) and "demo" in request.data:
            self.scope = "demo_answer"
            self.num_requests, self.duration = self.parse_rate("60/min")
        return super().allow_request(request, view)


class VoiceUpload(serializers.Serializer):
    audio = serializers.FileField()


class VoiceTranscriptionUpload(VoiceUpload):
    silero_vad = serializers.BooleanField(required=False, default=False)


class VoiceTiming(serializers.Serializer):
    request_id = serializers.UUIDField()
    speech_end_at = serializers.DateTimeField(allow_null=True)
    manual_send_at = serializers.DateTimeField(required=False)
    http_status = serializers.IntegerField(min_value=100, max_value=599, required=False)
    end_source = serializers.ChoiceField(choices=["vad", "manual"])
    outcome = serializers.ChoiceField(choices=["playing", "stt_error", "answer_error", "audio_error", "audio_blocked", "cancelled"])
    cancel_reason = serializers.ChoiceField(choices=[
        "session_changed", "playback_echo", "empty_transcript", "transcript_artifact",
        "speaker_unverified", "wake_word_required", "answer_pending",
    ], required=False)
    capture_ms = serializers.IntegerField(min_value=0)
    silence_ms = serializers.IntegerField(min_value=0, required=False)
    recorder_ms = serializers.IntegerField(min_value=0, required=False)
    file_prepare_ms = serializers.IntegerField(min_value=0, required=False)
    early_stt = serializers.BooleanField(required=False)
    stt_ms = serializers.IntegerField(min_value=0, required=False)
    provider_stt_ms = serializers.IntegerField(min_value=0, required=False)
    answer_ms = serializers.IntegerField(min_value=0, required=False)
    audio_start_ms = serializers.IntegerField(min_value=0, required=False)
    cue_start_ms = serializers.IntegerField(min_value=0, required=False)
    audio_source = serializers.ChoiceField(choices=["clip", "tts"], required=False)
    elapsed_ms = serializers.IntegerField(min_value=0)


class TimingThrottle(AnonRateThrottle):
    scope = "voice_timing"

    def get_rate(self):
        return "120/min" if settings.VOICE_RATE_LIMITS_ENABLED else None


@extend_schema(exclude=True)
@api_view(["POST"])
@parser_classes([JSONParser])
@throttle_classes([TimingThrottle])
def voice_timing(request):
    record = VoiceTiming(data=request.data)
    record.is_valid(raise_exception=True)
    logging.getLogger("voice.timing").info("voice_timing %s", json.dumps(record.data))
    return Response(status=status.HTTP_204_NO_CONTENT)


class VoiceTranscript(serializers.Serializer):
    model = serializers.CharField()
    transcript = serializers.CharField(allow_blank=True)
    stt_latency_ms = serializers.FloatField()
    fast_end = serializers.BooleanField(required=False)
    speech_overlap = serializers.BooleanField(required=False)


class VoiceError(serializers.Serializer):
    detail = serializers.CharField()


class VoiceAssistantResponse(VoiceTranscript):
    answer = serializers.CharField()
    tts_text = serializers.CharField(required=False)
    status = serializers.ChoiceField(choices=["ok", "partial"])


class VoiceAnswerRequest(serializers.Serializer):
    transcript = serializers.CharField(max_length=2000)
    demo = DemoContext(required=False)
    history = HistoryMessage(many=True, required=False, max_length=100)


class VoiceAnswerResponse(serializers.Serializer):
    state = DemoSnapshot(required=False)
    answer = serializers.CharField()
    tts_text = serializers.CharField(required=False)
    audio_url = serializers.CharField(required=False)
    end_conversation = serializers.BooleanField(required=False)
    smart_enabled = serializers.BooleanField(required=False)
    log_details = DemoLogDetails(required=False)
    status = serializers.ChoiceField(choices=["ok", "partial"])


class AudioTooLarge(APIException):
    status_code = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    default_detail = "Audio exceeds 10 MiB."


class VoiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Transcription is unavailable."

    @classmethod
    def from_transcription(cls, cause):
        if isinstance(cause.__cause__, ai_budget.BudgetExhausted):
            return cls({"code": "voice_budget_exhausted", "detail": "Voice request budget exhausted."})
        return cls()


class VoiceUpstreamError(APIException):
    status_code = status.HTTP_502_BAD_GATEWAY
    default_detail = "The audio could not be transcribed."


def validate_audio_upload(request, upload_serializer=VoiceUpload):
    upload = upload_serializer(data=request.data)
    if not upload.is_valid():
        raise ValidationError({"detail": str(next(iter(upload.errors.values()))[0])})

    audio = upload.validated_data["audio"]
    if audio.size > MAX_AUDIO_BYTES:
        raise AudioTooLarge()
    if Path(audio.name).suffix.lower() not in AUDIO_EXTENSIONS:
        raise UnsupportedMediaType(audio.content_type, detail="Unsupported audio format.")
    return upload.validated_data


def transcribe_upload(request):
    audio = validate_audio_upload(request)["audio"]
    try:
        return transcribe(audio, audio.name)
    except TranscriptionUnavailable as cause:
        raise VoiceUnavailable.from_transcription(cause) from None
    except TranscriptionError:
        raise VoiceUpstreamError() from None


@extend_schema(
    operation_id="transcribeVoice",
    description="Transcribe one Russian audio recording, up to 10 MiB.",
    request={"multipart/form-data": VoiceTranscriptionUpload},
    responses={
        200: VoiceTranscript, 400: VoiceError, 413: VoiceError, 415: VoiceError,
        429: VoiceError, 502: VoiceError, 503: VoiceError,
    },
)
@api_view(["POST"])
@parser_classes([MultiPartParser])
@renderer_classes([JSONRenderer])
@throttle_classes([VoiceTranscriptionThrottle])
def prepare_transcription(request):
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") != "1":
        return prepare_audio_upload(request, VoiceTranscriptionUpload)
    run = ai_budget.run_id()
    owner = browser_owner(request)
    if not run or not ai_budget.remaining("stt"):
        raise VoiceUnavailable()
    try:
        recording = str(UUID(request.headers.get("X-Voice-Recording", "")))
    except ValueError:
        raise ValidationError({"detail": "Manual recording ID required."}) from None
    if request.headers.get("X-Voice-Source") != "manual":
        raise ValidationError({"detail": "Manual recording source required."})
    prepared = prepare_audio_upload(request, VoiceTranscriptionUpload)
    with transaction.atomic():
        ride = DemoRide.objects.select_for_update().filter(pk=run, owner=owner).first()
        if ride is None:
            raise VoiceUnavailable()
        recordings = ride.state.get("qa_manual_recordings", [])
        if recording in recordings or not ride.state.get("qa_manual_stt_armed"):
            return Response({"detail": "Recording already submitted or not armed."}, status=409)
        attempts = ride.state.get("qa_manual_stt_attempts", 0)
        if attempts >= 5:
            return Response({"detail": "Manual STT limit reached."}, status=429)
        ride.state.pop("qa_manual_stt_armed")
        ride.state["qa_manual_stt_attempts"] = attempts + 1
        ride.state["qa_manual_recordings"] = [*recordings, recording]
        ride.save(update_fields=["state"])
    return prepared


def prepare_audio_upload(request, upload_serializer=VoiceUpload):
    response = Response()
    upload = validate_audio_upload(request, upload_serializer)
    response.voice_upload = upload["audio"]
    response.silero_vad = upload.get("silero_vad", False)
    return response


async def transcribe_prepared_upload(prepared):
    audio = getattr(prepared, "voice_upload", None)
    if audio is None:
        return prepared
    try:
        if getattr(prepared, "silero_vad", False):
            started = monotonic()
            try:
                has_speech, caution = await sync_to_async(inspect_vad_upload, thread_sensitive=False)(audio)
            except ValueError:
                raise TranscriptionError("Could not inspect the audio.") from None
            except RuntimeError:
                logging.getLogger(__name__).exception("Silero VAD unavailable")
                raise TranscriptionUnavailable("Silero VAD unavailable.") from None
            if not has_speech:
                return {"model": "silero-vad", "transcript": "", "stt_latency_ms": round((monotonic() - started) * 1000, 1)}
        else:
            caution = await sync_to_async(upload_needs_caution, thread_sensitive=False)(audio)
        result = await transcribe_async(audio, audio.name)
        if caution:
            result["speech_overlap"] = True
        elif can_confirm_early(result["transcript"]):
            result["fast_end"] = True
        return result
    except TranscriptionUnavailable as cause:
        error = VoiceUnavailable.from_transcription(cause)
    except TranscriptionError:
        error = VoiceUpstreamError()
    prepared.data = error.detail if isinstance(error.detail, dict) else {"detail": error.detail}
    prepared.status_code = error.status_code
    return prepared


@wraps(prepare_transcription)
async def transcribe_voice(request):
    prepared = await sync_to_async(prepare_transcription)(request)
    result = await transcribe_prepared_upload(prepared)
    if isinstance(result, dict):
        prepared.data = result
    return prepared


@extend_schema(
    operation_id="askVoiceAssistant",
    description="Transcribe audio and generate a text answer with the configured providers.",
    request={"multipart/form-data": VoiceUpload},
    responses={
        200: VoiceAssistantResponse, 400: VoiceError, 413: VoiceError, 415: VoiceError,
        429: VoiceError, 502: VoiceError, 503: VoiceError,
    },
)
@api_view(["POST"])
@parser_classes([MultiPartParser])
@renderer_classes([JSONRenderer])
@throttle_classes([VoiceTranscriptionThrottle])
def voice_assistant(request):
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        return Response({"detail": "Use the controlled transcription endpoint."}, status=403)
    result = transcribe_upload(request)
    return Response({**result, **assistant_answer(result["transcript"])})


def assistant_answer(transcript):
    if not transcript:
        return {"answer": "", "status": "ok"}
    try:
        reply = generate_answer(transcript)
    except AssistantUnavailable:
        reply = None
    return assistant_result(reply)


def assistant_result(reply):
    if reply is None:
        return {"answer": "Сейчас не могу ответить. Попробуй ещё раз.", "status": "partial"}
    return {"answer": reply["text"], "tts_text": reply["tts_text"], "status": "ok"}


@extend_schema(
    operation_id="answerVoiceTranscript",
    description="With demo context, include text/event-stream alongside application/json in Accept to receive an optional speech event followed by the committed answer.",
    request=VoiceAnswerRequest,
    responses={(200, "application/json"): VoiceAnswerResponse, (200, "text/event-stream"): OpenApiTypes.STR,
               400: VoiceError, 415: VoiceError, 429: VoiceError},
)
@api_view(["POST"])
@parser_classes([JSONParser])
@renderer_classes([JSONRenderer])
@throttle_classes([VoiceAnswerThrottle])
def answer_voice_transcript(request):
    if not isinstance(request.data, dict) or not isinstance(request.data.get("transcript"), str):
        raise ValidationError({"detail": "Send a JSON object with a transcript field."})
    serializer = VoiceAnswerRequest(data=request.data)
    if not serializer.is_valid():
        if "transcript" in serializer.errors:
            raise ValidationError({"detail": str(serializer.errors["transcript"][0])})
        raise ValidationError(serializer.errors)
    data = serializer.validated_data
    manual = os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1"
    if manual and (ai_budget.run_id() is None or data.get("demo", {}).get("session") != ai_budget.run_id()):
        return Response({"detail": "A controlled replay session is required."}, status=403)
    if "demo" in data:
        authorized_demo(request, data["demo"], create=not manual)
        if "text/event-stream" in request.headers.get("Accept", ""):
            events = demo_events(data["demo"], transcript=data["transcript"], history=data.get("history", []))
            return StreamingHttpResponse(
                stream_demo_events(events), content_type="text/event-stream",
                headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
            )
        return Response(run_demo(data["demo"], transcript=data["transcript"], history=data.get("history", [])))
    return Response(assistant_answer(serializer.validated_data["transcript"]))


class VoiceSynthesisThrottle(VoiceTranscriptionThrottle):
    scope = "voice_synthesis"


class VoiceSynthesisRequest(serializers.Serializer):
    text = serializers.CharField(max_length=1000)


@extend_schema(
    operation_id="synthesizeVoice",
    description="Generate an MP3 from the assistant's answer using Fish Audio.",
    request=VoiceSynthesisRequest,
    responses={
        (200, "audio/mpeg"): OpenApiTypes.BINARY,
        400: VoiceError, 415: VoiceError, 429: VoiceError, 502: VoiceError, 503: VoiceError,
    },
)
@api_view(["POST"])
@parser_classes([JSONParser])
@renderer_classes([JSONRenderer])
@throttle_classes([VoiceSynthesisThrottle])
def synthesize_voice(request):
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        run = ai_budget.run_id()
        if run is None:
            raise VoiceUnavailable()
        authorized_demo(request, {"session": run})
    if not isinstance(request.data, dict) or not isinstance(request.data.get("text"), str):
        raise ValidationError({"detail": "Send a JSON object with a text field."})
    serializer = VoiceSynthesisRequest(data=request.data)
    if not serializer.is_valid():
        raise ValidationError({"detail": str(serializer.errors["text"][0])})
    try:
        audio = synthesize(serializer.validated_data["text"])
    except SpeechSynthesisUnavailable:
        return Response({"detail": "Speech synthesis is unavailable."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    except SpeechSynthesisError:
        return Response({"detail": "Speech synthesis failed."}, status=status.HTTP_502_BAD_GATEWAY)
    return StreamingHttpResponse(audio, content_type="audio/mpeg",
                                 headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})


def sse_event(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_demo_events(events):
    advance = sync_to_async(next, thread_sensitive=True)
    try:
        while (event := await advance(events, None)) is not None:
            yield sse_event(*event)
    finally:
        await sync_to_async(events.close, thread_sensitive=True)()


async def assistant_events(result):
    yield sse_event("transcript", result)
    if not result["transcript"]:
        yield sse_event("answer", {"answer": "", "status": "ok"})
        return
    try:
        reply = await generate_answer_async(result["transcript"])
    except AssistantUnavailable:
        reply = None
    yield sse_event("answer", assistant_result(reply))


@extend_schema(
    operation_id="streamVoiceAssistant",
    description="Emit transcript and answer as two consecutive SSE events.",
    request={"multipart/form-data": VoiceUpload},
    responses={
        (200, "text/event-stream"): OpenApiTypes.STR,
        400: VoiceError, 413: VoiceError, 415: VoiceError, 429: VoiceError,
        502: VoiceError, 503: VoiceError,
    },
)
@api_view(["POST"])
@parser_classes([MultiPartParser])
@renderer_classes([JSONRenderer])
@throttle_classes([VoiceTranscriptionThrottle])
def prepare_voice_stream(request):
    if os.getenv("DRIVEE_QA_MANUAL_VOICE") == "1":
        return Response({"detail": "Use the controlled transcription endpoint."}, status=403)
    return prepare_audio_upload(request)


@wraps(prepare_voice_stream)
async def stream_voice_assistant(request):
    prepared = await sync_to_async(prepare_voice_stream)(request)
    result = await transcribe_prepared_upload(prepared)
    if not isinstance(result, dict):
        return result
    return StreamingHttpResponse(
        assistant_events(result),
        content_type="text/event-stream; charset=utf-8",
        headers={"Cache-Control": "no-store", "Allow": prepared["Allow"]},
    )
