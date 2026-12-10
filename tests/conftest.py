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
