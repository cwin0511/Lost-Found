$ErrorActionPreference = "Stop"
$ServerDir = Split-Path -Parent $PSScriptRoot
Set-Location $ServerDir

# 確保 uv 在 PATH 中
$env:Path = "$env:USERPROFILE\.local\bin;$env:LOCALAPPDATA\Microsoft\WinGet\Links;" + $env:Path

# 1. 建立資料目錄
$DataDir = "C:\lostfound-data"
if (Test-Path ".env") {
    $line = Get-Content ".env" | Where-Object { $_ -match "^DATA_DIR=" } | Select-Object -First 1
    if ($line) { $DataDir = ($line -split "=", 2)[1].Trim() }
}
"db","items","models","logs","apk","certs","bench" | ForEach-Object {
    New-Item -ItemType Directory -Force -Path (Join-Path $DataDir $_) | Out-Null
}

# 2. 若 .env 不存在，從 .env.example 複製並填入隨機密鑰
if (-not (Test-Path ".env")) {
    $bytes1 = New-Object byte[] 32
    $bytes2 = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes1)
    $rng.GetBytes($bytes2)
    $jwtSecret = [Convert]::ToBase64String($bytes1).Replace("+","-").Replace("/","_").TrimEnd("=")
    $workerToken = [Convert]::ToBase64String($bytes2).Replace("+","-").Replace("/","_").TrimEnd("=")

    $raw = Get-Content ".env.example" -Raw -Encoding UTF8
    $raw = $raw -replace "(?m)^JWT_SECRET=.*$", "JWT_SECRET=$jwtSecret"
    $raw = $raw -replace "(?m)^WORKER_TOKEN=.*$", "WORKER_TOKEN=$workerToken"
    Set-Content ".env" -Value $raw -Encoding UTF8
    Write-Host "已產生 .env（含隨機 JWT_SECRET 與 WORKER_TOKEN）"
} else {
    Write-Host ".env 已存在，略過建立"
}

# 3. 同步 Python 依賴
uv sync

# 4. 產生自簽憑證（若不存在）
uv run python scripts\gen_cert.py

# 5. 建立 DEMO 帳號與示範地點
uv run python scripts\seed_demo.py
