"""Screener must honor the same verified MOEX CA bundle as quote lookups."""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import screener


class ScreenerTlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_universe_request_uses_verified_moex_ssl_context(self):
        session = MagicMock()
        response = MagicMock()
        response.raise_for_status = MagicMock()
        response.json = AsyncMock(return_value={
            "securities": {"data": [["SBER", "Sber", 100.0, 2, "A"]]},
            "marketdata": {"data": [["SBER", 200000000]]},
        })
        request = MagicMock()
        request.__aenter__ = AsyncMock(return_value=response)
        request.__aexit__ = AsyncMock(return_value=False)
        session.get.return_value = request
        screener_obj = screener.Screener.__new__(screener.Screener)
        verified_ctx = object()
        with patch("screener._moex_ssl_context", return_value=verified_ctx):
            board = await screener_obj._moex_board(session)
        self.assertIn("SBER", board)
        self.assertIs(session.get.call_args.kwargs["ssl"], verified_ctx)
        self.assertEqual(session.get.call_args.kwargs["timeout"].total, 20)


if __name__ == "__main__":
    unittest.main()
