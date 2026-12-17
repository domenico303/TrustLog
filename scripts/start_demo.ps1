param(
    [string]$AdminUser = "demo-admin",
    [string]$AdminPass = "DemoAdmin2026!",
    [switch]$Sepolia
)

$ErrorActionPreference = "Stop"

$overlay = if ($Sepolia) { "compose.sepolia.yaml" } else { "compose.simulated.yaml" }
if ($Sepolia -and -not (Test-Path "secrets/sepolia_private_key.txt")) {
    throw "Manca secrets/sepolia_private_key.txt (necessario con -Sepolia). Avvia senza -Sepolia per la demo standard con gateway simulato."
}

$py = if (Test-Path "backend/.venv/Scripts/python.exe") {
    "backend/.venv/Scripts/python.exe"
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    "py -3.12"
} else {
    "python"
}

Write-Host "[1/5] Verifica/generazione segreti base non esistenti..."
if ($py -eq "py -3.12") {
    py -3.12 scripts/init_demo_secrets.py
} else {
    & $py scripts/init_demo_secrets.py
}

Write-Host "[2/5] Avvio servizi Docker (compose.yaml + $overlay)..."
docker compose -f compose.yaml -f $overlay up -d --build

Write-Host "[3/5] Attesa stato healthy del database..."
$healthy = $false
for ($i = 0; $i -lt 20; $i++) {
    $psJson = docker compose -f compose.yaml -f $overlay ps --format json
    if ($psJson) {
        $items = $psJson | ConvertFrom-Json
        $db = $items | Where-Object { $_.Service -eq "db" }
        if ($db -and $db.Health -eq "healthy") {
            $healthy = $true
            break
        }
    }
    Start-Sleep -Seconds 2
}
if (-not $healthy) {
    throw "Il servizio db non ha raggiunto lo stato healthy nei tempi previsti."
}

Write-Host "[4/5] Applicazione migrazioni V3 e verifica account admin..."
if ($py -eq "py -3.12") {
    py -3.12 scripts/migrate_v3.py --database trustlog
} else {
    & $py scripts/migrate_v3.py --database trustlog
}

$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$adminOut = ($AdminPass | docker compose -f compose.yaml -f $overlay exec -T backend `
    python -m app.infrastructure.create_admin --login $AdminUser --password-stdin 2>&1 | Out-String).Trim()
$adminRc = $LASTEXITCODE
$ErrorActionPreference = $prevEap

if ($adminOut) {
    Write-Host $adminOut
}

if ($adminRc -ne 0 -and -not ($adminOut -match "already exists|duplicate|unique|IntegrityError|UniqueViolation")) {
    throw "Creazione/verifica account admin fallita (exit code $adminRc)."
}

Write-Host "[5/5] Verifica endpoint web /console/..."
$okHttp = $false
for ($j = 0; $j -lt 10; $j++) {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/console/" -UseBasicParsing -TimeoutSec 5
        if ($resp.StatusCode -eq 200) {
            $okHttp = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}

if ($okHttp) {
    Write-Host "ESITO ATTESO: OK - Ambiente pronto su http://127.0.0.1:8000/console/ (utente: $AdminUser)."
    exit 0
} else {
    Write-Host "ESITO ATTESO: FALLITO - /console/ non ha risposto con HTTP 200."
    exit 1
}
