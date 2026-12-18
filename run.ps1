# Windows task runner (replaces Makefile). Usage: .\run.ps1 <setup|run|train|eval|test|smoke|frontend|rag-fetch|rag-index>
param([Parameter(Position = 0)][string]$Task = "help")
$ErrorActionPreference = "Continue"     # native tools write warnings to stderr; rely on exit codes instead
if (-not $env:HF_HUB_OFFLINE -and (Test-Path (Join-Path $PSScriptRoot "data\processed\rag\index_meta.json"))) {
    $env:HF_HUB_OFFLINE = "1"           # models already cached → never hit the network during the demo
}
$Py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }
Set-Location $PSScriptRoot

switch ($Task) {
    "setup"     { & $Py -m pip install -r requirements.txt; & $Py -m backend.db }
    "run"       { & $Py -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8000 }
    "frontend"  { Push-Location frontend; npm install; npm run dev; Pop-Location }
    "train"     { & $Py -m backend.qc.train; & $Py -m backend.forecast.train }
    "eval"      { & $Py -W ignore -m eval.run_all @($args); exit $LASTEXITCODE }
    "test"      { & $Py -m pytest -q tests }
    "smoke"     {
        $fail = 0
        foreach ($m in "eval.smoke", "eval.smoke_analytics", "eval.smoke_forecast", "eval.smoke_rag") {
            & $Py -W ignore -m $m 2>$null; if ($LASTEXITCODE -ne 0) { $fail++ }
        }
        exit $fail
    }
    "rag-fetch" { & $Py -m backend.rag.fetch }
    "rag-index" { & $Py -m backend.rag.index }
    "weather-backfill" { & $Py -m backend.weather.jobs backfill @($args) }
    "weather-refresh"  { & $Py -m backend.weather.jobs refresh }
    "weather-analytics" { & $Py -m backend.weather.analytics }
    default     { Write-Host "tasks: setup run frontend train eval test smoke rag-fetch rag-index weather-backfill weather-refresh weather-analytics" }
}
exit $LASTEXITCODE
