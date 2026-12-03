$ErrorActionPreference = 'Stop'
$env:PLAYWRIGHT_CHANNEL = 'msedge'
$env:SHIFT_E2E_ORIGIN = 'http://localhost:3181'
if (!$env:NODE_PATH) {
    $env:NODE_PATH = Join-Path ([System.IO.Path]::GetTempPath()) 'driveassist-shift-playwright/node_modules'
}
$root = 'qa/voice-acceptance/stage-05-01'
$results = foreach ($window in 1000, 900, 800, 700, 600) {
    $candidate = Join-Path $root "window-$window"
    New-Item -ItemType Directory -Force $candidate | Out-Null
    $env:VOICE_QA_ARTIFACT_DIR = (Resolve-Path $candidate).Path
    $env:VOICE_QA_SILENCE_MS = [string]$window
    node --test --test-name-pattern 'synthetic microphone' frontend/tests/voice-acceptance.e2e.cjs *> (Join-Path $candidate 'browser.tap')
    if ($LASTEXITCODE) {
        Get-Content (Join-Path $candidate 'browser.tap') -Tail 30 | Write-Host
        throw "Window $window failed"
    }
    $timings = Get-Content (Join-Path $candidate 'mock-native-timing.json') -Raw | ConvertFrom-Json
    $played = @($timings | Where-Object outcome -eq 'playing')
    $ordered = @($played.elapsed_ms | Sort-Object)
    Write-Host "Window $window finished with $($played.Count) played responses."
    [ordered]@{
        window_ms = $window
        count = $played.Count
        p50_ms = $ordered[[math]::Ceiling($played.Count * .50) - 1]
        p95_ms = $ordered[[math]::Ceiling($played.Count * .95) - 1]
        p99_ms = $ordered[[math]::Ceiling($played.Count * .99) - 1]
        induced_stt_errors = @($timings | Where-Object outcome -eq 'stt_error').Count
    }
}
$results | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $root 'browser-windows.json')
