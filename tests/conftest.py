import pytest


@pytest.fixture(autouse=True)
def daytime(monkeypatch, tmp_path_factory):
    """Night quiet (sommus/night.py) follows the clock: pin it off so tests don't depend on the hour they run, and
    keep its goodnight flag out of the real data folder. Tests about night set `night.FORCED = None`."""
    from sommus import night

    monkeypatch.setattr(night, "FORCED", False)
    folder = tmp_path_factory.mktemp("night")
    monkeypatch.setattr(night, "default_data_dir", lambda: folder)


@pytest.fixture(autouse=True)
def nothing_said_unasked(monkeypatch):
    """No model writes nudges in tests (sommus/initiative.py), and the server's tick doesn't start conversations from
    whatever is in the real vault today. Tests about either set them back."""
    from sommus import initiative, server

    async def no_check_in(self, now):
        return None

    monkeypatch.setattr(initiative, "OFFLINE", True)
    monkeypatch.setattr(server.Server, "check_in", no_check_in)
