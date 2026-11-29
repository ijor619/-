"""Safety and output regression tests for read-only MOEX TLS inspection."""
import asyncio
import ssl
import unittest
from unittest.mock import AsyncMock, patch

import ssl_diagnostics as diag


class TlsDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_untrusted_certificate_is_reported_without_secrets(self):
        err = ssl.SSLCertVerificationError(1, "certificate verify failed")
        output = b"""CONNECTED
Certificate chain
 0 s:CN=iss.moex.com
-----BEGIN CERTIFICATE-----
invalidfakebase64
-----END CERTIFICATE-----
Verify return code: 19 (self-signed certificate in certificate chain)
"""
        mock_run = AsyncMock(side_effect=[(0, output), (1, b"parse error")])
        with patch("ssl_diagnostics.asyncio.open_connection", new_callable=AsyncMock, side_effect=err), \
             patch("ssl_diagnostics._run_openssl", mock_run):
            text = await diag.collect_ssl_diagnostics()
        self.assertIn("ошибка сертификата", text)
        self.assertIn("self-signed certificate in certificate chain", text)
        self.assertNotIn("BEGIN CERTIFICATE", text)
        args = mock_run.await_args_list[0].args
        self.assertEqual(args[0], "s_client")
        self.assertIn("-servername", args)
        self.assertIn("iss.moex.com", args)
        self.assertNotIn("curl", args)

    async def test_valid_certificate_and_missing_openssl(self):
        from unittest.mock import Mock
        writer = Mock()
        writer.wait_closed = AsyncMock()
        with patch("ssl_diagnostics.asyncio.open_connection", new_callable=AsyncMock,
                   return_value=(object(), writer)), \
             patch("ssl_diagnostics._run_openssl", new_callable=AsyncMock,
                   side_effect=FileNotFoundError):
            text = await diag.collect_ssl_diagnostics()
        self.assertIn("сертификат доверенный", text)
        self.assertIn("OpenSSL отсутствует", text)
        writer.close.assert_called_once()

    def test_sanitizes_html_and_controls(self):
        self.assertEqual(diag._safe("<secret>\n", 50), "&lt;secret&gt;")


if __name__ == "__main__":
    unittest.main()
