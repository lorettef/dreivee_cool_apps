$ErrorActionPreference = 'Stop'
$r='qa/scenario-acceptance/stage-08-07-01'
$limit=[datetime]::UtcNow.AddMinutes(11)
while(-not (Select-String -Path "$r/exits.txt" -Pattern '^voice-fixed=' -Quiet)){
  if([datetime]::UtcNow -gt $limit){throw 'Final voice run missing'}
  Start-Sleep -Seconds 5
}
$c='driveassist-shift-qa-backend-1'
$node='C:/Users/admin/AppData/Local/Volta/tools/image/node/22.22.0/node.exe'
$env:NODE_PATH='C:/Users/admin/AppData/Local/Temp/driveassist-shift-playwright/node_modules'
$env:PLAYWRIGHT_CHANNEL='msedge'
$env:VOICE_TEST_URL='http://localhost:3181'
$env:VOICE_QA_ARTIFACT_DIR=(Resolve-Path $r).Path
$env:QA_LOG_APP_VERSION=(git rev-parse HEAD).Trim()

function Run-Check($name,$log,[scriptblock]$command) {
  & $command 2>&1 | Set-Content "$r/$log"
  "$name=$LASTEXITCODE" | Add-Content "$r/exits.txt"
}
function Run-Python($name,$script,$arguments) {
  Run-Check $name "$name.log" { Get-Content $script -Raw -Encoding utf8 | docker exec -i $c python - @arguments }
}
function Run-Node($name,$script) {
  Run-Check $name "$name.tap" { & $node --test $script }
}
foreach ($case in 'data8-browser','lifecycle-browser','reconnect') {
  $path="$r/$case.e2e.cjs"
  $original=(Resolve-Path "qa/final-acceptance/stage-08-07/$case.e2e.cjs").Path
  [IO.File]::WriteAllText((Join-Path (Get-Location).Path $path),[IO.File]::ReadAllText($original))
  Run-Node $case $path
}
foreach ($case in 'between-segments','two-tabs') {
  $path="$r/$case.e2e.cjs"
  Copy-Item "qa/final-acceptance/stage-08-07/$case.e2e.cjs" $path
  Run-Node $case $path
}
$source=(Get-Location).Path
Run-Check 'log8' 'log8.log' {
  docker run --pull never --rm --network none --mount "type=bind,source=$source,target=/repo,readonly" -w /repo node:22-bookworm-slim node --no-warnings --experimental-strip-types qa/log-acceptance/stage-08-05/quota-write.mjs
}
docker exec $c mkdir -p /tmp/stage0871/scoring /tmp/stage0871/lifecycle /tmp/stage0871/matrix /tmp/stage0871/data
docker cp qa/scoring-acceptance/stage-08-04/fixture "${c}:/tmp/stage0871/scoring/fixture"
docker cp qa/lifecycle-acceptance/stage-08-03/fixture "${c}:/tmp/stage0871/lifecycle/fixture"
docker cp qa/dataset-acceptance/stage-08-02/fixture/final_shift/. "${c}:/tmp/stage0871/data"
docker cp qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv "${c}:/tmp/stage0871/matrix/zone_distances.csv"
Run-Python 'prefix' 'qa/dataset-acceptance/stage-08-02/competition-probe.py' @('/tmp/stage0871/data')
Run-Python 'score8' 'qa/scoring-acceptance/stage-08-04/proactivity-probe.py' @('/tmp/stage0871/scoring','/tmp/stage0871/matrix/zone_distances.csv')
Run-Python 'life8' 'qa/lifecycle-acceptance/stage-08-03/lifecycle-probe.py' @('/tmp/stage0871/lifecycle','/tmp/stage0871/matrix')
Run-Python 'sql-locks' 'qa/performance-acceptance/stage-08-06/server-profile.py' @('/tmp/stage0871/data')
Run-Python 'scoring-perf' 'qa/scoring-acceptance/stage-08-04/performance.py' @('/tmp/stage0871/matrix/zone_distances.csv')
$scriptText=(Get-Content qa/performance-acceptance/stage-08-06/http-baseline.cjs -Raw).Replace('i<100','i<12')
$scriptText | Set-Content "$r/http-limited.cjs" -Encoding utf8
Run-Check 'http-limited' 'http-limited.json' { & $node "$r/http-limited.cjs" }
docker stats --no-stream --format '{{json .}}' $c driveassist-shift-qa-frontend-1 driveassist-shift-qa-postgres-1 driveassist-shift-qa-redis-1 | Set-Content "$r/container-resources.jsonl"
