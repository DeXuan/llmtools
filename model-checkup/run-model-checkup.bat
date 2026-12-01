@echo off
setlocal
cd /d "%~dp0"
rem Optional first argument = combo name to probe and rebuild against.
rem Example: run-model-checkup.bat my-combo
set COMBO=%~1
set OUT=%~dp0output

echo [model-checkup] probing the gateway the way an agent uses it...
echo.
if "%COMBO%"=="" (
  python model_checkup.py --limit 12 --workers 4 --timeout 45 --out "%OUT%"
) else (
  python model_checkup.py --combo "%COMBO%" --all --workers 6 --timeout 40 --out "%OUT%"
)
if errorlevel 1 (
  echo.
  echo FAILED. Check that the gateway is running and an API key is configured.
  echo   set LLMTOOLS_BASE_URL=http://127.0.0.1:20128/v1
  echo   set LLMTOOLS_API_KEY=...
  echo Then run this file again.
  pause
  exit /b 1
)
echo.
echo Done. Opening model-report.html ...
start "" "%OUT%\model-report.html"
pause
