@echo off
setlocal
rem PDF Edit : installe les dependances au premier lancement, puis demarre l'appli.
rem Fonctionne avec ou sans proxy : connexion directe d'abord, proxy de l'entreprise si besoin.
cd /d "%~dp0"
set "PROXY_HOST=internetto364.encara.loczl.ads:8080"

if exist ".venv\installe.ok" goto lancer

echo === Premiere installation de PDF Edit ===
set "PY=py -3"
where py >nul 2>nul || set "PY=python"
%PY% --version >nul 2>nul || goto pas_python

if exist ".venv\Scripts\python.exe" goto installer
echo Creation de l'environnement...
%PY% -m venv .venv
if errorlevel 1 goto erreur

:installer
set "PIP=.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt"

echo.
echo 1/3 Installation par connexion directe (sans proxy)...
%PIP% --proxy "" --timeout 15 --retries 1
if not errorlevel 1 goto ok

echo.
echo La connexion directe ne passe pas : essai par le proxy de l'entreprise.
echo Laissez l'identifiant vide si le proxy n'en demande pas.
echo Les identifiants ne sont enregistres nulle part.
set "PROXY_AUTH="
for /f "usebackq delims=" %%A in (`powershell -NoProfile -Command "$u = Read-Host 'Identifiant'; if ($u) { $s = Read-Host 'Mot de passe' -AsSecureString; $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s); $p = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b); [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b); [uri]::EscapeDataString($u) + ':' + [uri]::EscapeDataString($p) + '@' }"`) do set "PROXY_AUTH=%%A"
set "PROXY_URL=http://%PROXY_AUTH%%PROXY_HOST%"

echo 2/3 Installation par le proxy...
%PIP% --proxy "%PROXY_URL%"
if not errorlevel 1 goto ok

echo 3/3 Nouvel essai en tolerant l'inspection SSL du proxy...
%PIP% --proxy "%PROXY_URL%" --trusted-host pypi.org --trusted-host files.pythonhosted.org
if errorlevel 1 goto erreur

:ok
set "PROXY_URL="
set "PROXY_AUTH="
echo ok> ".venv\installe.ok"
echo Installation terminee.

:lancer
if /i "%~1"=="debug" (
    rem lancer.bat debug : garde la fenetre ouverte et affiche les erreurs
    ".venv\Scripts\python.exe" run.py %2
    pause
    exit /b 0
)
start "" ".venv\Scripts\pythonw.exe" run.py %*
exit /b 0

:pas_python
echo Python est introuvable. Installez Python 3.10 ou plus recent depuis python.org
echo en cochant "Add python.exe to PATH", puis relancez lancer.bat.
pause
exit /b 1

:erreur
set "PROXY_URL="
set "PROXY_AUTH="
echo.
echo Echec de l'installation (pas d'acces Internet, ou identifiants proxy refuses).
echo Relancez lancer.bat pour reessayer.
pause
exit /b 1
