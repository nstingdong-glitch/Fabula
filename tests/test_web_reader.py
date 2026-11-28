import email
import socket
import time
import unittest
from unittest.mock import patch

from chatlocal import web_reader

LIMITS = dict(timeout_seconds=5, max_response_bytes=4096, max_content_chars=500)


class FakeSocket:
    def settimeout(self, timeout):
        self.timeout = timeout


class FakeResponse:
    status = 200

    def __init__(self, body):
        self.body = body
        self.headers = email.message.Message()
        self.headers['Content-Type'] = 'text/plain; charset=utf-8'

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, size):
        body, self.body = self.body, b''
        return body


class FakeConnection:
    """Answers on some addresses only and remembers the order it was asked."""
    unreachable = set()
    tried = []

    def __init__(self, host, address, timeout):
        self.host, self.address, self.timeout = host, address, timeout
        self.sock = None

    def connect(self):
        FakeConnection.tried.append(self.address)
        if self.address in FakeConnection.unreachable:
            raise ConnectionRefusedError('no route to ' + self.address)
        self.sock = FakeSocket()

    def request(self, method, path, headers=None):
        self.path = path

    def getresponse(self):
        return FakeResponse(b'hello')

    def close(self):
        pass


def stalled_resolver(*args, **kwargs):
    time.sleep(3)
    return []


class PublicDestinationTest(unittest.TestCase):
    def test_a_stalled_resolver_does_not_outlive_the_timeout(self):
        with patch.object(socket, 'getaddrinfo', side_effect=stalled_resolver), \
                self.assertRaises(TimeoutError):
            web_reader.public_destination('https://example.com/a', 0.3)

    def test_a_resolver_error_is_not_reported_as_a_timeout(self):
        with patch.object(socket, 'getaddrinfo', side_effect=socket.gaierror('name unknown')), \
                self.assertRaises(socket.gaierror):
            web_reader.public_destination('https://example.com/a', 5)

    def test_addresses_are_deduplicated_and_returned(self):
        answer = [(None, None, None, '', ('1.1.1.1', 443)), (None, None, None, '', ('1.1.1.1', 443)),
                  (None, None, None, '', ('2606:4700::1', 443, 0, 0))]
        with patch.object(socket, 'getaddrinfo', return_value=answer):
            _, host, addresses = web_reader.public_destination('https://example.com/a', 5)
        self.assertEqual((host, addresses), ('example.com', ['1.1.1.1', '2606:4700::1']))


class ConnectTest(unittest.TestCase):
    def setUp(self):
        FakeConnection.tried = []
        FakeConnection.unreachable = set()
        destination = patch.object(web_reader, 'public_destination',
                                   return_value=('https://example.com/a', 'example.com',
                                                 ['2606:4700::1', '1.1.1.1']))
        destination.start()
        self.addCleanup(destination.stop)
        connection = patch.object(web_reader, 'PinnedHTTPS', FakeConnection)
        connection.start()
        self.addCleanup(connection.stop)

    def test_the_next_address_is_tried_when_the_first_does_not_answer(self):
        FakeConnection.unreachable = {'2606:4700::1'}
        result = web_reader.read_public_page('https://example.com/a', LIMITS)
        self.assertEqual((result['ok'], result['content']), (True, 'hello'))
        self.assertEqual(FakeConnection.tried, ['2606:4700::1', '1.1.1.1'])

    def test_every_address_failing_is_reported_as_unavailable(self):
        FakeConnection.unreachable = {'2606:4700::1', '1.1.1.1'}
        result = web_reader.read_public_page('https://example.com/a', LIMITS)
        self.assertEqual((result['ok'], result['error'], result['content']), (False, 'page_unavailable', ''))
        self.assertEqual(FakeConnection.tried, ['2606:4700::1', '1.1.1.1'])

    def test_no_address_means_unavailable(self):
        with self.assertRaises(ValueError):
            web_reader.connect_any('example.com', [], 5)


if __name__ == '__main__':
    unittest.main()
