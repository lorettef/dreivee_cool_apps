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
$limit=[datetime]::UtcNow.AddMinutes(10)
while(-not (Select-String -Path "$r/exits.txt" -Pattern '^data8=' -Quiet)){
  if([datetime]::UtcNow -gt $limit){throw 'Initial browser test stage did not finish'}
  Start-Sleep -Seconds 5
}
$env:QA_LOG_APP_VERSION=(git rev-parse HEAD).Trim()
Copy-Item "$r/browser.tap" "$r/browser-first.tap"
Run-Check 'browser' 'browser.tap' { & $node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs }
foreach($case in 'scenario','data8-browser','lifecycle-browser','reconnect','between-segments','two-tabs'){
  Run-Node $case "$r/$case.e2e.cjs"
}
$src=(Get-Location).Path
Run-Check 'log8' 'log8.log' {
  docker run --pull never --rm --network none --mount "type=bind,source=$src,target=/repo,readonly" -w /repo node:22-bookworm-slim node --no-warnings --experimental-strip-types qa/log-acceptance/stage-08-05/quota-write.mjs
}
docker exec $c mkdir -p /tmp/stage088/scoring /tmp/stage088/lifecycle /tmp/stage088/matrix /tmp/stage088/data
docker cp qa/scoring-acceptance/stage-08-04/fixture "${c}:/tmp/stage088/scoring/fixture"
docker cp qa/lifecycle-acceptance/stage-08-03/fixture "${c}:/tmp/stage088/lifecycle/fixture"
docker cp qa/dataset-acceptance/stage-08-02/fixture/final_shift/. "${c}:/tmp/stage088/data"
docker cp qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv "${c}:/tmp/stage088/matrix/zone_distances.csv"
Run-Python 'prefix' 'qa/dataset-acceptance/stage-08-02/competition-probe.py' @('/tmp/stage088/data')
Run-Python 'score8' 'qa/scoring-acceptance/stage-08-04/proactivity-probe.py' @('/tmp/stage088/scoring','/tmp/stage088/matrix/zone_distances.csv')
Run-Python 'life8' "$r/lifecycle-probe.py" @('/tmp/stage088/lifecycle','/tmp/stage088/matrix')
Run-Python 'redis-pipeline' 'qa/performance-acceptance/stage-08-06/redis-abba.py' @()
Run-Python 'rag-local' 'qa/performance-acceptance/stage-08-06/rag-local.py' @()
Run-Python 'intent-contract' 'qa/scenario-acceptance/stage-08-07-01/intent-contract.py' @()
'end' | Add-Content "$r/exits.txt"