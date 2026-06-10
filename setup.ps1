# setup.ps1 - create the local virtualenv and install everything the scraper needs.
#
#   .\setup.ps1
#
# Re-runnable: reuses an existing .venv and just (re)installs the dependencies and
# the Chromium build Playwright drives. Override the interpreter with:
#
#   $env:PYTHON = "C:\Path\To\python.exe"; .\setup.ps1

[CmdletBinding()]
param(
    [string]$Python = $env:PYTHON
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

Set-Location -LiteralPath $PSScriptRoot

$Venv = ".venv"
$VenvPython = Join-Path -Path $Venv -ChildPath "Scripts\python.exe"

function Resolve-PythonCommand {
    param(
        [string]$RequestedPython
    )

    if (-not [string]::IsNullOrWhiteSpace($RequestedPython)) {
        $RequestedPython = $RequestedPython.Trim('"')
        if (Get-Command -Name $RequestedPython -ErrorAction SilentlyContinue) {
            return @{
                FilePath = $RequestedPython
                Arguments = @()
            }
        }

        throw "error: '$RequestedPython' not found. Install Python 3.10+ (or set `$env:PYTHON to python.exe)."
    }

    if (Get-Command -Name "python" -ErrorAction SilentlyContinue) {
        return @{
            FilePath = "python"
            Arguments = @()
        }
    }

    if (Get-Command -Name "py" -ErrorAction SilentlyContinue) {
        return @{
            FilePath = "py"
            Arguments = @("-3")
        }
    }

    throw "error: Python not found. Install Python 3.10+ (or set `$env:PYTHON to python.exe)."
}

function Invoke-CheckedNative {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,

        [string[]]$Arguments = @(),

        [Parameter(Mandatory = $true)]
        [string]$Description
    )

    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed with exit code $LASTEXITCODE."
    }
}

$PythonCommand = Resolve-PythonCommand -RequestedPython $Python
$PythonFile = [string]$PythonCommand["FilePath"]
$PythonArgs = @($PythonCommand["Arguments"])

$PythonVersion = & $PythonFile @PythonArgs --version 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "error: '$PythonFile' failed to report its version."
}

$PythonLocation = & $PythonFile @PythonArgs -c "import sys; print(sys.executable)" 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "error: '$PythonFile' failed to report its executable path."
}

Write-Host "==> Using $PythonVersion at $PythonLocation"

if (-not (Test-Path -LiteralPath $Venv -PathType Container)) {
    Write-Host "==> Creating virtualenv in $Venv"
    Invoke-CheckedNative `
        -FilePath $PythonFile `
        -Arguments ($PythonArgs + @("-m", "venv", $Venv)) `
        -Description "virtualenv creation"
}
else {
    Write-Host "==> Reusing existing virtualenv in $Venv"
}

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    throw "error: expected virtualenv Python at '$VenvPython', but it was not found."
}

Write-Host "==> Upgrading pip"
Invoke-CheckedNative `
    -FilePath $VenvPython `
    -Arguments @("-m", "pip", "install", "--quiet", "--upgrade", "pip") `
    -Description "pip upgrade"

Write-Host "==> Installing Python dependencies (requirements.txt)"
& $VenvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "==> pip failed; retrying with trusted hosts (TLS-intercepting network?)"
    Invoke-CheckedNative `
        -FilePath $VenvPython `
        -Arguments @(
            "-m", "pip", "install",
            "--trusted-host", "pypi.org",
            "--trusted-host", "files.pythonhosted.org",
            "-r", "requirements.txt"
        ) `
        -Description "dependency installation"
}

Write-Host "==> Installing the Playwright Chromium browser"
Invoke-CheckedNative `
    -FilePath $VenvPython `
    -Arguments @("-m", "playwright", "install", "chromium") `
    -Description "Playwright Chromium installation"

Write-Host ""
Write-Host "Done. Next:"
Write-Host "  .\.venv\Scripts\Activate.ps1        # then: python -m wla serve"
Write-Host "or run without activating:"
Write-Host "  .\.venv\Scripts\python.exe -m wla login"
Write-Host "  .\.venv\Scripts\python.exe -m wla serve"
Write-Host "  .\.venv\Scripts\python.exe -m wla extract --seed `"https://launch.westlawasia.com/search?tocguid=I...`""
