"""Test configuration.

Two things this file has to get right, both of which bit us before:

1. The suite must never touch a real database. DATABASE_URL is pointed at a
   throwaway SQLite file before econscope.app is imported, so a developer's
   local instance/macroanalysis.db is left alone.

2. A developer's .env must not change the outcome. app.py calls load_dotenv()
   at import, so anything absent from os.environ gets filled in from .env.
   Setting these keys to empty strings up front blocks that: python-dotenv
   does not override a key that is already present, even when it is empty.
"""

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TEST_DB = os.path.join(tempfile.mkdtemp(prefix="econscope-tests-"), "test.db")

os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
os.environ["SECRET_KEY"] = "test-key-not-used-in-production"
os.environ["FLASK_ENV"] = "development"
os.environ["SKIP_INDICATOR_TEST"] = "1"
os.environ["FLASK_DEBUG"] = "1"

# The warmer makes real World Bank calls; keep it out of the suite.
os.environ["WARM_ON_START"] = "0"
os.environ["WARM_ON_SCHEDULE"] = "0"

# Cache to a throwaway directory, never the developer's or the volume's.
os.environ["DATA_CACHE_DIR"] = os.path.join(tempfile.mkdtemp(prefix="econscope-cache-"), "cache")

# Empty, not absent: absent would let .env supply a real value.
for _var in ("ADMIN_USERNAME", "ADMIN_EMAIL", "ADMIN_PASSWORD", "CONTACT_EMAIL"):
    os.environ[_var] = ""

os.environ.pop("FLY_APP_NAME", None)


@pytest.fixture(scope="session")
def app():
    from econscope.app import app as flask_app
    from econscope.models import db

    assert _TEST_DB in flask_app.config["SQLALCHEMY_DATABASE_URI"], (
        "tests are pointed at the wrong database: "
        f"{flask_app.config['SQLALCHEMY_DATABASE_URI']}"
    )

    flask_app.config["_SHIPPED_CSRF_ENABLED"] = flask_app.config["WTF_CSRF_ENABLED"]
    flask_app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    with flask_app.app_context():
        db.create_all()
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture(autouse=True)
def clean_users(app):
    """Each test starts with no users, so leftovers can't mask a failure."""
    from econscope.models import User, db

    with app.app_context():
        User.query.delete()
        db.session.commit()
    yield


@pytest.fixture
def fake_price_levels():
    """A small, fixed price level table so tests never touch the network."""
    return {
        "base_country": "USA",
        "base_label": "USA = 100",
        "base_year": 2025,
        "count": 3,
        "excluded_count": 0,
        "source": "World Bank International Comparison Program (CC BY 4.0)",
        "countries": [
            {"country_code": "CHE", "country": "Switzerland", "region": "Europe & Central Asia",
             "income_level": "High income", "price_level_index": 128.2, "data_year": 2025,
             "purchasing_power_index": 113.6, "gni_per_capita_ppp": 101000, "gni_year": 2024,
             "ppp_conversion_factor": 1.1, "exchange_rate": 0.88, "reliable": True},
            {"country_code": "USA", "country": "United States", "region": "North America",
             "income_level": "High income", "price_level_index": 100.0, "data_year": 2025,
             "purchasing_power_index": 100.0, "gni_per_capita_ppp": 89000, "gni_year": 2024,
             "ppp_conversion_factor": 1.0, "exchange_rate": 1.0, "reliable": True},
            {"country_code": "IND", "country": "India", "region": "South Asia",
             "income_level": "Lower middle income", "price_level_index": 22.8, "data_year": 2025,
             "purchasing_power_index": 13.0, "gni_per_capita_ppp": 11500, "gni_year": 2024,
             "ppp_conversion_factor": 19.9, "exchange_rate": 83.7, "reliable": True},
        ],
        "excluded": [],
    }
