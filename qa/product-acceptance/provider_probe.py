"""Verify outbound call counts through a mock transport. No credentials or network."""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx
from openai import OpenAI

from voice import llm_service, synthesis, transcription


def main():
    counts = Counter()

    def handle(request):
        counts[f"{request.method} {request.url.host}"] += 1
        return httpx.Response(503, json={"error": {"message": "QA unavailable"}})

    def call(function, error, *args):
        try:
            function(*args)
        except error:
            return
        raise AssertionError("The mock provider error was not surfaced")

    keys = dict(GROQ_API_KEY="", FISH_AUDIO_API_KEY="", OPENAI_API_KEY="", OPENAI_MODEL="")
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with (
            patch.dict("os.environ", keys),
            patch.object(transcription, "client", client),
            patch.object(transcription, "last_activity", float("-inf")),
            patch.object(synthesis, "client", client),
            patch.object(synthesis, "read_cached_audio", return_value=None),
            patch.object(llm_service, "_client", OpenAI(api_key="mock", http_client=client, max_retries=0)),
        ):
            call(transcription.transcribe, transcription.TranscriptionUnavailable, b"fixture", "qa.wav")
            call(synthesis.synthesize, synthesis.SpeechSynthesisUnavailable, "Тест")
            call(llm_service.generate_answer, llm_service.AssistantUnavailable, "Тест")
            assert not counts
            keys = {key: "mock" for key in keys}
            with patch.dict("os.environ", keys):
                for _ in range(2):
                    transcription.warm_transcription()
                    llm_service.warm_openai()
                with ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(lambda _: call(transcription.transcribe, transcription.TranscriptionError,
                                                b"fixture", "qa.wav"), range(2)))
                for _ in range(2):
                    call(synthesis.synthesize, synthesis.SpeechSynthesisError, "Тест")
                    call(llm_service.generate_answer, llm_service.AssistantUnavailable, "Тест")
    expected = {
        "GET api.groq.com": 1,
        "GET api.openai.com": 2,
        "POST api.groq.com": 2,
        "POST api.fish.audio": 2,
        "POST api.openai.com": 2,
    }
    assert counts == expected, counts
    print(json.dumps({"without_keys": 0, "mock_requests": counts, "external_requests": 0}, indent=2))


if __name__ == "__main__":
    main()
