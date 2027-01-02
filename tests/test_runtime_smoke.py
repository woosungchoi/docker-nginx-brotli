import tempfile
import unittest
from pathlib import Path

from aioquic.tls import AlertBadCertificate, verify_certificate
from cryptography import x509

from scripts.runtime_smoke import assert_response, issue_localhost_certificate


class CertificateTests(unittest.TestCase):
    def test_http3_verifies_localhost_and_rejects_wrong_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            ca, leaf = issue_localhost_certificate(Path(tmp))
            cert = x509.load_pem_x509_certificate(leaf.read_bytes())
            root = x509.load_pem_x509_certificate(ca.read_bytes())
            verify_certificate(cert, server_name="localhost", cafile=str(ca))
            with self.assertRaises(AlertBadCertificate):
                verify_certificate(cert, server_name="wrong.invalid", cafile=str(ca))
            with self.assertRaises(AlertBadCertificate):
                verify_certificate(root, server_name="localhost", cafile=str(ca))


class ResponseContractTests(unittest.TestCase):
    def test_only_exact_success_protocol_and_body_pass(self):
        assert_response('200', '3', b'fixture', b'fixture', '3')
        for status in ['301', '403', '404', '500']:
            with self.subTest(status=status), self.assertRaises(AssertionError):
                assert_response(status, '3', b'fixture', b'fixture', '3')
        with self.assertRaises(AssertionError):
            assert_response('200', '1.1', b'fixture', b'fixture', '3')
        with self.assertRaises(AssertionError):
            assert_response('200', '3', b'wrong', b'fixture', '3')
