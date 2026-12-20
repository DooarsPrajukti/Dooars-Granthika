# Dooars Granthika — Offline Desktop Version (Electron + SQLite)

## Overview
This is the **100% Offline Desktop Version** of Dooars Granthika built with **Electron** + **Django** + **SQLite**:
- Works completely without internet, MySQL, or PostgreSQL.
- Automatically creates and migrates your local SQLite database inside your Windows user data folder (`%APPDATA%\dooars-granthika-offline\data\dooars_granthika.sqlite3`) so library data is safely preserved across updates.
- Includes built-in **File → Backup SQLite Database...** and **File → Open Data Folder** menu options for one-click backups.

## Quick Launch
Double-click **`Start-Offline-App.bat`** or run from terminal:
```powershell
npm install
npm start
```

## Build Windows Installer (`.exe`)
```powershell
npm run build
```
The installer will be created inside the `dist/` folder.
