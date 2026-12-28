@echo off
if not exist "%~dp0instalar.ps1" (
  echo Extrae antes todo el ZIP y vuelve a abrir este archivo.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
echo.
pause
