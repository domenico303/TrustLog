param([switch]$Sepolia, [string]$AdminUser='demo-admin', [string]$AdminPass='DemoAdmin2026!')
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$mode = if ($Sepolia) { 'sepolia' } else { 'simulated' }
$project = "trustlog-windows-$mode"
$env:TRUSTLOG_SECRETS_DIR = "./secrets/$project"
$env:TRUSTLOG_HTTP_PORT = if ($Sepolia) { '8001' } else { '8000' }
$composeFiles = @('-p', $project, '-f', 'compose.yaml', '-f', "compose.$mode.yaml", '-f', 'compose.desktop.yaml')
if (-not $Sepolia) { $composeFiles += @('-f', 'compose.simulated-state.yaml') }

function Invoke-Compose {
    & docker compose @composeFiles @args
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose ha segnalato un errore: $args" }
}

function Test-DockerReady {
    $ErrorActionPreference = 'Continue'
    $engine = & docker info --format '{{.OSType}}' 2>$null
    return ($LASTEXITCODE -eq 0 -and $engine -eq 'linux')
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Installa Docker Desktop per Windows e completa il primo avvio, poi riprova.'
    }
    if (-not (Test-DockerReady)) {
        $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
        if (-not (Test-Path $desktop)) { throw 'Apri Docker Desktop e riprova.' }
        Start-Process $desktop
        Write-Host 'Attendo Docker Desktop...'
        $ready = $false
        for ($i = 0; $i -lt 60; $i++) {
            Start-Sleep 2
            if (Test-DockerReady) { $ready = $true; break }
        }
        if (-not $ready) { throw 'Docker Desktop non risponde. Completa il suo avvio e riprova.' }
    }
    if ($Sepolia -and (-not (Test-Path -PathType Leaf 'secrets/sepolia_private_key.txt'))) {
        throw 'Prepara la chiave del writer Sepolia in secrets/sepolia_private_key.txt (vedi README).'
    }
    Invoke-Compose build prepare

    if (-not $Sepolia) {
    Write-Host "Ripristino ambiente simulato: eliminazione dei volumi precedenti..." -ForegroundColor Yellow
    Invoke-Compose down -v
    }

    Invoke-Compose run --rm --no-deps -T prepare
    Invoke-Compose up -d --wait db

    $repairPath = Join-Path $PSScriptRoot 'ensure_db_password.sh'
    $repairScript = [System.IO.File]::ReadAllText($repairPath).Replace("`r`n", "`n")
    $encoded = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($repairScript))

Invoke-Compose exec -T db sh -c "printf %s $encoded | base64 -d | sh"
    Invoke-Compose exec -T db psql -X -v ON_ERROR_STOP=1 -U trustlog -d trustlog -f /bootstrap/migrate.sql
    Invoke-Compose up -d backend
    $AdminPass | docker compose @composeFiles exec -T backend python -m app.infrastructure.create_admin --login $AdminUser --password-stdin --if-missing
    if ($LASTEXITCODE -ne 0) { throw 'Verifica account demo fallita.' }
    Invoke-Compose exec -T backend python -m app.infrastructure.seed_demo $mode
    $url = "http://127.0.0.1:$($env:TRUSTLOG_HTTP_PORT)/console/"
    for ($i = 0; $i -lt 30; $i++) {
        try { $response = Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 3 }
        catch { Start-Sleep 2; continue }
        if ($response.StatusCode -eq 200) { Start-Process $url; exit 0 }
    }
    throw "La console non risponde su $url."
} catch {
    Write-Host $_ -ForegroundColor Red
    exit 1
}
