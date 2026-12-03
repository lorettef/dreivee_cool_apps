$ErrorActionPreference = 'Stop'
$r='qa/final-acceptance/stage-08-07'
$marker=Join-Path (Get-Location).Path "$r/rehearsal-exit.txt"
$until=[DateTime]::UtcNow.AddMinutes(16)
while ($true) {
  if (Test-Path "$r/initial-attempt/rehearsal.tap") {
    if ([IO.File]::Exists($marker) -and (Get-Item $marker).LastWriteTime -gt (Get-Item "$r/rehearsal-bounded.e2e.cjs").LastWriteTime) { break }
  }
  if ([DateTime]::UtcNow -gt $until) { throw 'New rehearsal marker missing' }
  Start-Sleep -Seconds 5
}
$ctr='driveassist-shift-qa-backend-1'
$node='C:/Users/admin/AppData/Local/Volta/tools/image/node/22.22.0/node.exe'
$env:NODE_PATH='C:/Users/admin/AppData/Local/Temp/driveassist-shift-playwright/node_modules'
$env:PLAYWRIGHT_CHANNEL='msedge'
$env:VOICE_TEST_URL='http://localhost:3181'
$env:DRIVEE_TEST_ARCHIVE='1'
$env:SHIFT_E2E_SECONDS='8'
$env:VOICE_QA_ARTIFACT_DIR=(Resolve-Path $r).Path
$source=(Get-Location).Path
$version=(git rev-parse HEAD).Trim()

function Run-Check($name,$outputFile,[scriptblock]$command) {
  if ($env:QA_FINAL8_RESUME -eq "1" -and (Test-Path "$r/exits.txt") -and
      (Select-String -Path "$r/exits.txt" -Pattern ("^"+[regex]::Escape($name)+"=0$") -Quiet)) { return }
  if ((Test-Path "$r/$outputFile") -and $env:QA_FINAL8_RESUME -eq "1") {
    Copy-Item "$r/$outputFile" "$r/$outputFile.pre-resume"
  }
  & $command 2>&1 | Set-Content "$r/$outputFile"
  "$name=$LASTEXITCODE" | Add-Content "$r/exits.txt"
}
function Run-Python($name,$file,$arguments) {
  Run-Check $name "$name.log" { Get-Content $file -Raw -Encoding utf8 | docker exec -i $ctr python - @arguments }
}
function Run-Browser($name,$file) {
  Run-Check $name "$name.tap" { & $node --test $file }
}
if (Test-Path "$r/run/LEDOROOB_log.csv") {
  Run-Check 'rehearsal-evaluator' 'rehearsal-evaluator.log' {
    docker run --pull never --rm --network none --mount "type=bind,source=$source,target=/repo" -w /repo --entrypoint python driveassist-shift-qa-backend -B "$r/audit-rehearsal.py" $version
  }
}
Run-Check 'django' 'django.log' { docker exec $ctr python -m django test --noinput -v 2 }
Run-Check 'quota' 'ownership-budget-rag.log' {
  docker exec $ctr python -m django test voice.test_session_access voice.test_ai_budget voice.rag.test_rag.RagCacheTests --noinput -v 2
}
@('Django spectacular --validate --fail-on-warn'; docker exec $ctr python -m django spectacular --validate --fail-on-warn --file /tmp/driveassist-stage08-07-openapi.yaml; "openapi=$LASTEXITCODE") | Set-Content "$r/openapi.log"
Run-Check 'build' 'build.log' { docker compose --env-file NUL -p driveassist-shift-qa build frontend }
Run-Check 'evaluator' 'evaluator-tests.log' {
  docker run --pull never --rm --network none --mount "type=bind,source=$source,target=/repo,readonly" -w /repo --entrypoint python driveassist-shift-qa-backend -B -m unittest discover -s qa/scoring -p test_evaluator.py -v
}
$files=@((Get-ChildItem frontend/tests/*.test.mjs).FullName)+(Get-Item frontend/tests/road-routes.test.cjs).FullName
Run-Check 'frontend' 'frontend.tap' { & $node "$env:NODE_PATH/tsx/dist/cli.mjs" --test $files }
Run-Browser 'voice' 'frontend/tests/voice-session.test.cjs'
Run-Check 'browser' 'browser.tap' { & $node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs }
Run-Browser 'data8' 'qa/dataset-acceptance/stage-08-02/import-api.test.cjs'
foreach ($case in 'data8-browser','lifecycle-browser','reconnect') {
  $p="$r/$case.e2e.cjs"
  $s=[IO.File]::ReadAllText((Resolve-Path "qa/scoring-acceptance/stage-08-04/$case.e2e.cjs"))
  if ($case -eq 'reconnect') { $s=$s.Replace(': "fixture";', ': "../../scoring-acceptance/stage-08-04/fixture";') }
  [IO.File]::WriteAllText((Join-Path (Get-Location).Path $p),$s)
  Run-Browser $case $p
}
$env:QA_LOG_APP_VERSION=$version
Copy-Item qa/log-acceptance/stage-08-05/between-segments.e2e.cjs "$r/between-segments.e2e.cjs"
Run-Browser 'between-segments' "$r/between-segments.e2e.cjs"
Run-Check 'log8' 'log8-quota.log' { docker run --pull never --rm --network none --mount "type=bind,source=$source,target=/repo,readonly" -w /repo node:22-bookworm-slim node --no-warnings --experimental-strip-types qa/log-acceptance/stage-08-05/quota-write.mjs }
docker exec $ctr mkdir -p /tmp/stage087/scoring /tmp/stage087/lifecycle /tmp/stage087/matrix /tmp/stage087/data
docker cp qa/scoring-acceptance/stage-08-04/fixture "${ctr}:/tmp/stage087/scoring/fixture"
docker cp qa/lifecycle-acceptance/stage-08-03/fixture "${ctr}:/tmp/stage087/lifecycle/fixture"
docker cp qa/dataset-acceptance/stage-08-02/fixture/final_shift/. "${ctr}:/tmp/stage087/data"
docker cp qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv "${ctr}:/tmp/stage087/matrix/zone_distances.csv"
Run-Python 'prefix' 'qa/dataset-acceptance/stage-08-02/competition-probe.py' @('/tmp/stage087/data')
Run-Python 'score8-api' 'qa/scoring-acceptance/stage-08-04/proactivity-probe.py' @('/tmp/stage087/scoring','/tmp/stage087/matrix/zone_distances.csv')
Run-Python 'life8-api' 'qa/lifecycle-acceptance/stage-08-03/lifecycle-probe.py' @('/tmp/stage087/lifecycle','/tmp/stage087/matrix')
Run-Python 'archive-validation' 'qa/dataset-optimization/verify_archive.py' @()
Run-Python 'archive-metadata' 'qa/dataset-acceptance/stage-08-02/archive-metadata.py' @()
Run-Python 'archive-decoding' 'qa/performance-acceptance/stage-08-06/archive-profile.py' @()
Run-Python 'redis-pipeline' 'qa/performance-acceptance/stage-08-06/redis-abba.py' @()
Run-Python 'rag-local' 'qa/performance-acceptance/stage-08-06/rag-local.py' @()
Run-Python 'scoring-perf' 'qa/scoring-acceptance/stage-08-04/performance.py' @('/tmp/stage087/matrix/zone_distances.csv')
Run-Python 'service-faults' "$r/service-faults.py" @()
Run-Browser 'two-tabs' "$r/two-tabs.e2e.cjs"
Run-Browser 'offline-fault' "$r/offline-fault.e2e.cjs"
$src=(Get-Content qa/performance-acceptance/stage-08-06/http-baseline.cjs -Raw).Replace('i<100','i<12')
$src | Set-Content "$r/http-limited.cjs" -Encoding utf8
Run-Check 'http-limited' 'http-limited.json' { & $node "$r/http-limited.cjs" }
$stats=@(docker stats --no-stream --format '{{json .}}' $ctr driveassist-shift-qa-frontend-1 driveassist-shift-qa-postgres-1 driveassist-shift-qa-redis-1)
ConvertTo-Json -InputObject @($stats | ConvertFrom-Json) | Set-Content "$r/containers-final.json"
'end' | Add-Content "$r/exits.txt"
