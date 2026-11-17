# Installation de PDF Edit (appelée par lancer.bat au premier lancement).
# 1) connexion directe ; 2) si elle échoue, proxy de l'entreprise avec identifiants (non enregistrés).
$ErrorActionPreference = 'Continue'
$defaultProxy = 'internetto365.encara.local.ads:8080'
$interactive = -not $env:PDFEDIT_NONINTERACTIVE

Write-Host '=== Premiere installation de PDF Edit ===' -ForegroundColor Cyan

# --- Python
$py = $null
foreach ($cand in @(@('py', '-3'), @('python'))) {
    try {
        $args0 = @($cand | Select-Object -Skip 1) + '--version'
        & $cand[0] @args0 *> $null
        if ($LASTEXITCODE -eq 0) { $py = $cand; break }
    } catch {}
}
if (-not $py) {
    Write-Host 'Python est introuvable. Installez Python 3.10+ depuis python.org en cochant "Add python.exe to PATH".' -ForegroundColor Red
    exit 1
}

# --- environnement
$venvPy = Join-Path (Get-Location) '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    Write-Host 'Creation de l''environnement...'
    $pyArgs = @($py | Select-Object -Skip 1) + @('-m', 'venv', '.venv')
    & $py[0] @pyArgs
    if (-not (Test-Path $venvPy)) { Write-Host 'Echec de la creation de l''environnement.' -ForegroundColor Red; exit 1 }
}

function Install([string[]]$extra) {
    $a = @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', 'requirements.txt') + $extra
    & $venvPy @a
    return ($LASTEXITCODE -eq 0)
}

Write-Host ''
Write-Host '1/3 Installation par connexion directe (sans proxy)...' -ForegroundColor Cyan
$ok = Install @('--timeout', '15', '--retries', '1')

if (-not $ok -and $interactive) {
    Write-Host ''
    Write-Host 'La connexion directe ne passe pas : essai par le proxy de l''entreprise.' -ForegroundColor Yellow
    $proxy = Read-Host "Adresse du proxy (Entree = $defaultProxy)"
    if ([string]::IsNullOrWhiteSpace($proxy)) { $proxy = $defaultProxy }
    $proxy = $proxy.Trim() -replace '^https?://', ''
    $user = Read-Host 'Identifiant (Entree si le proxy n''en demande pas)'
    $auth = ''
    if ($user) {
        $sec = Read-Host 'Mot de passe (rien ne s''affiche, c''est normal)' -AsSecureString
        $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
        $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b)
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b)
        $auth = [uri]::EscapeDataString($user.Trim()) + ':' + [uri]::EscapeDataString($pw) + '@'
        $pw = $null
    }
    $url = "http://$auth$proxy"
    Write-Host "2/3 Installation par le proxy $proxy ..." -ForegroundColor Cyan
    $ok = Install @('--proxy', $url)
    if (-not $ok) {
        Write-Host '3/3 Nouvel essai en tolerant l''inspection SSL du proxy...' -ForegroundColor Cyan
        $ok = Install @('--proxy', $url, '--trusted-host', 'pypi.org', '--trusted-host', 'files.pythonhosted.org')
    }
    $url = $null; $auth = $null
}

if (-not $ok) {
    Write-Host ''
    Write-Host 'Echec de l''installation : identifiant / mot de passe refuses, adresse du proxy erronee, ou pas d''acces Internet.' -ForegroundColor Red
    Write-Host 'Relancez lancer.bat pour reessayer.'
    exit 1
}
Set-Content -Path '.venv\installe.ok' -Value 'ok'
Write-Host 'Installation terminee.' -ForegroundColor Green
exit 0
