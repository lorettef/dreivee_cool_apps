from unittest.mock import patch

import httpx
from django.test import SimpleTestCase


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
