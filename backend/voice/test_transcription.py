from unittest.mock import patch

import httpx
from django.test import SimpleTestCase
from time import perf_counter

from .transcription import transcription_result


class TranscriptTests(SimpleTestCase):
    def test_subtitle_credit_is_silence_but_real_command_is_preserved(self):
        for text, expected in (("Субтитры создавал DimaTorzok.", ""), ("Продолжение следует…", ""),
                               ("Поменяй статус на свободен.", "Поменяй статус на свободен.")):
            with self.subTest(text=text):
                response = httpx.Response(200, json={"text": text})
                self.assertEqual(transcription_result(response, perf_counter())["transcript"], expected)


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
