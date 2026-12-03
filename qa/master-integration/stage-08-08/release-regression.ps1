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
$limit=[datetime]::UtcNow.AddMinutes(8)
while(-not (Select-String -Path "$r/exits.txt" -Pattern '^final-targeted-end$' -Quiet)){
  if([datetime]::UtcNow -gt $limit){throw 'Final targeted suite did not finish in time'}
  Start-Sleep -Seconds 4
}
foreach($f in 'demo_api.py','test_scenarios.py'){
  docker cp "backend/voice/$f" "${c}:/app/voice/$f"
  if($LASTEXITCODE){exit $LASTEXITCODE}
}
docker restart $c
if($LASTEXITCODE){exit $LASTEXITCODE}
$limit=[datetime]::UtcNow.AddSeconds(35)
while($true){
 try { if((Invoke-WebRequest http://localhost:3181/api/health/ -TimeoutSec 5).StatusCode -eq 200){break} } catch {}
 if([datetime]::UtcNow -gt $limit){throw 'No local health after serializer fix'}
 Start-Sleep -Seconds 2
}
Copy-Item "$r/django.log" "$r/django-before-serializer.log"
Copy-Item "$r/browser.tap" "$r/browser-before-serializer.tap"
Run-Check 'django-release' 'django.log' { docker exec $c python -m django test --noinput -v 2 }
Run-Check 'openapi-release' 'openapi.log' { docker exec $c python -m django spectacular --validate --fail-on-warn --file /tmp/08-08-openapi.yaml }
Run-Check 'browser-release' 'browser.tap' { & $node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs }
Run-Node 'voice-release' 'frontend/tests/voice-session.test.cjs'
'verified-end' | Add-Content "$r/exits.txt"