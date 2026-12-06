# Instalador 1-clic del Agente Autónomo de Streams en Windows (Task Scheduler persistente)
# Ejecutar en PowerShell dentro de la carpeta del repositorio EDICION-DE-VIDEO:
#   powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1

param(
    [string]$WatchDir = "D:\YOUTUBE\GRABACION",
    [string]$TaskName = "Matiascyt_Agente_Autonomo_Streams"
)

$ErrorActionPreference = "Stop"
$RepoDir = (Get-Location).Path
$PythonExe = (Get-Command python).Source

Write-Host "=== Instalando dependencias Python del Agente ===" -ForegroundColor Cyan
& $PythonExe -m pip install -q -U watchdog pyyaml faster-whisper scipy numpy google-api-python-client google-auth-oauthlib keyring

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-m agent.orchestrator --watch-dir `"$WatchDir`"" `
    -WorkingDirectory $RepoDir

# Arranca automáticamente al iniciar sesión en Windows y reintenta si se corta
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 2) `
    -ExecutionTimeLimit (New-TimeSpan -Days 365)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Agente autónomo persistente de producción y edición de streams (Lun-Sáb 17:00-00:00 ART)." `
    -Force | Out-Null

Write-Host ""
Write-Host "LISTO! Servicio persistente registrado en Windows Task Scheduler: $TaskName" -ForegroundColor Green
Write-Host "Carpeta vigilada: $WatchDir" -ForegroundColor Green
Write-Host "Corre en segundo plano aunque Antigravity esté cerrado y recupera trabajos tras reinicios." -ForegroundColor Green
Write-Host ""
Write-Host "Siguientes pasos:" -ForegroundColor Yellow
Write-Host "  1. Autorizá tus 2 canales de YouTube (OAuth seguro, solo subida privada):"
Write-Host "     python -m agent.youtube_uploader authorize finanzas C:\ruta\client_secrets.json"
Write-Host "     python -m agent.youtube_uploader authorize ia C:\ruta\client_secrets.json"
Write-Host "  2. (Opcional) Configurá TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID en Variables de Entorno."
Write-Host "  3. Iniciá el servicio ahora con: Start-ScheduledTask -TaskName $TaskName"
