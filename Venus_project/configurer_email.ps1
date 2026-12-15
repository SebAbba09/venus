<#
.SYNOPSIS
    Configure l'envoi des e-mails de Venus (codes de connexion) avec Gmail.

.DESCRIPTION
    Demande l'adresse Gmail d'envoi et son mot de passe d'application
    (16 lettres, créé sur https://myaccount.google.com/apppasswords ; la
    validation en deux étapes du compte Google doit être active). Le mot de
    passe est saisi masqué, écrit seulement dans .env (fichier ignoré par Git),
    puis un e-mail de test est envoyé à cette adresse.

    Redémarrez ensuite Venus pour qu'il lise la nouvelle configuration.
#>
$ErrorActionPreference = 'Stop'
$racine = Split-Path -Parent $MyInvocation.MyCommand.Path
$fichierEnv = Join-Path $racine '.env'
$python = Join-Path $racine '.venv\Scripts\python.exe'
$utf8 = New-Object Text.UTF8Encoding($false)

Write-Host ''
Write-Host ' Envoi des codes de connexion de Venus par Gmail' -ForegroundColor Cyan
Write-Host ' Il faut un mot de passe d''application Gmail (16 lettres) :' -ForegroundColor Gray
Write-Host '   https://myaccount.google.com/apppasswords' -ForegroundColor Gray
Write-Host ' (la validation en deux étapes du compte Google doit être activée).' -ForegroundColor Gray
Write-Host ''

if (-not (Test-Path -LiteralPath $python)) {
    Write-Host " Environnement Python introuvable : $python" -ForegroundColor Red
    exit 1
}

$adresse = (Read-Host ' Adresse Gmail qui enverra les codes').Trim()
if ($adresse -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') {
    Write-Host ' Adresse invalide.' -ForegroundColor Red
    exit 1
}

$secret = Read-Host ' Mot de passe d''application (16 lettres, rien ne s''affiche)' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try {
    $motDePasse = ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)) -replace '\s', ''
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if ($motDePasse -notmatch '^[A-Za-z]{16}$') {
    Write-Host ' Un mot de passe d''application Gmail contient 16 lettres (les espaces sont ignorés).' -ForegroundColor Red
    Write-Host ' Ce n''est pas le mot de passe habituel du compte Google.' -ForegroundColor Red
    exit 1
}

# Replace the previous e-mail lines of .env, keep everything else.
$lignes = @()
if (Test-Path -LiteralPath $fichierEnv) {
    $lignes = @([IO.File]::ReadAllLines($fichierEnv) | Where-Object {
        $_ -notmatch '^\s*EMAIL_HOST_(USER|PASSWORD)\s*=' -and $_ -ne '# Envoi des e-mails : codes de connexion (configurer_email.ps1)'
    })
}
$lignes += '# Envoi des e-mails : codes de connexion (configurer_email.ps1)'
$lignes += "EMAIL_HOST_USER=$adresse"
$lignes += "EMAIL_HOST_PASSWORD=$motDePasse"
[IO.File]::WriteAllText($fichierEnv, (($lignes -join "`r`n") + "`r`n"), $utf8)
$motDePasse = $null
Write-Host ' Configuration enregistrée dans .env.' -ForegroundColor Green

# Test message, with the settings Venus will use.
Write-Host ' Envoi d''un e-mail de test...' -ForegroundColor Gray
$env:PYTHONUTF8 = '1'
$env:VM_TEST_DESTINATAIRE = $adresse
$test = @'
import os, smtplib
from django.core.mail import send_mail
try:
    send_mail('Venus : test d\u2019envoi des codes',
              'Si vous lisez ce message, les codes de connexion de Venus partiront bien.',
              None, [os.environ['VM_TEST_DESTINATAIRE']])
    print('ENVOI_OK')
except smtplib.SMTPAuthenticationError:
    print('ENVOI_AUTH')
except Exception as exc:
    print('ENVOI_ECHEC ' + exc.__class__.__name__)
'@
Push-Location $racine
$ErrorActionPreference = 'Continue'  # Django writes notices on stderr
try {
    $sortie = (& $python manage.py shell -c $test 2>$null) -join "`n"
} finally {
    Pop-Location
    Remove-Item Env:\VM_TEST_DESTINATAIRE -ErrorAction SilentlyContinue
}

if ($sortie -match 'ENVOI_OK') {
    Write-Host " E-mail de test envoyé à $adresse : vérifiez la boîte de réception." -ForegroundColor Green
    Write-Host ' Redémarrez Venus pour que les codes de connexion partent par e-mail.' -ForegroundColor Cyan
} elseif ($sortie -match 'ENVOI_AUTH') {
    Write-Host ' Gmail refuse l''identification : vérifiez l''adresse et recréez un mot de passe d''application.' -ForegroundColor Red
    exit 2
} else {
    Write-Host " L'e-mail de test n'est pas parti ($sortie). Vérifiez la connexion Internet et réessayez." -ForegroundColor Red
    exit 3
}
