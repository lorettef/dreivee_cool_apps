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
$limit=[datetime]::UtcNow.AddMinutes(12)
while(-not (Select-String -Path "$r/exits.txt" -Pattern '^verified-end$' -Quiet)){
  if([datetime]::UtcNow -gt $limit){throw 'Release browser suite did not reach completion'}
  Start-Sleep -Seconds 4
}
$env:QA_LOG_APP_VERSION=(git rev-parse HEAD).Trim()
foreach($case in 'data8-browser','lifecycle-browser','between-segments'){
  Copy-Item "$r/$case.tap" "$r/$case-before-microphone.tap"
  Run-Check "$case-final" "$case.tap" { & $node --test "$r/$case.e2e.cjs" }
}
'terminal-retries-end' | Add-Content "$r/exits.txt"