#Requires -Version 5.1
<#
  나는야 주식왕 — 매일 작업 등록 해제
      powershell -ExecutionPolicy Bypass -File scripts\scheduler\unregister_tasks.ps1 -WhatIf   # 미리보기
      powershell -ExecutionPolicy Bypass -File scripts\scheduler\unregister_tasks.ps1
  실행 중인 작업은 멈추지 않습니다(끝나면 다시 뜨지 않음). 기록·장부 파일은 지우지 않습니다.
#>
param([switch]$WhatIf)
$names = 'morning', 'ws', 'intraday_paper', 'cancel', 'close', 'evening' | ForEach-Object { "StockKing_$_" }
foreach ($n in $names) {
    $t = Get-ScheduledTask -TaskName $n -TaskPath '\StockKing\' -ErrorAction SilentlyContinue
    if (-not $t) { Write-Host "없음: $n"; continue }
    if ($WhatIf) { Write-Host "[미리보기] 해제 예정: $n"; continue }
    Unregister-ScheduledTask -TaskName $n -TaskPath '\StockKing\' -Confirm:$false
    Write-Host "해제: $n"
}
if (-not $WhatIf) { Unregister-ScheduledTask -TaskName 'StockKing_ws_record' -Confirm:$false -ErrorAction SilentlyContinue }
