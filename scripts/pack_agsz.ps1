# Pack agsz/tool_server into a deploy zip.
#
# Usage (run from repo root):
#   powershell -ExecutionPolicy Bypass -File scripts\pack_agsz.ps1
#
# Output: dist\agsz_deploy_<timestamp>.zip
#
# Source layout (in repo):
#   sz_tools/agsz/
#     ├── deploy/
#     │   ├── docker-compose.yml
#     │   ├── .env.example
#     │   └── DEPLOY.md
#     ├── sync/          (agsz-sync: FTP -> local disk, stdlib-only, runs outside Docker)
#     └── tool_server/
#
# Zip layout (server-side):
#   agsz_deploy/
#     ├── docker-compose.yml
#     ├── .env.example
#     ├── DEPLOY.md
#     ├── sync/
#     └── tool_server/
#
# Excluded: __pycache__, .venv, .env*, etc.

[CmdletBinding()]
param(
    [string] $OutputDir = "dist"
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $RepoRoot

$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$Stage = Join-Path $RepoRoot "$OutputDir\agsz_deploy_staging_$Timestamp"
$ZipPath = Join-Path $RepoRoot "$OutputDir\agsz_deploy_$Timestamp.zip"

if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force -Path $Stage | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path $ZipPath) | Out-Null

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Write-Host "==> Staging at $Stage" -ForegroundColor Cyan

function Copy-WithExcludes {
    param(
        [string] $Source,
        [string] $Dest,
        [string[]] $Excludes
    )
    if (-not (Test-Path $Source)) { return }
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    Get-ChildItem -Path $Source -Recurse -Force | ForEach-Object {
        $relPath = $_.FullName.Substring($Source.Length).TrimStart('\','/')
        $skip = $false
        foreach ($pat in $Excludes) {
            if ($relPath -like $pat -or $_.Name -like $pat) {
                $skip = $true
                break
            }
        }
        if ($skip) { return }
        $target = Join-Path $Dest $relPath
        if ($_.PSIsContainer) {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
        } else {
            $parent = Split-Path $target
            if (-not (Test-Path $parent)) {
                New-Item -ItemType Directory -Force -Path $parent | Out-Null
            }
            Copy-Item -LiteralPath $_.FullName -Destination $target -Force
        }
    }
}

$commonExcludes = @(
    "__pycache__", "*.pyc", "*.pyo", "*.pyd",
    ".venv", "venv", ".pytest_cache",
    ".env", ".env.local", "*.log"
)

Write-Host "==> Copy agsz/tool_server -> tool_server" -ForegroundColor Green
Copy-WithExcludes -Source (Join-Path $RepoRoot "sz_tools\agsz\tool_server") `
                  -Dest   (Join-Path $Stage    "tool_server") `
                  -Excludes $commonExcludes

Write-Host "==> Copy agsz/sync -> sync" -ForegroundColor Green
Copy-WithExcludes -Source (Join-Path $RepoRoot "sz_tools\agsz\sync") `
                  -Dest   (Join-Path $Stage    "sync") `
                  -Excludes $commonExcludes

Write-Host "==> Copy deploy files" -ForegroundColor Green
$deployFiles = @{
    "sz_tools\agsz\deploy\docker-compose.yml" = "docker-compose.yml"
    "sz_tools\agsz\deploy\.env.example"       = ".env.example"
    "sz_tools\agsz\deploy\DEPLOY.md"          = "DEPLOY.md"
}
foreach ($srcRel in $deployFiles.Keys) {
    $src = Join-Path $RepoRoot $srcRel
    $dstName = $deployFiles[$srcRel]
    if (Test-Path $src) {
        Copy-Item -LiteralPath $src -Destination (Join-Path $Stage $dstName) -Force
    } else {
        Write-Warning "missing: $srcRel (skipped)"
    }
}

# zip 内的 docker-compose.yml 里 context 是 `..`，但部署目录里没有上层
# （解压出来就是 agsz_deploy/ 这一层），所以要把 context 改成 `.`。
Write-Host "==> Patch staged docker-compose for flat deploy layout" -ForegroundColor Green
$composeStaged = Join-Path $Stage "docker-compose.yml"
(Get-Content -LiteralPath $composeStaged -Raw) `
    -replace 'context:\s*\.\.', 'context: .' `
    | Set-Content -LiteralPath $composeStaged -Encoding UTF8

# Rename staging top dir to agsz_deploy so the zip extracts to that name
$Final = Join-Path (Split-Path $Stage) "agsz_deploy"
if (Test-Path $Final) { Remove-Item -Recurse -Force $Final }
Rename-Item -LiteralPath $Stage -NewName "agsz_deploy"

Write-Host "==> Compress to $ZipPath" -ForegroundColor Cyan
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $Final -DestinationPath $ZipPath -CompressionLevel Optimal

Remove-Item -Recurse -Force $Final

$sizeMB = "{0:N2}" -f ((Get-Item $ZipPath).Length / 1MB)
Write-Host ""
Write-Host "==> DONE" -ForegroundColor Yellow
Write-Host "    zip:  $ZipPath"
Write-Host "    size: $sizeMB MB"
Write-Host ""
Write-Host "Upload the zip to the server and follow DEPLOY.md." -ForegroundColor Yellow
