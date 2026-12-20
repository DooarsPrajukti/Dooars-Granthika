@echo off
title Dooars Granthika - Offline Desktop App
cd /d "%~dp0"
if not exist "node_modules\electron" (
    echo Installing Electron desktop runtime for first launch...
    call npm install
)
call npm start
