from io import BytesIO
from unittest.mock import patch
import wave

import httpx
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.test import override_settings
from time import perf_counter

from .transcription import transcribe, transcription_result


@override_settings(VOICE_RATE_LIMITS_ENABLED=False)
class OptionalVadTests(SimpleTestCase):
    @patch("voice.views.transcribe_async")
    def test_enabled_vad_skips_groq_for_silence(self, stt):
        audio = BytesIO()
        with wave.open(audio, "wb") as recording:
            recording.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            recording.writeframes(bytes(32000))
        response = self.client.post("/api/voice/transcribe/", {
            "audio": SimpleUploadedFile("silence.wav", audio.getvalue(), "audio/wav"),
            "silero_vad": "true",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["model"], "silero-vad")
        stt.assert_not_called()

    @patch("voice.views.transcribe_async", return_value={"model": "groq", "transcript": "Ставь 500", "stt_latency_ms": 10})
    @patch("voice.views.inspect_vad_upload", return_value=(True, False))
    def test_enabled_vad_still_sends_speech_to_groq(self, inspect, stt):
        response = self.client.post("/api/voice/transcribe/", {
            "audio": SimpleUploadedFile("speech.wav", b"speech", "audio/wav"),
            "silero_vad": "true",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["transcript"], "Ставь 500")
        inspect.assert_called_once()
        stt.assert_awaited_once()


class TranscriptTests(SimpleTestCase):
    def test_subtitle_credit_is_silence_but_real_command_is_preserved(self):
        for text, expected in (("Субтитры создавал DimaTorzok.", ""), ("Продолжение следует…", ""),
                               (" ", ""), ("Поменяй статус на свободен.", "Поменяй статус на свободен.")):
            with self.subTest(text=text):
                response = httpx.Response(200, json={"text": text})
                self.assertEqual(transcription_result(response, perf_counter())["transcript"], expected)

    @patch.dict("os.environ", {"STT_PROVIDER": "groq", "GROQ_API_KEY": "test"})
    @patch("voice.transcription.Path.is_dir", return_value=True)
    @patch("voice.transcription.client.post")
    @patch("voice.transcription.transcribe_vosk")
    def test_fallback_reuses_the_entire_uploaded_recording(self, vosk, post, _model_available):
        recording = BytesIO(b"recorded command")

        def unavailable(*args, **kwargs):
            kwargs["files"]["file"][1].read()
            return httpx.Response(503)

        post.side_effect = unavailable
        def recognize(audio):
            self.assertEqual(audio.read(), b"recorded command")
            return {"transcript": "убери фильтры", "model": "vosk"}

        vosk.side_effect = recognize
        self.assertEqual(transcribe(recording, "audio.webm")["transcript"], "убери фильтры")
        self.assertEqual(post.call_args.kwargs["data"]["prompt"], "Драйви")
        vosk.assert_called_once()


class VoiceWarmupTests(SimpleTestCase):
    @patch.dict("os.environ", {"GROQ_API_KEY": "test", "STT_PROVIDER": "groq"})
    @patch("voice.views._last_warmup", float("-inf"))
    @patch("voice.transcription.last_activity", float("-inf"))
    @patch("voice.transcription.client.get")
    @patch("voice.views.warm_openai")
    @patch("voice.views.warm_synthesis")
    def test_warmup_failure_is_nonblocking_and_has_cooldown(self, fish, openai, get):
        get.side_effect = httpx.ConnectTimeout("unavailable")
        for _ in range(2):
            self.assertEqual(self.client.post("/api/voice/warmup/").status_code, 204)
        get.assert_called_once()
        openai.assert_called_once()
        fish.assert_called_once()
