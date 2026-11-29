"""Read-only MOEX TLS diagnostics. Never send credentials or HTTP requests."""
from __future__ import annotations

import asyncio
import re
import ssl

HOST = "iss.moex.com"
PORT = 443
_CERT_PATTERN = re.compile(
    rb"-----BEGIN CERTIFICATE-----\s+.*?-----END CERTIFICATE-----",
    re.DOTALL,
)
_MAX_CERTS = 5


def _safe(text: str, limit: int = 170) -> str:
    """Keep terminal/control output out of Telegram HTML and logs."""
    import html
    cleaned = "".join(c if c.isprintable() else " " for c in text)
    return html.escape(cleaned.strip()[:limit])


async def _run_openssl(*args: str, input_data: bytes | None = None) -> tuple[int, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "openssl", *args,
        stdin=asyncio.subprocess.PIPE if input_data is not None
              else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(input_data), 9)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        raise
    return proc.returncode or 0, stdout[:32000]


async def collect_ssl_diagnostics(ca_context: ssl.SSLContext | None = None) -> str:
    """Check verified handshake, then read the public presented cert chain.

    s_client uses a metadata-only TLS handshake without enforcing trust to
    capture the *untrusted* presented certificates. No HTTP, credentials,
    cookies, bot tokens or trading requests are transmitted.
    """
    lines = ["🔐 <b>MOEX TLS · iss.moex.com:443</b>"]
    ctx = ca_context if ca_context is not None else ssl.create_default_context()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(HOST, PORT, ssl=ctx, server_hostname=HOST),
            timeout=8,
        )
        del reader
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=3)
        lines.append("Проверка Python TLS: ✅ сертификат доверенный")
    except ssl.SSLCertVerificationError as exc:
        lines.append("Проверка Python TLS: ❌ ошибка сертификата")
        lines.append(f"Причина: <code>{_safe(str(exc), 250)}</code>")
    except (OSError, asyncio.TimeoutError) as exc:
        lines.append(f"Python TLS: ⚠️ <code>{_safe(str(exc)) or 'тайм-аут'}</code>")
    except Exception as exc:
        lines.append(f"Python TLS: ⚠️ {_safe(type(exc).__name__)}")

    try:
        # This second handshake is INSPECTION ONLY. Trust remains enforced in
        # all real bot HTTP requests, including MOEX data retrieval.
        _, output = await _run_openssl(
            "s_client", "-connect", f"{HOST}:{PORT}",
            "-servername", HOST, "-showcerts", "-verify", "5",
        )
        presented = _CERT_PATTERN.findall(output)[:_MAX_CERTS]
        lines.append(f"Сертификатов от сервера: <b>{len(presented)}</b>")
        for i, pem in enumerate(presented, start=1):
            code, details = await _run_openssl(
                "x509", "-noout", "-subject", "-issuer", "-dates",
                "-fingerprint", "-sha256", input_data=pem,
            )
            if code != 0:
                lines.append(f"Сертификат {i}: не удалось прочитать")
                continue
            fields = details.decode("utf-8", errors="replace").splitlines()
            lines.append(f"<b>Сертификат {i}</b>")
            for field in fields:
                if field.startswith(("subject=", "issuer=", "notBefore=", "notAfter=", "sha256 Fingerprint=", "SHA256 Fingerprint=")):
                    lines.append(f"<code>{_safe(field, 200)}</code>")
        match = re.search(rb"Verify return code:\s*(\d+)\s*\(([^\r\n)]*)\)", output)
        if match:
            lines.append(
                "OpenSSL: <code>" + _safe(match.group(1).decode() + " " +
                match.group(2).decode("utf-8", "replace"), 160) + "</code>"
            )
        elif not presented:
            lines.append("OpenSSL не получил цепочку: проверьте сеть и логи Bothost")
    except FileNotFoundError:
        lines.append("OpenSSL отсутствует в контейнере")
    except asyncio.TimeoutError:
        lines.append("OpenSSL: время подключения истекло")
    except Exception as exc:
        lines.append(f"OpenSSL: ошибка {_safe(type(exc).__name__)}")

    lines.append("<i>Только публичные сертификаты. SSL для запросов к бирже не отключён.</i>")
    return "\n".join(lines)[:3800]
