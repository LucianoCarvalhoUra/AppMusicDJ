# test-local.ps1

<#
.SYNOPSIS
  Monta um ambiente isolado em desktop\.test-env e inicia o AppMusicDJ para testes locais.
.EXAMPLE
  .\test-local.ps1                  # Compila o front-end (se houver), copia tudo e abre o app
  .\test-local.ps1 -SkipFrontend    # Pula o npm build (instantÃ¢neo quando vocÃª sÃ³ mexeu no Python)
  .\test-local.ps1 -UseRealData     # Usa sua pasta real de mÃºsicas/banco em vez da pasta de teste
#>
[CmdletBinding()]
param(
    [switch]$SkipFrontend,
    [switch]$UseRealData
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$DesktopDir  = $PSScriptRoot
$ProjectRoot = Split-Path $DesktopDir -Parent
$FrontendDir = Join-Path $ProjectRoot "frontend"
$TestRoot    = Join-Path $DesktopDir ".test-env"
$AppDir      = Join-Path $TestRoot "app"
$DataDir     = Join-Path $TestRoot "data"
$CacheDir    = Join-Path $DesktopDir ".cache"
$BinDir      = Join-Path $AppDir "bin"

# 1. Encerra somente uma instância anterior iniciada nesta pasta de teste
Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object {
        $_.CommandLine -and
        $_.CommandLine.IndexOf($AppDir, [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
        $_.CommandLine.IndexOf("run.py", [StringComparison]::OrdinalIgnoreCase) -ge 0
    } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 400

# 2. Localiza o Python do ambiente virtual (.venv)
$Py = @(
    (Join-Path $ProjectRoot ".venv\Scripts\python.exe"),
    (Join-Path $DesktopDir ".venv\Scripts\python.exe")
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $Py) {
    Write-Host "ERRO: Ambiente virtual .venv nÃ£o encontrado." -ForegroundColor Red
    exit 1
}

# 3. Prepara a pasta isolada de execuÃ§Ã£o (.test-env\app)
Write-Host "==> Montando pasta de teste em desktop\.test-env..." -ForegroundColor Cyan
if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $AppDir, $BinDir, $DataDir | Out-Null

Copy-Item (Join-Path $DesktopDir "run.py") $AppDir -Force
Copy-Item (Join-Path $DesktopDir "djcrate") (Join-Path $AppDir "djcrate") -Recurse -Force
Get-ChildItem -Path $AppDir -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

# 4. Compila e copia o front-end (React)
$DistDir = Join-Path $FrontendDir "dist"
if (-not $SkipFrontend -or -not (Test-Path (Join-Path $DistDir "index.html"))) {
    Write-Host "==> Compilando front-end (React)..." -ForegroundColor Cyan
    Push-Location $FrontendDir
    try {
        if (-not (Test-Path "node_modules")) { npm install }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Falha ao compilar o front-end." }
    } finally {
        Pop-Location
    }
}

$WebDest = Join-Path $AppDir "djcrate\web"
if (Test-Path $WebDest) { Remove-Item $WebDest -Recurse -Force }
New-Item -ItemType Directory -Force -Path $WebDest | Out-Null
Copy-Item (Join-Path $DistDir "*") $WebDest -Recurse -Force

# 5. Garante yt-dlp, ffmpeg, ffprobe e deno (usa cache para baixar apenas uma vez)
Write-Host "==> Preparando ferramentas (yt-dlp, ffmpeg, ffprobe, deno)..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null

$ytCache = Join-Path $CacheDir "yt-dlp.exe"
if (-not (Test-Path $ytCache)) {
    Write-Host "  Baixando yt-dlp.exe..."
    Invoke-WebRequest "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe" -OutFile $ytCache -UseBasicParsing
}
Copy-Item $ytCache (Join-Path $BinDir "yt-dlp.exe") -Force

$denoExeCache = Join-Path $CacheDir "deno\deno.exe"
if (-not (Test-Path $denoExeCache)) {
    Write-Host "  Baixando deno.exe..."
    $denoZip = Join-Path $CacheDir "deno.zip"
    Invoke-WebRequest "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" -OutFile $denoZip -UseBasicParsing
    Expand-Archive $denoZip -DestinationPath (Join-Path $CacheDir "deno") -Force
}
Copy-Item $denoExeCache (Join-Path $BinDir "deno.exe") -Force

$ffCacheDir = Join-Path $CacheDir "ffmpeg-lgpl"
$ffmpegFound = Get-ChildItem -Path $ffCacheDir -Recurse -Filter "ffmpeg.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $ffmpegFound) {
    Write-Host "  Baixando ffmpeg e ffprobe..."
    $ffZip = Join-Path $CacheDir "ffmpeg-lgpl.zip"
    Invoke-WebRequest "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-lgpl.zip" -OutFile $ffZip -UseBasicParsing
    Expand-Archive $ffZip -DestinationPath $ffCacheDir -Force
}
foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
    $binFile = Get-ChildItem -Path $ffCacheDir -Recurse -Filter $tool | Select-Object -First 1
    Copy-Item $binFile.FullName (Join-Path $BinDir $tool) -Force
}

# 6. Inicia o aplicativo a partir da pasta de teste
if (-not $UseRealData) {
    $env:DJCRATE_DATA_DIR = $DataDir
    Write-Host "==> Dados e downloads de teste isolados em: $DataDir" -ForegroundColor Yellow
} else {
    Remove-Item Env:\DJCRATE_DATA_DIR -ErrorAction SilentlyContinue
    Write-Host "==> Usando biblioteca e pastas reais do usuÃ¡rio." -ForegroundColor Yellow
}

Write-Host "==> Iniciando AppMusicDJ em http://appmusicdj.localhost:8765 (Ctrl+C ou Bandeja > Sair para encerrar)..." -ForegroundColor Green
Set-Location $AppDir
& $Py (Join-Path $AppDir "run.py")