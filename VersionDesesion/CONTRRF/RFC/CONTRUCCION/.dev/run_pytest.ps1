
$ErrorActionPreference = "Stop"

$devDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$py = Join-Path $devDir "venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    $py = Join-Path $devDir ".python\python.exe"
}

if (-not (Test-Path $py)) {
    throw "Python interpreter not found in .dev\venv or .dev\.python."
}

$gestor = Join-Path $devDir "gestor_entorno.py"
$pytestConfig = Join-Path $devDir "pytest.ini"
$cacheDir = Join-Path $devDir ".pytest_cache"

if (-not (Test-Path $gestor)) {
    throw "gestor_entorno.py not found: $gestor"
}

if (-not (Test-Path $pytestConfig)) {
    throw "pytest.ini not found: $pytestConfig"
}

# Keep pytest cache inside .dev.
# Do not disable the default cacheprovider plugin.

$env:PYTEST_ADDOPTS = "-o cache_dir=$cacheDir -c $pytestConfig"

& $py $gestor pytest @args

$exitCode = $LASTEXITCODE

exit $exitCode
