import pytest

from unknownplayer import store


@pytest.fixture(autouse=True)
def sample_project(tmp_path, monkeypatch):
    """Never run the test suite with the operator's real project settings."""
    settings = tmp_path / "sample.json"
    settings.write_text(
        '{"name":"Test","url":"https://example.invalid/","version":"1",'
        '"policy":"public","safe":true}'
    )
    monkeypatch.setattr(store, "PILOT_FILE", settings)
    return settings
