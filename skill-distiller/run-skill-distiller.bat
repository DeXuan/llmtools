@echo off
setlocal
cd /d "%~dp0"
rem Optional first argument = the directory that holds your memory files.
rem Default: %USERPROFILE%\WorkBuddy
set ROOT=%~1
if "%ROOT%"=="" set ROOT=%USERPROFILE%\WorkBuddy
set OUT=%~dp0output-raw

echo [skill-distiller] scanning memory files (rule-based, no gateway needed)...
echo root: %ROOT%
echo.
python distill.py --root "%ROOT%" --out "%OUT%"
if errorlevel 1 (
  echo.
  echo FAILED. Check that Python is installed and that the root path exists.
  pause
  exit /b 1
)
echo.
echo Done. Opening review.html ...
start "" "%OUT%\review.html"
pause
