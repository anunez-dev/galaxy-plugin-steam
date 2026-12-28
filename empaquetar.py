"""Makes in dist the ZIP of a release, its notes and its tag, with the version of src/manifest.json.   py empaquetar.py"""
import json, os, re, shutil, zipfile
ROOT = os.path.dirname(os.path.abspath(__file__))
NAMES = {'origin': 'ea', 'uplay': 'ubisoft'}


def main():
    manifest = json.load(open(os.path.join(ROOT, 'src', 'manifest.json'), encoding='utf-8-sig'))
    version, platform = manifest['version'], manifest['platform']
    folder, name = f"{platform}_{manifest['guid']}", f"galaxy-{NAMES.get(platform, platform)}-plugin-v{version}.zip"
    changelog = open(os.path.join(ROOT, 'CHANGELOG.md'), encoding='utf-8').read()
    title, changes = re.search(r'^## (.*?)\n(.*?)(?=^---|^## |\Z)', changelog, re.S | re.M).groups()
    assert version in title, f'The first entry of CHANGELOG.md is not {version}'
    dist = os.path.join(ROOT, 'dist'); shutil.rmtree(dist, ignore_errors=True); os.makedirs(dist)
    with zipfile.ZipFile(os.path.join(dist, name), 'w', zipfile.ZIP_DEFLATED) as z:
        for where, dirs, files in os.walk(os.path.join(ROOT, 'src')):
            dirs[:] = sorted(d for d in dirs if d != '__pycache__')
            for file in sorted(files):
                path = os.path.join(where, file)
                if not file.endswith('.pyc'): z.write(path, folder + '/' + os.path.relpath(path, os.path.join(ROOT, 'src')).replace(os.sep, '/'))
        for file in ('README.md', 'CHANGELOG.md', 'LICENSE'):
            if os.path.exists(os.path.join(ROOT, file)): z.write(os.path.join(ROOT, file), f'{folder}/{file}')
        for file in ('Instalar.cmd', 'instalar.ps1'): z.write(os.path.join(ROOT, file), file)
    with open(os.path.join(dist, 'notas.md'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(f'''{changes.strip()}

## Install / Instalar

1. Close GOG Galaxy, also in the system tray. · Cierra GOG Galaxy, también en la bandeja.
2. Download `{name}` and extract all of it. · Descarga `{name}` y extráelo entero.
3. Double-click `Instalar.cmd`, or copy the folder `{folder}` into `%localappdata%\\GOG.com\\Galaxy\\plugins\\installed\\`, replacing the previous one. · Haz doble clic en `Instalar.cmd`, o copia esa carpeta ahí, en lugar de la anterior.
''')
    open(os.path.join(dist, 'etiqueta.txt'), 'w', newline='\n').write('v' + version)
    print(name, os.path.getsize(os.path.join(dist, name)), 'bytes')


main()
