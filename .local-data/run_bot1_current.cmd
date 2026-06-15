@echo off
cd /d "C:\Users\Dinova\IdeaProjects\untitled1\bot1_v3_telegram_tick"
set PYTHONPATH=src
set PYTHONIOENCODING=utf-8
if not exist logs mkdir logs
python -m bot1_v3_latest.main --config config/development.yaml >> logs\bot1.out.log 2>> logs\bot1.err.log
