[CmdletBinding()]
param(
    [string]$WorkPath = (Join-Path $env:TEMP "ApocalypterSaveEditor-build")
)

$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    & py -3.12 -c "import PyInstaller"
    if ($LASTEXITCODE -ne 0) {
        throw 'Python 3.12 and PyInstaller are required. Install requirements-build.txt and retry.'
    }
    & py -3.12 -m PyInstaller --noconfirm --workpath $WorkPath --distpath (Join-Path $PSScriptRoot 'dist') ApocalypterSaveEditor.spec
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    $folder = Join-Path $PSScriptRoot 'dist\ApocalypterSaveEditor'
    $exe = Join-Path $folder 'ApocalypterSaveEditor.exe'
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Executable not found: $exe" }
    $zip = Join-Path $PSScriptRoot 'dist\ApocalypterSaveEditor.zip'
    Compress-Archive -Path $folder -DestinationPath $zip -Force
    Write-Host "Built $exe"
    Write-Host "Packaged $zip"
}
finally {
    Pop-Location
}
