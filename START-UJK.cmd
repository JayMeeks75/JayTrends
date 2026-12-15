@echo off
rem Started by Project Dock. Same command as the TrendingAgent logon task.
cd /d "%~dp0"
"venv\Scripts\trend.exe" run --serve
