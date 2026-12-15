<#
Starts the backend with the local model and graph database:
Ollama + Neo4j + CrewAI/DeepEval, all on 127.0.0.1.

Expects the portable tools under -Tools (see backend/docs/knowledge.md).
MongoDB must already be running, and backend/.env must be set up.
Settings are passed as environment variables; no file is edited.
#>
param(
    [string]$Tools = "$env:USERPROFILE\agentic-tools",
    [int]$Port = 8000
)
$ErrorActionPreference = 'Stop'
$backend = Join-Path (Split-Path $PSScriptRoot) 'backend'
$python = "$Tools\venv313\Scripts\python.exe"
$jre = (Get-ChildItem "$Tools\jre" -Directory | Select-Object -First 1).FullName
$neo4j = (Get-ChildItem "$Tools\neo4j" -Directory | Select-Object -First 1).FullName

function Test-Listening([int]$Number) {
    [bool](Get-NetTCPConnection -State Listen -LocalPort $Number -ErrorAction SilentlyContinue)
}

if (Test-Listening $Port) { throw "Port $Port is already in use. Stop the other backend first." }

if (-not (Test-Listening 11434)) {
    $env:OLLAMA_MODELS = "$Tools\models"
    $env:OLLAMA_HOST = '127.0.0.1:11434'
    $env:OLLAMA_NO_CLOUD = '1'
    $env:OLLAMA_CONTEXT_LENGTH = '4096'
    $env:OLLAMA_MAX_LOADED_MODELS = '1'
    Start-Process "$Tools\ollama\ollama.exe" -ArgumentList 'serve' -WindowStyle Minimized
}
if (-not (Test-Listening 7687)) {
    $env:JAVA_HOME = $jre
    Start-Process "$neo4j\bin\neo4j.bat" -ArgumentList 'console' -WindowStyle Minimized
}
foreach ($wait in 11434, 7687) {
    $tries = 0
    while (-not (Test-Listening $wait)) {
        if (++$tries -gt 90) { throw "Nothing is listening on port $wait." }
        Start-Sleep -Seconds 1
    }
}

$env:LLM_PROVIDER = 'ollama'
$env:GRAPH_BACKEND = 'neo4j'
$env:CREW_ENABLED = 'true'
$env:NEO4J_PASSWORD = (Get-Content "$Tools\neo4j-password.txt" -Raw).Trim()
Set-Location $backend
& $python -m uvicorn app.main:app --port $Port
