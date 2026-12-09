param([string]$Python = 'python', [string]$Output = "$PSScriptRoot\dist")
$ErrorActionPreference = 'Stop'
# Runs Python and fails only on a non-zero exit code. Windows PowerShell 5.1
# turns redirected native stderr (PyInstaller logs INFO there) into error
# records, which 'Stop' would treat as fatal; the local 'Continue' avoids that.
function Invoke-Python([string]$Failure) {
    $ErrorActionPreference = 'Continue'
    & $Python @args
    if ($LASTEXITCODE -ne 0) { throw $Failure }
}
New-Item -ItemType Directory -Force $Output | Out-Null
$Output = (Resolve-Path -LiteralPath $Output).Path
Invoke-Python 'Dependency license collection failed.' "$PSScriptRoot\tools\collect_licenses.py" "$Output\licenses"
# Both distributions include Python. Vendor flashing software and USB drivers
# remain external dependencies; never copy a workstation's vendor folder here.
$common = @('--noconfirm', '--windowed', '--collect-all', 'webview', '--hidden-import', 'webview.platforms.edgechromium',
    '--hidden-import', 'clr', '--exclude-module', 'tkinter', '--name', 'BraxRepairTool',
    '--icon', "$PSScriptRoot\brax_snwriter\assets\app-icon.ico",
    '--paths', $PSScriptRoot,
    '--add-data', "$PSScriptRoot\brax_snwriter\assets;brax_snwriter/assets",
    '--add-data', "$PSScriptRoot\brax_snwriter\app\web;brax_snwriter/app/web",
    '--add-data', "$PSScriptRoot\capabilities.json;.",
    '--add-data', "$Output\licenses;licenses")
Invoke-Python 'Executable build failed.' -m PyInstaller @common --onedir `
    --distpath $Output --workpath "$Output\build" --specpath $Output `
    "$PSScriptRoot\repair_app.py"
Invoke-Python 'Standalone executable build failed.' -m PyInstaller @common --onefile `
    --distpath "$Output\standalone" --workpath "$Output\build-onefile" --specpath "$Output\standalone" `
    "$PSScriptRoot\repair_app.py"
$release = Join-Path $Output 'release'
New-Item -ItemType Directory -Force $release | Out-Null
Copy-Item -LiteralPath "$Output\standalone\BraxRepairTool.exe" -Destination "$release\BraxDeviceToolkit-Windows.exe" -Force
foreach ($file in @('README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'WINDOWS-REPAIR-APP.md', 'NATIVE-FLASH.md')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination "$Output\BraxRepairTool" -Force
}
Compress-Archive -Path "$Output\BraxRepairTool" -DestinationPath "$release\BraxDeviceToolkit-Windows.zip" -Force
$lines = Get-ChildItem -LiteralPath $release -File | Where-Object { $_.Extension -in @('.exe', '.zip') } | Sort-Object Name | ForEach-Object {
    '{0}  {1}' -f (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant(), $_.Name
}
[IO.File]::WriteAllLines("$release\SHA256SUMS.txt", [string[]]$lines, [Text.UTF8Encoding]::new($false))
