from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from plexadm import audit
from plexadm.config import FileSinkConfig, LoggingConfig


@pytest.fixture(autouse=True)
def _isolate_from_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep tests away from the real ~/.plexconfig.ini and whatever audit sink it names.

    Real bug found live: tests that go through cli.main() configured auditing from the user's
    config, so `make test` wrote fake `library_scan` events into the production OpenSearch index.
    """
    log_path = tmp_path / "audit.log"
    config_path = tmp_path / "plexconfig.ini"
    config_path.write_text(f"[logging]\nsink = file\n\n[logging.file]\npath = {log_path}\n", encoding="utf-8")
    monkeypatch.setenv("PLEXADM_CONFIG", str(config_path))
    monkeypatch.delenv("PLEXADM_COMP_CONFLICT_GUARD", raising=False)
    audit.configure(LoggingConfig(sink="file", file=FileSinkConfig(path=log_path)))
    # The count is process-wide, so a test that provokes a write failure would fail later main() calls.
    monkeypatch.setattr(audit, "_FAILURE_COUNT", 0)
    yield
    audit.configure(LoggingConfig(sink="file", file=FileSinkConfig(path=log_path)))
