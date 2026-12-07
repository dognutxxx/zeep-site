"""Host protocol tests using hardware stubs; these are NOT MCU execution."""
import asyncio
import importlib.util
import json
import io
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from lab import Lab


class Reader:
    def __init__(self, data):
        self.data = data

    async def read(self, n):
        result, self.data = self.data[:n], self.data[n:]
        return result


class Writer:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, data):
        self.data.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class FirmwareProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name('main.py')
        spec = importlib.util.spec_from_file_location('iot_firmware_test', path)
        module = importlib.util.module_from_spec(spec)
        machine = types.SimpleNamespace(ADC=object, Pin=object)
        dht = types.SimpleNamespace(DHT11=object)
        with patch.dict(sys.modules, {'machine': machine, 'network': types.SimpleNamespace(), 'dht': dht}):
            spec.loader.exec_module(module)
        cls.module = module

    def request(self, data, lab=None):
        writer = Writer()
        asyncio.run(self.module.serve_client(Reader(data), writer, lab or Lab()))
        self.assertTrue(writer.closed)
        return bytes(writer.data)

    def test_control_then_state_runs_shared_lab(self):
        lab = Lab()
        response = self.request(b'POST /api/control?op=source&value=manual HTTP/1.1\r\n\r\n', lab)
        self.assertIn(b'200 OK', response)
        lab.step()
        with patch.object(self.module.gc, 'mem_free', return_value=1000, create=True):
            response = self.request(b'GET /api/state HTTP/1.1\r\n\r\n', lab)
        body = json.loads(response.split(b'\r\n\r\n', 1)[1])
        self.assertEqual(body['source'], 'manual')
        self.assertEqual(body['samples'], 1)

    def test_bad_and_oversized_request_are_refused(self):
        self.assertIn(b'400 Bad Request', self.request(b'garbage\r\n\r\n'))
        self.assertIn(b'431 Request Header Fields Too Large',
                      self.request(b'GET / HTTP/1.1\r\nX: ' + b'a' * 2100 + b'\r\n\r\n'))
        self.assertIn(b'400 Bad Request', self.request(
            b'POST /api/control?op=input&value=nan HTTP/1.1\r\n\r\n'))

    def test_fragmented_serial_does_not_block_and_recovers_after_overflow(self):
        class Input:
            data = '~MODELESS STA'

            def read(self, n):
                result, self.data = self.data[:n], self.data[n:]
                return result

            def readline(self):
                raise AssertionError('readline would block the sampler on partial input')

        stream = Input()
        poller = types.SimpleNamespace(register=lambda *a: None,
                                       poll=lambda *a: bool(stream.data))
        now, yields = [0], [0]
        output = io.StringIO()
        lab = Lab()

        async def sleep_ms(ms):
            now[0] += max(ms, 10)
            yields[0] += 1
            lab.step()  # Model other scheduled work making progress.
            if yields[0] == 3:
                stream.data += 'TE\r\n'
            elif yields[0] == 4:
                stream.data += 'x' * 600 + '\n~MODELESS STATE\n'
            elif yields[0] == 20:
                stream.data += '~MODELESS STA'
            elif yields[0] == 130:
                stream.data += 'TE\n~MODELESS STATE\n'
            elif yields[0] == 135:
                raise asyncio.CancelledError()

        with patch.object(self.module.sys, 'stdin', stream), \
             patch.object(self.module.sys, 'stdout', output), \
             patch.object(self.module.select, 'poll', return_value=poller, create=True), \
             patch.object(self.module.select, 'POLLIN', 1, create=True), \
             patch.object(self.module.asyncio, 'sleep_ms', sleep_ms, create=True), \
             patch.object(self.module.time, 'ticks_ms', lambda: now[0], create=True), \
             patch.object(self.module.time, 'ticks_diff', lambda a, b: a-b, create=True), \
             patch.object(self.module.gc, 'mem_free', return_value=1000, create=True):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(self.module.usb_serial_loop(lab))
        frames = [json.loads(line[len('~MODELESS '):])
                  for line in output.getvalue().splitlines()]
        self.assertEqual(len(frames), 3)
        self.assertGreaterEqual(frames[0]['samples'], 3)
        self.assertGreater(frames[-1]['samples'], 130)


if __name__ == '__main__':
    unittest.main()
