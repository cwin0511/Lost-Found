@echo off
title Shiguang Launcher
echo Cleaning up old server/worker processes (ports 8443 / 8880)...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8443,8880 -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 4 } | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }; Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*app.worker.runner*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul
echo Starting Shiguang Server (HTTPS 8443 / HTTP 8880)...
start "Shiguang Server" /D "C:\lostfound\server" cmd /k ".venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8443 --ssl-keyfile C:\lostfound-data\certs\server.key --ssl-certfile C:\lostfound-data\certs\server.crt"
timeout /t 4 /nobreak >nul
echo Starting Shiguang AI Worker...
start "Shiguang AI Worker" /D "C:\lostfound\server" cmd /k ".venv\Scripts\python.exe -m app.worker.runner"
echo.
echo Current LAN URLs (use these exact IPs):
powershell -NoProfile -Command "$ips = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.InterfaceAlias -notlike '*vEthernet*' } | Select-Object -ExpandProperty IPAddress; foreach ($ip in $ips) { Write-Host ('  Pair / QR   : https://' + $ip + ':8443/pair'); Write-Host ('  APK HTTP    : http://' + $ip + ':8880/download'); Write-Host ('  Admin Panel : https://' + $ip + ':8443/admin') }"
echo   Local Admin : https://127.0.0.1:8443/admin
echo   Local Pair  : https://127.0.0.1:8443/pair
echo.
pause
