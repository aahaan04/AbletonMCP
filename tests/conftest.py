import pytest


@pytest.fixture(autouse=True)
def _isolated_state_dir(tmp_path, monkeypatch):
    """Recorded edition limits go to a temp folder, never ~/.ableton-mcp."""
    monkeypatch.setenv("ABLETON_MCP_STATE_DIR", str(tmp_path / "state"))
