# Agente Autónomo de Producción y Edición de Streams (`agent/`)

Sistema modular y persistente que supervisa `D:\YOUTUBE\GRABACION`, detecta grabaciones terminadas de OBS, verifica sincronización con Google Drive, transcribe localmente con `faster-whisper`, segmenta temas respetando contexto, edita en estilo **intermedio natural** (`1.12x`, `-14 LUFS`, ducking opcional, sin subtítulos ni gráficos invasivos), genera títulos/descripciones SEO responsables y sube los videos a YouTube **siempre en PRIVADO**.

## Seguridad OAuth 2.0 para YouTube (Sin contraseñas ni cookies)
1. En [Google Cloud Console](https://console.cloud.google.com/), creá un proyecto y habilitá **YouTube Data API v3**.
2. En **Credenciales → Crear credenciales → ID de cliente OAuth → Aplicación de escritorio**, descargá `client_secrets.json` en una carpeta privada fuera de git (ej. `C:\Users\Matias\.secrets\youtube_client_secrets.json`).
3. Autorizá cada canal por separado (se abrirá tu navegador oficial de Google):
   ```powershell
   python -m agent.youtube_uploader authorize finanzas "C:\Users\Matias\.secrets\youtube_client_secrets.json"
   python -m agent.youtube_uploader authorize ia "C:\Users\Matias\.secrets\youtube_client_secrets.json"
   ```
4. Los tokens se guardan cifrados en **Windows Credential Manager (`keyring`)** usando únicamente el alcance mínimo `https://www.googleapis.com/auth/youtube.upload`.
5. `privacyStatus="private"` y `notifySubscribers=False` están **bloqueados en código** (`agent/youtube_uploader.py`).

## Pruebas Escalonadas Recomendadas
```powershell
# Prueba 1A: Solo detección (no edita ni modifica nada)
python -m agent.orchestrator --once --detect-only --watch-dir "D:\YOUTUBE\GRABACION"

# Prueba 1B: Detección + transcripción + informe de temas (sin editar ni subir)
python -m agent.orchestrator --once --analyze-only --watch-dir "D:\YOUTUBE\GRABACION"

# Prueba 2: Edición intermedia natural local (sin subir a YouTube)
python -m agent.orchestrator --once --no-upload --watch-dir "D:\YOUTUBE\GRABACION"

# Prueba 3: Verificar autorización YouTube y subir en PRIVADO
python -m agent.youtube_uploader status
python -m agent.orchestrator --once --watch-dir "D:\YOUTUBE\GRABACION"

# Activar servicio autónomo persistente en Windows
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1
```
