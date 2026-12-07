"""The web app sends its security headers on every path (web/next.config.js).
A rendered check needs a running Next server; this pins the configuration."""
from __future__ import annotations

from pathlib import Path

CONFIG = (Path(__file__).resolve().parents[1] / "web" / "next.config.js").read_text()


def test_every_path_gets_the_security_headers():
    assert 'source: "/:path*"' in CONFIG
    for header, must in {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Strict-Transport-Security": "max-age=63072000",
        "Content-Security-Policy": "frame-ancestors 'none'",
        "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
    }.items():
        line = next(ln for ln in CONFIG.splitlines() if f'"{header}"' in ln or f"key: \"{header}\"" in ln)
        block = CONFIG[CONFIG.index(line):CONFIG.index(line) + 400]
        assert must in block, header
    csp = CONFIG[CONFIG.index('"Content-Security-Policy"'):]
    for directive in ("object-src 'none'", "base-uri 'self'"):
        assert directive in csp[:400]
