# Creates database warehouse_demo on local PostgreSQL from the SQL files in .\db
# Usage (from the project root, where the "db" folder is):
#   powershell -ExecutionPolicy Bypass -File .\create_db.ps1
#   ... -Recreate   drop the database and create it again
#   ... -NoDemo     schema only, without demo data
param(
    [string]$PgBin = "C:\Program Files\PostgreSQL\18\bin",
    [string]$HostName = "localhost",
    [int]$Port = 5432,
    [string]$User = "postgres",
    [string]$Db = "warehouse_demo",
    [switch]$Recreate,
    [switch]$NoDemo
)

$ErrorActionPreference = "Stop"
$env:PGCLIENTENCODING = "UTF8"
$psql = Join-Path $PgBin "psql.exe"
$dbDir = Join-Path $PSScriptRoot "db"
if (-not (Test-Path $psql)) { throw "psql.exe not found: $psql (use -PgBin)" }
if (-not (Test-Path (Join-Path $dbDir "prepare_access.sql"))) { throw "db\prepare_access.sql not found. Run the script from the project root." }

if (-not $env:PGPASSWORD) {
    $sec = Read-Host "Password of PostgreSQL user '$User'" -AsSecureString
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
}

function Invoke-Psql {
    param([string]$Database, [string[]]$PsqlArgs)
    & $psql -X -h $HostName -p $Port -U $User -d $Database -v ON_ERROR_STOP=1 -q @PsqlArgs
    if ($LASTEXITCODE -ne 0) { throw "psql failed (exit code $LASTEXITCODE)" }
}

# 1. Database
$exists = & $psql -X -h $HostName -p $Port -U $User -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname='$Db'"
if ($exists -eq "1") {
    if (-not $Recreate) { throw "Database $Db already exists. Run with -Recreate to rebuild it." }
    Invoke-Psql "postgres" @("-c", "DROP DATABASE `"$Db`" WITH (FORCE)")
}
Invoke-Psql "postgres" @("-c", "CREATE DATABASE `"$Db`"")

# 2. Roles (prepare_access.sql grants to the legacy role "warehouse", so it must exist)
Invoke-Psql "postgres" @("-c", "DO `$`$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='warehouse') THEN CREATE ROLE warehouse NOLOGIN; END IF; END `$`$;")
Write-Host "Applying prepare_access.sql ..."
Invoke-Psql $Db @("-f", (Join-Path $dbDir "prepare_access.sql"))
Invoke-Psql $Db @("-c", "ALTER SCHEMA public OWNER TO warehouse_owner")

# 3. Schema, then demo data
$files = @("01_schema.sql", "02_triggers.sql", "03_functions.sql", "04_security.sql",
           "06_stage_1.sql", "07_stage_2.sql", "08_stage_3.sql", "09_stage_4.sql",
           "10_stage_5.sql", "11_stage_6.sql")
if (-not $NoDemo) { $files += @("05_seed_demo.sql", "12_seed_showcase.sql") }

foreach ($f in $files) {
    Write-Host "Applying $f ..."
    Invoke-Psql $Db @("-f", (Join-Path $dbDir $f))
}
if (-not $NoDemo) { Invoke-Psql $Db @("-c", "SELECT fn_refresh_daily_stock_movement(false)") }

Write-Host ""
Write-Host "Done. DBeaver: host=$HostName port=$Port database=$Db user=$User"
