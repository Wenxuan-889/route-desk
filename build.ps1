$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (Get-Process -Name RouteDesk -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq (Join-Path $PSScriptRoot 'dist\RouteDesk\RouteDesk.exe') }) {
    throw '请先从托盘退出 RouteDesk，再重新构建。'
}
if (!(Test-Path .venv\Scripts\python.exe)) { python -m venv .venv }
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE) { throw "Dependency installation failed" }
& $py -m unittest discover -v
if ($LASTEXITCODE) { throw "Tests failed" }
& $py -m PyInstaller --clean --noconfirm --distpath dist RouteDesk.spec
if ($LASTEXITCODE) { throw "Build failed" }
Copy-Item -LiteralPath '.\使用说明.md' -Destination '.\dist\RouteDesk'
Copy-Item -LiteralPath '.\notices' -Destination '.\dist\RouteDesk' -Recurse
$ws = New-Object -ComObject WScript.Shell
$lnk=$ws.CreateShortcut((Join-Path $PSScriptRoot '启动网络分流管理器.lnk'))
$lnk.TargetPath=Join-Path $PSScriptRoot 'dist\RouteDesk\RouteDesk.exe'
$lnk.WorkingDirectory=Join-Path $PSScriptRoot 'dist\RouteDesk'
$lnk.Save()



