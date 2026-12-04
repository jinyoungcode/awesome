#Requires -Version 5.1
<#
  나는야 주식왕 — 매일 작업 5개(morning·intraday_paper·cancel·close·evening)를 Windows 작업 스케줄러에 등록 (대표 결정 12/4)
  대표님이 직접 실행(관리자 권한 불필요):
      cd C:\stockking\awesome
      powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1 -WhatIf   # 미리보기(등록 안 함)
      powershell -ExecutionPolicy Bypass -File scripts\scheduler\register_tasks.ps1           # 등록(이미 있으면 갱신)
  - 현재 사용자 계정, '사용자가 로그온할 때만 실행'(비밀번호 저장 없음), 절전 중이면 깨워서 실행.
  - 깨우지 못해 늦게 뜨면 실행기가 마감 시각을 보고 건너뛰고 ALERT 를 남깁니다(늦은 주문 방지).
  - 해제: scripts\scheduler\unregister_tasks.ps1
  -S4U: '로그온 여부와 관계없이 실행 + 비밀번호 저장 안 함'(로그아웃·재부팅 뒤 로그인 안 해도 실행).
        관리자 PowerShell 에서 실행해야 할 수 있습니다(SCHEDULER_SETUP §2.1). 네트워크 공유·Windows 자격 증명은 못 씀(이 작업들은 안 씀).
#>
[CmdletBinding()]
param([switch]$WhatIf, [switch]$S4U)
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runner = Join-Path $PSScriptRoot 'run_task.ps1'
$jobs = @(
    @{ Name = 'morning'; At = '08:05'; Hours = 1; Desc = '장 전: 코드 갱신·테스트·장부 시작점·시작 점검·연결 점검·S02 제출(모의)' },
    @{ Name = 'intraday_paper'; At = '08:50'; Hours = 8; Desc = '모의 단타 러너 08:50~15:40 (D-064, 시세 기록 겸함, 모의 전용)' },
    @{ Name = 'cancel';  At = '15:15'; Hours = 1; Desc = 'S02 지정가 잔량 취소(모의). live sweep 은 승인 뒤에만' },
    @{ Name = 'close';   At = '15:45'; Hours = 2; Desc = '장 마감: 체결 반영·장부·대사·점검표' },
    @{ Name = 'evening'; At = '18:35'; Hours = 4; Desc = '저녁: 분봉·대조·S02 입력·점검·다음 거래일 계획' }
)
$user = "$env:USERDOMAIN\$env:USERNAME"
$logon = if ($S4U) { 'S4U' } else { 'Interactive' }
$mode = if ($S4U) { '로그온 여부와 관계없이 실행(S4U)' } else { '로그온 중일 때만 실행' }
Write-Host ("등록 대상 계정: {0} ({1}, 비밀번호 저장 없음, 절전 깨우기 켬)" -f $user, $mode)
foreach ($j in $jobs) {
    $name = "StockKing_$($j.Name)"
    $arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`" -Job $($j.Name)"
    if ($WhatIf) {
        Write-Host ("[미리보기] {0}  평일 {1}  최대 {2}시간  — {3}" -f $name, $j.At, $j.Hours, $j.Desc)
        Write-Host ("            powershell.exe {0}" -f $arg)
        continue
    }
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg -WorkingDirectory $RepoRoot
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $j.At
    $settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours $j.Hours)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType $logon -RunLevel Limited
    Register-ScheduledTask -TaskName $name -TaskPath '\StockKing\' -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description "나는야 주식왕: $($j.Desc)" -Force | Out-Null
    $info = Get-ScheduledTaskInfo -TaskName $name -TaskPath '\StockKing\'
    Write-Host ("등록: {0}  평일 {1}  다음 실행 {2}" -f $name, $j.At, $info.NextRunTime)
}
# 예전 작업 정리: 12/4 단일 작업, 그리고 시세 기록 전용 ws(intraday_paper 가 기록을 겸하므로 같은 시각 웹소켓 2개 금지)
if (-not $WhatIf) {
    Unregister-ScheduledTask -TaskName 'StockKing_ws_record' -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName 'StockKing_ws' -TaskPath '\StockKing\' -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host '정리: StockKing_ws(시세 기록 전용) — StockKing_intraday_paper 가 기록을 겸합니다'
    Write-Host '완료. 확인: 작업 스케줄러 > 작업 스케줄러 라이브러리 > StockKing'
}
