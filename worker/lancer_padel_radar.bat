@echo off
chcp 65001 >nul
title Padel Radar - worker (laisser ouvert)
cd /d "%~dp0"
call "%~dp0.venv\Scripts\activate.bat"
echo Padel Radar tourne. Deposez les videos dans le dossier a-analyser
echo ou envoyez-les depuis la page web. Fermez cette fenetre pour arreter.
echo.
:boucle
python worker.py
echo.
echo Le worker s'est arrete (code %errorlevel%). Redemarrage dans 30 s... (fermez la fenetre pour arreter)
timeout /t 30 >nul
goto boucle
