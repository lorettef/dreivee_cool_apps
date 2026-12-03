param([switch]$RetryOnly)

$ErrorActionPreference = 'Stop'
$env:GROQ_API_KEY = ''
$env:OPENAI_API_KEY = ''
$env:FISH_AUDIO_API_KEY = ''
$qa = @('compose', '--env-file', 'NUL', '-p', 'driveassist-shift-qa')
$temporary = Join-Path ([System.IO.Path]::GetTempPath()) "driveassist-ab-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $temporary | Out-Null
$baseline = 'eefe5d5'
$current = git rev-parse --short HEAD
foreach ($module in 'demo_api.py', 'replay.py') {
    git show "${baseline}:backend/voice/$module" | Set-Content -Encoding utf8 (Join-Path $temporary $module)
    if ($LASTEXITCODE) { throw "Cannot read baseline $module" }
}

$results = foreach ($arm in 'before', 'after', 'after', 'before') {
    $files = @()
    if ($arm -eq 'before') {
        foreach ($module in 'demo_api.py', 'replay.py') {
            $files += @('-v', "${temporary}/${module}:/app/voice/${module}:ro")
        }
    }
    $archive = $null
    if (!$RetryOnly) {
        $server = "driveassist-ab-$([guid]::NewGuid().ToString('N'))"
        docker @qa run --rm --no-deps -d --name $server --entrypoint uvicorn @files backend config.asgi:application --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log | Out-Null
        if ($LASTEXITCODE) { throw "Cannot start $server" }
        try {
            docker exec $server python -c "import time, socket
for attempt in range(50):
    try:
        with socket.create_connection(('127.0.0.1', 8000), timeout=1):
            break
    except OSError:
        time.sleep(0.2)
else:
    raise SystemExit('QA server did not start')"
            if ($LASTEXITCODE) { throw "Cannot reach $server" }
            $archive = Get-Content -Raw -Encoding utf8 qa/dataset-optimization/endurance.py | docker exec -i $server python -
            if ($LASTEXITCODE) { throw "Archive workload failed for $arm" }
        } finally {
            docker stop $server | Out-Null
        }
    }
    $measureStale = [int](!$RetryOnly)
    $retry = docker @qa run --rm --no-deps --entrypoint python @files -e ORDER_MEASURE_SAMPLES=128 -e ORDER_MEASURE_STALE=$measureStale -v "${PWD}/qa/order-lifecycle/measure.py:/app/measure_integration.py:ro" backend -m django test measure_integration --settings=config.settings | Where-Object { $_ -match '^\{' }
    if ($LASTEXITCODE) { throw "Retry workload failed for $arm" }
    $sample = [ordered]@{
        arm = $arm
        sha = $(if ($arm -eq 'before') { $baseline } else { $current })
        archive = $(if ($archive) { ($archive -join "`n") | ConvertFrom-Json })
        orders = $retry | ConvertFrom-Json
    }
    if ($RetryOnly) {
        Write-Host "$arm retry p95 $($sample.orders.operations.retry.p95_ms) ms"
    } else {
        Write-Host "$arm archive p95 $($sample.archive.latency.p95_ms) ms, retry p95 $($sample.orders.operations.retry.p95_ms) ms"
    }
    $sample
}
$output = if ($RetryOnly) { 'integration-retry-control.json' } else { 'integration-ab.json' }
$results | ConvertTo-Json -Depth 12 | Set-Content -Encoding utf8 "qa/order-lifecycle/$output"
