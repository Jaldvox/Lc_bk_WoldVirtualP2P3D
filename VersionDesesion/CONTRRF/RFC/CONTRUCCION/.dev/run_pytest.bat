
@echo off
setlocal

cd /d "%~dp0"

set "PY=%~dp0venv\Scripts\python.exe"

if not exist "%PY%" (
    set "PY=%~dp0.python\python.exe"
)

if not exist "%PY%" (
    echo ERROR: Python interpreter not found.
    echo Checked:
    echo   %~dp0venv\Scripts\python.exe
    echo   %~dp0.python\python.exe
    exit /b 1
)

REM Keep pytest cache inside the .dev directory.
REM Preserve pytest's default cacheprovider plugin.

set "PYTEST_ADDOPTS=-o cache_dir=%~dp0.pytest_cache -c %~dp0pytest.ini"

"%PY%" gestor_entorno.py pytest %*

exit /b %ERRORLEVEL%
