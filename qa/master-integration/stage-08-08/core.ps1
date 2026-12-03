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
$deadline=[datetime]::UtcNow.AddMinutes(5)
while(-not (Test-Path "$r/exits.txt") -or -not (Select-String -Path "$r/exits.txt" -Pattern '^compose-up=0$' -Quiet)){
  if([datetime]::UtcNow -gt $deadline){throw 'QA candidate did not start'}
  Start-Sleep -Seconds 4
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
docker cp backend/voice/test_replay.py "${c}:/app/voice/test_replay.py"
if($LASTEXITCODE){exit $LASTEXITCODE}
Run-Check 'django' 'django.log' { docker exec $c python -m django test --noinput -v 2 }
Run-Check 'migrations' 'migrations.log' { docker exec $c python -m django migrate --check }
Run-Check 'openapi' 'openapi.log' { docker exec $c python -m django spectacular --validate --fail-on-warn --file /tmp/08-08-openapi.yaml }
Run-Check 'quota' 'quota.log' { docker exec $c python -m django test voice.test_session_access voice.test_ai_budget voice.rag.test_rag --noinput -v 2 }
$src=(Get-Location).Path
Run-Check 'evaluator' 'evaluator.log' {
  docker run --pull never --rm --network none --mount "type=bind,source=$src,target=/repo,readonly" -w /repo --entrypoint python driveassist-shift-qa-backend -B -m unittest discover -s qa/scoring -p test_evaluator.py -v
}
Run-Python 'archive' 'qa/dataset-optimization/verify_archive.py' @()
Run-Python 'archive-metadata' 'qa/dataset-acceptance/stage-08-02/archive-metadata.py' @()
$files=@((Get-ChildItem frontend/tests/*.test.mjs).FullName)+(Get-Item frontend/tests/road-routes.test.cjs).FullName
Run-Check 'frontend' 'frontend.tap' { & $node "$env:NODE_PATH/tsx/dist/cli.mjs" --test $files }
Run-Check 'browser' 'browser.tap' { & $node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs }
Run-Node 'voice' 'frontend/tests/voice-session.test.cjs'
Run-Node 'data8' 'qa/dataset-acceptance/stage-08-02/import-api.test.cjs'
