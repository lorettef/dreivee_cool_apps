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
$limit=[datetime]::UtcNow.AddMinutes(6)
while(-not (Select-String -Path "$r/exits.txt" -Pattern '^compose-up-final=0$' -Quiet)){
  if([datetime]::UtcNow -gt $limit){throw 'Final QA candidate did not start'}
  Start-Sleep -Seconds 4
}
$limit=[datetime]::UtcNow.AddSeconds(35)
while($true){
 try { if((Invoke-WebRequest http://localhost:3181/api/health/ -TimeoutSec 5).StatusCode -eq 200){break} } catch {}
 if([datetime]::UtcNow -gt $limit){throw 'Final QA health endpoint did not become ready'}
 Start-Sleep -Seconds 2
}
docker cp backend/voice/test_scenarios.py "${c}:/app/voice/test_scenarios.py"
if($LASTEXITCODE){exit $LASTEXITCODE}
Copy-Item "$r/django.log" "$r/django-intermediate.log"
Run-Check 'django-final' 'django.log' { docker exec $c python -m django test --noinput -v 2 }
$files=@((Get-ChildItem frontend/tests/*.test.mjs).FullName)+(Get-Item frontend/tests/road-routes.test.cjs).FullName
Run-Check 'frontend-final' 'frontend.tap' { & $node "$env:NODE_PATH/tsx/dist/cli.mjs" --test $files }
Run-Check 'voice-targeted-final' 'voice-targeted.tap' {
  & $node --test --test-name-pattern 'voice advice waits|mobile presentation|a corrected bid|explicit farewell|one microphone session|processing and spoken|order cards fit|postpone a break|rates the order|park dropoff|CSV shift 65266|CSV demand question' frontend/tests/voice-session.test.cjs
}