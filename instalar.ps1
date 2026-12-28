# Instala el plugin en GOG Galaxy. Sirve desde el ZIP descargado y desde el repositorio.
$ErrorActionPreference = 'Stop'
$source = @(Join-Path $PSScriptRoot 'src') + @(Get-ChildItem -LiteralPath $PSScriptRoot -Directory | ForEach-Object { $_.FullName }) |
    Where-Object { Test-Path -LiteralPath (Join-Path $_ 'manifest.json') } | Select-Object -First 1
if (-not $source) { throw 'Falta la carpeta del plugin. Extrae todo el ZIP y vuelve a ejecutarlo.' }
if (Get-Process GalaxyClient -ErrorAction SilentlyContinue) { throw 'Cierra GOG Galaxy (tambien en la bandeja) y vuelve a ejecutarlo.' }
$plugins = Join-Path $env:LOCALAPPDATA 'GOG.com\Galaxy\plugins\installed'
if (-not (Test-Path -LiteralPath $plugins)) { throw "No se encuentra $plugins. Abre GOG Galaxy una vez antes de instalar el plugin." }
$manifest = Get-Content -LiteralPath (Join-Path $source 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$target = Join-Path $plugins ($manifest.platform + '_' + $manifest.guid)
if (Test-Path -LiteralPath $target) {
    # Fuera de "installed": Galaxy carga todas las carpetas que haya dentro.
    $backup = Join-Path ([Environment]::GetFolderPath('MyDocuments')) ('GOG-' + $manifest.platform + '-plugin-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    Move-Item -LiteralPath $target -Destination $backup
    "Copia de seguridad de la version anterior: $backup"
}
Copy-Item -LiteralPath $source -Destination $target -Recurse
'README.md', 'CHANGELOG.md', 'LICENSE' | ForEach-Object { Join-Path $PSScriptRoot $_ } | Where-Object { Test-Path -LiteralPath $_ } | ForEach-Object { Copy-Item -LiteralPath $_ -Destination $target }
Get-ChildItem -LiteralPath $target -Recurse -File | Unblock-File
'Instalado: ' + $manifest.name + ' ' + $manifest.version + '. Ya puedes abrir GOG Galaxy.'
