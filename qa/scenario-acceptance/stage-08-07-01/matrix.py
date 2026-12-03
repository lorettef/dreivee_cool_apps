"""Build SCENE8 from this stage's recorded probes."""
import csv
import json
from pathlib import Path

root = Path(__file__).resolve().parent
runs = dict(line.split("=", 1) for line in (root / "exits.txt").read_text(
    encoding="utf-8-sig").splitlines() if "=" in line)


def gate(*checks):
    results = [runs.get(check) for check in checks]
    if any(value not in ("0", None) for value in results):
        return "FAIL"
    return "PASS" if all(value == "0" for value in results) else "NOT_RUN"


cases = [
    (gate("scenario", "django"), "Благодарность после оценки", "trace.json, Спасибо; django.log, test_thanks_cannot_close_a_dialogue"),
    (gate("voice-fixed", "scenario"), "Явное завершение диалога", "voice.tap, explicit farewell; trace.json"),
    (gate("scenario"), "Просьба соблюдать тишину", "trace.json, quiet; 4,5 с без опроса после Помолчи"),
    (gate("scenario"), "Возобновление помощника", "trace.json, resumed; запрос заработка после открытия голосового режима"),
    (gate("scenario", "django"), "Контекст текущего заказа", "trace.json, вопрос подачи и переходы по одному заказу"),
    (gate("life8", "lifecycle-browser"), "Контекст следующего заказа", "life8.log и lifecycle-browser.tap, раздельные заказы; intent-contract.log, точная фраза без локального действия"),
    (gate("scenario", "django"), "Контекст завершённого заказа", "scenario/LEDOROOB_log.csv, ID в строке оценки; trace.json"),
    (gate("scenario", "voice-fixed"), "Ответ Да в разных состояниях", "trace.json подтверждает trip; voice.tap проверяет подтверждение сообщения"),
    (gate("scenario", "django"), "Ответ Нет в разных состояниях", "trace.json отменяет подтверждение завершения; django.log сценарии отказа"),
    (gate("django", "voice-fixed"), "Пропуск рекомендации", "django.log, test_proactive_smart_then_feed_recommends_once_and_waits_for_a_command; voice.tap, skip"),
    (gate("django", "voice-fixed"), "Отклонение заказа", "django.log, test_final_decline_and_recommendation_are_scoped_to_the_effective_feed_occurrence; voice.tap карточки"),
    (gate("django", "voice-fixed"), "Пропуск оценки", "voice.tap, one microphone session recommends accepts drives and skips the rating"),
    (gate("scenario", "django", "life8"), "Завершение и начисление", "trace.json, 480 ₽ один раз; life8.log и django.log, повтор"),
    (gate("scenario"), "Переход от оценки к поиску", "trace.json, offer после оценки и отдельный новый совет"),
    (gate("django", "score8"), "Новый заказ во время разговора", "django.log, test_background_advice_waits_for_order_disambiguation; score8.log"),
    (gate("voice-fixed", "between-segments"), "Устаревший HTTP-ответ", "voice.tap, interrupted late reply; between-segments.tap, задержанный TTS и смена хода"),
    (gate("between-segments", "voice-fixed"), "Последовательность аудиосегментов", "between-segments.tap; voice.tap, starts on the first SSE phrase"),
    (gate("scenario", "between-segments"), "Конкуренция уведомлений и ответов", "trace.json, peakPlaying; between-segments.tap, прерывание совета"),
    (gate("voice-fixed", "reconnect"), "Потеря сети и восстановление", "voice.tap, lost transcription upload и voice bid outage; reconnect.tap"),
    (gate("two-tabs", "reconnect"), "Две вкладки", "two-tabs.json и reconnect.tap, общий UUID и один резерв"),
    (gate("django", "score8", "between-segments"), "Актуальность перед озвучиванием", "django.log, test_proactive_revalidates_before_speech_and_before_bid; score8.log; between-segments.tap"),
    (gate("scenario", "between-segments", "log8"), "Согласованность интерфейса и CSV", "оригинальный QA CSV, trace.json и between-segments.tap; ручной поздний интерфейс ограничен источником"),
    (gate("scenario", "score8"), "Сохранение инициативных рекомендаций", "trace.json, два различных совета; score8.log"),
    (gate("scenario"), "Полный пользовательский сценарий", "scenario.tap, вариант с детерминированным Бери; scenario-first.tap сохраняет первую попытку"),
    (gate("django", "frontend", "browser", "voice-fixed", "build", "openapi", "evaluator", "data8", "life8",
          "score8", "log8", "archive", "prefix", "data8-browser", "scoring-perf", "sql-locks", "http-limited"), "Регрессия предыдущих этапов", "exits.txt и логи повторной регрессии"),
]
with (root / "SCENE8.csv").open("w", encoding="utf-8", newline="") as stream:
    writer = csv.writer(stream)
    writer.writerow(("id", "status", "scenario", "evidence"))
    for number, (status, scenario, evidence) in enumerate(cases, 1):
        writer.writerow((f"SCENE8-{number:02}", status, scenario, evidence))
print(json.dumps({status: sum(row[0] == status for row in cases)
                  for status in ("PASS", "FAIL", "BLOCKED", "NOT_RUN")}, indent=2))
