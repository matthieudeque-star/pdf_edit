@echo off
rem PDF Edit : installe les dependances au premier lancement (via le proxy), puis demarre l'appli.
cd /d "%~dp0"
set "PROXY_HOST=internetto364.encara.loczl.ads:8080"

if exist ".venv\installe.ok" goto lancer

echo === Premiere installation de PDF Edit ===
echo Identifiants du proxy : laissez l'identifiant vide si le proxy n'en demande pas.
echo Ils servent uniquement a cette installation et ne sont enregistres nulle part.
echo.
set "PROXY_AUTH="
for /f "usebackq delims=" %%A in (`powershell -NoProfile -Command "$u = Read-Host 'Identifiant'; if ($u) { $s = Read-Host 'Mot de passe' -AsSecureString; $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s); $p = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b); [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b); [uri]::EscapeDataString($u) + ':' + [uri]::EscapeDataString($p) + '@' }"`) do set "PROXY_AUTH=%%A"
set "PROXY_URL=http://%PROXY_AUTH%%PROXY_HOST%"

set "PY=py -3"
where py >nul 2>nul || set "PY=python"
if exist ".venv\Scripts\python.exe" goto installer
echo Creation de l'environnement...
%PY% -m venv .venv
if errorlevel 1 goto erreur

:installer
echo Installation de PyMuPDF et PySide6 (quelques minutes)...
".venv\Scripts\python.exe" -m pip install --proxy "%PROXY_URL%" -r requirements.txt
if not errorlevel 1 goto ok
echo.
echo Nouvel essai en tolerant l'inspection SSL du proxy...
".venv\Scripts\python.exe" -m pip install --proxy "%PROXY_URL%" --trusted-host pypi.org --trusted-host files.pythonhosted.org -r requirements.txt
if errorlevel 1 goto erreur

:ok
set "PROXY_URL="
set "PROXY_AUTH="
echo ok> ".venv\installe.ok"

:lancer
start "" ".venv\Scripts\pythonw.exe" run.py %*
exit /b 0

:erreur
set "PROXY_URL="
set "PROXY_AUTH="
echo.
echo Echec de l'installation. Verifiez vos identifiants proxy et que Python 3.10+ est installe.
echo Relancez lancer.bat pour reessayer.
pause
exit /b 1
