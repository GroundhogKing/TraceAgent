@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto fail
)
".venv\Scripts\python.exe" -c "import yaml, PySide6.QtWidgets, httpx, dotenv, mcp, jsonschema, onnxruntime, tokenizers, numpy, agent_studio.strategies" 2>nul || (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
)
".venv\Scripts\python.exe" main.py || goto fail
exit /b 0
:fail
pause
exit /b 1
