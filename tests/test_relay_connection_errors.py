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

    def test_certificate_error_includes_safe_verification_detail(self):
        reason = ssl.SSLCertVerificationError("unable to get local issuer certificate")
        reason.verify_code = 20
        reason.verify_message = "unable to get local issuer certificate"
        message = connection_message(urllib.error.URLError(reason))
        self.assertIn("verification code 20", message)
        self.assertIn("issuer certificate is not trusted", message)

    def test_certificate_error_does_not_echo_untrusted_exception_text(self):
        reason = ssl.SSLCertVerificationError("https://user:password@example.test/private")
        reason.verify_code = 1
        reason.verify_message = "https://user:password@example.test/private"
        message = connection_message(urllib.error.URLError(reason))
        self.assertNotIn("password", message)
        self.assertNotIn("example.test", message)
        self.assertIn("verification code 1", message)

    def test_certificate_error_reports_successful_windows_tls_check(self):
        reason = ssl.SSLCertVerificationError("certificate has expired")
        reason.verify_code = 10
        reason.verify_message = "certificate has expired"
        message = connection_message(urllib.error.URLError(reason), windows_check="verified:405")
        self.assertIn("verification code 10", message)
        self.assertIn("Windows TLS check passed (HTTP 405)", message)
        self.assertIn("Python and Windows certificate paths differ", message)
