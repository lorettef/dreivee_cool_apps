$ErrorActionPreference='Stop'
$r='qa/scenario-acceptance/stage-08-07-01'
$node='C:/Users/admin/AppData/Local/Volta/tools/image/node/22.22.0/node.exe'
$env:NODE_PATH='C:/Users/admin/AppData/Local/Temp/driveassist-shift-playwright/node_modules'
$env:PLAYWRIGHT_CHANNEL='msedge'
$env:VOICE_TEST_URL='http://localhost:3181'
$env:DRIVEE_TEST_ARCHIVE='1'
$env:SHIFT_E2E_SECONDS='8'
$env:VOICE_QA_ARTIFACT_DIR=(Resolve-Path $r).Path
$until=[datetime]::UtcNow.AddMinutes(7)
while((Select-String -Path "$r/exits.txt" -Pattern '^build=' | Measure-Object).Count -lt 2 -or
      -not (Select-String -Path "$r/exits.txt" -Pattern '^data8=' -Quiet)){
  if([datetime]::UtcNow -gt $until){throw 'First browser run or corrected build has not finished'}
  Start-Sleep -Seconds 5
}
if ((Select-String -Path "$r/exits.txt" -Pattern '^build=' | Select-Object -Last 1).Line -ne 'build=0') {
  throw 'Corrected build failed'
}
foreach($file in 'voice.tap','browser.tap','frontend.tap','scenario.tap','trace.json','LEDOROOB_log.csv'){
  Copy-Item "$r/$file" "$r/before-button-fix-$file"
}
docker compose --env-file NUL -p driveassist-shift-qa up -d --no-deps frontend 2>&1 | Set-Content "$r/frontend-container.log"
"frontend-container=$LASTEXITCODE" | Add-Content "$r/exits.txt"
if($LASTEXITCODE){exit $LASTEXITCODE}
$until=[datetime]::UtcNow.AddSeconds(35)
while($true){
  try { if((Invoke-WebRequest http://localhost:3181/replay/ -TimeoutSec 4).StatusCode -eq 200){break} } catch {}
  if([datetime]::UtcNow -gt $until){throw 'Frontend unavailable after recreation'}
  Start-Sleep -Seconds 2
}
$files=@((Get-ChildItem frontend/tests/*.test.mjs).FullName)+(Get-Item frontend/tests/road-routes.test.cjs).FullName
& $node "$env:NODE_PATH/tsx/dist/cli.mjs" --test $files 2>&1 | Set-Content "$r/frontend.tap"
"frontend=$LASTEXITCODE" | Add-Content "$r/exits.txt"
& $node --test "$r/scenario.e2e.cjs" 2>&1 | Set-Content "$r/scenario.tap"
"scenario=$LASTEXITCODE" | Add-Content "$r/exits.txt"
& $node --test --test-concurrency=1 frontend/tests/order-lifecycle.e2e.cjs frontend/tests/shift-lifecycle.e2e.cjs frontend/tests/time-synchronization.e2e.cjs frontend/tests/voice-acceptance.e2e.cjs 2>&1 | Set-Content "$r/browser.tap"
"browser=$LASTEXITCODE" | Add-Content "$r/exits.txt"
& $node --test frontend/tests/voice-session.test.cjs 2>&1 | Set-Content "$r/voice.tap"
"voice-fixed=$LASTEXITCODE" | Add-Content "$r/exits.txt"
