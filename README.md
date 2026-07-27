# EconScope

**Explore, compare and forecast macroeconomic data for nearly every country in the world.**

[econscope.xyz](https://econscope.xyz)

EconScope pulls indicators from the World Bank, joins them with IMF forecasts, and renders
them as interactive charts, rankings and correlations. It began as a CS50 final project
called MacroAnalysis and has since grown into a full economic analysis toolkit.

---

## Features

**Macroeconomic data**

- Interactive world map for country selection, with a search box that accepts `US`, `U.S.`, `United States`, `United States of America` and similar variants
- Dozens of World Bank indicators, fetched concurrently via a `ThreadPoolExecutor`
- Resizable, draggable Plotly charts
- Multi-country and multi-indicator comparison
- Correlation analysis between any two indicators, within or across countries
- Country rankings for any supported indicator and year
- Country profile pages and an embeddable chartbook
- Economic calendar of data releases and central bank decisions

**Calculators and tools**

- Inflation calculator driven by real CPI series
- Cost-of-living and PPP comparison between countries
- FIRE (financial independence) calculator with country-specific inputs
- Policy simulator with regression models (linear, ElasticNet, random forest)

**Markets** *(requires free API keys — see Configuration)*

- Stock screener and advanced charting
- Portfolio tracking and a paper-trading simulator
- Crypto prices and search
- News headlines on country pages

**Accounts**

- Registration, login, activity history
- Admin dashboard with usage analytics

---

## Tech stack

Flask · SQLAlchemy · Flask-Login · Flask-Migrate · Plotly · scikit-learn · pandas · APScheduler · gunicorn/gevent · SQLite or Postgres · deployed on Fly.io

---

## Running locally

Requires Python 3.10+.

```bash
git clone https://github.com/PenguinsAreSuperCool/EconScope.git
cd EconScope

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Set SECRET_KEY in .env — see the instructions in that file.
# Every API key is optional; the macro features work without any of them.

python run.py
```

The app starts on <http://localhost:5555> and creates a SQLite database at
`econscope/instance/macroanalysis.db` on first run.

### With Docker

```bash
docker build -t econscope .
docker run -p 8080:8080 --env-file .env -v econscope_data:/data econscope
```

Configuration is passed at runtime — no secrets are baked into the image.

---

## Configuration

All settings come from environment variables. `.env.example` documents each one.

| Variable | Required | Purpose |
|---|---|---|
| `SECRET_KEY` | **Yes** | Signs session cookies. Must stay stable across restarts. |
| `DATABASE_URL` | No | Postgres connection string. Defaults to local SQLite. |
| `PORT`, `FLASK_ENV`, `FLASK_DEBUG` | No | Flask runtime settings. |
| `CONTACT_EMAIL` | No | Address shown on the About and Privacy pages. Both omit it when unset. Set it if you deploy publicly. |
| `ADMIN_USERNAME`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` | No | Creates an admin account on first start when all three are set. |
| `FINNHUB_API_KEY` | No | Stock quotes and company profiles. |
| `TWELVE_DATA_API_KEY` | No | Equity time series fallback. |
| `FMP_API_KEY` | No | Index quotes and historical prices. |
| `NEWSAPI_KEY` | No | Country news headlines. |
| `COINGECKO_KEY` | No | Crypto prices. |
| `BASE_URL` | No | Absolute base URL for sitemap entries. Defaults to the upstream site. |
| `DATA_CACHE_DIR` | No | Where cached World Bank data is written. Defaults to `/data/cache` when a volume is mounted. |
| `WARM_ON_START`, `WARM_ON_SCHEDULE`, `WARM_INTERVAL_HOURS` | No | Control cache pre-warming. See Caching below. |
| `WARM_WORKERS`, `WARM_BATCH_PAUSE` | No | How hard the warmer hits the World Bank API. |

### Security notes for self-hosting

- `SECRET_KEY` is **required in production**. The app refuses to start without it rather than generating a throwaway key, which would log every user out on each restart and break multi-worker deployments.
- The admin login path is **disabled unless `ADMIN_USERNAME`, `ADMIN_EMAIL` and `ADMIN_PASSWORD` are all set**. There are no default admin credentials.
- Never bake a `.env` into the container image. Pass configuration at runtime.

---

## Caching

World Bank data is slow to fetch, so it is cached aggressively.

**The cache must live on persistent storage.** It defaults to `/data/cache`
when a volume is mounted there, and falls back to a local directory otherwise.
On Fly.io with `min_machines_running = 0` the machine stops whenever the site
is idle, and anything not on the volume is lost — which previously meant almost
every visitor paid a cold fetch.

A background warmer pre-fetches the expensive data shortly after boot and then
every `WARM_INTERVAL_HOURS`, in this order:

1. **Ranking tables** — the shared bottleneck. Ranking one country requires
   fetching every country for that indicator, so one warm table speeds up every
   country page using it.
2. **The chartbook** — 25 charts, 387 country-series.
3. **Headline indicators for the most-requested countries.**

It is deliberately unhurried (a small thread pool, a pause between batches) and
gives up quietly if the World Bank is unavailable. Set `WARM_ON_START=0` to
disable it entirely — useful in development.

---

## Deploying

The included `fly.toml` targets [Fly.io](https://fly.io) and is specific to the
upstream deployment. If you are forking, change at least:

- `app` — the Fly application name, which must be globally unique
- `primary_region` — currently `cdg` (Paris)
- `[[mounts]] source` — the volume name backing the SQLite database at `/data`

Set `BASE_URL` to your own domain so generated sitemaps point at your site.
Note that `econscope.xyz` is also hardcoded in the SEO metadata and
schema.org blocks inside the templates, and in `static/robots.txt`. If you are
running a public fork, search and replace it — otherwise your canonical URLs
and structured data will point back here. Making that a single setting is an
open issue.

Then set your secrets and deploy:

```bash
fly secrets set SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
fly deploy
```

The image is a plain Flask container, so it also runs on any host that can
build a Dockerfile.

---

## Project layout

```
econscope/
├── app.py            all routes and view logic
├── models.py         SQLAlchemy models
├── forms.py          WTForms definitions
├── utils.py          CoinGecko helpers
├── init_db.py        create tables from scratch
├── migrations/       Alembic schema history
├── templates/        Jinja2 templates
└── static/           CSS, JS and bundled datasets
Dockerfile            container image
docker-entrypoint.sh  migrate, then start gunicorn
fly.toml              Fly.io deployment config
run.py                local development entry point
```

`app.py` is currently a single large module. Splitting it into Flask blueprints
is the main planned refactor — see [Contributing](#contributing).

---

## Data sources and attribution

- **World Bank Open Data** — indicator time series, rankings, and the PPP figures behind the salary equivalence calculator. Licensed [CC BY 4.0](https://datacatalog.worldbank.org/public-licenses).
- **IMF World Economic Outlook** — forecasts.
- Market, crypto and news data come from the third-party APIs listed above, each under its own terms of service.

Cost-of-living comparisons use the World Bank International Comparison Program:
`PA.NUS.PRVT.PP` (consumption PPP conversion factor) divided by `PA.NUS.FCRF`
(official exchange rate), indexed to the United States. See
[`econscope/price_levels.py`](econscope/price_levels.py) for the derivation and
its caveats, and [`econscope/static/data/README.md`](econscope/static/data/README.md)
for the provenance of the remaining bundled file.

Cached World Bank responses in `econscope/rankings_cache/` are generated at runtime and are not committed.

---

## Running the checks

```bash
ruff check .
SKIP_INDICATOR_TEST=1 FLASK_DEBUG=1 pytest -q
```

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).
Areas that would help most:

1. Splitting `app.py` into blueprints by domain — the largest open item

---

## License

[MIT](LICENSE) © Leonardo Lupchinski
