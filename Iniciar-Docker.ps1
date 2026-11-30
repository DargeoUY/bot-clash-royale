$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if (!(Test-Path .env)) {
        $random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        function New-Secret {
            $bytes = New-Object byte[] 32
            $random.GetBytes($bytes)
            [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
        }
        try {
            $appSecret = New-Secret
            $bridgeKey = New-Secret
            $password = (New-Secret).Substring(0, 24)
        } finally {
            $random.Dispose()
        }
        $content = @"
APP_SECRET=$appSecret
BOOTSTRAP_ADMIN=admin
BOOTSTRAP_PASSWORD=$password
BRIDGE_KEY=$bridgeKey
COOKIE_SECURE=0
BIND_ADDRESS=127.0.0.1
WEB_PORT=18080
"@
        $envPath = Join-Path $PSScriptRoot '.env'
        [IO.File]::WriteAllText($envPath, $content, [Text.UTF8Encoding]::new($false))
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        & icacls $envPath '/inheritance:r' '/grant:r' "*${sid}:(F)" '*S-1-5-18:(F)' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'No se pudieron restringir los permisos del archivo .env.' }
        Write-Host "Usuario inicial: admin"
        Write-Host "Contraseña inicial: $password"
    }
    & docker compose up -d --build --wait --wait-timeout 360
    if ($LASTEXITCODE -ne 0) { throw 'Docker Compose no completó el arranque.' }
    $port = (Get-Content .env | Where-Object { $_ -match '^WEB_PORT=\d+$' } | Select-Object -Last 1) -replace '^WEB_PORT=', ''
    if (!$port) { $port = '18080' }
    Write-Host "Panel: http://localhost:${port}"
} finally {
    Pop-Location
}
