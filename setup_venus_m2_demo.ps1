#Requires -Version 5.1
<#
.SYNOPSIS
    Initialise la base PostgreSQL venus_m2_demo pour Venus M2.

.DESCRIPTION
    Ce script cree la base de demonstration venus_m2_demo, applique les
    migrations Django, puis verifie le schema en lecture seule. Il ne
    modifie aucun fichier du projet, aucune variable d'environnement
    permanente, et ne touche pas aux bases venus_m2_dev ni test_venus_m2_dev.

    pgvector doit deja etre installe au niveau du serveur PostgreSQL.
    Ce script ne l'installe pas et ne le modifie pas.

    A lancer MANUELLEMENT. Ne jamais laisser un outil l'executer.

.NOTES
    - Les mots de passe sont lus via Read-Host -AsSecureString.
    - Ils ne sont jamais affiches ni passes en argument de commande.
    - Les variables d'environnement Django et PostgreSQL sont limitees
      au processus courant et restaurees dans des blocs finally.
    - En cas d'echec partiel apres creation de la base, celle-ci n'est
      pas supprimee automatiquement. L'etat doit etre inspecte avant
      toute relance.
    - PowerShell ne garantit pas l'effacement memoire immediat des
      secrets apres leur mise a null.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------
$TARGET_DB  = 'venus_m2_demo'
$APP_ROLE   = 'venus_m2_app'
$PG_HOST    = '127.0.0.1'
$PG_PORT    = '5432'
$ENCODING   = 'UTF8'
$TEMPLATE   = 'template0'
$PYTHON     = 'D:\Venus_M2\Venus_project\.venv\Scripts\python.exe'
$MANAGE     = 'D:\Venus_M2\Venus_project\manage.py'
$PROTECTED_DBS = @('venus_m2_dev', 'test_venus_m2_dev')

# ---------------------------------------------------------------------------
# Liste exhaustive des migrations attendues apres manage.py migrate
# Source : fichiers du depot + apps Django internes (Django 5.2.17)
# Format : "app|nom_migration"
# ---------------------------------------------------------------------------
$EXPECTED_MIGRATIONS = @(
    'contenttypes|0001_initial',
    'contenttypes|0002_remove_content_type_name',
    'auth|0001_initial',
    'auth|0002_alter_permission_name_max_length',
    'auth|0003_alter_user_email_max_length',
    'auth|0004_alter_user_username_opts',
    'auth|0005_alter_user_last_login_null',
    'auth|0006_require_contenttypes_0002',
    'auth|0007_alter_validators_add_error_messages',
    'auth|0008_alter_user_username_max_length',
    'auth|0009_alter_user_last_name_max_length',
    'auth|0010_alter_group_name_max_length',
    'auth|0011_update_proxy_permissions',
    'auth|0012_alter_user_first_name_max_length',
    'admin|0001_initial',
    'admin|0002_logentry_remove_auto_add',
    'admin|0003_logentry_add_action_flag_choices',
    'sessions|0001_initial',
    'users|0001_initial',
    'users|0002_alter_user_groups_alter_user_is_active',
    'chat|0001_initial',
    'knowledge|0001_initial',
    'knowledge|0002_document_access_policy',
    'knowledge|0003_chunk_embedding'
)

# ---------------------------------------------------------------------------
# Fonctions utilitaires
# ---------------------------------------------------------------------------

function Write-Step { param([string]$M)
    Write-Host ""; Write-Host "==> $M" -ForegroundColor Cyan }

function Write-OK   { param([string]$M)
    Write-Host "    [OK] $M" -ForegroundColor Green }

function Write-Fail { param([string]$M)
    Write-Host "    [ECHEC] $M" -ForegroundColor Red }

function Write-Warn { param([string]$M)
    Write-Host "    [AVERTISSEMENT] $M" -ForegroundColor Yellow }

function Assert-NotProtected {
    param([string]$DbName)
    foreach ($p in $PROTECTED_DBS) {
        if ($DbName -ieq $p) {
            Write-Fail "La base '$DbName' est protegee et ne peut pas etre touchee."
            exit 1
        }
    }
}

function ConvertTo-PlainText {
    <#
    Convertit une SecureString en texte clair pour la transmission via
    variable d'environnement. Doit etre mise a null des que possible.
    PowerShell ne garantit pas l'effacement memoire immediat apres mise a null.
    #>
    param([System.Security.SecureString]$S)
    $b = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($S)
    try   { return [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($b) }
    finally { [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

function Invoke-PsqlQuery {
    <#
    Execute psql avec PGPASSWORD et PGUSER positionnees uniquement pour ce bloc,
    puis les restaure dans tous les chemins (succes, erreur, exception).
    Le mot de passe n'est jamais passe en argument de commande.
    Retourne [pscustomobject]@{ ExitCode=int ; Lines=string[] }
    Lines contient les lignes non vides de stdout+stderr, trimmees.
    #>
    param(
        [string]$User,
        [System.Security.SecureString]$Pw,
        [string[]]$PsqlArgs,
        [string]$Stdin = $null
    )
    $savedPw   = [System.Environment]::GetEnvironmentVariable('PGPASSWORD')
    $savedUser = [System.Environment]::GetEnvironmentVariable('PGUSER')
    $plain     = $null
    $ec        = -1
    $raw       = @()
    try {
        $plain          = ConvertTo-PlainText $Pw
        $env:PGPASSWORD = $plain
        $env:PGUSER     = $User
        if ($null -ne $Stdin) { $raw = $Stdin | & $script:psqlExe @PsqlArgs 2>&1 }
        else                  { $raw = & $script:psqlExe @PsqlArgs 2>&1 }
        $ec = $LASTEXITCODE
    } finally {
        $plain = $null
        if ($null -eq $savedPw)   { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
        else                       { $env:PGPASSWORD = $savedPw }
        if ($null -eq $savedUser) { Remove-Item Env:PGUSER -ErrorAction SilentlyContinue }
        else                       { $env:PGUSER = $savedUser }
    }
    $lines = @($raw | ForEach-Object { "$_".Trim() } | Where-Object { $_ -ne '' })
    return [pscustomobject]@{ ExitCode = $ec; Lines = $lines }
}

function Save-DjangoEnv {
    $h = @{}
    foreach ($v in @('DJANGO_DB_ENGINE','DJANGO_DB_NAME','DJANGO_DB_USER',
                      'DJANGO_DB_PASSWORD','DJANGO_DB_HOST','DJANGO_DB_PORT')) {
        $h[$v] = [System.Environment]::GetEnvironmentVariable($v)
    }
    return $h
}

function Restore-DjangoEnv {
    param([hashtable]$H)
    # Le mot de passe est efface en premier dans tous les cas.
    # On tente la suppression puis on verifie l'absence effective.
    # Aucune valeur n'est affichee ni retournee a aucun moment.
    $restoreErrors = @()
    try {
        Remove-Item Env:DJANGO_DB_PASSWORD -ErrorAction Stop
    } catch {
        $restoreErrors += 'DJANGO_DB_PASSWORD'
    }
    if ($restoreErrors.Count -eq 0 -and
        [System.Environment]::GetEnvironmentVariable('DJANGO_DB_PASSWORD') -ne $null) {
        $restoreErrors += 'DJANGO_DB_PASSWORD'
    }
    foreach ($v in $H.Keys) {
        # DJANGO_DB_PASSWORD deja traitee ci-dessus.
        if ($v -eq 'DJANGO_DB_PASSWORD') { continue }
        try {
            if ($null -eq $H[$v]) {
                Remove-Item "Env:$v" -ErrorAction SilentlyContinue
            } else {
                Set-Item "Env:$v" $H[$v]
            }
        } catch {
            # Aucune valeur n'est affichee. Seul le nom de la variable est rapporte.
            $restoreErrors += $v
        }
    }
    if ($restoreErrors.Count -gt 0) {
        Write-Warn "Restauration incomplete pour les variables : $($restoreErrors -join ', ')"
        Write-Warn "Verifiez manuellement l'etat de ces variables dans votre session."
    }
}

function Show-PartialInitWarning {
    Write-Host ""
    Write-Warn "La base '$TARGET_DB' existe et peut etre dans un etat partiel."
    Write-Warn "Ce script ne la supprime jamais automatiquement."
    Write-Warn "Inspectez son etat avant toute relance."
}

# ---------------------------------------------------------------------------
# Bloc de requetes SQL - toutes declarees ici pour eviter les imbrications
# de guillemets dans les appels a Invoke-PsqlQuery.
# Les apostrophes SQL sont doublee ou les chaines definies en @'...'@.
# ---------------------------------------------------------------------------

$SQL_CHECK_ROLE      = "SELECT rolname FROM pg_roles WHERE rolname = '$APP_ROLE';"
$SQL_CHECK_DB        = "SELECT datname FROM pg_database WHERE datname = '$TARGET_DB';"
$SQL_CHECK_PGVECTOR  = "SELECT name FROM pg_available_extensions WHERE name = 'vector';"
$SQL_CREATE_PGVECTOR = 'CREATE EXTENSION vector;'
$SQL_CURRENT_DB      = 'SELECT current_database();'
$SQL_CURRENT_USER    = 'SELECT current_user;'
$SQL_DB_OWNER        = "SELECT pg_catalog.pg_get_userbyid(datdba) FROM pg_database WHERE datname = '$TARGET_DB';"
$SQL_ENCODING        = "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname = '$TARGET_DB';"
# COALESCE pour eviter NULL sur connexion via socket Unix
$SQL_SERVER_ADDR     = "SELECT COALESCE(inet_server_addr()::text, 'socket-local'), COALESCE(inet_server_port()::text, 'local');"
$SQL_EXT_VERSION     = "SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';"
$SQL_MIGRATIONS      = "SELECT app || '|' || name FROM django_migrations ORDER BY app, name;"
# format_type retourne 'vector(1024)' pour VectorField(dimensions=1024).
# Requete stockee dans une variable car elle contient plusieurs apostrophes.
$SQL_VECTOR_DIM = "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relname = 'knowledge_chunkembedding' AND a.attname = 'embedding' AND a.attnum > 0 AND NOT a.attisdropped;"

# Requetes pour verifier la presence de tables dans information_schema
function Get-SqlTableCheck {
    param([string]$TableName)
    return "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_name = '$TableName';"
}

# ---------------------------------------------------------------------------
# Parametres psql communs
# --tuples-only --no-align : sortie stable, independante de la langue du serveur
# --field-separator | : separateur de colonnes predictable
# ---------------------------------------------------------------------------
$PsqlConn   = @('--host', $PG_HOST, '--port', $PG_PORT, '--no-password')
$PsqlTuples = $PsqlConn + @('--tuples-only', '--no-align', '--field-separator', '|')

# ---------------------------------------------------------------------------
# 0. Localisation de psql.exe
# ---------------------------------------------------------------------------
Write-Step "Recherche de psql.exe"

$psqlExe = $null
$found = Get-Command psql -ErrorAction SilentlyContinue
if ($found) {
    $psqlExe = $found.Source
    Write-OK "psql trouve dans le PATH : $psqlExe"
} else {
    foreach ($c in @(
        'D:\PostgreSql\bin\psql.exe',
        'C:\Program Files\PostgreSQL\18\bin\psql.exe',
        'C:\Program Files\PostgreSQL\17\bin\psql.exe',
        'C:\Program Files\PostgreSQL\16\bin\psql.exe',
        'C:\Program Files\PostgreSQL\15\bin\psql.exe',
        'C:\Program Files\PostgreSQL\14\bin\psql.exe'
    )) {
        if (Test-Path $c) { $psqlExe = $c; Write-OK "psql trouve : $psqlExe"; break }
    }
}

if ($null -eq $psqlExe) {
    Write-Fail "psql.exe introuvable dans le PATH ni dans les emplacements standards."
    Write-Host ""
    Write-Host "    Ajoutez le dossier bin de PostgreSQL au PATH," -ForegroundColor Yellow
    Write-Host "    ex. : C:\Program Files\PostgreSQL\18\bin" -ForegroundColor Yellow
    exit 1
}

# ---------------------------------------------------------------------------
# 1. Verification de Python et manage.py
# ---------------------------------------------------------------------------
Write-Step "Verification de Python"

if (-not (Test-Path $PYTHON)) {
    Write-Fail "Python introuvable : $PYTHON"
    Write-Host "    Verifiez que le venv est cree." -ForegroundColor Yellow
    exit 1
}
Write-OK "Python : $PYTHON"

if (-not (Test-Path $MANAGE)) {
    Write-Fail "manage.py introuvable : $MANAGE"
    exit 1
}
Write-OK "manage.py : $MANAGE"

# ---------------------------------------------------------------------------
# 2. Lecture masquee des mots de passe
# ---------------------------------------------------------------------------
Write-Step "Saisie des mots de passe (masques)"

Write-Host ""
Write-Host "    Mot de passe du role PostgreSQL 'postgres' (administrateur) :" -ForegroundColor Yellow
$pgAdminPw = Read-Host -AsSecureString

Write-Host ""
Write-Host "    Mot de passe du role applicatif '$APP_ROLE' :" -ForegroundColor Yellow
$appPw = Read-Host -AsSecureString

# ---------------------------------------------------------------------------
# 3. Verification que le role applicatif existe
# ---------------------------------------------------------------------------
Write-Step "Verification du role '$APP_ROLE'"

$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname','postgres','--command',$SQL_CHECK_ROLE))

if ($r.ExitCode -ne 0) {
    Write-Fail "Impossible de contacter PostgreSQL (verif role)."
    Write-Host "    Verifiez que PostgreSQL est en cours d'execution" -ForegroundColor Yellow
    Write-Host "    et que le mot de passe postgres est correct." -ForegroundColor Yellow
    exit 1
}

if ($r.Lines.Count -eq 0 -or $r.Lines[0] -ne $APP_ROLE) {
    Write-Fail "Le role '$APP_ROLE' n'existe pas dans PostgreSQL."
    Write-Host "    Creez d'abord ce role avant d'executer ce script." -ForegroundColor Yellow
    exit 1
}
Write-OK "Role '$APP_ROLE' present."

# ---------------------------------------------------------------------------
# 4. Verification que la base n'existe pas deja
# ---------------------------------------------------------------------------
Write-Step "Verification de l'absence de '$TARGET_DB'"

Assert-NotProtected $TARGET_DB

$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname','postgres','--command',$SQL_CHECK_DB))

if ($r.ExitCode -ne 0) {
    Write-Fail "Impossible de verifier l'existence de la base."
    exit 1
}

if ($r.Lines.Count -gt 0 -and $r.Lines[0] -eq $TARGET_DB) {
    Write-Host ""
    Write-Warn "La base '$TARGET_DB' existe deja."
    Write-Warn "Le script s'arrete sans aucune modification."
    Write-Host ""
    Write-Warn "Si la base est partiellement initialisee, inspectez son etat"
    Write-Warn "manuellement avant toute relance. Ce script ne la touchera pas."
    exit 0
}
Write-OK "La base '$TARGET_DB' n'existe pas encore."

# ---------------------------------------------------------------------------
# 5. Confirmation explicite
# ---------------------------------------------------------------------------
Write-Step "Confirmation avant creation"

Write-Host ""
Write-Host "    Base cible   : $TARGET_DB" -ForegroundColor White
Write-Host "    Proprietaire : $APP_ROLE"  -ForegroundColor White
Write-Host "    Encodage     : $ENCODING"  -ForegroundColor White
Write-Host "    Template     : $TEMPLATE"  -ForegroundColor White
Write-Host "    Hote / Port  : ${PG_HOST}:${PG_PORT}" -ForegroundColor White
Write-Host ""
Write-Host "    Pour confirmer, saisissez exactement :" -ForegroundColor Yellow
Write-Host "    CREER venus_m2_demo"                   -ForegroundColor Yellow
Write-Host ""

$confirmation = Read-Host "Confirmation"
if ($confirmation -cne 'CREER venus_m2_demo') {
    Write-Host ""
    Write-Host "    Confirmation incorrecte. Script annule. Aucune base creee." -ForegroundColor Yellow
    exit 0
}

# ---------------------------------------------------------------------------
# 6. Creation de la base
# ---------------------------------------------------------------------------
Write-Step "Creation de la base '$TARGET_DB'"

$createBase = $PsqlConn + @('--username','postgres','--dbname','postgres')

# Tentative 1 : avec locale fr_FR.UTF-8
$sqlCreate1 = "CREATE DATABASE `"$TARGET_DB`" OWNER `"$APP_ROLE`" ENCODING '$ENCODING' TEMPLATE $TEMPLATE LC_COLLATE 'fr_FR.UTF-8' LC_CTYPE 'fr_FR.UTF-8';"
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw -PsqlArgs $createBase -Stdin $sqlCreate1
$r.Lines | ForEach-Object { Write-Host "    $_" }

if ($r.ExitCode -ne 0) {
    Write-Host "    Repli : tentative avec locale C..." -ForegroundColor Yellow
    $sqlCreate2 = "CREATE DATABASE `"$TARGET_DB`" OWNER `"$APP_ROLE`" ENCODING '$ENCODING' TEMPLATE $TEMPLATE;"
    $r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw -PsqlArgs $createBase -Stdin $sqlCreate2
    $r.Lines | ForEach-Object { Write-Host "    $_" }
}

if ($r.ExitCode -ne 0) {
    Write-Fail "La creation de la base '$TARGET_DB' a echoue."
    exit 1
}
Write-OK "Base '$TARGET_DB' creee."
# A partir d'ici la base existe. Tout echec ulterieur la laisse en etat partiel.
# Elle ne sera jamais supprimee automatiquement.

# ---------------------------------------------------------------------------
# 7. Verification en lecture seule que pgvector est disponible sur le serveur
# ---------------------------------------------------------------------------
Write-Step "Verification de la disponibilite de pgvector sur le serveur"

$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_CHECK_PGVECTOR))

if ($r.ExitCode -ne 0) {
    Write-Fail "Impossible de lire pg_available_extensions."
    Show-PartialInitWarning
    exit 1
}

if ($r.Lines.Count -eq 0 -or $r.Lines[0] -ne 'vector') {
    Write-Fail "pgvector (extension 'vector') n'est pas disponible sur ce serveur."
    Write-Host "    pgvector doit etre installe au niveau du serveur avant d'executer ce script." -ForegroundColor Yellow
    Show-PartialInitWarning
    exit 1
}
Write-OK "pgvector disponible sur le serveur."

# ---------------------------------------------------------------------------
# 7.b Activation de pgvector dans la base de demonstration
#     Cette operation ne modifie que venus_m2_demo et n'installe ni ne met
#     a jour les fichiers de l'extension sur le serveur PostgreSQL.
# ---------------------------------------------------------------------------
Write-Step "Activation de pgvector dans '$TARGET_DB'"

$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlConn + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_CREATE_PGVECTOR))

if ($r.ExitCode -ne 0) {
    Write-Fail "Impossible d'activer pgvector dans '$TARGET_DB'."
    $r.Lines | ForEach-Object { Write-Host "    $_" }
    Show-PartialInitWarning
    exit 1
}
Write-OK "pgvector active dans '$TARGET_DB'."

# Confirmer l'activation et relever la version avant toute migration.
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_EXT_VERSION))

if ($r.ExitCode -ne 0 -or $r.Lines.Count -ne 1 -or $r.Lines[0] -notmatch '^vector\|[^|]+$') {
    Write-Fail "pgvector n'est pas confirme actif dans '$TARGET_DB'."
    $r.Lines | ForEach-Object { Write-Host "    $_" }
    Show-PartialInitWarning
    exit 1
}
Write-OK "pgvector confirme : $($r.Lines[0])"

# ---------------------------------------------------------------------------
# 8 & 9. Migrations Django
# ---------------------------------------------------------------------------
Write-Step "Application des migrations Django sur '$TARGET_DB'"

$savedDj = Save-DjangoEnv
$migrateExit = 1

try {
    $env:DJANGO_DB_ENGINE   = 'postgresql'
    $env:DJANGO_DB_NAME     = $TARGET_DB
    $env:DJANGO_DB_USER     = $APP_ROLE
    $env:DJANGO_DB_HOST     = $PG_HOST
    $env:DJANGO_DB_PORT     = $PG_PORT
    $env:DJANGO_DB_PASSWORD = ConvertTo-PlainText $appPw

    Write-Host "    Variables Django positionnees (processus courant uniquement)." -ForegroundColor DarkGray
    Write-Host "    Lancement de : manage.py migrate --verbosity=1" -ForegroundColor DarkGray
    Write-Host ""

    & $PYTHON $MANAGE migrate --verbosity=1
    $migrateExit = $LASTEXITCODE

} finally {
    Restore-DjangoEnv -H $savedDj
    Write-Host ""
    Write-Host "    Variables Django restaurees." -ForegroundColor DarkGray
}

if ($migrateExit -ne 0) {
    Write-Fail "manage.py migrate a echoue (code $migrateExit)."
    Show-PartialInitWarning
    exit 1
}
Write-OK "Migrations appliquees (code 0)."

# ---------------------------------------------------------------------------
# 10. Verifications post-migration - toutes bloquantes
#     Toutes les requetes SQL sont en variables (voir haut du script).
#     Format --tuples-only --no-align : independant de la langue du serveur.
# ---------------------------------------------------------------------------
Write-Step "Verifications post-migration (lecture seule)"

$verifyFailed = $false

# - 10.a-1 : nom de la base -
Write-Host ""; Write-Host "    --- 10.a-1 : nom de la base ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_CURRENT_DB))
if ($r.ExitCode -ne 0 -or $r.Lines.Count -eq 0) {
    Write-Fail "Impossible de lire current_database()."
    $verifyFailed = $true
} elseif ($r.Lines[0] -ne $TARGET_DB) {
    Write-Fail "Nom de base inattendu : '$($r.Lines[0])' (attendu : '$TARGET_DB')."
    $verifyFailed = $true
} else { Write-OK "current_database() = $($r.Lines[0])" }

# - 10.a-2 : proprietaire de la base -
Write-Host ""; Write-Host "    --- 10.a-2 : proprietaire de la base ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_DB_OWNER))
if ($r.ExitCode -ne 0 -or $r.Lines.Count -eq 0) {
    Write-Fail "Impossible de lire le proprietaire."
    $verifyFailed = $true
} elseif ($r.Lines[0] -ne $APP_ROLE) {
    Write-Fail "Proprietaire inattendu : '$($r.Lines[0])' (attendu : '$APP_ROLE')."
    $verifyFailed = $true
} else { Write-OK "Proprietaire = $($r.Lines[0])" }

# - 10.a-3 : connexion avec le role applicatif -
Write-Host ""; Write-Host "    --- 10.a-3 : connexion applicative '$APP_ROLE' ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User $APP_ROLE -Pw $appPw `
    -PsqlArgs ($PsqlTuples + @('--username',$APP_ROLE,'--dbname',$TARGET_DB,'--command',$SQL_CURRENT_USER))
if ($r.ExitCode -ne 0 -or $r.Lines.Count -eq 0) {
    Write-Fail "Connexion avec '$APP_ROLE' impossible."
    $verifyFailed = $true
} elseif ($r.Lines[0] -ne $APP_ROLE) {
    Write-Fail "current_user inattendu : '$($r.Lines[0])' (attendu : '$APP_ROLE')."
    $verifyFailed = $true
} else { Write-OK "current_user = $($r.Lines[0])" }

# - 10.a-4 : encodage -
Write-Host ""; Write-Host "    --- 10.a-4 : encodage ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_ENCODING))
if ($r.ExitCode -ne 0 -or $r.Lines.Count -eq 0) {
    Write-Fail "Impossible de lire l'encodage."
    $verifyFailed = $true
} elseif ($r.Lines[0] -ne 'UTF8') {
    Write-Fail "Encodage inattendu : '$($r.Lines[0])' (attendu : UTF8)."
    $verifyFailed = $true
} else { Write-OK "Encodage = $($r.Lines[0])" }

# - 10.a-5 : hote et port -
# inet_server_addr() retourne NULL sur socket Unix => COALESCE vers 'socket-local'.
# Si la connexion a reussi avec --host $PG_HOST --port $PG_PORT,
# l'hote et le port sont confirmes par les parametres psql.
Write-Host ""; Write-Host "    --- 10.a-5 : hote et port ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_SERVER_ADDR))
if ($r.ExitCode -ne 0) {
    Write-Fail "Impossible de lire les informations de connexion."
    $verifyFailed = $true
} else {
    if ($r.Lines.Count -gt 0) {
        $parts = $r.Lines[0].Split('|')
        $addr  = if ($parts.Count -gt 0) { $parts[0] } else { '' }
        $port  = if ($parts.Count -gt 1) { $parts[1] } else { '' }
        if ($addr -eq 'socket-local') {
            Write-OK "Connexion locale (socket Unix) - parametres psql confirmes : ${PG_HOST}:${PG_PORT}"
        } elseif ($addr -eq $PG_HOST -and $port -eq $PG_PORT) {
            Write-OK "Hote = $addr  Port = $port"
        } else {
            # Non bloquant : la connexion a reussi avec les bons parametres --host/--port
            Write-Warn "Adresse retournee : '${addr}:${port}' (parametres psql : ${PG_HOST}:${PG_PORT})."
        }
    } else {
        Write-Warn "Aucune ligne retournee pour l'hote/port (connexion locale probable)."
    }
}

# - 10.b : pgvector actif dans la base apres migrate -
Write-Host ""; Write-Host "    --- 10.b : pgvector actif dans '$TARGET_DB' ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_EXT_VERSION))
if ($r.ExitCode -ne 0) {
    Write-Fail "Echec requete pg_extension."
    $verifyFailed = $true
} elseif ($r.Lines.Count -eq 0) {
    Write-Fail "pgvector non active dans '$TARGET_DB' apres migrate."
    Write-Host "    La migration 0003_chunk_embedding exige pgvector." -ForegroundColor Yellow
    $verifyFailed = $true
} else {
    $parts = $r.Lines[0].Split('|')
    if ($parts[0] -ne 'vector') {
        Write-Fail "Resultat inattendu pour pg_extension : '$($r.Lines[0])'."
        $verifyFailed = $true
    } else {
        Write-OK "pgvector actif, version $($parts[1])"
    }
}

# - 10.c : tables attendues -
foreach ($tbl in @('django_migrations','knowledge_document','knowledge_chunkembedding')) {
    Write-Host ""; Write-Host "    --- 10.c : table '$tbl' ---" -ForegroundColor White
    $sqlTbl = Get-SqlTableCheck $tbl
    $r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
        -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$sqlTbl))
    if ($r.ExitCode -ne 0) {
        Write-Fail "Echec requete pour '$tbl'."
        $verifyFailed = $true
    } elseif ($r.Lines.Count -eq 0 -or $r.Lines[0] -ne $tbl) {
        Write-Fail "Table '$tbl' absente."
        $verifyFailed = $true
    } else {
        Write-OK "Table '$tbl' presente."
    }
}

# - 10.d : dimension reelle du champ vectoriel -
# pgvector encode la dimension dans atttypmod avec un decalage de 4
# (atttypmod = dimensions + 4).
# format_type(atttypid, atttypmod) retourne directement 'vector(1024)'.
# Distingue : colonne absente, type non-vector, dimension erronee.
Write-Host ""; Write-Host "    --- 10.d : dimension de knowledge_chunkembedding.embedding ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_VECTOR_DIM))
if ($r.ExitCode -ne 0) {
    Write-Fail "Echec requete format_type sur embedding."
    $verifyFailed = $true
} elseif ($r.Lines.Count -eq 0) {
    Write-Fail "Colonne 'embedding' absente de 'knowledge_chunkembedding'."
    $verifyFailed = $true
} else {
    $typeStr = $r.Lines[0]
    if (-not $typeStr.StartsWith('vector(')) {
        Write-Fail "Type inattendu : '$typeStr' (attendu : vector(1024))."
        $verifyFailed = $true
    } elseif ($typeStr -ne 'vector(1024)') {
        Write-Fail "Dimension incorrecte : '$typeStr' (attendu : vector(1024))."
        $verifyFailed = $true
    } else {
        Write-OK "Type = $typeStr"
    }
}

# - 10.e : migrations attendues (toutes les apps) -
Write-Host ""; Write-Host "    --- 10.e : migrations attendues ---" -ForegroundColor White
$r = Invoke-PsqlQuery -User 'postgres' -Pw $pgAdminPw `
    -PsqlArgs ($PsqlTuples + @('--username','postgres','--dbname',$TARGET_DB,'--command',$SQL_MIGRATIONS))
if ($r.ExitCode -ne 0) {
    Write-Fail "Impossible de lire django_migrations."
    $verifyFailed = $true
} else {
    $applied      = @($r.Lines)
    $missingCount = 0
    foreach ($exp in $EXPECTED_MIGRATIONS) {
        if ($applied -ccontains $exp) { Write-OK "    $exp" }
        else { Write-Fail "    MANQUANTE : $exp"; $missingCount++; $verifyFailed = $true }
    }
    if ($missingCount -eq 0) {
        Write-OK "$($EXPECTED_MIGRATIONS.Count) migrations attendues - toutes presentes."
    } else {
        Write-Fail "$missingCount migration(s) manquante(s) sur $($EXPECTED_MIGRATIONS.Count) attendues."
    }
}

# - Bilan -
if ($verifyFailed) {
    Write-Host ""
    Write-Fail "Une ou plusieurs verifications ont echoue."
    Show-PartialInitWarning
    exit 1
}

# ---------------------------------------------------------------------------
# Recapitulatif final (sans aucun secret)
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "==========================================================" -ForegroundColor Green
Write-Host "  RECAPITULATIF" -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Green
Write-Host ""
Write-Host "  Base initialisee       : $TARGET_DB" -ForegroundColor White
Write-Host "  Proprietaire           : $APP_ROLE"  -ForegroundColor White
Write-Host "  Hote / Port            : ${PG_HOST}:${PG_PORT}" -ForegroundColor White
Write-Host "  Migrations appliquees  : $($EXPECTED_MIGRATIONS.Count)" -ForegroundColor White
Write-Host "  pgvector               : actif" -ForegroundColor White
Write-Host "  Verifications          : toutes OK" -ForegroundColor White
Write-Host ""
Write-Host "  Contenu de la base :" -ForegroundColor White
Write-Host "    - Schema Django complet (toutes les apps)" -ForegroundColor DarkGray
Write-Host "    - Groupes metier crees par la migration 0002_document_access_policy :" -ForegroundColor DarkGray
Write-Host "        Etudiant  |  Personnel  |  Administrateur documentaire" -ForegroundColor DarkGray
Write-Host "    - Aucun utilisateur Django cree ni affecte a ces groupes" -ForegroundColor DarkGray
Write-Host "    - Aucun document, version, chunk ni embedding" -ForegroundColor DarkGray
Write-Host ""
Write-Host "  Aucun fichier du projet n'a ete modifie." -ForegroundColor DarkGray
Write-Host "  Aucun secret n'a ete affiche ni persiste." -ForegroundColor DarkGray
Write-Host ""
Write-Host "  Prochaines etapes :" -ForegroundColor Cyan
Write-Host "    1. Creer un superutilisateur Django :" -ForegroundColor White
Write-Host "       python manage.py createsuperuser" -ForegroundColor DarkGray
Write-Host "    2. Depuis Django Admin, affecter des utilisateurs aux groupes" -ForegroundColor White
Write-Host "       deja presents (crees par migration) :" -ForegroundColor DarkGray
Write-Host "       Etudiant / Personnel / Administrateur documentaire" -ForegroundColor DarkGray
Write-Host "    3. Creer les categories et documents de demonstration." -ForegroundColor White
Write-Host "    4. Indexer les documents :" -ForegroundColor White
Write-Host "       python manage.py index_document_embeddings --document-version-id <id>" -ForegroundColor DarkGray
Write-Host ""
Write-Host "==========================================================" -ForegroundColor Green
