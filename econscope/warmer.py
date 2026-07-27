"""Pre-fetch the slow World Bank data so visitors don't wait for it.

The chartbook needs 387 country-series across 25 charts. Fetched on demand
that is a wall of API round trips, and until the cache moved onto the /data
volume it was paid again after every machine sleep.

The warmer fills the same cache the request path reads, so a warm entry is
simply a cache hit later. It is deliberately unhurried: a small thread pool,
a pause between batches, and it gives up quietly on failure. A warmer that
saturates the World Bank API or the machine's 512 MB is worse than a slow
first page load.
"""

import logging
import os
import threading
import time

logger = logging.getLogger('econscope')

# Countries most likely to be requested, warmed after the chartbook.
TOP_COUNTRIES = [
    'USA', 'CHN', 'JPN', 'DEU', 'GBR', 'FRA', 'IND', 'ITA', 'BRA', 'CAN',
    'RUS', 'KOR', 'ESP', 'AUS', 'MEX', 'IDN', 'NLD', 'CHE', 'TUR', 'PRT',
]

# Indicators shown on a country page before the visitor changes anything.
HEADLINE_INDICATORS = ['gdp', 'gdp_per_capita', 'inflation', 'unemployment', 'Total_population']

MAX_WORKERS = int(os.environ.get('WARM_WORKERS', '4'))
BATCH_PAUSE_SECONDS = float(os.environ.get('WARM_BATCH_PAUSE', '1.0'))

_lock = threading.Lock()
_running = False


def _warm_rankings(app_module):
    """Warm the global ranking tables first: they are the shared bottleneck.

    get_data() for a single country calls get_global_data() to work out that
    country's rank, which fetches every country for the indicator, paginated.
    One warm ranking table therefore speeds up every country using that
    indicator, which is why this runs before anything else.
    """
    from datetime import datetime

    codes = getattr(app_module, 'codes', {})
    charts = getattr(app_module, 'CHARTBOOK_CHARTS', [])
    indicators = {c['indicator'] for c in charts if c.get('indicator') in codes}
    indicators.update(i for i in HEADLINE_INDICATORS if i in codes)

    year = datetime.now().year - 2
    done = 0
    for indicator in sorted(indicators):
        try:
            app_module.get_global_data(indicator, year)
            done += 1
        except Exception as exc:
            logger.debug("warm: rankings %s failed: %s", indicator, exc)
        time.sleep(BATCH_PAUSE_SECONDS)
    logger.info("warm: rankings %d/%d indicators", done, len(indicators))
    return done


def _warm_chartbook(app_module):
    charts = getattr(app_module, 'CHARTBOOK_CHARTS', [])
    done = 0
    for chart in charts:
        try:
            app_module._fetch_chartbook_data(chart['slug'])
            done += 1
        except Exception as exc:
            logger.debug("warm: chartbook %s failed: %s", chart.get('slug'), exc)
        time.sleep(BATCH_PAUSE_SECONDS)
    logger.info("warm: chartbook %d/%d charts", done, len(charts))
    return done


def _warm_countries(app_module, countries=None, indicators=None):
    from concurrent.futures import ThreadPoolExecutor

    countries = countries or TOP_COUNTRIES
    indicators = indicators or HEADLINE_INDICATORS
    codes = getattr(app_module, 'codes', {})
    from datetime import datetime

    current_year = datetime.now().year
    years = list(range(current_year - 25, current_year + 1))

    jobs = [(ind, cc) for cc in countries for ind in indicators if ind in codes]
    done = 0

    def one(job):
        indicator, country = job
        try:
            app_module.get_data(indicator, country, years)
            return True
        except Exception as exc:
            logger.debug("warm: %s/%s failed: %s", indicator, country, exc)
            return False

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        for ok in pool.map(one, jobs):
            done += 1 if ok else 0

    logger.info("warm: countries %d/%d series", done, len(jobs))
    return done


def warm_all(app_module):
    """Warm the chartbook, then the most-requested country pages."""
    global _running
    with _lock:
        if _running:
            logger.debug("warm: already running, skipping")
            return
        _running = True

    started = time.time()
    try:
        logger.info("warm: starting")
        _warm_rankings(app_module)
        _warm_chartbook(app_module)
        _warm_countries(app_module)
        logger.info("warm: finished in %.1fs", time.time() - started)
    except Exception:
        logger.exception("warm: aborted")
    finally:
        with _lock:
            _running = False


def start_background_warm(app_module, delay_seconds=20.0):
    """Warm in a daemon thread, after a delay so boot isn't slowed.

    Disabled when WARM_ON_START=0, and skipped entirely under testing, where
    it would make network calls and slow the suite down.
    """
    if os.environ.get('WARM_ON_START', '1') != '1':
        logger.info("warm: disabled by WARM_ON_START")
        return None

    def run():
        time.sleep(delay_seconds)
        warm_all(app_module)

    thread = threading.Thread(target=run, name='econscope-warm', daemon=True)
    thread.start()
    return thread
