"""Launch a native Discord process with its own loopback CONNECT proxy."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time

import persistence
from web_proxy import LocalProxy


@contextmanager
def channel_lock(root):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    identity = hashlib.sha256(persistence.key(root).encode()).hexdigest()[:24]
    handle = kernel.CreateMutexW(None, True, 'Local\\DiscordUnbound.Phoenix.' + identity)
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    acquired = error != 183
    try:
        if error == 183:
            # A previous worker keeps its proxy alive briefly for Discord's own restart.
            result = kernel.WaitForSingleObject(handle, 7500)
            if result == 0xffffffff:
                raise ctypes.WinError(ctypes.get_last_error())
            acquired = result in (0, 0x80)
            if not acquired:
                raise RuntimeError('Bu kanal için Phoenix yardımcısı zaten çalışıyor.')
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def start(root, runner):
    with tempfile.TemporaryDirectory(prefix='unbound-phoenix-') as folder:
        report = Path(folder) / 'ready.json'
        worker = persistence.spawn([*runner, '--phoenix-worker', str(root), '--report', str(report)])
        deadline = time.monotonic() + 25
        while True:
            if report.is_file():
                status = json.loads(report.read_text(encoding='utf-8'))
                if 'error' in status:
                    raise RuntimeError(status['error'])
                return status
            if worker.poll() is not None:
                raise RuntimeError('Phoenix bağlantı yardımcısı başlatılamadı.')
            if time.monotonic() >= deadline:
                raise RuntimeError('Phoenix bağlantı yardımcısı başlatma süresini aştı.')
            time.sleep(.1)


def run(executable, started, wait_for_restart=None):
    proxy = LocalProxy(secrets.token_hex(24), threading.Event(), direct_https=True)
    proxy.start()
    try:
        url = f'http://127.0.0.1:{proxy.port}'
        env = os.environ.copy()
        for variable in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[variable] = env[variable.lower()] = url
        env['NO_PROXY'] = env['no_proxy'] = 'localhost,127.0.0.1,::1'
        if getattr(sys, 'frozen', False) and os.name == 'nt':
            # The dedicated worker launches only the externally installed Discord.
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        child = subprocess.Popen([str(executable), f'--proxy-server={url}'],
                                 cwd=str(executable.parent), close_fds=True, env=env)
        if child.poll() is not None:
            raise RuntimeError('Phoenix açılırken kapandı.')
        try:
            started(proxy.port)
        finally:
            child.wait()
            if wait_for_restart:
                wait_for_restart()
    finally:
        proxy.close()
