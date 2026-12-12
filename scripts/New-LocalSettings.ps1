[CmdletBinding()]
param(
    [string]$EnvFile = '.env',
    [ValidateRange(1, 65535)][int]$DbHostPort = 5433,
    [ValidateRange(1, 65535)][int]$WebHostPort = 8000,
    [switch]$WithoutDemo
)

$ErrorActionPreference = 'Stop'
$warehouseConfigPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($EnvFile)
$warehouseRandom = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $warehouseSettingNames = 'POSTGRES_PASSWORD', 'WAREHOUSE_MIGRATOR_PASSWORD', 'WAREHOUSE_APP_PASSWORD'
    if (-not $WithoutDemo) {
        $warehouseSettingNames += 'WAREHOUSE_CLERK_PASSWORD', 'WAREHOUSE_MANAGER_PASSWORD'
    }
    $warehouseSettings = foreach ($warehouseSetting in $warehouseSettingNames) {
        $warehouseSecret = New-Object byte[] 24
        $warehouseRandom.GetBytes($warehouseSecret)
        $warehouseEncoded = [Convert]::ToBase64String($warehouseSecret).Replace('+', '_').Replace('/', '-')
        "$warehouseSetting=$warehouseEncoded"
    }
    $warehouseSettings += "WAREHOUSE_DEMO=$((-not $WithoutDemo).ToString().ToLowerInvariant())"
    $warehouseSettings += "DB_HOST_PORT=$DbHostPort", "WEB_HOST_PORT=$WebHostPort"
    $warehouseStream = [System.IO.File]::Open($warehouseConfigPath, [System.IO.FileMode]::CreateNew)
    try {
        $warehouseWriter = New-Object System.IO.StreamWriter($warehouseStream, (New-Object System.Text.UTF8Encoding($false)))
        try {
            foreach ($warehouseSetting in $warehouseSettings) {
                $warehouseWriter.WriteLine($warehouseSetting)
            }
        } finally {
            $warehouseWriter.Dispose()
        }
    } finally {
        $warehouseStream.Dispose()
    }
} finally {
    $warehouseRandom.Dispose()
}
Write-Output "Конфигурация создана: $warehouseConfigPath"
