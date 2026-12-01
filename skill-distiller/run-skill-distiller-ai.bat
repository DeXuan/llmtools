@echo off
setlocal
cd /d "%~dp0"
rem Optional first argument = the directory that holds your memory files.
set ROOT=%~1
if "%ROOT%"=="" set ROOT=%USERPROFILE%\WorkBuddy
set OUT=%~dp0output

echo [skill-distiller] rule-based pass + AI rewrite via the gateway.
echo Requires an OpenAI-compatible gateway and an API key:
echo   set LLMTOOLS_BASE_URL=http://127.0.0.1:20128/v1
echo   set LLMTOOLS_API_KEY=...
echo.
python distill.py --root "%ROOT%" --out "%OUT%" --refine --refine-workers 5
if errorlevel 1 (
  echo.
  echo FAILED. Is the gateway up? Try run-skill-distiller.bat for the offline pass.
  pause
  exit /b 1
)
echo.
echo Done. Opening review.html ...
start "" "%OUT%\review.html"
pause
