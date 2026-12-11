"""Installed Discord variants and the native proxy launch boundary."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def make_install(root, folder, exe, electron=False, complete=True):
    version = root / folder
    version.mkdir(parents=True)
    if complete:
        (version / exe).write_bytes(b'MZ')
    if electron:
        archive = version / 'resources/app.asar'
        archive.parent.mkdir()
        archive.write_bytes(b'fixture')
    else:
        (version / 'discord-packaging.json').write_text('{}', encoding='utf-8')
    return version


class ClientDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.report = self.base / 'clients.json'

    def list_clients(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / 'src/app.py'), '--list-clients', '--report', str(self.report)],
            env={**os.environ, 'LOCALAPPDATA': str(self.base)}, capture_output=True, text=True, timeout=8,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return {row['channel']: row for row in json.loads(self.report.read_text(encoding='utf-8'))}

    def test_each_channel_uses_its_selected_distribution(self):
        stable = self.base / 'Discord'
        ptb = self.base / 'DiscordPTB'
        classic = make_install(stable, 'app-1.0.9273', 'Discord.exe', electron=True)
        make_install(stable, 'phoenix-2.0.101321', 'Discord.exe')
        make_install(ptb, 'app-1.0.1238', 'DiscordPTB.exe', electron=True)
        make_install(ptb, 'phoenix-2.0.9', 'DiscordPTB.exe')
        native = make_install(ptb, 'phoenix-2.0.12', 'DiscordPTB.exe')
        make_install(ptb, 'phoenix-2.0.30', 'DiscordPTB.exe', complete=False)
        settings = ptb / 'launcher_settings.toml'
        settings.write_text('distribution = "phoenix"\n', encoding='utf-8')

        found = self.list_clients()
        self.assertEqual(found['Discord']['kind'], 'electron')
        self.assertTrue(Path(found['Discord']['executable']).samefile(classic / 'Discord.exe'))
        self.assertEqual(found['DiscordPTB']['kind'], 'phoenix')
        self.assertTrue(Path(found['DiscordPTB']['executable']).samefile(native / 'DiscordPTB.exe'))

        settings.write_text('distribution = "app"\n', encoding='utf-8')
        self.assertEqual(self.list_clients()['DiscordPTB']['kind'], 'electron')

    def test_canary_with_only_native_installed_is_discovered(self):
        exe = make_install(self.base / 'DiscordCanary', 'phoenix-2.0.7', 'DiscordCanary.exe')
        found = self.list_clients()['DiscordCanary']
        self.assertEqual(found['kind'], 'phoenix')
        self.assertTrue(Path(found['executable']).samefile(exe / 'DiscordCanary.exe'))


if __name__ == '__main__':
    unittest.main()
