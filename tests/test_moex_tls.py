"""Regression tests for MOEX HTTPS verification settings."""
import os
import ssl
import unittest
from unittest.mock import patch

import moex


class MoexTlsTests(unittest.TestCase):
    def tearDown(self):
        moex._moex_ssl_context.cache_clear()

    def test_default_uses_aiohttp_verified_tls(self):
        with patch.dict(os.environ, {"MOEX_CA_BUNDLE": ""}):
            moex._moex_ssl_context.cache_clear()
            self.assertIsNone(moex._moex_ssl_context())

    def test_custom_ca_is_added_to_verified_context(self):
        with patch.dict(os.environ, {"MOEX_CA_BUNDLE": "/app/data/trusted-root.pem"}):
            moex._moex_ssl_context.cache_clear()
            with patch("moex.ssl.create_default_context") as factory:
                ctx = moex._moex_ssl_context()
                factory.assert_called_once_with()
                ctx.load_verify_locations.assert_called_once_with(
                    cafile="/app/data/trusted-root.pem"
                )

    def test_standard_context_requires_cert_and_hostname(self):
        ctx = ssl.create_default_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)


if __name__ == "__main__":
    unittest.main()
