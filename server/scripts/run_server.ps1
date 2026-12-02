$ErrorActionPreference = "Stop"
$ServerDir = Split-Path -Parent $PSScriptRoot
Set-Location $ServerDir
$env:Path = "$env:USERPROFILE\.local\bin;$env:LOCALAPPDATA\Microsoft\WinGet\Links;" + $env:Path

$DataDir = "D:\lostfound-data"
$Port = "8443"
if (Test-Path ".env") {
    Get-Content ".env" | ForEach-Object {
        if ($_ -match "^DATA_DIR=(.+)$") { $DataDir = $Matches[1].Trim() }
        if ($_ -match "^PORT=(.+)$") { $Port = $Matches[1].Trim() }
    }
}

$KeyFile = Join-Path $DataDir "certs\server.key"
$CertFile = Join-Path $DataDir "certs\server.crt"

uv run uvicorn app.main:app --host 0.0.0.0 --port $Port --ssl-keyfile $KeyFile --ssl-certfile $CertFile
