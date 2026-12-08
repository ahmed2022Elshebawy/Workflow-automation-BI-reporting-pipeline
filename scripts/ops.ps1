<#  Ops Intel — PowerShell equivalents of the Makefile targets (for Windows without make).
    Usage:  .\scripts\ops.ps1 up | down | logs | reseed | brief | test | n8n | n8n-import | status
#>
param([Parameter(Position = 0)][string]$Target = "help")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Get-EnvValue([string]$Name, [string]$Default) {
    if (Test-Path .env) {
        $line = Get-Content .env | Where-Object { $_ -match "^\s*$Name\s*=" } | Select-Object -First 1
        if ($line) { $v = ($line -split "=", 2)[1].Trim().Trim('"'); if ($v) { return $v } }
    }
    return $Default
}
$port = Get-EnvValue "API_HOST_PORT" "8080"
$api = "http://localhost:$port"
$pgUser = Get-EnvValue "POSTGRES_USER" "opsintel"
$pgPass = Get-EnvValue "POSTGRES_PASSWORD" "opsintel_dev_password"

switch ($Target) {
    "up" {
        if (-not (Test-Path .env)) { Copy-Item .env.example .env }
        docker compose up --build -d
        Write-Host "Dashboard: $api   API docs: $api/docs" -ForegroundColor Green
    }
    "down" { docker compose --profile n8n down }
    "logs" { docker compose logs -f api }
    "status" { docker compose ps; Invoke-RestMethod "$api/ready" | ConvertTo-Json }
    "reseed" { docker compose exec api python -m app.seed --force }
    "brief" {
        $key = Get-EnvValue "API_KEY" ""
        $r = Invoke-RestMethod -Method Post "$api/api/reports/executive-brief" -ContentType "application/json" `
            -Headers @{ "X-API-Key" = $key } -Body '{"force_regenerate": true}'
        Write-Host $r.brief.headline -ForegroundColor Cyan
        Write-Host "Trend: $($r.brief.overall_trend)   Grounded: $($r.grounding.passed)   Source: $($r.source)"
    }
    "test" {
        $exists = docker compose exec -T db psql -U $pgUser -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='opsintel_test'"
        if ($exists -notmatch "1") { docker compose exec -T db psql -U $pgUser -d postgres -c "CREATE DATABASE opsintel_test" }
        docker compose run --rm --no-deps --user root --entrypoint sh -v "${PWD}/backend:/srv" `
            -e "TEST_DATABASE_URL=postgresql+asyncpg://${pgUser}:${pgPass}@db:5432/opsintel_test" api `
            -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider"
    }
    "n8n" { docker compose --profile n8n up --build -d; Write-Host "n8n: http://localhost:5678" -ForegroundColor Green }
    "n8n-import" { docker compose exec n8n n8n import:workflow --separate --input=/workflows }
    default { Write-Host "Targets: up | down | logs | status | reseed | brief | test | n8n | n8n-import" }
}
