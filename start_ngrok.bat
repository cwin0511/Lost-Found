@echo off
title Shiguang ngrok Static Tunnel
set "NGROK_BIN=C:\lostfound\tools\ngrok\ngrok.exe"
echo Starting ngrok HTTPS tunnel at https://maternity-amiss-country.ngrok-free.dev ...
"%NGROK_BIN%" http --domain=maternity-amiss-country.ngrok-free.dev https://127.0.0.1:8443
pause
