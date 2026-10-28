@echo off
rem Lance PDF Edit : cree l'environnement la premiere fois, puis demarre l'application.
cd /d "%~dp0"
if not exist .venv (
    echo Premiere installation, patientez...
    py -3 -m venv .venv || goto erreur
    .venv\Scripts\python -m pip install --upgrade pip || goto erreur
    .venv\Scripts\python -m pip install -r requirements.txt || goto erreur
)
start "" .venv\Scripts\pythonw run.py %*
exit /b 0
:erreur
echo Echec de l'installation. Verifiez que Python 3.10+ est installe (python.org).
pause
