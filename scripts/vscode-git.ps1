param(
    [Parameter(Mandatory=$true)]
    [ValidateSet("push", "release", "workflow")]
    [string]$Action,
    [string]$Message = "chore: atualizacao do projeto",
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"

switch ($Action) {
    "push" {
        Write-Host "==> Preparando arquivos e enviando para o GitHub..." -ForegroundColor Cyan
        git add -A
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }

        $status = git status --porcelain
        if ($status) {
            git -c gc.auto=0 -c maintenance.auto=false commit -m $Message
            if ($LASTEXITCODE -ne 0) {
                exit $LASTEXITCODE
            }
        } else {
            Write-Host "Nenhuma alteracao pendente para commit; verificando commits locais para envio." -ForegroundColor Yellow
        }

        git -c gc.auto=0 -c maintenance.auto=false push
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }

        Write-Host "Concluido! Alteracoes enviadas para o Git." -ForegroundColor Green
    }

    "release" {
        if ($Version -notmatch '^\d+\.\d+\.\d+$') {
            Write-Host "ERRO: Informe a versao no formato X.Y.Z (ex: 1.2.0)" -ForegroundColor Red
            exit 1
        }

        Write-Host "==> Atualizando arquivos para a versao $Version..." -ForegroundColor Cyan
        if (Test-Path "desktop\installer.iss") {
            (Get-Content "desktop\installer.iss") -replace '#define AppVersion "[^"]+"', "#define AppVersion `"$Version`"" | Set-Content "desktop\installer.iss"
        }
        if (Test-Path "desktop\djcrate\__init__.py") {
            (Get-Content "desktop\djcrate\__init__.py") -replace '__version__\s*=\s*"[^"]+"', "__version__ = `"$Version`"" | Set-Content "desktop\djcrate\__init__.py"
        }

        git add -A
        git commit -m "chore(release): versao v$Version" --allow-empty
        git push

        git tag -f -a "v$Version" -m "Release v$Version"
        git push origin "v$Version" --force

        Write-Host "Release v$Version criada! O build do instalador ja foi iniciado no GitHub Actions." -ForegroundColor Green
    }

    "workflow" {
        if (Get-Command gh -ErrorAction SilentlyContinue) {
            Write-Host "==> Disparando Build Windows installer via GitHub CLI..." -ForegroundColor Cyan
            gh workflow run build-windows.yml
            Write-Host "Workflow iniciado com sucesso!" -ForegroundColor Green
        } else {
            Write-Host "GitHub CLI (gh) nao instalado. Abrindo pagina do Actions no navegador..." -ForegroundColor Yellow
            $remoteUrl = (git remote get-url origin) -replace '\.git$', ''
            Start-Process "$remoteUrl/actions/workflows/build-windows.yml"
        }
    }
}
