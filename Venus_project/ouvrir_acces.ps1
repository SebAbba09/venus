<#
.SYNOPSIS
    Ouvre Venus aux membres de l'administration par un lien Cloudflare.

.DESCRIPTION
    Démarre Venus en mode production sur ce PC (adresse 127.0.0.1 seulement),
    puis un tunnel Cloudflare protégé par e-mail : seules les adresses listées
    dans .env (M2_ACCES_EMAILS) reçoivent le code qui ouvre le lien. Ensuite,
    chacun se connecte à Venus avec son compte.

    Le lien change à chaque lancement et une session Cloudflare dure 4 heures
    au plus. Le PC doit rester allumé ; il ne se met pas en veille tant que
    l'accès est ouvert. Ctrl+C coupe l'accès pour tout le monde.

.PARAMETER Port
    Port local du serveur Venus (défaut : 8010).

.PARAMETER Threads
    Nombre de requêtes traitées en parallèle (défaut : 6).

.PARAMETER Emails
    Adresses autorisées, à la place de M2_ACCES_EMAILS (ex. : *@ecole.sn).

.EXAMPLE
    .\ouvrir_acces.ps1
#>
[CmdletBinding()]
param(
    [int]$Port = 8010,
    [int]$Threads = 6,
    [string[]]$Emails
)

$ErrorActionPreference = 'Stop'
$racine = $PSScriptRoot
$fichierEnv = Join-Path $racine '.env'
$python = Join-Path $racine '.venv\Scripts\python.exe'
$dossierJournaux = Join-Path $racine 'logs'

function Write-Etape([string]$Texte) {
    Write-Host "-> $Texte" -ForegroundColor Cyan
}

function Stop-AvecErreur([string]$Texte) {
    Write-Host ''
    Write-Host $Texte -ForegroundColor Red
    exit 1
}

function Get-ValeurEnv([string]$Nom) {
    if (-not (Test-Path -LiteralPath $fichierEnv)) { return $null }
    foreach ($ligne in [IO.File]::ReadAllLines($fichierEnv)) {
        if ($ligne -match ('^\s*' + [regex]::Escape($Nom) + '\s*=\s*(.*?)\s*$')) {
            return $Matches[1].Trim('"', "'")
        }
    }
    return $null
}

function Read-Journal([string]$Chemin) {
    if (-not (Test-Path -LiteralPath $Chemin)) { return '' }
    $flux = [IO.File]::Open($Chemin, 'Open', 'Read', 'ReadWrite')
    try { return (New-Object IO.StreamReader($flux)).ReadToEnd() } finally { $flux.Dispose() }
}

function Get-FinJournal([string]$Chemin) {
    return ((Read-Journal $Chemin) -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 15) -join "`n"
}

function Test-ServeurModele([int]$PortModele) {
    try {
        $reponse = Invoke-WebRequest -Uri "http://127.0.0.1:$PortModele/health" -UseBasicParsing -TimeoutSec 3
        return $reponse.StatusCode -eq 200
    } catch {
        return $false
    }
}

# --- 1. Vérifications, avant de lancer quoi que ce soit -----------------------

if (-not $Emails) { $Emails = @((Get-ValeurEnv 'M2_ACCES_EMAILS') -split ',') }
$Emails = @($Emails | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($Emails.Count -eq 0) {
    Stop-AvecErreur ("Aucune adresse autorisée : le lien serait ouvert à tout internet, l'accès n'est pas lancé.`n" +
        "Ajoutez dans le fichier .env une ligne comme :`n" +
        "  M2_ACCES_EMAILS=prenom.nom@ecole.sn,autre.membre@ecole.sn`n" +
        "(ou *@ecole.sn pour autoriser toutes les adresses de l'école).")
}
$invalides = @($Emails | Where-Object { $_ -notmatch '^(\*|[^@\s]+)@[^@\s]+\.[^@\s]+$' })
if ($invalides.Count -gt 0) {
    Stop-AvecErreur ('Adresse(s) invalide(s) dans M2_ACCES_EMAILS : ' + ($invalides -join ', '))
}

if (-not (Get-ValeurEnv 'EMAIL_HOST_USER') -or -not (Get-ValeurEnv 'EMAIL_HOST_PASSWORD')) {
    Stop-AvecErreur ("La double authentification envoie les codes de connexion par e-mail : ajoutez dans .env`n" +
        "  EMAIL_HOST_USER=adresse.d.envoi@gmail.com`n" +
        "  EMAIL_HOST_PASSWORD=<mot de passe d'application Gmail, 16 lettres>`n" +
        "(compte Google > Sécurité > Validation en deux étapes > Mots de passe des applications).")
}

if (-not (Test-Path -LiteralPath $python)) {
    Stop-AvecErreur "Environnement Python introuvable : $python"
}
$cloudflared = Join-Path $racine '.venv\Scripts\cloudflared.exe'
if (-not (Test-Path -LiteralPath $cloudflared)) {
    $commande = Get-Command cloudflared -ErrorAction SilentlyContinue
    if (-not $commande) {
        Stop-AvecErreur ("cloudflared est introuvable. Téléchargez cloudflared-windows-amd64.exe depuis`n" +
            "https://github.com/cloudflare/cloudflared/releases/latest et enregistrez-le sous`n$cloudflared")
    }
    $cloudflared = $commande.Source
}
foreach ($nom in 'config.yml', 'config.yaml') {
    $configuration = Join-Path $env:USERPROFILE ".cloudflared\$nom"
    if (Test-Path -LiteralPath $configuration) {
        Stop-AvecErreur "Cloudflare refuse les liens rapides quand ce fichier existe : $configuration (renommez-le le temps de l'accès)."
    }
}
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    Stop-AvecErreur "Le port $Port est déjà utilisé. Fermez l'autre serveur, ou lancez : .\ouvrir_acces.ps1 -Port 8030"
}

# Answer model: when M2_LLAMACPP_MODELE is set, the access starts llama-server
# on this machine and Venus answers with it (M2_GENERATOR_BACKEND=llamacpp for
# this launch only; the development server keeps its own setting).
$modele = Get-ValeurEnv 'M2_LLAMACPP_MODELE'
$avecModele = [bool]$modele
if ($avecModele) {
    $llamaServer = Join-Path $racine '.venv\llama-cpp\llama-server.exe'
    if (-not (Test-Path -LiteralPath $llamaServer)) {
        Stop-AvecErreur ("llama-server est introuvable. Décompressez la version Windows CPU de llama.cpp`n" +
            "(https://github.com/ggml-org/llama.cpp/releases, fichier llama-…-bin-win-cpu-x64.zip) dans`n" +
            (Join-Path $racine '.venv\llama-cpp'))
    }
    if (-not (Test-Path -LiteralPath $modele)) {
        Stop-AvecErreur "Modèle de réponse introuvable (M2_LLAMACPP_MODELE dans .env) : $modele"
    }
    $urlModele = Get-ValeurEnv 'M2_LLAMACPP_URL'
    if (-not $urlModele) { $urlModele = 'http://127.0.0.1:8020' }
    $portModele = ([uri]$urlModele).Port
    $threadsModele = Get-ValeurEnv 'M2_LLAMACPP_THREADS'
    if (-not $threadsModele) { $threadsModele = '4' }
}

if (-not (Get-ValeurEnv 'DJANGO_SECRET_KEY')) {
    $octets = New-Object byte[] 48
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($octets)
    $cle = [Convert]::ToBase64String($octets).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    $contenu = if (Test-Path -LiteralPath $fichierEnv) { [IO.File]::ReadAllText($fichierEnv) } else { '' }
    $prefixe = if ($contenu -and -not $contenu.EndsWith("`n")) { "`r`n" } else { '' }
    [IO.File]::AppendAllText($fichierEnv, "$prefixe# Clé secrète du mode production (ouvrir_acces.ps1)`r`nDJANGO_SECRET_KEY=$cle`r`n",
        (New-Object Text.UTF8Encoding($false)))
    Write-Etape 'Clé secrète de production créée dans .env.'
}

# --- 2. Mode production, pour ce lancement seulement --------------------------

$variables = @{
    DJANGO_ENV             = 'production'
    DJANGO_ALLOWED_HOSTS   = '127.0.0.1,localhost,.trycloudflare.com'
    DJANGO_SETTINGS_MODULE = 'Venus_project.settings'
    PYTHONUTF8             = '1'
}
if ($avecModele) { $variables['M2_GENERATOR_BACKEND'] = 'llamacpp' }
$anciennes = @{}
foreach ($nom in $variables.Keys) {
    $anciennes[$nom] = [Environment]::GetEnvironmentVariable($nom, 'Process')
    [Environment]::SetEnvironmentVariable($nom, $variables[$nom], 'Process')
}

if (-not ('VenusAcces.Veille' -as [type])) {
    Add-Type -Namespace VenusAcces -Name Veille -MemberDefinition `
        '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
}

$serveur = $null
$tunnel = $null
$modeleProcessus = $null
$codeSortie = 0
Push-Location -LiteralPath $racine
try {
    Write-Etape 'Vérification de la base de données...'
    & $python manage.py migrate --check | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw ("La base de données ne répond pas ou n'est pas à jour. Vérifiez que PostgreSQL tourne, " +
            'puis lancez : .\.venv\Scripts\python.exe manage.py migrate')
    }

    Write-Etape 'Préparation des feuilles de style et des scripts...'
    & $python manage.py collectstatic --noinput -v 0 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'La préparation des fichiers statiques a échoué.' }

    $sonde = 'import django; django.setup(); from django.conf import settings; ' +
        'from knowledge.memoire import memoire_disponible_mo as m; ' +
        'print(m() or -1, settings.M2_MEMOIRE_MIN_CHARGEMENT_MO, settings.M2_EMBEDDING_PROVIDER)'
    $mesure = (& $python -c $sonde | Select-Object -Last 1) -split ' '
    if ($mesure.Count -ge 3 -and $mesure[2] -eq 'qwen3' -and [int]$mesure[0] -ge 0 -and [int]$mesure[0] -lt [int]$mesure[1]) {
        $avertissement = 'Attention : {0} Mo de mémoire disponibles, il en faut {1} pour charger Qwen3. ' -f $mesure[0], $mesure[1]
        $avertissement += 'Venus démarre, mais les réponses tirées des documents seront indisponibles. Ajoutez un ' +
            'fichier d''échange sur D: (Paramètres système avancés > Performances > Avancé > Mémoire virtuelle) ' +
            'puis redémarrez ; ou libérez de la mémoire : le modèle se chargera à la question suivante.'
        Write-Host $avertissement -ForegroundColor Yellow
    }

    # Keep the PC awake while the access is open (ES_CONTINUOUS | ES_SYSTEM_REQUIRED).
    [void][VenusAcces.Veille]::SetThreadExecutionState([uint32]'0x80000001')

    New-Item -ItemType Directory -Force -Path $dossierJournaux | Out-Null
    $horodatage = Get-Date -Format 'yyyyMMdd_HHmmss'
    $journalServeur = Join-Path $dossierJournaux "acces_serveur_$horodatage.log"
    $journalServeurErreurs = Join-Path $dossierJournaux "acces_serveur_${horodatage}_erreurs.log"
    $journalTunnel = Join-Path $dossierJournaux "acces_tunnel_$horodatage.log"
    $journalTunnelSortie = Join-Path $dossierJournaux "acces_tunnel_${horodatage}_sortie.log"

    if ($avecModele) {
        if (Get-NetTCPConnection -LocalPort $portModele -State Listen -ErrorAction SilentlyContinue) {
            if (-not (Test-ServeurModele $portModele)) {
                throw "Le port $portModele (modèle de réponse) est pris par un autre programme."
            }
            Write-Etape "Modèle de réponse déjà lancé sur le port $portModele : réutilisé."
        } else {
            Write-Etape 'Démarrage du modèle de réponse (Qwen2.5-1.5B, 8 bits)...'
            $journalModele = Join-Path $dossierJournaux "acces_modele_$horodatage.log"
            $journalModeleSortie = Join-Path $dossierJournaux "acces_modele_${horodatage}_sortie.log"
            $modeleProcessus = Start-Process -FilePath $llamaServer -WorkingDirectory (Split-Path $llamaServer) -NoNewWindow -PassThru `
                -ArgumentList @('-m', "`"$modele`"", '--host', '127.0.0.1', '--port', "$portModele",
                    '-c', '8192', '-t', "$threadsModele", '-np', '1') `
                -RedirectStandardOutput $journalModeleSortie -RedirectStandardError $journalModele
            $pretModele = $false
            for ($i = 0; $i -lt 120 -and -not $pretModele; $i++) {
                if ($modeleProcessus.HasExited) { throw ("Le modèle de réponse n'a pas démarré :`n" + (Get-FinJournal $journalModele)) }
                $pretModele = Test-ServeurModele $portModele
                if (-not $pretModele) { Start-Sleep -Seconds 1 }
            }
            if (-not $pretModele) { throw "Le modèle de réponse ne répond pas (voir $journalModele)." }
        }
    }

    Write-Etape "Démarrage de Venus (mode production, 127.0.0.1:$Port)..."
    $serveur = Start-Process -FilePath $python -WorkingDirectory $racine -NoNewWindow -PassThru `
        -ArgumentList @('servir_production.py', '--port', "$Port", '--threads', "$Threads") `
        -RedirectStandardOutput $journalServeur -RedirectStandardError $journalServeurErreurs
    $pret = $false
    for ($i = 0; $i -lt 90 -and -not $pret; $i++) {
        if ($serveur.HasExited) { throw ("Venus n'a pas démarré :`n" + (Get-FinJournal $journalServeurErreurs)) }
        try {
            # Same header as the tunnel: production redirects plain http to https.
            $reponse = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/users/login/" -UseBasicParsing -TimeoutSec 5 `
                -Headers @{ 'X-Forwarded-Proto' = 'https' } -MaximumRedirection 0
            $pret = $reponse.StatusCode -eq 200
        } catch {
            Start-Sleep -Seconds 1
        }
    }
    if (-not $pret) { throw "Venus ne répond pas sur le port $Port (voir $journalServeurErreurs)." }

    Write-Etape 'Ouverture du tunnel Cloudflare protégé par e-mail...'
    $tunnel = Start-Process -FilePath $cloudflared -WorkingDirectory $racine -NoNewWindow -PassThru `
        -ArgumentList @('tunnel', '--no-autoupdate', '--url', "http://127.0.0.1:$Port", '--allowed-mail', ($Emails -join ',')) `
        -RedirectStandardOutput $journalTunnelSortie -RedirectStandardError $journalTunnel
    $lien = $null
    for ($i = 0; $i -lt 90; $i++) {
        if ($tunnel.HasExited) { throw ("Le tunnel Cloudflare n'a pas démarré :`n" + (Get-FinJournal $journalTunnel)) }
        $journal = Read-Journal $journalTunnel
        if (-not $lien) {
            $lien = [regex]::Matches($journal, 'https://[a-z0-9-]+\.trycloudflare\.com') |
                ForEach-Object { $_.Value } |
                Where-Object { $_ -notmatch '^https://(login|api|www)\.' } |
                Select-Object -First 1
        }
        if ($lien -and $journal -match 'Registered tunnel connection') { break }
        Start-Sleep -Seconds 1
    }
    if (-not $lien) { throw "Cloudflare n'a pas donné de lien (voir $journalTunnel)." }

    try { Set-Clipboard -Value $lien } catch { }
    $ligne = '=' * 70
    Write-Host ''
    Write-Host $ligne -ForegroundColor Green
    Write-Host ' Venus est accessible à cette adresse (lien copié) :' -ForegroundColor Green
    Write-Host ''
    Write-Host "     $lien" -ForegroundColor White
    Write-Host ''
    Write-Host (' Adresses autorisées : ' + ($Emails -join ', '))
    if ($avecModele) {
        Write-Host ' Réponses : rédigées par Qwen2.5-1.5B (8 bits) sur ce PC.'
    } else {
        Write-Host ' Réponses : mode démonstration (M2_LLAMACPP_MODELE absent de .env).' -ForegroundColor Yellow
    }
    Write-Host ' Message à envoyer :'
    Write-Host "   Ouvrez $lien , saisissez votre adresse e-mail,"
    Write-Host '   recopiez le code reçu par e-mail, puis connectez-vous à Venus.'
    Write-Host ''
    Write-Host ' Le lien change à chaque lancement. Gardez cette fenêtre ouverte ;'
    Write-Host ' Ctrl+C coupe l''accès pour tout le monde.'
    Write-Host $ligne -ForegroundColor Green

    while ($true) {
        Start-Sleep -Seconds 2
        if ($serveur.HasExited) {
            throw "Le serveur Venus s'est arrêté (journal : $journalServeurErreurs)."
        }
        if ($tunnel.HasExited) {
            throw "Le tunnel Cloudflare s'est arrêté (journal : $journalTunnel)."
        }
        if ($modeleProcessus -and $modeleProcessus.HasExited) {
            throw "Le modèle de réponse s'est arrêté (journal : $journalModele)."
        }
    }
} catch {
    Write-Host ''
    Write-Host $_.Exception.Message -ForegroundColor Red
    $codeSortie = 1
} finally {
    foreach ($processus in @($tunnel, $serveur, $modeleProcessus)) {
        if ($processus -and -not $processus.HasExited) {
            # /T: the venv python.exe starts the real interpreter as a child process.
            & taskkill.exe /PID $processus.Id /T /F 2>$null | Out-Null
        }
    }
    foreach ($nom in $variables.Keys) {
        [Environment]::SetEnvironmentVariable($nom, $anciennes[$nom], 'Process')
    }
    [void][VenusAcces.Veille]::SetThreadExecutionState([uint32]'0x80000000')
    Pop-Location
    Write-Host ''
    Write-Host 'Accès coupé : le lien ne fonctionne plus.' -ForegroundColor Yellow
}
exit $codeSortie
