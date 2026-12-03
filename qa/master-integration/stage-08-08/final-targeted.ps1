$ErrorActionPreference='Stop'
$r='qa/master-integration/stage-08-08'
$c='driveassist-shift-qa-backend-1'
$node='C:/Users/admin/AppData/Local/Volta/tools/image/node/22.22.0/node.exe'
$env:NODE_PATH='C:/Users/admin/AppData/Local/Temp/driveassist-shift-playwright/node_modules'
$env:PLAYWRIGHT_CHANNEL='msedge'
$env:VOICE_TEST_URL='http://localhost:3181'
$env:DRIVEE_TEST_ARCHIVE='1'
$env:SHIFT_E2E_SECONDS='15'
$env:VOICE_QA_ARTIFACT_DIR=(Resolve-Path $r).Path
function Run-Check($name,$log,[scriptblock]$command){
  & $command 2>&1 | Set-Content "$r/$log"
  "$name=$LASTEXITCODE" | Add-Content "$r/exits.txt"
}
function Run-Node($name,$script){
  Run-Check $name "$name.tap" { & $node --test $script }
}
function Run-Python($name,$script,$argsForScript){
  Run-Check $name "$name.log" { Get-Content $script -Raw -Encoding utf8 | docker exec -i $c python - @argsForScript }
}
function Run-Check($name,$log,[scriptblock]$command){
  & $command 2>&1 | Set-Content "$r/$log"
  "$name=$LASTEXITCODE" | Add-Content "$r/exits.txt"
}
function Run-Node($name,$script){
  Run-Check $name "$name.tap" { & $node --test $script }
}
function Run-Python($name,$script,$argsForScript){
  Run-Check $name "$name.log" { Get-Content $script -Raw -Encoding utf8 | docker exec -i $c python - @argsForScript }
}
$limit=[datetime]::UtcNow.AddMinutes(6)
while(-not (Select-String -Path "$r/exits.txt" -Pattern '^voice-targeted-final=' -Quiet)){
  if([datetime]::UtcNow -gt $limit){throw 'Focused final QA tests did not finish in time'}
  Start-Sleep -Seconds 4
}
$env:QA_LOG_APP_VERSION=(git rev-parse HEAD).Trim()
foreach($case in 'browser','scenario','data8-browser','lifecycle-browser','reconnect','between-segments','two-tabs'){
  Copy-Item "$r/$case.tap" "$r/$case-initial.tap"
}
if (Test-Path "$r/scenario/LEDOROOB_log.csv"){
  Copy-Item "$r/scenario/LEDOROOB_log.csv" "$r/scenario-initial-export.csv"
  Copy-Item "$r/trace.json" "$r/scenario-initial-trace.json"
}
Run-Check 'browser-final' 'browser.tap' { & $node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs }
foreach($case in 'scenario','data8-browser','lifecycle-browser','reconnect','between-segments','two-tabs'){
  Run-Node "$case-final" "$r/$case.e2e.cjs"
  Move-Item -Force "$r/$case-final.tap" "$r/$case.tap"
}
Run-Check 'openapi-final' 'openapi.log' { docker exec $c python -m django spectacular --validate --fail-on-warn --file /tmp/08-08-openapi.yaml }
Run-Check 'migrations-final' 'migrations.log' { docker exec $c python -m django migrate --check }
Run-Python 'archive-final' 'qa/dataset-optimization/verify_archive.py' @()
Run-Python 'archive-metadata-final' 'qa/dataset-acceptance/stage-08-02/archive-metadata.py' @()
docker inspect --format '{{.Name}} {{.Image}} {{.State.Health.Status}}' $c driveassist-shift-qa-frontend-1 driveassist-shift-qa-caddy-1 | Set-Content "$r/health-final.txt"
(Invoke-WebRequest http://localhost:3181/api/health/ -TimeoutSec 6).StatusCode | Add-Content "$r/health-final.txt"
(Invoke-WebRequest http://localhost:3181/replay/ -TimeoutSec 6).StatusCode | Add-Content "$r/health-final.txt"
'final-targeted-end' | Add-Content "$r/exits.txt"