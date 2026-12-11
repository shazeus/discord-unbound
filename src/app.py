"""Discord Unbound for Windows. No third-party runtime dependencies."""
from __future__ import annotations
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import clients

HERE = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
STATE = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'DiscordUnbound'
VERSION = '0.4.0'
STATE.mkdir(parents=True, exist_ok=True)


def discord_processes():
    """Get executable paths without command lines, account data or tokens."""
    if os.name != 'nt':
        return []
    class ENTRY(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                    ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                    ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                    ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', wintypes.LONG),
                    ('dwFlags', wintypes.DWORD), ('szExeFile', wintypes.WCHAR * 260)]
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ENTRY)]
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    snapshot = k.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError('Islem listesi okunamadi; guvenli yama uygulanmadi.')
    result = []
    try:
        e = ENTRY(); e.dwSize = ctypes.sizeof(e)
        more = k.Process32FirstW(snapshot, ctypes.byref(e))
        while more:
            if e.szExeFile.lower() in ('discord.exe', 'discordcanary.exe', 'discordptb.exe'):
                handle = k.OpenProcess(0x1000, False, e.th32ProcessID)
                path = None
                if handle:
                    try:
                        buf = ctypes.create_unicode_buffer(32768); length = wintypes.DWORD(len(buf))
                        if k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(length)):
                            path = buf.value
                    finally:
                        k.CloseHandle(handle)
                result.append({'pid': e.th32ProcessID, 'path': path})
            more = k.Process32NextW(snapshot, ctypes.byref(e))
    finally:
        k.CloseHandle(snapshot)
    return result


def assert_closed(asar):
    app_dir = Path(asar).parent.parent.resolve()
    for proc in discord_processes():
        if proc['path'] is None or Path(proc['path']).resolve().parent == app_dir:
            raise RuntimeError('Bu Discord surumu acik. Tepsi simgesinden Discord\'u tamamen kapatip tekrar deneyin.')


def find_asars():
    import patcher
    return [Path(item['asar_path']) for item in patcher.discover()]


def hook_source():
    return (HERE / 'bridge-hook.cjs').read_text(encoding='utf-8')


def disabled_marker(asar):
    return channel_disabled_marker(Path(asar).resolve().parent.parent.parent)


def channel_disabled_marker(root):
    key = hashlib.sha256(str(root.resolve()).casefold().encode('utf-8')).hexdigest()
    return STATE / ('disabled-' + key + '.json')


def apply_to(asar, explicit=True):
    import patcher
    assert_closed(asar)
    hook = hook_source()
    current = patcher.inspect(asar)
    if current['patched'] and current['manifest'].get('hook_sha256') != hashlib.sha256(hook.encode('utf-8')).hexdigest():
        # Only our exact, hash-verified previous patch can be migrated.
        patcher.restore(asar)
    result = patcher.patch(Path(asar), hook)
    if explicit: disabled_marker(asar).unlink(missing_ok=True)
    return result


def restore_from(asar):
    import patcher
    assert_closed(asar)
    # A running observer must not immediately reapply a deliberately removed patch.
    disabled_marker(asar).write_text('{"disabled":true}', encoding='utf-8')
    result = patcher.restore(asar)
    import persistence
    persistence.disable(STATE, Path(asar).resolve().parent.parent.parent)
    return result


def disable_startup(asar):
    return disable_channel(Path(asar).resolve().parent.parent.parent)


def disable_channel(root):
    import persistence
    channel_disabled_marker(root).write_text('{"disabled":true}', encoding='utf-8')
    persistence.disable(STATE, root)
    return {'status': 'startup_disabled'}


def prepare_latest(root):
    """Resolve again at launch; Update.exe may otherwise select a different ASAR."""
    import patcher
    client = clients.electron_client(Path(root).resolve())
    if not client:
        raise RuntimeError('Discord kurulumu bulunamadi.')
    asar = client.asar
    for attempt in range(10):
        try:
            apply_to(asar, explicit=False)
            return asar
        except patcher.PatchError as exc:
            if 'patch lock' not in str(exc) or attempt == 9:
                raise
            time.sleep(.2)


def watcher_step(seen, pending, root_keys=None):
    """One stable-file pass, scoped to explicitly registered channels."""
    import persistence
    import patcher
    roots = persistence.read(STATE)['roots']
    for asar in find_asars():
        root = asar.resolve().parent.parent.parent
        if (persistence.key(root) not in roots or
                (root_keys is not None and persistence.key(root) not in root_keys) or
                disabled_marker(asar).exists()):
            continue
        try:
            if clients.distribution(root) == 'phoenix':
                continue
            sig = (asar.stat().st_size, asar.stat().st_mtime_ns)
            identity = str(asar)
            if seen.get(identity) == sig:
                continue
            if pending.get(identity) != sig:
                pending[identity] = sig
                continue
            if not patcher.verify_patch(asar, hook_source()):
                assert_closed(asar)
                apply_to(asar, explicit=False)
            seen[identity] = (asar.stat().st_size, asar.stat().st_mtime_ns)
            status = {'status': 'patched', 'version': asar.parent.parent.name}
        except Exception as exc:
            status = {'status': 'waiting_or_unsupported', 'version': asar.parent.parent.name,
                      'error_type': type(exc).__name__}
        (STATE / 'watcher.json').write_text(json.dumps(status), encoding='utf-8')


def run_watcher():
    """Resume per-user registrations until deliberately disabled; never kill Discord."""
    import persistence
    # Named mutex prevents multiple supervisors applying the same patch.
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    identity = hashlib.sha256(subprocess.list2cmdline(runner()).casefold().encode()).hexdigest()[:20]
    handle = k.CreateMutexW(None, False, 'Local\\DiscordUnbound.UpdateWatcher.' + identity)
    if ctypes.get_last_error() == 183:
        k.CloseHandle.argtypes = [wintypes.HANDLE]; k.CloseHandle(handle)
        return
    seen = {}
    pending = {}
    try:
        while True:
            entries = persistence.read(STATE)['roots']
            current = [str(Path(part).resolve()).casefold() for part in runner()]
            owned = {key for key, entry in entries.items()
                     if [str(Path(part).resolve()).casefold() for part in entry['runner']] == current}
            if not owned:
                break
            watcher_step(seen, pending, owned)
            time.sleep(1)
    finally:
        k.CloseHandle.argtypes = [wintypes.HANDLE]; k.CloseHandle(handle)


def channel_running(root):
    root = root.resolve()
    for proc in discord_processes():
        if proc['path'] is None or root in Path(proc['path']).resolve().parents:
            return True
    return False


def assert_channel_closed(root):
    if channel_running(root):
        raise RuntimeError("Discord açık. Tepsi simgesinden tamamen kapatıp yeniden deneyin.")


def restore_channel(root):
    import patcher

    assert_channel_closed(root)
    disable_channel(root)
    restored = 0
    errors = []
    for item in patcher.discover(root):
        asar = Path(item['asar_path'])
        try:
            if patcher.has_saved_patch(asar):
                assert_closed(asar)
                patcher.restore(asar)
                restored += 1
        except (OSError, patcher.PatchError, ValueError) as exc:
            errors.append(f"{item['version']}: {exc}")
    if errors:
        raise RuntimeError(f'{restored} arşiv geri yüklendi. ' + ' | '.join(errors))
    return restored


def managed_runner(root):
    import persistence
    entry = persistence.read(STATE)['roots'].get(persistence.key(root))
    if not entry or channel_disabled_marker(root).exists():
        raise RuntimeError('Bu kurulum için kalıcı başlatma etkin değil.')
    return entry['runner']


def launch(asar, register=True):
    import persistence
    root = Path(asar).resolve().parent.parent.parent
    assert_channel_closed(root)
    if not register:
        persistent_runner = managed_runner(root)
    selected = prepare_latest(root)
    if register:
        persistent_runner = persistence.enable(STATE, root)
        channel_disabled_marker(root).unlink(missing_ok=True)
    # Patch the numerically newest complete version before starting that exact EXE.
    # Its native in-app update checks still run; no stale Update.exe selection.
    app_dir = selected.parent.parent
    exe = app_dir / clients.EXECUTABLES[root.name]
    if not exe.is_file():
        raise RuntimeError('Discord calistirilabilir dosyasi bulunamadi.')
    persistence.spawn(persistent_runner + ['--watch'])
    subprocess.Popen([str(exe)], cwd=str(app_dir), close_fds=True)


def launch_client(root, register=True):
    import persistence
    import phoenix

    client = clients.selected_client(root)
    if client is None:
        raise RuntimeError('Bu kanalda açılmaya hazır bir Discord kurulumu bulunamadı.')
    if client.asar:
        launch(client.asar, register)
        return {'status': 'started', 'kind': 'electron'}
    assert_channel_closed(client.root)
    command = persistence.durable_runner(STATE) if register else managed_runner(client.root)
    status = phoenix.start(client.root, command)
    if register:
        try:
            persistence.enable(STATE, client.root)
            channel_disabled_marker(client.root).unlink(missing_ok=True)
        except (OSError, RuntimeError, ValueError) as exc:
            status['startup_warning'] = str(exc)
    return status


def wait_for_phoenix_restart(root):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        for process in discord_processes():
            if process['path']:
                folder = Path(process['path']).resolve().parent
                if folder.parent == root and clients.PHOENIX_VERSION.fullmatch(folder.name):
                    deadline = time.monotonic() + 5
                    break
        time.sleep(.5)


def phoenix_worker(root, report):
    import phoenix
    from proxy_settings import atomic_json

    try:
        with phoenix.channel_lock(root):
            client = clients.selected_client(root)
            if client is None or client.asar:
                raise RuntimeError('Phoenix dağıtımı seçili veya kurulu değil.')
            assert_channel_closed(client.root)
            if not report.parent.is_dir():
                return
            phoenix.run(
                client.executable,
                lambda port: atomic_json(report, {'status': 'started', 'kind': 'phoenix', 'port': port}),
                lambda: wait_for_phoenix_restart(client.root),
            )
    except Exception as exc:
        if report.parent.is_dir() and not report.exists():
            atomic_json(report, {'error': str(exc)})
        raise


def runner():
    return [sys.executable] if getattr(sys, 'frozen', False) else [sys.executable, str(Path(__file__).resolve())]


def gui():
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk(); root.title(f'Discord Unbound | {VERSION}'); root.geometry('740x680'); root.minsize(680, 640)
    assets = HERE / 'assets' if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1] / 'assets'
    root._brand_icon = tk.PhotoImage(file=str(assets / 'discord-unbound-icon.png'))
    root.iconphoto(True, root._brand_icon)
    frame = ttk.Frame(root, padding=24); frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='Discord Unbound', font=('Segoe UI', 23, 'bold')).pack(anchor='w')
    ttk.Label(frame, text='Discord için yerel bağlantı · Shazeus', font=('Segoe UI', 11)).pack(anchor='w', pady=(0, 15))
    ttk.Label(frame, text='Discord’u tepsiden tamamen kapat. Kurulumu seçip Bağlan ve aç düğmesine bas.', wraplength=650).pack(anchor='w')
    ttk.Label(frame, text='Başlatıcı, seçili Discord sürümüne uygun bağlantıyı açar ve kullanıcı başlangıç kaydını yönetir.', wraplength=650).pack(anchor='w', pady=(6, 0))
    choices = ttk.Combobox(frame, state='readonly'); choices.pack(fill='x', pady=16)
    log = tk.Text(frame, height=10, wrap='word', font=('Segoe UI', 10)); log.pack(fill='both', expand=True)
    controls = ttk.Frame(frame); controls.pack(fill='x', pady=(16, 0))
    installations = []
    def say(message):
        def write(): log.insert('end', str(message) + '\n'); log.see('end')
        root.after(0, write)
    def refresh():
        nonlocal installations
        installations = clients.discover()
        choices['values'] = [f'{client.root.name} · {client.kind.title()} {client.version}' for client in installations]
        if installations:
            try:
                running_roots = {Path(process['path']).resolve().parent.parent for process in discord_processes()
                                 if process['path']}
            except OSError:
                running_roots = set()
            preferred = next((index for index, client in enumerate(installations) if client.root in running_roots), 0)
            choices.current(preferred)
        else:
            choices.set('')
            say('Açılmaya hazır bir Discord kurulumu bulunamadı.')
        update_controls()
    def update_controls(_event=None):
        index = choices.current()
        client = installations[index] if index >= 0 else None
        for kind, button in buttons.items():
            enabled = client is not None and (kind != 'patch' or client.asar is not None)
            button.config(state='normal' if enabled else 'disabled')
    def action(kind):
        if choices.current() < 0: return
        client = installations[choices.current()]
        choices.config(state='disabled')
        for b in buttons.values(): b.config(state='disabled')
        def task():
            try:
                if kind == 'disable':
                    disable_channel(client.root)
                    say('Başlangıç kaydı kaldırıldı.')
                elif kind == 'restore':
                    restored = restore_channel(client.root)
                    say(f'Başlangıç kaydı kaldırıldı. Geri yüklenen Electron arşivi: {restored}.')
                elif kind == 'patch':
                    apply_to(client.asar)
                    say('Electron yaması hazır.')
                else:
                    result = launch_client(client.root)
                    say(f"Discord {result['kind'].title()} bağlantısıyla açıldı.")
                    if result.get('startup_warning'):
                        say('Başlangıç kaydı: ' + result['startup_warning'])
            except Exception as exc: say(f'Islem tamamlanmadi: {exc}')
            finally:
                def done():
                    choices.config(state='readonly')
                    update_controls()
                root.after(0, done)
        threading.Thread(target=task, daemon=True).start()
    buttons = {}
    for label, kind in [('Bağlan ve aç', 'launch'), ('Yalnızca yamala', 'patch'), ('Orijinale dön', 'restore'),
                        ('Başlangıç kaydını kapat', 'disable')]:
        b = ttk.Button(controls, text=label, command=lambda k=kind: action(k))
        b.pack(side='left', padx=(0, 8))
        buttons[kind] = b
    choices.bind('<<ComboboxSelected>>', update_controls)
    ttk.Separator(frame).pack(fill='x', pady=(18, 10))
    ttk.Label(frame, text='Normal tarayıcıda Discord', font=('Segoe UI', 12, 'bold')).pack(anchor='w')
    ttk.Label(frame, text='Yalnızca Discord adresleri yerel yardımcıdan geçer. Kapatınca önceki Windows PAC ayarı geri yüklenir.', wraplength=670).pack(anchor='w', pady=(4, 8))
    web_status = tk.StringVar(value='Web erişimi durumu kontrol ediliyor…')
    ttk.Label(frame, textvariable=web_status).pack(anchor='w')
    web_controls = ttk.Frame(frame); web_controls.pack(fill='x', pady=(8, 0))
    web_buttons = []
    def web_action(kind):
        for button in web_buttons: button.config(state='disabled')
        def task():
            try:
                import web_access
                if kind == 'stop': result = web_access.stop()
                elif kind in ('start', 'open'):
                    result = web_access.start(runner())
                    if kind == 'open':
                        import webbrowser
                        webbrowser.open('https://discord.com/app')
                else: result = web_access.status()
                text = 'Web erişimi açık · yerel yardımcı çalışıyor' if result['active'] else 'Web erişimi kapalı'
                root.after(0, lambda: web_status.set(text))
                if result.get('mode') == 'previous-local-pac-unavailable' and kind != 'status':
                    say('Önceki yerel PAC erişilemiyordu. Adresi yedeklendi; kapatınca geri yüklenecek.')
            except Exception as exc: say(str(exc))
            finally: root.after(0, lambda: [button.config(state='normal') for button in web_buttons])
        threading.Thread(target=task, daemon=True).start()
    for label, kind in [('Web erişimini aç', 'start'), ('Web erişimini kapat', 'stop'), ('Discord sitesini aç', 'open')]:
        button = ttk.Button(web_controls, text=label, command=lambda k=kind: web_action(k)); button.pack(side='left', padx=(0, 10)); web_buttons.append(button)
    def close():
        def finish():
            try:
                import web_access
                web_access.stop()
            except Exception as exc:
                root.after(0, lambda message=str(exc): say('Web yardımcısı: ' + message))
            finally: root.after(0, root.destroy)
        for button in web_buttons: button.config(state='disabled')
        threading.Thread(target=finish, daemon=True).start()
    root.protocol('WM_DELETE_WINDOW', close)
    root.after(100, lambda: web_action('status'))
    refresh(); root.mainloop()


def main():
    parser = argparse.ArgumentParser(description='Discord Unbound connection launcher for Windows')
    parser.add_argument('--watch', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--resume', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--managed-root', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--phoenix-worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--list', action='store_true')
    parser.add_argument('--list-clients', action='store_true', help='List the selected Discord distribution in each channel')
    parser.add_argument('--version', action='store_true')
    parser.add_argument('--asar', type=Path)
    parser.add_argument('--patch', action='store_true')
    parser.add_argument('--restore', action='store_true')
    parser.add_argument('--disable-startup', action='store_true')
    parser.add_argument('--enable-startup', action='store_true')
    parser.add_argument('--launch', action='store_true')
    parser.add_argument('--channel', choices=clients.EXECUTABLES, help='Use the selected client for this Discord channel')
    parser.add_argument('--inspect', action='store_true')
    parser.add_argument('--web-start', action='store_true', help='Enable Discord-only Windows browser PAC')
    parser.add_argument('--web-stop', action='store_true', help='Disable web helper and restore previous PAC')
    parser.add_argument('--web-status', action='store_true', help='Show web helper status without private configuration')
    parser.add_argument('--web-worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--web-guard', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--report', type=Path, help='Write CLI result as JSON (also works with windowed EXE)')
    args = parser.parse_args()
    def emit(value):
        data = json.dumps(value, indent=2, default=str)
        if args.report: args.report.write_text(data, encoding='utf-8')
        elif sys.stdout is not None: print(data)
    if args.watch or args.resume: return run_watcher()
    if args.phoenix_worker:
        if args.report is None: parser.error('--phoenix-worker requires --report')
        return phoenix_worker(args.phoenix_worker, args.report)
    if args.managed_root:
        root = args.managed_root.resolve()
        import persistence
        if persistence.key(root) not in persistence.read(STATE)['roots']:
            raise RuntimeError('Kurulum kayitli degil.')
        # A duplicate Windows startup invocation must not touch an active client.
        if not channel_running(root):
            launch_client(root, register=False)
        return
    if args.web_worker or args.web_guard is not None or args.web_start or args.web_stop or args.web_status:
        import web_access
        if args.web_worker: return web_access.worker(runner())
        if args.web_guard is not None: return web_access.guard(args.web_guard)
        if args.web_start: emit(web_access.start(runner()))
        elif args.web_stop: emit(web_access.stop())
        else: emit(web_access.status())
        return
    if args.version:
        emit({'version': VERSION, 'hook_sha256': hashlib.sha256(hook_source().encode('utf-8')).hexdigest()}); return
    if args.list:
        emit([str(p) for p in find_asars()]); return
    if args.list_clients:
        emit([{'channel': client.root.name, 'kind': client.kind, 'version': client.version,
               'executable': client.executable} for client in clients.discover()])
        return
    if args.channel:
        if not args.launch or args.asar:
            parser.error('--channel requires --launch and cannot be used with --asar')
        emit(launch_client(Path(os.environ['LOCALAPPDATA']) / args.channel))
        return
    if args.asar:
        import patcher
        if args.enable_startup:
            import persistence
            if not patcher.verify_patch(args.asar, hook_source()):
                raise RuntimeError('Once Discord kapaliyken guncel yamayi uygulayin.')
            command = persistence.enable(STATE, args.asar.resolve().parent.parent.parent)
            persistence.spawn(command + ['--watch'])
            result = {'status': 'startup_enabled'}
        elif args.disable_startup:
            result = disable_startup(args.asar)
        elif args.restore:
            result = restore_from(args.asar)
        elif args.patch or args.launch:
            result = apply_to(args.asar)
            if args.launch: launch(args.asar)
        else: result = patcher.inspect(args.asar)
        emit(result); return
    gui()


if __name__ == '__main__':
    try: main()
    except Exception as exc:
        if sys.stderr is not None: print(str(exc), file=sys.stderr)
        sys.exit(1)
