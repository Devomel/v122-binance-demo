@echo off
cd /d "%~dp0"
py -m venv .venv
if errorlevel 1 goto fail
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto fail
.venv\Scripts\python.exe -m unittest -v test_local
if errorlevel 1 goto fail
echo INSTALL OK
pause
exit /b 0
:fail
echo INSTALL FAILED. Check the messages above.
pause
exit /b 1
