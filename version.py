"""Auvren's version: the one place it is written.

The server reports it (`/api/health`), and packaging/build.ps1 hands it to
the installer (`ISCC /DAppVersion=...`), which records it in Windows'
installed-programs list. The installer reads that back on an upgrade to
know whether the copy it is replacing understands `auvren-cli --quit`
(0.6.0 and later) — so raise it with every release.
"""
__version__ = "0.6.0"
