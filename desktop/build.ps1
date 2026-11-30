<#
.SYNOPSIS
  Gera o DJ Crate Manager para Windows: front-end + ferramentas + executável + instalador.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\build.ps1

.NOTES
  Requisitos na máquina de build: Python 3.11 ou 3.12 (64 bits, com tcl/tk), Node.js LTS e
  (opcional, para o instalador) Inno Setup 6.3+.   winget install JRSoftware.InnoSetup
#>
[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$FrontendDir = "",
    [ValidateSet("lgpl", "gpl")][string]$FfmpegVariant = "lgpl",
    [switch]$SkipFrontend,
    [switch]$SkipInstaller,
    [switch]$RefreshTools
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = $PSScriptRoot
Set-Location $Root

function Step($message) { Write-Host ""; Write-Host "==> $message" -ForegroundColor Cyan }
function Fail($message) { Write-Host "ERRO: $message" -ForegroundColor Red; exit 1 }
function Run($exe, $argList) {
    & $exe @argList
    if ($LASTEXITCODE -ne 0) { Fail "Falhou: $exe $($argList -join ' ')" }
}
function Download($url, $dest) {
    if ((Test-Path $dest) -and -not $RefreshTools) { Write-Host "  (em cache) $dest"; return }
    Write-Host "  baixando $url"
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
}

# --- versão ---
$versionLine = Select-String -Path "djcrate\__init__.py" -Pattern '__version__ = "(.+)"'
$Version = $versionLine.Matches[0].Groups[1].Value
Write-Host "DJ Crate Manager $Version" -ForegroundColor Green

# --- 1. ambiente Python ---
Step "Preparando o ambiente Python (.venv-build)"
if (-not (Get-Command $Python -ErrorAction SilentlyContinue)) {
    Fail "Python não encontrado. Instale o Python 3.12 (python.org) marcando 'Add python.exe to PATH'."
}
$Venv = Join-Path $Root ".venv-build"
$Py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $Py)) { Run $Python @("-m", "venv", $Venv) }
Run $Py @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
Run $Py @("-m", "pip", "install", "-r", "requirements.txt", "-r", "requirements-build.txt", "--quiet")
Run $Py @("-c", "import tkinter")   # o seletor de pastas depende do tcl/tk do Python

# --- 2. front-end ---
if (-not $SkipFrontend) {
    Step "Compilando o front-end (React)"
    if ($FrontendDir -eq "") { $FrontendDir = Join-Path (Split-Path $Root -Parent) "frontend" }
    if (-not (Test-Path (Join-Path $FrontendDir "package.json"))) {
        Fail "Front-end não encontrado em '$FrontendDir'. Use -FrontendDir <caminho da pasta frontend>."
    }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { Fail "Node.js/npm não encontrado. Instale o Node.js LTS." }
    Push-Location $FrontendDir
    try {
        if (-not (Test-Path "node_modules")) { Run "npm" @("install") }
        Run "npm" @("run", "build")
    } finally { Pop-Location }

    $Web = Join-Path $Root "djcrate\web"
    if (Test-Path $Web) { Remove-Item $Web -Recurse -Force }
    New-Item -ItemType Directory -Path $Web | Out-Null
    Copy-Item (Join-Path $FrontendDir "dist\*") $Web -Recurse
}
if (-not (Test-Path (Join-Path $Root "djcrate\web\index.html"))) {
    Fail "djcrate\web\index.html não existe. Rode sem -SkipFrontend."
}

# --- 3. ferramentas embutidas ---
Step "Baixando yt-dlp, ffmpeg e Deno"
$Cache = Join-Path $Root ".cache"
$Bin = Join-Path $Root "bin"
New-Item -ItemType Directory -Force -Path $Cache, $Bin | Out-Null

Download "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe" (Join-Path $Cache "yt-dlp.exe")
Copy-Item (Join-Path $Cache "yt-dlp.exe") (Join-Path $Bin "yt-dlp.exe") -Force

$ffZip = Join-Path $Cache "ffmpeg-$FfmpegVariant.zip"
Download "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-$FfmpegVariant.zip" $ffZip
$ffDir = Join-Path $Cache "ffmpeg-$FfmpegVariant"
if ((Test-Path $ffDir) -and $RefreshTools) { Remove-Item $ffDir -Recurse -Force }
if (-not (Test-Path $ffDir)) { Expand-Archive -Path $ffZip -DestinationPath $ffDir -Force }
foreach ($name in @("ffmpeg.exe", "ffprobe.exe")) {
    $found = Get-ChildItem -Path $ffDir -Recurse -Filter $name | Select-Object -First 1
    if (-not $found) { Fail "$name não encontrado dentro do zip do ffmpeg." }
    Copy-Item $found.FullName (Join-Path $Bin $name) -Force
}

$denoZip = Join-Path $Cache "deno.zip"
Download "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" $denoZip
$denoDir = Join-Path $Cache "deno"
if ((Test-Path $denoDir) -and $RefreshTools) { Remove-Item $denoDir -Recurse -Force }
if (-not (Test-Path $denoDir)) { Expand-Archive -Path $denoZip -DestinationPath $denoDir -Force }
Copy-Item (Join-Path $denoDir "deno.exe") (Join-Path $Bin "deno.exe") -Force

# --- 4. ícone e executável ---
Step "Gerando o ícone"
Run $Py @("tools\make_icon.py")

Step "Gerando o executável (PyInstaller)"
Run $Py @("-m", "PyInstaller", "djcrate.spec", "--noconfirm", "--clean")
$Exe = Join-Path $Root "dist\DJCrateManager\DJCrateManager.exe"
if (-not (Test-Path $Exe)) { Fail "O executável não foi gerado." }

# --- 5. autoteste do pacote ---
Step "Autoteste do pacote (ferramentas embutidas, conversão para MP3, banco de dados)"
$SelfData = Join-Path $Root ".selftest-data"
if (Test-Path $SelfData) { Remove-Item $SelfData -Recurse -Force }
$env:DJCRATE_DATA_DIR = $SelfData
$proc = Start-Process -FilePath $Exe -ArgumentList "--selftest" -Wait -PassThru
Remove-Item Env:\DJCRATE_DATA_DIR -ErrorAction SilentlyContinue
$report = Join-Path $SelfData "logs\selftest.json"
if (Test-Path $report) {
    $result = Get-Content $report -Raw | ConvertFrom-Json
    foreach ($item in $result.checks.PSObject.Properties) {
        $mark = if ($item.Value.ok) { "OK   " } else { "FALHA" }
        $color = if ($item.Value.ok) { "Green" } else { "Red" }
        Write-Host ("  {0} {1}" -f $mark, $item.Name) -ForegroundColor $color
    }
}
if ($proc.ExitCode -ne 0) { Fail "O autoteste falhou. Veja $report" }

# --- 6. instalador ---
if (-not $SkipInstaller) {
    Step "Gerando o instalador (Inno Setup)"
    $iscc = $null
    $cmd = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
    foreach ($candidate in @(
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"))) {
        if (-not $iscc -and (Test-Path $candidate)) { $iscc = $candidate }
    }
    if ($iscc) {
        Run $iscc @("/DAppVersion=$Version", "installer.iss")
        Write-Host ""
        Write-Host "Instalador: output\DJCrateManager-Setup-$Version.exe" -ForegroundColor Green
    } else {
        Write-Host "Inno Setup não encontrado: o instalador não foi gerado." -ForegroundColor Yellow
        Write-Host "Instale com:  winget install JRSoftware.InnoSetup   e rode o build de novo."
    }
}

Write-Host ""
Write-Host "Pronto. Executável (sem instalar): dist\DJCrateManager\DJCrateManager.exe" -ForegroundColor Green
