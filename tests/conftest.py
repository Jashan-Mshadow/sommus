import pytest


@pytest.fixture(autouse=True)
def daytime(monkeypatch, tmp_path_factory):
    """Night quiet (sommus/night.py) follows the clock: pin it off so tests don't depend on the hour they run, and
    keep its goodnight flag out of the real data folder. Tests about night set `night.FORCED = None`."""
    from sommus import night

    monkeypatch.setattr(night, "FORCED", False)
    folder = tmp_path_factory.mktemp("night")
    monkeypatch.setattr(night, "default_data_dir", lambda: folder)
