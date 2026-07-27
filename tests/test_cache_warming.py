"""Tests for persistent cache location and the warmer.

The warmer is exercised with stubs; it must never make real World Bank calls
from the suite.
"""

import os

import pytest

from econscope import storage, warmer


def test_cache_root_prefers_the_configured_directory(monkeypatch, tmp_path):
    target = tmp_path / "configured"
    monkeypatch.setenv("DATA_CACHE_DIR", str(target))
    assert storage.cache_root() == str(target)
    assert target.is_dir()


def test_cache_root_falls_back_when_unwritable(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_CACHE_DIR", "/proc/definitely-not-writable")
    root = storage.cache_root()
    assert os.path.isdir(root)
    assert "definitely-not-writable" not in root


def test_subdir_is_created_under_the_root(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_CACHE_DIR", str(tmp_path / "c"))
    path = storage.subdir("rankings")
    assert os.path.isdir(path)
    assert path.startswith(str(tmp_path / "c"))


def test_flask_cache_is_filesystem_backed(app):
    """SimpleCache is wiped whenever the machine sleeps, which on Fly is
    whenever the site is idle. The cache must be on disk."""
    assert app.config["CACHE_TYPE"] == "FileSystemCache"
    assert os.path.isdir(app.config["CACHE_DIR"])


class _StubApp:
    """Minimal stand-in exposing what the warmer reaches for."""

    CHARTBOOK_CHARTS = [
        {"slug": "a", "indicator": "gdp"},
        {"slug": "b", "indicator": "inflation"},
    ]
    codes = {"gdp": "X", "inflation": "Y", "unemployment": "Z"}

    def __init__(self, fail=False):
        self.fail = fail
        self.charts_fetched = []
        self.series_fetched = []
        self.rankings_fetched = []

    def _fetch_chartbook_data(self, slug):
        if self.fail:
            raise RuntimeError("upstream down")
        self.charts_fetched.append(slug)
        return {"USA": []}

    def get_data(self, indicator, country, years):
        self.series_fetched.append((indicator, country))
        return {}

    def get_global_data(self, indicator, year):
        self.rankings_fetched.append(indicator)
        return {}


@pytest.fixture(autouse=True)
def no_sleeping(monkeypatch):
    monkeypatch.setattr(warmer.time, "sleep", lambda *_: None)


def test_warm_rankings_covers_chartbook_and_headline_indicators():
    stub = _StubApp()
    warmer._warm_rankings(stub)
    assert "gdp" in stub.rankings_fetched
    assert "inflation" in stub.rankings_fetched
    # only indicators present in codes are attempted
    assert all(i in stub.codes for i in stub.rankings_fetched)


def test_warm_chartbook_visits_every_chart():
    stub = _StubApp()
    warmer._warm_chartbook(stub)
    assert stub.charts_fetched == ["a", "b"]


def test_warm_countries_only_requests_known_indicators(monkeypatch):
    monkeypatch.setattr(warmer, "TOP_COUNTRIES", ["USA", "DEU"])
    monkeypatch.setattr(warmer, "HEADLINE_INDICATORS", ["gdp", "not_an_indicator"])
    stub = _StubApp()
    warmer._warm_countries(stub)
    assert sorted(stub.series_fetched) == [("gdp", "DEU"), ("gdp", "USA")]


def test_warm_all_survives_upstream_failure():
    """A broken World Bank must not take the app down."""
    stub = _StubApp(fail=True)
    warmer.warm_all(stub)  # must not raise


def test_warm_all_does_not_run_concurrently(monkeypatch):
    stub = _StubApp()
    calls = []
    monkeypatch.setattr(warmer, "_warm_rankings", lambda m: calls.append("r"))
    monkeypatch.setattr(warmer, "_warm_chartbook", lambda m: calls.append("c"))

    def reentrant(_module):
        warmer.warm_all(stub)  # should be refused while the first is running
        calls.append("s")

    monkeypatch.setattr(warmer, "_warm_countries", reentrant)
    warmer.warm_all(stub)
    assert calls == ["r", "c", "s"]


def test_background_warm_is_disabled_by_env(monkeypatch):
    monkeypatch.setenv("WARM_ON_START", "0")
    assert warmer.start_background_warm(_StubApp()) is None
