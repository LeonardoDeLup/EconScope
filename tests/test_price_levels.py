"""Tests for the price level computation.

These exercise the maths and the guards, not the World Bank API: _fetch_indicator
is replaced with fixtures so the suite runs offline and deterministically.
"""

import pytest

from econscope import price_levels


def _series(values_by_country):
    """{'USA': {2025: 1.0}} -> the shape _fetch_indicator returns."""
    return {
        code: {"name": code, "by_year": dict(years)}
        for code, years in values_by_country.items()
    }


@pytest.fixture
def patched(monkeypatch):
    def install(ppp, fx, gni=None, metadata=None):
        payloads = {
            "PA.NUS.PRVT.PP": _series(ppp),
            "PA.NUS.FCRF": _series(fx),
            "NY.GNP.PCAP.PP.CD": _series(gni or {}),
        }
        monkeypatch.setattr(price_levels, "_fetch_indicator",
                            lambda ind, s, e: payloads[ind])
        monkeypatch.setattr(price_levels, "_fetch_country_metadata",
                            lambda: metadata or {})
        monkeypatch.setattr(price_levels, "_is_country", lambda c: True)
    return install


def test_base_country_is_exactly_100(patched):
    patched(ppp={"USA": {2025: 1.0}}, fx={"USA": {2025: 1.0}})
    result = price_levels._build(2020, 2025)
    usa = next(c for c in result["countries"] if c["country_code"] == "USA")
    assert usa["price_level_index"] == 100.0


def test_index_reflects_ppp_over_exchange_rate(patched):
    # CHE: 1.107 / 0.880 = 1.258 -> 125.8 against a US base of 1.0
    patched(
        ppp={"USA": {2025: 1.0}, "CHE": {2025: 1.107209}},
        fx={"USA": {2025: 1.0}, "CHE": {2025: 0.880441}},
    )
    result = price_levels._build(2020, 2025)
    che = next(c for c in result["countries"] if c["country_code"] == "CHE")
    assert che["price_level_index"] == pytest.approx(125.8, abs=0.2)


def test_years_are_paired_not_taken_independently(patched):
    """The bug this guards against put Argentina at 3.5 and Zimbabwe at 0.1.

    PPP is only current to 2021; the exchange rate runs to 2025 and has moved by
    a factor of 100. Taking each indicator's own latest year pairs 2021 PPP with
    2025 FX and produces nonsense. Both must come from 2021.
    """
    patched(
        ppp={"USA": {2025: 1.0}, "ARG": {2021: 50.0}},
        fx={"USA": {2025: 1.0}, "ARG": {2021: 100.0, 2025: 10000.0}},
    )
    result = price_levels._build(2015, 2025)
    arg = next(c for c in result["countries"] if c["country_code"] == "ARG")
    assert arg["data_year"] == 2021
    assert arg["price_level_index"] == pytest.approx(50.0)  # not 0.5


def test_implausible_indices_are_held_out(patched):
    patched(
        ppp={"USA": {2025: 1.0}, "ZWE": {2025: 0.001}, "IRN": {2025: 5.0}},
        fx={"USA": {2025: 1.0}, "ZWE": {2025: 1.0}, "IRN": {2025: 1.0}},
    )
    result = price_levels._build(2020, 2025)
    included = {c["country_code"] for c in result["countries"]}
    excluded = {c["country_code"] for c in result["excluded"]}
    assert "ZWE" in excluded and "IRN" in excluded
    assert "ZWE" not in included and "IRN" not in included
    assert result["excluded_count"] == 2


def test_aggregates_are_dropped(patched):
    patched(
        ppp={"USA": {2025: 1.0}, "EMU": {2025: 0.9}},
        fx={"USA": {2025: 1.0}, "EMU": {2025: 0.9}},
        metadata={"EMU": {"region": "Aggregates", "income_level": ""}},
    )
    result = price_levels._build(2020, 2025)
    assert "EMU" not in {c["country_code"] for c in result["countries"]}


def test_country_with_no_overlapping_year_is_skipped(patched):
    patched(
        ppp={"USA": {2025: 1.0}, "XXX": {2019: 1.0}},
        fx={"USA": {2025: 1.0}, "XXX": {2025: 1.0}},
    )
    result = price_levels._build(2020, 2025)
    assert "XXX" not in {c["country_code"] for c in result["countries"]}


def test_zero_exchange_rate_does_not_divide_by_zero(patched):
    patched(
        ppp={"USA": {2025: 1.0}, "BAD": {2025: 1.0}},
        fx={"USA": {2025: 1.0}, "BAD": {2025: 0.0}},
    )
    result = price_levels._build(2020, 2025)
    assert "BAD" not in {c["country_code"] for c in result["countries"]}


def test_purchasing_power_is_none_when_gni_missing(patched):
    patched(
        ppp={"USA": {2025: 1.0}, "NOG": {2025: 1.0}},
        fx={"USA": {2025: 1.0}, "NOG": {2025: 1.0}},
        gni={"USA": {2024: 89000.0}},
    )
    result = price_levels._build(2020, 2025)
    nog = next(c for c in result["countries"] if c["country_code"] == "NOG")
    assert nog["purchasing_power_index"] is None
