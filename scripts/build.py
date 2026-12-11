"""Build the single Windows x64 installer from the project root."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    if os.name != 'nt': raise SystemExit('The packaged executable must be built on Windows x64.')
    dist = ROOT / 'dist'
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
               '--name', 'DiscordUnbound', '--distpath', str(dist), '--workpath', str(ROOT / 'build/pyinstaller'),
               '--specpath', str(ROOT / 'build'), '--add-data', str(ROOT / 'src/bridge-hook.cjs') + ';.',
               '--add-data', str(ROOT / 'assets/discord-unbound-icon.png') + ';assets',
               '--add-data', str(ROOT / 'LICENSE') + ';licenses',
               '--add-data', str(ROOT / 'third-party') + ';licenses/third-party',
               '--icon', str(ROOT / 'assets/discord-unbound.ico'), str(ROOT / 'src/app.py')]
    subprocess.run(command, cwd=ROOT, check=True)
    version_report = ROOT / 'build/packaged-version.json'
    subprocess.run([str(dist / 'DiscordUnbound.exe'), '--version', '--report', str(version_report)], check=True, timeout=20)
    report = json.loads(version_report.read_text(encoding='utf-8'))
    expected = hashlib.sha256((ROOT / 'src/bridge-hook.cjs').read_text(encoding='utf-8').encode()).hexdigest()
    if report['hook_sha256'] != expected: raise SystemExit('Embedded hook does not match source')
    installer = dist / 'DiscordUnbound.exe'
    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    print(json.dumps({'version': report['version'], 'installer': str(installer),
                      'embedded_hook_matches_source': True, 'sha256': digest}, indent=2))


if __name__ == '__main__': main()
