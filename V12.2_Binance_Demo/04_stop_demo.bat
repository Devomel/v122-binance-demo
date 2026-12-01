@echo off
cd /d "%~dp0"
echo This requests cancellation and closing of managed DEMO trades at market.
set /p confirm=Type STOP to confirm: 
if /i not "%confirm%"=="STOP" exit /b 0
type nul > STOP
echo Stop requested. Keep the bot open until STOP_COMPLETE appears.
echo If the bot is not running, restart it to process the request or close orders and positions manually in DEMO.
pause
