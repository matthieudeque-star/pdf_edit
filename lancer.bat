@echo off
rem PDF Edit : installe les dependances au premier lancement (installer.ps1), puis demarre l'appli.
cd /d "%~dp0"
if exist ".venv\installe.ok" goto lancer
rem "iex" : evite le blocage des scripts PowerShell par la strategie de l'entreprise
powershell -NoProfile -Command "iex ([IO.File]::ReadAllText((Join-Path (Get-Location) 'installer.ps1')))"
if not exist ".venv\installe.ok" goto echec

:lancer
if /i "%~1"=="debug" goto debug
start "" ".venv\Scripts\pythonw.exe" run.py %*
exit /b 0

:debug
rem lancer.bat debug : garde la fenetre ouverte et affiche les erreurs
".venv\Scripts\python.exe" run.py %2
pause
exit /b 0

:echec
pause
exit /b 1
