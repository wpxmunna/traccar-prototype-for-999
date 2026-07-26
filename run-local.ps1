<#
.SYNOPSIS
  Bring the whole 999 demo up on this Windows machine (docker + python).

.DESCRIPTION
  Rehearsal harness for the it_vm install. Everything binds to 127.0.0.1.
  The real deployment uses scripts/install-traccar.sh + install-feeder.sh.

.EXAMPLE
  .\run-local.ps1            # start traccar, admin, units, feeder, dashboard
  .\run-local.ps1 -Verify    # start, then run the Done-when checks
  .\run-local.ps1 -Down      # stop everything and delete the docker volumes
#>
param(
  [switch]$Verify,
  [switch]$Down,
  [switch]$NoDashboard
)

# NOTE: deliberately NOT 'Stop'. docker writes ordinary progress to stderr, and
# PowerShell wraps native stderr in ErrorRecords - with -ErrorAction Stop that
# aborts the script on a perfectly successful `docker compose down`. We check
# $LASTEXITCODE after each native call instead.
$ErrorActionPreference = 'Continue'
Set-Location $PSScriptRoot

$py     = (Get-Command python).Source
$pwFile = Join-Path $PSScriptRoot '.traccar.pw'

function Invoke-Step {
  param([string]$What, [scriptblock]$Body)
  & $Body
  if ($LASTEXITCODE -ne 0) {
    Write-Host "`n$What failed (exit $LASTEXITCODE)" -ForegroundColor Red
    exit 1
  }
}

function Stop-Helpers {
  Get-CimInstance Win32_Process -Filter "Name like '%python%'" |
    Where-Object { $_.CommandLine -match 'feeder\.py|serve\.py' } |
    ForEach-Object {
      Write-Host "  stopping pid $($_.ProcessId)"
      Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

if ($Down) {
  Stop-Helpers
  docker compose down -v | Out-Null
  Remove-Item $pwFile, .feeder.log, .feeder.err, .dashboard.log, .dashboard.err `
              -ErrorAction SilentlyContinue
  Write-Host "demo torn down." -ForegroundColor Green
  exit 0
}

if (-not (Test-Path .env)) {
  Copy-Item .env.example .env
  Write-Host "created .env from .env.example"
}

Write-Host "`n== 1/5 traccar container ==" -ForegroundColor Cyan
Invoke-Step 'docker compose up' { docker compose up -d | Out-Null }

Write-Host "`n== 2/5 admin account ==" -ForegroundColor Cyan
Invoke-Step 'bootstrap_admin.py' { & $py scripts\bootstrap_admin.py --password-file $pwFile }

Write-Host "`n== 3/5 patrol units ==" -ForegroundColor Cyan
$env:TRACCAR_PASSWORD_FILE = $pwFile
Invoke-Step 'seed_resources.py' { & $py scripts\seed_resources.py }

Write-Host "`n== 4/5 mobility feeder ==" -ForegroundColor Cyan
Stop-Helpers
$feeder = Start-Process -FilePath $py `
  -ArgumentList 'feeder\feeder.py','--ingest','http://127.0.0.1:7094' `
  -PassThru -WindowStyle Hidden `
  -RedirectStandardOutput '.feeder.log' -RedirectStandardError '.feeder.err'
Write-Host "  feeder pid $($feeder.Id)  (log: .feeder.log)"

if (-not $NoDashboard) {
  Write-Host "`n== 5/5 dashboard ==" -ForegroundColor Cyan
  $dash = Start-Process -FilePath $py `
    -ArgumentList 'dashboard\serve.py','--password-file',$pwFile `
    -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput '.dashboard.log' -RedirectStandardError '.dashboard.err'
  Write-Host "  dashboard pid $($dash.Id)  (log: .dashboard.log)"
}

$user = ((Get-Content .env | Select-String '^TRACCAR_USER=') -replace '.*=','').Trim()
Write-Host "`nTraccar UI   http://127.0.0.1:7093" -ForegroundColor Green
Write-Host "Dashboard    http://127.0.0.1:7095" -ForegroundColor Green
Write-Host "Login        $user  /  $((Get-Content $pwFile -Raw).Trim())"
Write-Host "Stop with    .\run-local.ps1 -Down"

if ($Verify) {
  Write-Host "`n== verify ==" -ForegroundColor Cyan
  Start-Sleep -Seconds 8
  & $py scripts\verify.py
  exit $LASTEXITCODE
}
