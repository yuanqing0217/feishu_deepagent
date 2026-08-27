# Windows screenshot agent launcher: venv + deps + run
param(
    [string]$BaseUrl = "",
    [string]$Token = ""
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$Python = $null
$PyArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    try {
        & py -3 --version | Out-Null
        if ($LASTEXITCODE -eq 0) {
            $Python = "py"
            $PyArgs = @("-3")
        }
    } catch {}
}
if (-not $Python -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $Python = "python"
}
if (-not $Python) {
    Write-Host "ERROR: Python 3 not found. Install from https://www.python.org/downloads/"
    exit 1
}

Write-Host ">>> Python: $Python $($PyArgs -join ' ')"
Write-Host ">>> Workdir: $PSScriptRoot"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host ">>> Creating venv .venv ..."
    & $Python @PyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$VenvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

Write-Host ">>> Installing dependencies ..."
& $VenvPy -m pip install -q --upgrade pip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $VenvPy -m pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not (Test-Path ".env")) {
    if (Test-Path ".env.example") {
        Copy-Item ".env.example" ".env"
        Write-Host ">>> Created .env from .env.example - edit BOT_BASE_URL and WIN_AGENT_TOKEN"
    } else {
        Write-Host "ERROR: missing .env"
        exit 1
    }
}

$extra = @()
if ($BaseUrl) { $extra += @("--base-url", $BaseUrl) }
if ($Token) { $extra += @("--token", $Token) }

Write-Host ">>> Starting windows_agent ..."
Write-Host ">>> Tip: edit .env for BOT_BASE_URL / WIN_AGENT_TOKEN; Ctrl+C to stop"
Write-Host ""

# Avoid UTF-8 BOM on .env when users save with Notepad
if (Test-Path ".env") {
    $raw = [System.IO.File]::ReadAllBytes((Resolve-Path ".env"))
    if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) {
        $text = [System.IO.File]::ReadAllText((Resolve-Path ".env"), [System.Text.UTF8Encoding]::new($true))
        [System.IO.File]::WriteAllText((Join-Path $PSScriptRoot ".env"), $text, [System.Text.UTF8Encoding]::new($false))
    }
}

$env:PYTHONUNBUFFERED = "1"
& $VenvPy -u agent.py @extra
exit $LASTEXITCODE
