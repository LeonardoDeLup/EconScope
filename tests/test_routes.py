"""Smoke tests: every public page should render without a server error.

External data is stubbed so the suite is deterministic and offline.
"""

import pytest

PUBLIC_PAGES = [
    "/",
    "/about",
    "/map",
    "/compare",
    "/correlations",
    "/rankings",
    "/login",
    "/register",
    "/privacy_policy",
    "/cost-of-living",
    "/cost-of-living/compare",
    "/inflation-calculator",
    "/fire-calculator",
    "/economic-calendar",
    "/chartbook",
    "/stock-screener",
    "/policy-simulator",
    "/robots.txt",
]

LOGIN_REQUIRED_PAGES = [
    "/advanced-chart",
    "/portfolio",
    "/simulator",
    "/profile",
    "/admin/dashboard",
]


@pytest.fixture(autouse=True)
def stub_external(monkeypatch, fake_price_levels):
    from econscope import price_levels
    monkeypatch.setattr(price_levels, "get_price_levels",
                        lambda force_refresh=False: fake_price_levels)


@pytest.mark.parametrize("path", PUBLIC_PAGES)
def test_public_page_renders(client, path):
    response = client.get(path)
    assert response.status_code == 200, f"{path} returned {response.status_code}"


def test_price_levels_api_shape(client, fake_price_levels):
    payload = client.get("/api/price-levels").get_json()
    assert payload["base_country"] == "USA"
    assert "World Bank" in payload["source"]
    usa = next(c for c in payload["countries"] if c["country_code"] == "USA")
    assert usa["price_level_index"] == 100.0


def test_price_levels_api_degrades_gracefully(client, monkeypatch):
    from econscope import price_levels

    def boom(force_refresh=False):
        raise RuntimeError("World Bank unreachable")

    monkeypatch.setattr(price_levels, "get_price_levels", boom)
    response = client.get("/api/price-levels")
    assert response.status_code == 503
    assert "error" in response.get_json()


def test_cost_of_living_page_has_no_hardcoded_data(client):
    """The page used to ship a hardcoded array of invented figures."""
    body = client.get("/cost-of-living").get_data(as_text=True)
    assert "var CITIES" not in body
    assert "World Bank" in body


def test_salary_page_states_what_it_excludes(client):
    body = client.get("/cost-of-living/compare").get_data(as_text=True)
    assert "does not model taxes" in body.lower() or "not model taxes" in body.lower()


def test_unknown_page_is_404(client):
    assert client.get("/no-such-page-exists").status_code == 404


@pytest.mark.parametrize("path", LOGIN_REQUIRED_PAGES)
def test_private_page_redirects_anonymous_users(client, path):
    response = client.get(path, follow_redirects=False)
    assert response.status_code in (301, 302, 401, 403), \
        f"{path} served {response.status_code} to an anonymous user"
