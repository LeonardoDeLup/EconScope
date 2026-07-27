# Contributing to EconScope

Thanks for taking a look. Issues and pull requests are both welcome.

## Getting set up

```bash
git clone https://github.com/PenguinsAreSuperCool/EconScope.git
cd EconScope
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # set SECRET_KEY; API keys are optional
python run.py
```

Run the checks before opening a pull request:

```bash
ruff check .
SKIP_INDICATOR_TEST=1 FLASK_DEBUG=1 pytest -q
```

`SKIP_INDICATOR_TEST=1` skips probing ~178 World Bank endpoints at startup,
which makes the suite fast and offline. CI runs the same two commands.

## Where help is most useful

**Splitting `app.py` into blueprints.** It is pretty big. The natural seams are macro data, portfolio and paper trading, the policy simulator, the calculators and admin. Small incremental extractions are much easier to review than one large move.
