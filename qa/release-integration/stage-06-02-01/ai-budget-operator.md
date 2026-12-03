# Управление бюджетом голосового запуска

На целевой машине команды выполняет оператор из каталога выбранного релиза. Используются та же конфигурация Compose и тот же проект, что при развёртывании. Пример ниже предполагает Bash и уже настроенные обязательные переменные production Compose.

```bash
compose() { docker compose -f compose.yaml -f compose.production.yaml "$@"; }
RUN=$(python3 -c 'import uuid; print(uuid.uuid4())')
compose exec -T backend python -m django ai_budget --help
compose exec -T backend python -m django ai_budget open "$RUN" --total "$TOTAL" \
  --stt "$STT" --llm "$LLM" --tts "$TTS" --embeddings "$EMBEDDINGS" --warmup "$WARMUP"
compose exec -T backend python -m django ai_budget status "$RUN"
```

Числа `TOTAL`, `STT`, `LLM`, `TTS`, `EMBEDDINGS` и `WARMUP` оператор задаёт по плану запуска. Ноль отключает компонент. Бюджет учитывает попытки, включая неудачные HTTP-запросы. Токены и денежные расходы проверяются отдельно.

Файл `AI_BUDGET_ENV_FILE` по умолчанию читается из `/home/deploy/drivee-copilot/config/ai-budget.env`. Он хранится отдельно от управляемого деплоем `voice.env`. Записать в него UUID открытого запуска и параметры допуска. Для обычного голосового контура ручной режим выключен.

```dotenv
DRIVEE_AI_BUDGET_RUN=<UUID из команды open>
DRIVEE_AI_BUDGET_REQUIRED=1
DRIVEE_AI_LIVE_EGRESS=1
DRIVEE_QA_MANUAL_VOICE=0
```

Для публичного демо оператор может запустить workflow **Configure production voice usage** с режимом `unmetered`. Он записывает `DRIVEE_AI_UNMETERED=1` и `DRIVEE_AI_LIVE_EGRESS=1` без UUID бюджета. В production этот режим разрешает распознавание, генерацию ответа и озвучку без общего бюджета. Проверка адреса провайдера и лимиты HTTP-маршрутов продолжают действовать. Прогрев и эмбеддинги требуют отдельного бюджета. Режим `budgeted` позволяет снова включить бюджет. Чтобы вернуться к прежнему незакрытому бюджету на 60 вызовов, укажите его исходный `resume_run_id`.

После изменения env-файла пересоздать backend. Обычный restart сохраняет окружение старого контейнера.

```bash
compose up -d --no-deps --force-recreate --wait backend
compose exec -T backend python -m django ai_budget status "$RUN"
compose exec -T backend python -c 'from voice.ai_budget import controlled, run_id, remaining; import os; print({"controlled": controlled(), "run": str(run_id()), "egress": os.getenv("DRIVEE_AI_LIVE_EGRESS") == "1", "remaining": {k: remaining(k) for k in ("stt", "llm", "tts", "embeddings", "warmup")}})'
```

В выделенном ручном QA выставить `DRIVEE_QA_MANUAL_VOICE=1`, пересоздать backend и импортировать финальный пакет в браузере владельца. Открыть replay с параметром `qa_manual_voice=1`. Каждый допуск разрешает одну запись. В текущем ручном режиме предусмотрено не более пяти попыток STT.

```bash
compose exec -T backend python -m django ai_budget arm "$RUN"
compose exec -T backend python -m django ai_budget status "$RUN"
```

Чтобы остановить egress, сначала закрыть бюджет в общей базе, затем поставить `DRIVEE_AI_LIVE_EGRESS=0` в env-файле и пересоздать backend. Закрытый UUID повторно не открывается.

```bash
compose exec -T backend python -m django ai_budget close "$RUN"
compose exec -T backend python -m django ai_budget status "$RUN"
# После смены флага в ai-budget.env
compose up -d --no-deps --force-recreate --wait backend
compose exec -T backend python -m django ai_budget status "$RUN"
```
