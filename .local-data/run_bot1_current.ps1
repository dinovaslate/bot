$ErrorActionPreference = 'Continue'
Set-Location -LiteralPath 'C:\Users\Dinova\IdeaProjects\untitled1\bot1_v3_telegram_tick'
$env:PYTHONPATH = 'src'
$env:PYTHONIOENCODING = 'utf-8'
if (-not (Test-Path -LiteralPath 'logs')) { New-Item -ItemType Directory -Path 'logs' | Out-Null }
python -m bot1_v3_latest.main --config config/development.yaml 1>> logs\bot1.out.log 2>> logs\bot1.err.log
