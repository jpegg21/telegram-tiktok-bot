$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvDir = Join-Path $PSScriptRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"

$venvHealthy = $false
if (Test-Path -LiteralPath $venvPython) {
    try {
        & $venvPython -c "import sys" *> $null
        if ($LASTEXITCODE -eq 0) {
            $venvHealthy = $true
        }
    } catch {
        $venvHealthy = $false
    }
}

if (-not $venvHealthy) {
    if (Test-Path -LiteralPath $venvDir) {
        Write-Host "Существующее окружение .venv сломано или указывает на отсутствующий Python. Пересоздаю..." -ForegroundColor Yellow
        Remove-Item -LiteralPath $venvDir -Recurse -Force
    }
    $baseCmd = $null
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $baseCmd = @("python")
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $baseCmd = @("py", "-3")
    }
    if (-not $baseCmd) {
        throw "Python не найден. Установите Python 3.11+ и попробуйте снова."
    }
    Write-Host "Создаю виртуальное окружение .venv..."
    if ($baseCmd.Count -eq 2) {
        & $baseCmd[0] $baseCmd[1] -m venv $venvDir
    } else {
        & $baseCmd[0] -m venv $venvDir
    }
    & $venvPython -m pip install --upgrade pip
    & $venvPython -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
} else {
    & $venvPython -c "import aiogram, yt_dlp, dotenv, curl_cffi" *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Устанавливаю недостающие зависимости..." -ForegroundColor Yellow
        & $venvPython -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
    }
}

$envFile = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path -LiteralPath $envFile)) {
    $envExample = Join-Path $PSScriptRoot ".env.example"
    if (Test-Path -LiteralPath $envExample) {
        Copy-Item -LiteralPath $envExample -Destination $envFile
        Write-Host "Создан файл .env из .env.example. Вставьте TELEGRAM_BOT_TOKEN в .env и запустите скрипт снова." -ForegroundColor Yellow
    } else {
        Write-Host "Не найден файл .env (и .env.example отсутствует)." -ForegroundColor Red
    }
    exit 1
}

& $venvPython (Join-Path $PSScriptRoot "bot.py")
