@echo off
setlocal
cd /d "%~dp0"

rem Evita iniciar outra copia quando o Mini ja esta rodando neste computador.
powershell -NoProfile -Command "if (@((Get-CimInstance Win32_Process).Where({ $_.Name -eq 'python.exe' -and $_.CommandLine -like '*HermesAgent*render_bridge*mini_worker.py*' })).Count -gt 0) { exit 0 } else { exit 1 }" >nul 2>nul
if not errorlevel 1 (
  echo Hermes Mini ja esta em execucao neste computador.
  echo Pode fechar esta janela e usar o Workspace.
  pause
  exit /b 0
)

where uv >nul 2>nul
if errorlevel 1 (
  echo [ERRO] O uv nao foi encontrado no PATH.
  echo Instale o uv pelo instalador oficial do Hermes ou abra um terminal novo.
  pause
  exit /b 1
)

set "AGENT_DIR=%~dp0HermesAgent"
if not exist "%AGENT_DIR%\pyproject.toml" (
  echo [ERRO] A pasta HermesAgent esta incompleta.
  echo Consulte LEIA-ME.md para concluir a preparacao.
  pause
  exit /b 1
)

if not exist "%~dp0.env" (
  echo [ERRO] O arquivo .env nao foi encontrado.
  echo Ele deve conter HERMES_MINI_URL e HERMES_MINI_TOKEN.
  pause
  exit /b 1
)

if not exist "%AGENT_DIR%\.venv\Scripts\hermes.exe" (
  echo Preparando o Hermes Agent local. Na primeira vez pode demorar alguns minutos.
  uv sync --project "%AGENT_DIR%" --locked --no-dev
  if errorlevel 1 (
    echo [ERRO] A preparacao do Hermes falhou. Leia o erro acima e tente novamente.
    pause
    exit /b 1
  )
)

echo Iniciando Hermes Mini. Mantenha esta janela aberta durante o uso.
uv run --project "%AGENT_DIR%" --no-sync python "%AGENT_DIR%\render_bridge\mini_worker.py"
if errorlevel 1 (
  echo [ERRO] Hermes Mini encerrou. O log local do Gateway fica em data\logs\gateway.log.
  pause
)
endlocal
