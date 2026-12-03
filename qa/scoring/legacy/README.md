# Офлайн-оценщик Drivee по старой методике

Код зафиксирован из `a30af62` для воспроизведения исторических расчётов. Для регламента от 03.12.2026 используйте [новый оценщик](../README.md).

Python 3.11+ и стандартная библиотека. Команды из корня проекта в PowerShell.

```powershell
$py = 'data/experiments/.venv/Scripts/python.exe'
$f = 'qa/scoring/legacy/fixtures'
$manifest = Join-Path ([System.IO.Path]::GetTempPath()) 'drivee-legacy-synthetic-manifest.json'
$data = Get-Content "$f/run-manifest.json" -Raw | ConvertFrom-Json
$data.log_sha256 = (Get-FileHash "$f/log.csv" -Algorithm SHA256).Hash.ToLowerInvariant()
$data | ConvertTo-Json | Set-Content -Encoding utf8 $manifest
& $py -B qa/scoring/legacy/evaluator.py self-test
& $py -B qa/scoring/legacy/evaluator.py validate --log "$f/log.csv" --manifest $manifest --run-id validate-demo-02
& $py -B qa/scoring/legacy/evaluator.py evaluate --log "$f/log.csv" --manifest $manifest --labels "$f/labels.csv" --commands "$f/command-observations.jsonl" --timing "$f/timing.csv" --lifecycle "$f/order-lifecycle.csv" --run-id evaluate-demo-02
```

Пример использует искусственную фикстуру. Исходный паспорт из исторической ветки содержит другой хеш, поэтому для этой синтетической копии команда создаёт отдельный временный паспорт. Для собственного журнала используйте заранее зафиксированный исходный хеш и подготовьте доказательства по [методике](methodology.md). Без дополнительных файлов доступна валидация и частичный результат. Новый идентификатор сохраняет JSON и Markdown в отдельной папке `results/<origin>/<run-id>/`. Ошибка входа даёт ненулевой код выхода. Неполные доказательства дают `NOT_EVALUABLE` и пустой итог.

Журнал тестовой смены выгружается существующим интерфейсом. Для сравнения Local и Production укажите окружение в manifest. Все вычисления происходят локально после выгрузки.


Запуск с реальными измерениями скорости дополнительно принимает --acoustic. Схема и правила пары описаны в методике. Без этого файла real_ts доступен только как диагностическая задержка реального запуска.
