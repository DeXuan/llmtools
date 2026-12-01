@echo off
setlocal
cd /d "%~dp0"
set OUT=%~dp0output

echo [model-checkup] full sweep: every model the gateway advertises.
echo This takes several minutes and costs one call per model.
echo Use run-model-checkup.bat for the normal, quota-friendly run.
echo.
python model_checkup.py --all --workers 8 --timeout 40 --out "%OUT%"
if errorlevel 1 (
  echo.
  echo FAILED. Check that the gateway is running and an API key is configured.
  pause
  exit /b 1
)
echo.
echo Done. Opening model-report.html ...
start "" "%OUT%\model-report.html"
pause
