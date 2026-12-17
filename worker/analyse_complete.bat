@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Padel Radar - analyse complete
call "%~dp0.venv\Scripts\activate.bat"
set "VID=C:\Users\allib\Desktop\Padel radar\output_video (1).mp4"
set "OUT=C:\Users\allib\Desktop\Padel radar\output_video (1)_analyse_complete"
set "CAL=C:\Users\allib\Desktop\Padel radar\output_video (1)_analyse\calibration.json"
del "%OUT%_fin.txt" 2>nul
python padel_tracker.py "%VID%" --out "%OUT%" --calib "%CAL%" --start 5 --device 0 --annotate --vignettes
set RC=%errorlevel%
if %RC% neq 0 ( echo L'analyse a echoue : resultats non archives. ) else ( echo. & echo Archivage... & python archive_results.py "%OUT%" )
echo %RC%> "%OUT%_fin.txt"
pause
