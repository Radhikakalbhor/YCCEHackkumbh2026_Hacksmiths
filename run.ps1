# Windows task runner (replaces Makefile). Usage: .\run.ps1 <setup|run|train|eval|test|smoke|frontend|rag-fetch|rag-index>
param([Parameter(Position = 0)][string]$Task = "help")
$ErrorActionPreference = "Stop"
$Py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }
Set-Location $PSScriptRoot

switch ($Task) {
    "setup"     { & $Py -m pip install -r requirements.txt; & $Py -m backend.db }
    "run"       { & $Py -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8000 }
    "frontend"  { Push-Location frontend; npm install; npm run dev; Pop-Location }
    "train"     { & $Py -m backend.qc.train; & $Py -m backend.forecast.train }
    "eval"      { & $Py -m eval.eval_qc; & $Py -m eval.eval_forecast }
    "test"      { & $Py -m pytest -q tests }
    "smoke"     { & $Py -m eval.smoke; & $Py -m eval.smoke_analytics; & $Py -m eval.smoke_forecast; & $Py -m eval.smoke_rag }
    "rag-fetch" { & $Py -m backend.rag.fetch }
    "rag-index" { & $Py -m backend.rag.index }
    default     { Write-Host "tasks: setup run frontend train eval test smoke rag-fetch rag-index" }
}
exit $LASTEXITCODE
