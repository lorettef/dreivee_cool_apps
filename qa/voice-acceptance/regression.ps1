$ErrorActionPreference = 'Stop'
$env:GROQ_API_KEY = ''
$env:OPENAI_API_KEY = ''
$env:FISH_AUDIO_API_KEY = ''
$env:PLAYWRIGHT_CHANNEL = 'msedge'
$env:VOICE_TEST_URL = 'http://localhost:3181'
$env:SHIFT_E2E_SECONDS = '8'
$artifactDir = if ($env:VOICE_QA_ARTIFACT_DIR) { $env:VOICE_QA_ARTIFACT_DIR } else { 'qa/voice-acceptance' }
New-Item -ItemType Directory -Force -Path $artifactDir | Out-Null
$env:VOICE_QA_ARTIFACT_DIR = (Resolve-Path $artifactDir).Path
$qa = @('compose', '--env-file', 'NUL', '-p', 'driveassist-shift-qa')
$temp = [System.IO.Path]::GetTempPath()
if (!$env:NODE_PATH) { $env:NODE_PATH = Join-Path $temp 'driveassist-shift-playwright/node_modules' }
$directory = Join-Path $temp "driveassist-voice-check-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $directory | Out-Null
$tracker = Join-Path $directory 'resource.cjs'
@'
process.on("exit", () => {
  const usage = process.resourceUsage();
  require("node:fs").appendFileSync(process.env.QA_NODE_RESOURCES,
    JSON.stringify({user_us:usage.userCPUTime, system_us:usage.systemCPUTime, max_rss_kib:usage.maxRSS}) + "\n");
});
'@ | Set-Content -Encoding utf8 $tracker
$results = [ordered]@{}

function Run-QA([string]$name, [scriptblock]$command) {
    $log = Join-Path $directory "$name.txt"
    $env:QA_NODE_RESOURCES = Join-Path $directory "$name-resource.jsonl"
    $watch = [Diagnostics.Stopwatch]::StartNew()
    & $command *> $log
    $code = $LASTEXITCODE
    $watch.Stop()
    $processes = if (Test-Path $env:QA_NODE_RESOURCES) {
        @(Get-Content $env:QA_NODE_RESOURCES | ForEach-Object { $_ | ConvertFrom-Json })
    }
    $results[$name] = [ordered]@{
        exit = $code
        seconds = [math]::Round($watch.Elapsed.TotalSeconds, 3)
        node_processes = $processes
        summary = @(Get-Content $log | Where-Object { $_ -match '^# (tests|pass|fail|skipped)|^not ok |^Ran |^OK|^RESOURCE ' })
    }
    Write-Host "$name exit=$code seconds=$($results[$name].seconds)"
    Get-Content $log -Tail 6 | Write-Host
    return $log
}

$nodeTracker = $tracker.Replace('\', '/')
$env:NODE_OPTIONS = "--require=`"$nodeTracker`""
$django = @'
import json, os, resource, sys, time
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
from django.core.management import execute_from_command_line
started=time.process_time()
try:
    execute_from_command_line(["django", "test"])
finally:
    print("RESOURCE", json.dumps({"cpu_seconds": round(time.process_time()-started, 3),
                                  "rss_high_water_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))
'@
$null = Run-QA 'django' { docker @qa run --rm --entrypoint python backend -c $django }
$null = Run-QA 'units' {
    $files = (Get-ChildItem 'frontend/tests/*.test.mjs').FullName + (Get-Item 'frontend/tests/road-routes.test.cjs').FullName
    & (Join-Path $env:NODE_PATH '.bin/tsx.cmd') --test $files
}
$null = Run-QA 'typescript' {
    $dockerfile = (Get-Content frontend/Dockerfile -Raw) + "`nFROM build AS typecheck`nRUN ./node_modules/.bin/tsc --noEmit`n"
    $dockerfile | docker buildx build --target typecheck --output type=cacheonly -f - frontend
}
$null = Run-QA 'browser' {
    node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs
}
$null = Run-QA 'build' { docker @qa build frontend }
$null = Run-QA 'openapi' { docker exec driveassist-shift-qa-backend-1 python -m django spectacular --validate --fail-on-warn --file /tmp/driveassist-stage05-openapi.yaml }
$archive = Run-QA 'archive' { Get-Content -Raw -Encoding utf8 qa/dataset-optimization/verify_archive.py | docker exec -i driveassist-shift-qa-backend-1 python - }
if (!$results.archive.exit) {
    $archiveText = Get-Content $archive -Raw
    $archiveText.Substring($archiveText.IndexOf('{')) | Set-Content -Encoding utf8 (Join-Path $artifactDir 'archive-verification.json')
}
$legacy = Run-QA 'legacy' { node --test frontend/tests/voice-session.test.cjs }
$results.legacy.summary | Set-Content -Encoding utf8 (Join-Path $artifactDir 'legacy-summary.txt')
$results | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8 (Join-Path $artifactDir 'local-regression.json')
Write-Host "QA command logs: $directory"
if ($results.Values | Where-Object { $_.exit -ne 0 }) { exit 1 }
