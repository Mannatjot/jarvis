import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _memory_in_a_temp_file(tmp_path, monkeypatch):
    """Tests never touch the user's real memory (data/memory.db), even ones using the real settings."""
    from config.settings import MemorySettings
    monkeypatch.setattr(MemorySettings, "path", lambda self, root, data: tmp_path / "test-memory.db")


@pytest.fixture(autouse=True)
def _audit_in_a_temp_folder(tmp_path, monkeypatch):
    """Tests never write the user's real action log (data/audit), which the dashboard shows as what JARVIS did."""
    from config.settings import Settings
    from security.audit_logger import AuditLogger
    real = (Settings().paths.data / "audit").resolve()
    init = AuditLogger.__init__

    def redirected(self, directory):
        if Path(directory).resolve() == real:
            directory = tmp_path / "audit"
        init(self, directory)

    monkeypatch.setattr(AuditLogger, "__init__", redirected)


@pytest.fixture(autouse=True)
def _permission_rules_in_a_temp_folder(tmp_path, monkeypatch):
    """Tests never read or write the user's real Permissions rules (data/permissions.json)."""
    from config.settings import Settings
    from security.tighter_rules import TighterRules
    real = (Settings().paths.data / "permissions.json").resolve()
    init = TighterRules.__init__

    def redirected(self, path):
        if Path(path).resolve() == real:
            path = tmp_path / "permissions.json"
        init(self, path)

    monkeypatch.setattr(TighterRules, "__init__", redirected)
