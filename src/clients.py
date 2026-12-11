"""Identify the distribution selected in each official Discord channel."""
from dataclasses import dataclass
import os
from pathlib import Path
import re

import patcher


EXECUTABLES = {'Discord': 'Discord.exe', 'DiscordPTB': 'DiscordPTB.exe',
               'DiscordCanary': 'DiscordCanary.exe'}
PHOENIX_VERSION = re.compile(r'phoenix-(\d+(?:\.\d+){2,3})')


@dataclass(frozen=True)
class Client:
    root: Path
    version: str
    executable: Path
    asar: Path | None = None

    @property
    def kind(self):
        return 'electron' if self.asar else 'phoenix'


def distribution(root):
    try:
        with (root / 'launcher_settings.toml').open(encoding='utf-8-sig') as settings:
            text = settings.read(16384)
    except FileNotFoundError:
        return None
    match = re.search(r'''(?m)^[ \t]*distribution[ \t]*=[ \t]*["']([a-z]+)["'][ \t]*(?:#[^\n]*)?$''', text)
    return match.group(1) if match else None


def installed_executable(root, version_dir):
    executable = version_dir / EXECUTABLES[root.name]
    if (executable.is_file() and version_dir.resolve().parent == root
            and executable.resolve() == executable):
        return executable
    return None


def phoenix_client(root):
    versions = []
    for folder in root.glob('phoenix-*'):
        match = PHOENIX_VERSION.fullmatch(folder.name)
        if match and (folder / 'discord-packaging.json').is_file():
            executable = installed_executable(root, folder)
            if executable:
                version = match.group(1)
                versions.append(Client(root, version, executable))
    return max(versions, key=lambda client: tuple(map(int, client.version.split('.'))), default=None)


def electron_client(root):
    for item in patcher.discover(root):
        asar = Path(item['asar_path'])
        executable = installed_executable(root, asar.parent.parent)
        if executable:
            return Client(root, item['version'], executable, asar)
    return None


def selected_client(root):
    root = Path(root).resolve()
    if root.name not in EXECUTABLES or not root.is_dir():
        return None
    selected = distribution(root)
    if selected == 'phoenix':
        return phoenix_client(root)
    electron = electron_client(root)
    return electron or (phoenix_client(root) if selected is None else None)


def discover():
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        return []
    return [client for name in EXECUTABLES if (client := selected_client(Path(local) / name))]
