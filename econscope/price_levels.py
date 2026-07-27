"""Comparative price levels and purchasing power, from World Bank ICP data.

Everything here derives from three World Bank indicators, all published under
CC BY 4.0 and therefore citable and redistributable:

    PA.NUS.PRVT.PP    PPP conversion factor, household final consumption
                      expenditure (local currency units per international $)
    PA.NUS.FCRF       Official exchange rate (local currency units per US$,
                      period average)
    NY.GNP.PCAP.PP.CD GNI per capita, PPP (current international $)

The comparative price level of a country is the ratio of its consumption PPP
conversion factor to its market exchange rate:

    price_level_ratio = PA.NUS.PRVT.PP / PA.NUS.FCRF

That ratio answers "how many dollars does it take to buy, in this country,
what one dollar buys in the base country". Normalising it against a base
country and multiplying by 100 gives the familiar index where the base = 100.
A country at 130 is about 30% more expensive than the base; a country at 60 is
about 40% cheaper.

This is the same construction the World Bank used for its now-archived
"price level ratio" indicator (PA.NUS.PPPC.RF), rebuilt from the two
underlying series that are still maintained.

Caveats:

* These are national averages. They say nothing about individual cities, and
  the gap between a capital and a rural area can be larger than the gap
  between two countries.
* PPP conversion factors are benchmarked periodically by the International
  Comparison Program and extrapolated between benchmarks, so recent years are
  estimates rather than fresh price surveys.
* Exchange rates are period averages, so the index moves with the currency.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import requests

WORLD_BANK_API = "https://api.worldbank.org/v2"
USER_AGENT = "EconScope"

INDICATORS = {
    "ppp_private_consumption": "PA.NUS.PRVT.PP",
    "exchange_rate": "PA.NUS.FCRF",
    "gni_per_capita_ppp": "NY.GNP.PCAP.PP.CD",
}

BASE_COUNTRY = "USA"

LOOKBACK_YEARS = 6

# Where the official exchange rate diverges sharply from the rate people
# actually transact at, the index is arithmetically correct but meaningless.
# Zimbabwe and Argentina have both landed below 5, Iran above 350.
PLAUSIBLE_MIN = 15.0
PLAUSIBLE_MAX = 200.0

CACHE_TTL_SECONDS = 7 * 24 * 60 * 60

_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rankings_cache")
_CACHE_PATH = os.path.join(_CACHE_DIR, "price_levels.json")

# In-process memo so repeated requests in one worker don't re-read the file.
_memo: dict[str, Any] | None = None
_memo_at: float = 0.0


def _fetch_indicator(indicator: str, start_year: int, end_year: int) -> dict[str, dict[str, Any]]:
    """Return {iso3: {'name': str, 'by_year': {year: value}}} for one indicator.

    The full year map is kept rather than just the latest value, because the
    price level is only meaningful when its numerator and denominator come
    from the same year. Pairing a 2021 PPP factor with a 2025 exchange rate
    produces nonsense for any country with meaningful inflation.
    """
    url = (
        f"{WORLD_BANK_API}/country/all/indicator/{indicator}"
        f"?format=json&date={start_year}:{end_year}&per_page=20000"
    )
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    response.raise_for_status()
    payload = response.json()

    if not isinstance(payload, list) or len(payload) < 2 or not payload[1]:
        raise ValueError(f"Unexpected World Bank response for {indicator}")

    series: dict[str, dict[str, Any]] = {}
    for row in payload[1]:
        iso3 = row.get("countryiso3code")
        value = row.get("value")
        if not iso3 or value is None:
            continue
        try:
            year = int(row["date"])
            value = float(value)
        except (TypeError, ValueError, KeyError):
            continue
        entry = series.setdefault(iso3, {"name": row["country"]["value"], "by_year": {}})
        entry["by_year"][year] = value
    return series


def _fetch_country_metadata() -> dict[str, dict[str, str]]:
    """Return {iso3: {'region': str, 'income_level': str}}; aggregates have region 'Aggregates'."""
    url = f"{WORLD_BANK_API}/country?format=json&per_page=400"
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or len(payload) < 2 or not payload[1]:
        return {}
    return {
        row["id"]: {
            "region": (row.get("region") or {}).get("value", "").strip(),
            "income_level": (row.get("incomeLevel") or {}).get("value", "").strip(),
        }
        for row in payload[1]
        if row.get("id")
    }


def _is_country(iso3: str) -> bool:
    """Filter out World Bank aggregates such as 'Euro area' or 'Arab World'."""
    try:
        import pycountry

        return pycountry.countries.get(alpha_3=iso3) is not None
    except Exception:
        return len(iso3) == 3


def _latest_common_year(*year_maps: dict[int, float]) -> int | None:
    shared = set(year_maps[0])
    for other in year_maps[1:]:
        shared &= set(other)
    return max(shared) if shared else None


def _build(start_year: int, end_year: int) -> dict[str, Any]:
    series = {key: _fetch_indicator(ind, start_year, end_year) for key, ind in INDICATORS.items()}

    try:
        metadata = _fetch_country_metadata()
    except Exception:
        metadata = {}

    ppp = series["ppp_private_consumption"]
    fx = series["exchange_rate"]
    gni = series["gni_per_capita_ppp"]

    if BASE_COUNTRY not in ppp or BASE_COUNTRY not in fx:
        raise ValueError(f"Base country {BASE_COUNTRY} missing from World Bank response")

    base_year = _latest_common_year(ppp[BASE_COUNTRY]["by_year"], fx[BASE_COUNTRY]["by_year"])
    if base_year is None:
        raise ValueError("No year with both PPP and exchange rate data for the base country")
    base_ratio = ppp[BASE_COUNTRY]["by_year"][base_year] / fx[BASE_COUNTRY]["by_year"][base_year]

    base_gni_years = gni.get(BASE_COUNTRY, {}).get("by_year", {})
    base_gni = base_gni_years.get(max(base_gni_years)) if base_gni_years else None

    countries: list[dict[str, Any]] = []
    for iso3, ppp_row in ppp.items():
        if not _is_country(iso3) or iso3 not in fx:
            continue

        year = _latest_common_year(ppp_row["by_year"], fx[iso3]["by_year"])
        if year is None:
            continue

        fx_value = fx[iso3]["by_year"][year]
        if not fx_value:
            continue

        meta = metadata.get(iso3, {})
        if meta.get("region") == "Aggregates":
            continue

        ratio = ppp_row["by_year"][year] / fx_value
        index = round(100 * ratio / base_ratio, 1)

        record: dict[str, Any] = {
            "country_code": iso3,
            "country": ppp_row["name"],
            "region": meta.get("region") or "Other",
            "income_level": meta.get("income_level") or "",
            "price_level_index": index,
            "ppp_conversion_factor": ppp_row["by_year"][year],
            "exchange_rate": fx_value,
            "data_year": year,
            "reliable": PLAUSIBLE_MIN <= index <= PLAUSIBLE_MAX,
        }

        gni_years = gni.get(iso3, {}).get("by_year", {})
        if gni_years and base_gni:
            gni_year = max(gni_years)
            record["purchasing_power_index"] = round(100 * gni_years[gni_year] / base_gni, 1)
            record["gni_per_capita_ppp"] = round(gni_years[gni_year])
            record["gni_year"] = gni_year
        else:
            record["purchasing_power_index"] = None
            record["gni_per_capita_ppp"] = None
            record["gni_year"] = None

        countries.append(record)

    countries.sort(key=lambda c: c["price_level_index"], reverse=True)
    reliable = [c for c in countries if c["reliable"]]

    return {
        "base_country": BASE_COUNTRY,
        "base_label": f"{BASE_COUNTRY} = 100",
        "base_year": base_year,
        "generated_at": int(time.time()),
        "source": "World Bank International Comparison Program (CC BY 4.0)",
        "indicators": INDICATORS,
        "count": len(reliable),
        "excluded_count": len(countries) - len(reliable),
        "countries": reliable,
        "excluded": [
            {"country_code": c["country_code"], "country": c["country"],
             "price_level_index": c["price_level_index"], "data_year": c["data_year"]}
            for c in countries if not c["reliable"]
        ],
    }


def _read_cache() -> dict[str, Any] | None:
    try:
        with open(_CACHE_PATH, encoding="utf-8") as handle:
            cached = json.load(handle)
    except (OSError, ValueError):
        return None
    if time.time() - cached.get("generated_at", 0) > CACHE_TTL_SECONDS:
        return None
    return cached


def _write_cache(data: dict[str, Any]) -> None:
    try:
        os.makedirs(_CACHE_DIR, exist_ok=True)
        tmp = _CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, _CACHE_PATH)
    except OSError:
        pass


def get_price_levels(force_refresh: bool = False) -> dict[str, Any]:
    """Return the comparative price level table, using cache where possible.

    Falls back to a stale cache if the World Bank API is unreachable, so a
    transient upstream outage degrades freshness rather than breaking the page.
    """
    global _memo, _memo_at

    if not force_refresh and _memo and time.time() - _memo_at < CACHE_TTL_SECONDS:
        return _memo

    if not force_refresh:
        cached = _read_cache()
        if cached:
            _memo, _memo_at = cached, time.time()
            return cached

    from datetime import datetime

    end_year = datetime.now().year
    try:
        data = _build(end_year - LOOKBACK_YEARS, end_year)
    except Exception:
        try:
            with open(_CACHE_PATH, encoding="utf-8") as handle:
                stale = json.load(handle)
            stale["stale"] = True
            return stale
        except (OSError, ValueError):
            raise

    _write_cache(data)
    _memo, _memo_at = data, time.time()
    return data
