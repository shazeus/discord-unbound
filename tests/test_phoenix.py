"""Phoenix uses a live process-local proxy for the lifetime of its child."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from web_proxy import LocalProxy


class PhoenixLaunchTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows channel mutex')
    def test_relaunch_waits_for_the_exiting_worker_to_release_the_channel(self):
        from phoenix import channel_lock

        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=1) as pool:
            root = Path(folder) / 'DiscordPTB'
            waiting = threading.Event()

            def relaunch():
                waiting.set()
                with channel_lock(root):
                    return 'released'

            with channel_lock(root):
                attempt = pool.submit(relaunch)
                self.assertTrue(waiting.wait(1))
                with self.assertRaises(FutureTimeout):
                    attempt.result(timeout=.2)
            self.assertEqual(attempt.result(timeout=2), 'released')

    def test_proxy_listens_before_discord_launches_and_closes_on_exit(self):
        import phoenix

        executable = Path('DiscordPTB/phoenix-2.0.101304/DiscordPTB.exe').absolute()
        launch_port = None

        def spawn(argv, **kwargs):
            nonlocal launch_port
            self.assertEqual(argv[0], str(executable))
            self.assertEqual(kwargs['cwd'], str(executable.parent))
            flag, url = argv[1].split('=', 1)
            self.assertEqual(flag, '--proxy-server')
            self.assertTrue(url.startswith('http://127.0.0.1:'))
            launch_port = int(url.rsplit(':', 1)[1])
            self.assertEqual(kwargs['env']['HTTPS_PROXY'], url)
            with socket.create_connection(('127.0.0.1', launch_port), timeout=2) as peer:
                peer.sendall(b'CONNECT localhost:443 HTTP/1.1\r\nHost: localhost\r\n\r\n')
                self.assertIn(b'403', peer.recv(1024).split(b'\r\n', 1)[0])
            return Mock(poll=lambda: None, wait=lambda: 0)

        started = []
        with patch.object(phoenix.subprocess, 'Popen', side_effect=spawn):
            phoenix.run(executable, started.append)

        self.assertEqual(started, [launch_port])
        with self.assertRaises(OSError):
            socket.create_connection(('127.0.0.1', launch_port), timeout=1)

    def test_other_public_https_traffic_passes_through_unchanged(self):
        resolver = Mock()
        resolver.system.return_value = ['1.1.1.1']
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            listener.settimeout(3)

            def connect(address, port):
                self.assertEqual((address, port), ('1.1.1.1', 443))
                return socket.create_connection(listener.getsockname(), timeout=2)

            proxy = LocalProxy('a' * 48, threading.Event(), resolver, connect, direct_https=True)
            proxy.start()
            try:
                with socket.create_connection(('127.0.0.1', proxy.port), timeout=3) as peer:
                    peer.sendall(b'CONNECT login.example.com:443 HTTP/1.1\r\nHost: login.example.com\r\n\r\n')
                    with peer.makefile('rb') as response:
                        self.assertIn(b'200', response.readline())
                    upstream, _ = listener.accept()
                    with upstream:
                        upstream.settimeout(2)
                        peer.sendall(b'opaque encrypted payload')
                        with upstream.makefile('rb') as payload:
                            self.assertEqual(payload.read(24), b'opaque encrypted payload')
            finally:
                proxy.close()


if __name__ == '__main__':
    unittest.main()
