#Requires -Version 5.1
<#
  나는야 주식왕 — 작업 스케줄러가 부르는 실행 래퍼. 환경변수를 맞추고 python -m stockking.ops.scheduler run <작업> 을 실행.
  직접 실행(점검용):  powershell -ExecutionPolicy Bypass -File scripts\scheduler\run_task.ps1 -Job evening -WhatIf
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('morning', 'ws', 'intraday_paper', 'cancel', 'close', 'evening')]
    [string]$Job,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $RepoRoot
$env:PYTHONUTF8 = '1'
# S4U(로그온 없이 실행)에서 APPDATA 가 비면 키 파일을 엉뚱한 곳(~/.config)에서 찾게 되므로 채운다
if (-not $env:APPDATA) { $env:APPDATA = Join-Path $env:USERPROFILE 'AppData\Roaming' }
Remove-Item Env:STOCKKING_ACCOUNT -ErrorAction SilentlyContinue      # 모의 일정 — live 프로필이 섞이지 않게
if (-not $env:STOCKKING_SECRETS_FILE) { $env:STOCKKING_SECRETS_FILE = Join-Path $env:APPDATA 'stockking\secrets.env' }
if (-not $env:STOCKKING_DATA_DIR) { $env:STOCKKING_DATA_DIR = Join-Path $env:USERPROFILE 'stockking-data' }
if (-not $env:STOCKKING_OPERATING_CAPITAL) { $env:STOCKKING_OPERATING_CAPITAL = 'auto' }
if (-not $env:STOCKKING_GIT) { $env:STOCKKING_GIT = 'C:\Program Files\Git\cmd\git.exe' }
$vpy = Join-Path $RepoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $vpy)) {
    $alert = Join-Path $env:STOCKKING_DATA_DIR ("ops_log\ALERT_{0}_{1}.txt" -f (Get-Date -Format yyyyMMdd), $Job)
    New-Item -ItemType Directory -Force -Path (Split-Path $alert) | Out-Null
    Set-Content -Path $alert -Value "가상환경 없음: $vpy" -Encoding UTF8
    exit 2
}
$a = @('-m', 'stockking.ops.scheduler', 'run', $Job)
if ($WhatIf) { $a += '--what-if' }
& $vpy @a
exit $LASTEXITCODE
