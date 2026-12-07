import json
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        cls.url = 'http://127.0.0.1:%d' % port
        cls.process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('simulator.py')),
                                        '--port', str(port)], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE)
        for _ in range(100):
            try:
                with urlopen(cls.url + '/api/state', timeout=0.2):
                    return
            except (URLError, TimeoutError):
                if cls.process.poll() is not None:
                    raise RuntimeError(cls.process.stderr.read().decode())
                time.sleep(0.02)
        cls.process.terminate()
        cls.process.wait(timeout=3)
        raise RuntimeError('Server did not start')

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=3)
        cls.process.stderr.close()

    def test_real_http_routes_and_invalid_input(self):
        with urlopen(self.url) as response:
                body = response.read()
                self.assertIn(b'Modelless Latent Runtime', body)
                self.assertIn(b'webgl-canvas', body)
        with urlopen(self.url + '/api/state') as response:
            state = json.load(response)
            self.assertFalse(state['on_device'])
            self.assertGreater(state['samples'], 0)
        request = Request(self.url + '/api/control?op=source&value=manual', data=b'')
        with urlopen(request) as response:
            self.assertTrue(json.load(response)['ok'])
        with self.assertRaises(HTTPError) as failure:
            urlopen(Request(self.url + '/api/control?op=input&value=nan', data=b''))
        self.assertEqual(failure.exception.code, 400)
        failure.exception.close()
        with self.assertRaises(HTTPError) as failure:
            urlopen(self.url + '/api/control?op=reset')
        self.assertEqual(failure.exception.code, 404)
        failure.exception.close()


if __name__ == '__main__':
    unittest.main()
