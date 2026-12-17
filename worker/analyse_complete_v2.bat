@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Padel Radar - analyse complete v2 (priorite basse)
call "%~dp0.venv\Scripts\activate.bat"
set "VID=C:\Users\allib\Desktop\Padel radar\output_video (1).mp4"
set "OUT=C:\Users\allib\Desktop\Padel radar\output_video (1)_analyse_complete_v2"
set "CAL=C:\Users\allib\Desktop\Padel radar\output_video (1)_analyse\calibration.json"
del "%OUT%_fin.txt" 2>nul
python padel_tracker.py "%VID%" --out "%OUT%" --calib "%CAL%" --start 5 --device 0 --vignettes
echo %errorlevel%> "%OUT%_fin.txt"
echo.
echo Termine. Cette fenetre peut etre fermee.
