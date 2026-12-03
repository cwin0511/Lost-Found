$ErrorActionPreference = "Stop"
$DataDir = "C:\lostfound-data"
$BackupRoot = Join-Path $DataDir "backups"
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$StageDir = Join-Path $BackupRoot "stage_$Stamp"
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

$env:Path = "$env:USERPROFILE\.local\bin;$env:LOCALAPPDATA\Microsoft\WinGet\Links;" + $env:Path
Set-Location "C:\lostfound\server"

# 1. SQLite Online Backup API (safe while API/Worker run in WAL mode)
@'
import sqlite3
from pathlib import Path
import sys

src = Path(r"C:\lostfound-data\db\lostfound.db")
dst = Path(sys.argv[1]) / "lostfound.db"
if src.is_file():
    s_conn = sqlite3.connect(str(src))
    d_conn = sqlite3.connect(str(dst))
    with d_conn:
        s_conn.backup(d_conn)
    d_conn.close()
    s_conn.close()
    print("[OK] SQLite 線上熱備份完成:", dst)
'@ | uv run python - $StageDir

# 2. Copy certs & items metadata/models
foreach ($sub in @("certs", "items", "apk")) {
    $p = Join-Path $DataDir $sub
    if (Test-Path $p) {
        Copy-Item -Path $p -Destination (Join-Path $StageDir $sub) -Recurse -Force
    }
}

$ZipPath = Join-Path $BackupRoot "shiguang_backup_$Stamp.zip"
Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipPath -Force
Remove-Item -Path $StageDir -Recurse -Force
Write-Host "[OK] 完整備份壓縮檔已建立：$ZipPath"
