"""Guards that must not regress: they are the difference between a public
repository and a public vulnerability."""

import os

import pytest

from econscope.app import DEV_SECRET_KEY, is_production, resolve_secret_key

# resolve_secret_key takes the environment as an argument rather than reading
# os.environ, so these cases don't depend on the developer's .env and don't
# need importlib.reload (which re-runs load_dotenv and undoes the setup).


@pytest.mark.parametrize("env", [
    {"FLY_APP_NAME": "prod"},
    {"FLASK_ENV": "production"},
])
def test_production_refuses_to_start_without_secret_key(env):
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        resolve_secret_key(env)


def test_production_accepts_an_explicit_key():
    assert resolve_secret_key({"FLY_APP_NAME": "prod", "SECRET_KEY": "abc"}) == "abc"


def test_development_falls_back_to_a_labelled_dev_key():
    assert resolve_secret_key({}) is None          # caller substitutes the dev key
    assert "insecure" in DEV_SECRET_KEY
    assert not is_production({})


def test_running_app_has_a_secret_key(app):
    assert app.config["SECRET_KEY"]


@pytest.mark.parametrize(
    "identifier,password",
    [
        ("admin", "change_this_password_in_env_file"),
        ("admin@example.com", "change_this_password_in_env_file"),
        ("admin", "admin"),
        ("admin", ""),
    ],
)
def test_no_admin_backdoor_when_env_unset(client, identifier, password):
    """With no ADMIN_* vars, the old hardcoded defaults must not grant access."""
    response = client.post(
        "/login",
        data={"identifier": identifier, "password": password},
        follow_redirects=False,
    )
    assert "/admin" not in response.headers.get("Location", "")


def test_admin_user_is_not_auto_created_by_a_failed_login(client, app):
    from econscope.models import User

    client.post("/login", data={"identifier": "admin",
                                "password": "change_this_password_in_env_file"})
    with app.app_context():
        assert User.query.filter(User.username.ilike("admin")).first() is None


def test_session_cookie_flags(app):
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_csrf_is_enabled_by_default(app):
    """The suite disables CSRF to post forms; assert on the shipped default."""
    assert app.config["_SHIPPED_CSRF_ENABLED"] is True


def test_no_personal_email_is_hardcoded_in_templates():
    """The contact address comes from CONTACT_EMAIL, not from the source."""
    import pathlib
    import re

    templates = pathlib.Path(__file__).resolve().parent.parent / "econscope" / "templates"
    pattern = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    offenders = []
    for template in templates.glob("*.html"):
        for match in pattern.findall(template.read_text(encoding="utf-8")):
            if match.endswith("example.com") or "@media" in match:
                continue
            offenders.append(f"{template.name}: {match}")
    assert not offenders, f"hardcoded email addresses found: {offenders}"


def test_contact_email_renders_when_configured(app, client):
    app.config["CONTACT_EMAIL"] = "contact@example.org"
    try:
        body = client.get("/privacy_policy").get_data(as_text=True)
        assert "contact@example.org" in body
    finally:
        app.config["CONTACT_EMAIL"] = ""


def test_privacy_page_degrades_without_contact_email(app, client):
    app.config["CONTACT_EMAIL"] = ""
    body = client.get("/privacy_policy").get_data(as_text=True)
    assert "operator of this site" in body


def test_no_env_file_is_readable_from_the_package():
    """The Dockerfile used to COPY .env into the image. Make sure nothing
    reintroduces a committed secrets file inside the package."""
    package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert not os.path.exists(os.path.join(package_dir, "econscope", ".env"))
