"""Build SCENE8 from this stage's recorded probes."""
import csv
import json
import re
from pathlib import Path

root = Path(__file__).resolve().parent
runs = dict(line.split("=", 1) for line in (root / "exits.txt").read_text(
    encoding="utf-8-sig").splitlines() if "=" in line)


def gate(*checks):
    results = [runs.get(check) for check in checks]
    if any(value not in ("0", None) for value in results):
        return "FAIL"
    return "PASS" if all(value == "0" for value in results) else "NOT_RUN"


def voice_case(pattern):
    report = root / "voice-release.tap"
    if not report.exists():
        return "NOT_RUN"
    for line in report.read_text(encoding="utf-8-sig").splitlines():
        match = re.match(r"^(not ok|ok) \d+ - (.*)$", line)
        if match and pattern in match[2]:
            if "# SKIP" in line:
                return "BLOCKED"
            return "PASS" if match[1] == "ok" else "FAIL"
    return "NOT_RUN"


def combined(pattern, *checks):
    results = (voice_case(pattern), gate(*checks))
    return next((status for status in ("FAIL", "BLOCKED", "NOT_RUN") if status in results), "PASS")

cases = [
    (gate("scenario-final", "django-release"), "Благодарность после оценки", "trace.json, Спасибо; django.log, test_thanks_cannot_close_a_dialogue"),
    (combined("explicit farewell", "scenario-final"), "Явное завершение диалога", "voice-release.tap, explicit farewell; trace.json"),
    (gate("scenario-final"), "Просьба соблюдать тишину", "trace.json, quiet; 4,5 с без опроса после Помолчи"),
    (gate("scenario-final"), "Возобновление помощника", "trace.json, resumed; запрос заработка после открытия голосового режима"),
    (gate("scenario-final", "django-release"), "Контекст текущего заказа", "trace.json, вопрос подачи и переходы по одному заказу"),
    (gate("life8", "lifecycle-browser-final"), "Контекст следующего заказа", "life8.log и lifecycle-browser.tap, раздельные заказы; intent-contract.log, точная фраза без локального действия"),
    (gate("scenario-final", "django-release"), "Контекст завершённого заказа", "scenario/LEDOROOB_log.csv, ID в строке оценки; trace.json"),
    (combined("360px order flow changes shortcuts", "scenario-final"), "Ответ Да в разных состояниях", "trace.json подтверждает trip; voice.tap проверяет подтверждение сообщения"),
    (gate("scenario-final", "django-release"), "Ответ Нет в разных состояниях", "trace.json отменяет подтверждение завершения; django.log сценарии отказа"),
    (combined("district drive uses the full smart notice", "django-release"), "Пропуск рекомендации", "django.log, test_proactive_smart_then_feed_recommends_once_and_waits_for_a_command; voice-release.tap, skip"),
    (combined("order cards fit the viewport", "django-release"), "Отклонение заказа", "django.log, test_final_decline_and_recommendation_are_scoped_to_the_effective_feed_occurrence; voice.tap карточки"),
    (combined("one microphone session recommends", "django-release"), "Пропуск оценки", "voice-release.tap, one microphone session recommends accepts drives and skips the rating"),
    (gate("scenario-final", "django-release", "life8"), "Завершение и начисление", "trace.json, 480 ₽ один раз; life8.log и django.log, повтор"),
    (gate("scenario-final"), "Переход от оценки к поиску", "trace.json, offer после оценки и отдельный новый совет"),
    (gate("django-release", "score8"), "Новый заказ во время разговора", "django.log, test_background_advice_waits_for_order_disambiguation; score8.log"),
    (combined("interrupting a streaming answer", "between-segments-final"), "Устаревший HTTP-ответ", "voice-release.tap, interrupted late reply; between-segments.tap, задержанный TTS и смена хода"),
    (combined("voice starts on the first SSE phrase", "between-segments-final"), "Последовательность аудиосегментов", "between-segments.tap; voice-release.tap, starts on the first SSE phrase"),
    (gate("scenario-final", "between-segments-final"), "Конкуренция уведомлений и ответов", "trace.json, peakPlaying; between-segments.tap, прерывание совета"),
    (combined("lost transcription upload", "reconnect-final"), "Потеря сети и восстановление", "voice-release.tap, lost transcription upload и voice bid outage; reconnect.tap"),
    (gate("two-tabs-final", "reconnect-final"), "Две вкладки", "two-tabs.json и reconnect.tap, общий UUID и один резерв"),
    (gate("django-release", "score8", "between-segments-final"), "Актуальность перед озвучиванием", "django.log, test_proactive_revalidates_before_speech_and_before_bid; score8.log; between-segments.tap"),
    (gate("scenario-final", "between-segments-final", "log8"), "Согласованность интерфейса и CSV", "оригинальный QA CSV, trace.json и between-segments.tap"),
    (gate("scenario-final", "score8"), "Сохранение инициативных рекомендаций", "trace.json, два различных совета; score8.log"),
    (gate("scenario-final"), "Полный пользовательский сценарий", "scenario.tap, вариант с детерминированным Бери; scenario-initial.tap сохраняет первый прогон"),
    (gate("django-release", "frontend-final", "browser-release", "voice-release", "build-final", "openapi-release", "evaluator", "data8", "life8",
          "score8", "log8", "archive-final", "prefix", "data8-browser-final", "redis-pipeline", "rag-local", "production-config", "migrations-final"), "Регрессия предыдущих этапов", "exits.txt и логи повторной регрессии"),
]
with (root / "SCENE8.csv").open("w", encoding="utf-8", newline="") as stream:
    writer = csv.writer(stream)
    writer.writerow(("id", "status", "scenario", "evidence"))
    for number, (status, scenario, evidence) in enumerate(cases, 1):
        writer.writerow((f"SCENE8-{number:02}", status, scenario, evidence))
print(json.dumps({status: sum(row[0] == status for row in cases)
                  for status in ("PASS", "FAIL", "BLOCKED", "NOT_RUN")}, indent=2))
