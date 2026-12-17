@echo off
chcp 65001 >nul
cd /d "%~dp0"
if "%~1"=="" (
  echo Glisse une video sur ce fichier pour lancer le test de 1 minute.
  pause
  exit /b 1
)
call "%~dp0.venv\Scripts\activate.bat"
python padel_tracker.py "%~1" --max-seconds 60 --start 10 --device 0 --annotate %2 %3
if %errorlevel% neq 0 (
  echo L'analyse a echoue : resultats non archives.
) else (
  echo.
  echo Archivage des resultats sur la Freebox...
  python archive_results.py "%~dpn1_analyse"
)
pause
