import socket
import ssl
import unittest
import urllib.error

from remote_support.client import connection_message


class RelayConnectionMessageTests(unittest.TestCase):
    def test_transport_errors_are_actionable(self):
        cases = [
            (ssl.SSLCertVerificationError(), "certificate"),
            (ssl.SSLError(), "TLS handshake"),
            (TimeoutError(), "timed out"),
            (socket.gaierror(), "DNS"),
        ]
        for reason, expected in cases:
            with self.subTest(reason=type(reason).__name__):
                self.assertIn(expected, connection_message(urllib.error.URLError(reason)))

    def test_unknown_errors_do_not_expose_urls(self):
        self.assertNotIn("secret", connection_message(urllib.error.URLError("https://secret")))
