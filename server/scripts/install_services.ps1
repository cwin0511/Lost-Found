$ErrorActionPreference = "Stop"
$ServerDir = "C:\lostfound\server"
$UvExe = "$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe"
if (-not (Test-Path $UvExe)) { $UvExe = (Get-Command uv).Source }

Write-Host "=== 註冊 拾光 Lost&Found 開機背景工作排程 ==="
$ApiAction = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$ServerDir\scripts\run_server.ps1`"" `
    -WorkingDirectory $ServerDir
$WorkerAction = New-ScheduledTaskAction -Execute $UvExe `
    -Argument "run python -m app.worker.runner" `
    -WorkingDirectory $ServerDir

$Trigger = New-ScheduledTaskTrigger -AtStartup
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "ShiguangLostFoundAPI" -Action $ApiAction -Trigger $Trigger -Settings $Settings -Force | Out-Null
Register-ScheduledTask -TaskName "ShiguangLostFoundWorker" -Action $WorkerAction -Trigger $Trigger -Settings $Settings -Force | Out-Null

Write-Host "[OK] 已註冊兩項背景排程任務：ShiguangLostFoundAPI 與 ShiguangLostFoundWorker"
Write-Host "可立即啟動：Start-ScheduledTask -TaskName ShiguangLostFoundAPI; Start-ScheduledTask -TaskName ShiguangLostFoundWorker"
