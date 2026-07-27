import hmac
import json
import logging
import os
import re
import signal
import sys
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from itertools import combinations

import numpy as np
import pandas as pd
import pycountry
import requests
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_caching import Cache
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect
from sklearn.linear_model import ElasticNet
from sklearn.metrics import r2_score
from sklearn.preprocessing import StandardScaler
from sqlalchemy import func

from .utils import get_coingecko_history, get_coingecko_price, get_trending_coins, search_coingecko_coins

load_dotenv()

from econscope import price_levels, storage
from econscope.forms import LoginForm, RegistrationForm
from econscope.models import (
    ActivityLog,
    PaperHolding,
    PaperPortfolio,
    PolicySimulationModel,
    StockHolding,
    StockPortfolio,
    User,
    db,
)

logging.basicConfig(
    level=os.environ.get('LOG_LEVEL', 'INFO').upper(),
    format='%(asctime)s %(levelname)-8s %(name)s: %(message)s',
)
logger = logging.getLogger('econscope')

FINNHUB_API_KEY = os.environ.get('FINNHUB_API_KEY')
TWELVE_DATA_API_KEY = os.environ.get('TWELVE_DATA_API_KEY')
FMP_API_KEY = os.environ.get('FMP_API_KEY')
NEWSAPI_KEY = os.environ.get('NEWSAPI_KEY')

def get_fmp_price(symbol):
    if not FMP_API_KEY:
        return None
    url = f'https://financialmodelingprep.com/api/v3/quote/{symbol}?apikey={FMP_API_KEY}'
    logger.info(url)
    try:
        response = requests.get(url, timeout=10)
        logger.info(response)
        logger.info(response.status_code)
        if response.status_code == 200:
            data = response.json()
            logger.info(data)
            if isinstance(data, list) and data and 'price' in data[0]:
                return data[0]['price']
        return None
    except Exception:
        return None

def get_fmp_history(symbol, start_date, end_date):
    if not FMP_API_KEY:
        return []
    url = f"https://financialmodelingprep.com/api/v3/historical-price-full/{symbol}?from={start_date.strftime('%Y-%m-%d')}&to={end_date.strftime('%Y-%m-%d')}&apikey={FMP_API_KEY}"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            if 'historical' in data:
                result = [
                    {'date': v['date'], 'close': float(v['close'])}
                    for v in reversed(data['historical'])
                ]
                if not result:
                    return [{'error': 'No data available for this symbol and range (FMP).'}]
                return result
            elif 'Error Message' in data:
                return [{'error': data['Error Message']}]
        return [{'error': 'No data available for this symbol and range (FMP).'}]
    except Exception:
        return [{'error': 'Error fetching data from FMP.'}]

def get_finnhub_price(symbol):
    if not FINNHUB_API_KEY:
        return None
    url = f'https://finnhub.io/api/v1/quote?symbol={symbol.upper()}&token={FINNHUB_API_KEY}'
    try:
        response = requests.get(url, timeout=5)
        if response.status_code == 200:
            data = response.json()
            return data.get('c')
        else:
            return None
    except Exception:
        return None


try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler = BackgroundScheduler()

    def update_stock_prices():
        """Background task to update stock and cryptocurrency prices"""
        with app.app_context():
            holdings = StockHolding.query.all()

            crypto_holdings = []
            stock_holdings = []

            for holding in holdings:
                if holding.is_crypto:
                    crypto_holdings.append(holding)
                else:
                    stock_holdings.append(holding)

            paper_holdings = PaperHolding.query.all()
            for holding in paper_holdings:
                if holding.is_crypto:
                    crypto_holdings.append(holding)
                else:
                    stock_holdings.append(holding)

            if crypto_holdings:
                try:
                    crypto_ids = list(set(h.symbol.lower() for h in crypto_holdings))

                    url = f'https://api.coingecko.com/api/v3/simple/price?ids={",".join(crypto_ids)}&vs_currencies=usd'
                    response = requests.get(url, timeout=10)

                    if response.status_code == 200:
                        prices = response.json()
                        for holding in crypto_holdings:
                            crypto_id = holding.symbol.lower()
                            if crypto_id in prices and 'usd' in prices[crypto_id]:
                                holding.current_price = prices[crypto_id]['usd']
                                holding.last_updated = datetime.utcnow()
                            else:
                                logger.info(f"Could not find price for crypto ID: {crypto_id}")
                except Exception as e:
                    logger.error(f"Error updating crypto prices: {e}")

            batch_size = 10
            for i in range(0, len(stock_holdings), batch_size):
                batch = stock_holdings[i:i + batch_size]
                for holding in batch:
                    try:
                        current_price = get_finnhub_price(holding.symbol)
                        if not current_price:
                            current_price = get_fmp_price(holding.symbol)
                        if current_price:
                            holding.current_price = current_price
                            holding.last_updated = datetime.utcnow()
                    except Exception as e:
                        logger.error(f"Error updating price for {holding.symbol}: {e}")

                db.session.commit()
                gc.collect()

    scheduler.add_job(
        func=update_stock_prices,
        trigger=IntervalTrigger(minutes=30),
        id='update_stock_prices',
        name='Update stock prices every 30 minutes',
        replace_existing=True
    )

    def cleanup_memory():
        """Periodic task to clean up memory"""
        import os

        import psutil

        process = psutil.Process(os.getpid())
        memory_before = process.memory_info().rss / 1024 / 1024

        logger.info(f"Memory cleanup starting. Current usage: {memory_before:.1f} MB")

        collected = gc.collect()

        memory_after = process.memory_info().rss / 1024 / 1024
        saved = memory_before - memory_after

        logger.info(f"Memory cleanup complete. Collected {collected} objects. New usage: {memory_after:.1f} MB (saved {saved:.1f} MB)")

    scheduler.add_job(
        func=cleanup_memory,
        trigger=IntervalTrigger(minutes=30),
        id='cleanup_memory',
        name='Clean up memory every 30 minutes',
        replace_existing=True
    )

    scheduler.start()
except ImportError as e:
    logger.warning(f"Warning: APScheduler not available. Stock price updates will not work: {e}")
    scheduler = None
except Exception as e:
    logger.error(f"Warning: Failed to initialize scheduler: {e}")
    scheduler = None

app = Flask(__name__)
app.jinja_env.add_extension('jinja2.ext.do')

DEV_SECRET_KEY = 'dev-insecure-key-do-not-use-in-production'


def is_production(env=None):
    env = os.environ if env is None else env
    return bool(env.get('FLY_APP_NAME')) or env.get('FLASK_ENV') == 'production'


def resolve_secret_key(env=None):
    """Return the session signing key, or raise in production when unset.

    Kept as a function so it can be tested without reimporting the module.
    Reloading re-runs load_dotenv(), which restores anything a test just
    removed from the environment.
    """
    env = os.environ if env is None else env
    key = env.get('SECRET_KEY')
    if key:
        return key
    if is_production(env):
        raise RuntimeError(
            "SECRET_KEY is not set. Refusing to start in production with an "
            "ephemeral key, which would invalidate every session on restart. "
            "Generate one with:  python -c \"import secrets; "
            "print(secrets.token_hex(32))\"  and set it in the environment."
        )
    return None


IS_PRODUCTION = is_production()
_secret_key = resolve_secret_key()

if not _secret_key:
    _secret_key = DEV_SECRET_KEY
    logger.warning("SECRET_KEY is not set; using an insecure development key. See .env.example.")

app.config['SECRET_KEY'] = _secret_key

# Contact address shown on the About and Privacy pages. Left unset in the
# repository so forks don't publish the upstream author's address.
app.config['CONTACT_EMAIL'] = (os.environ.get('CONTACT_EMAIL') or '').strip()

if IS_PRODUCTION and not app.config['CONTACT_EMAIL']:
    logger.warning(
        "CONTACT_EMAIL is not set; the privacy policy will render without a "
        "contact address. Most privacy regimes expect one on a public site."
    )


@app.context_processor
def inject_site_config():
    # current_app, not the module global: the global rebinds if the module is
    # reloaded, which would silently read another app's configuration.
    return {'contact_email': current_app.config.get('CONTACT_EMAIL', '')}


@app.after_request
def strip_html_comments(response):
    """Strip HTML comments before serving - dev notes stay in templates but never reach users.
    Skips content inside <script> and <style> tags to avoid breaking JS/CSS.
    """
    if response.content_type and 'text/html' in response.content_type:
        data = response.get_data(as_text=True)
        parts = re.split(r'(<script[\s\S]*?</script>|<style[\s\S]*?</style>)', data, flags=re.IGNORECASE)
        result = []
        for i, part in enumerate(parts):
            if i % 2 == 0:
                part = re.sub(r'<!--.*?-->', '', part, flags=re.DOTALL)
            result.append(part)
        data = ''.join(result)
        response.set_data(data)
    return response
# FileSystemCache, not SimpleCache: an in-memory cache is wiped every time the
# machine stops, and with min_machines_running = 0 it stops whenever the site is
# idle. That made almost every visitor pay a cold World Bank fetch. Writing to
# the /data volume means the cache survives sleep.
cache_config = {
    'CACHE_TYPE': 'FileSystemCache',
    'CACHE_DIR': storage.subdir('flask-cache'),
    'CACHE_DEFAULT_TIMEOUT': 3600,
    'CACHE_THRESHOLD': 5000,
}
app.config.from_mapping(cache_config)
cache = Cache(app)

import gc
from functools import wraps


def optimize_memory(func):
    """Decorator to optimize memory usage by forcing garbage collection after function execution"""
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        finally:
            gc.collect()
    return wrapper

DATABASE_URL = os.environ.get('DATABASE_URL')
if DATABASE_URL:
    app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL
elif os.environ.get('FLY_APP_NAME'):
    # Production environment on Fly.io, use the mounted volume
    prod_db_path = os.path.join('/data', 'macroanalysis.db')
    app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{prod_db_path}'
else:
    local_db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', 'macroanalysis.db')
    app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{local_db_path}'

logger.info(f"Using database URI: {app.config['SQLALCHEMY_DATABASE_URI']}")

@app.before_request
def redirect_to_new_domain():
    if request.host == "macroanalysis.app":
        return redirect("https://econscope.xyz" + request.full_path, code=301)

db_uri = app.config['SQLALCHEMY_DATABASE_URI']
if db_uri.startswith('sqlite:////'):
    db_path = db_uri.replace('sqlite:////', '/')
    db_dir = os.path.dirname(db_path)
    os.makedirs(db_dir, exist_ok=True)
    logger.info(f"Using absolute database path: {db_path}")
    logger.info(f"Database directory: {db_dir}")
elif db_uri.startswith('sqlite:///'):
    db_path = os.path.join(app.instance_path, db_uri.replace('sqlite:///', ''))
    os.makedirs(app.instance_path, exist_ok=True)
    logger.info(f"Using relative database path: {db_path}")
    logger.info(f"Instance path: {app.instance_path}")
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = not bool(os.environ.get('FLASK_DEBUG') or os.environ.get('FLASK_ENV') == 'development')
app.config['WTF_CSRF_ENABLED'] = True
app.config['WTF_CSRF_TIME_LIMIT'] = None  # Disable CSRF token timeout

if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite'):
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'pool_size': 5,
        'pool_recycle': 300,
        'pool_pre_ping': True,
        'connect_args': {
            'check_same_thread': False,
            'timeout': 30
        }
    }
else:
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'pool_size': 10,
        'max_overflow': 5,
        'pool_recycle': 300,
        'pool_pre_ping': True,
        'pool_timeout': 30
    }

db.init_app(app)
migrate = Migrate(app, db)
csrf = CSRFProtect(app)

with app.app_context():
    db.create_all()

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

@app.teardown_appcontext
def shutdown_session(exception=None):
    """Remove database sessions at the end of the request or when the application shuts down."""
    db.session.remove()

@app.teardown_request
def teardown_request(exception=None):
    """Ensure database session is closed after each request."""
    if exception:
        db.session.rollback()
    db.session.remove()

@app.errorhandler(500)
def internal_error(e):
    return "An internal error occurred. Please try again later.", 500


sitemap_initialized = False
sitemap_lock = threading.Lock()

@app.before_request
def initialize_sitemap_cache():
    """Generate and cache the sitemap before the first request (thread-safe)."""
    global sitemap_initialized
    if sitemap_initialized:
        return

    with sitemap_lock:
        if sitemap_initialized:
            return

        def task():
            with app.app_context():
                logger.info("Generating and caching all sitemaps in background thread...")
                base_url = os.environ.get('BASE_URL', 'https://econscope.xyz')

                for part_name, generator_func in SITEMAP_GENERATORS.items():
                    filename = f"sitemap-{part_name}.xml"
                    cache_key = f"sitemap_{filename}"
                    logger.info(f"Generating {filename}...")
                    sitemap_content = generator_func(base_url)
                    cache.set(cache_key, sitemap_content, timeout=0)

                logger.info("Generating sitemap index...")
                sitemap_index_content = generate_sitemap_index(base_url)
                cache.set('sitemap_index_xml', sitemap_index_content, timeout=0)

                logger.info("All sitemaps have been cached.")

        thread = threading.Thread(target=task)
        thread.daemon = True
        thread.start()

        sitemap_initialized = True

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# Comprehensive World Bank API Indicators
codes_raw = {
    "gdp": ("NY.GDP.MKTP.CD", "$"),
    "gdp_per_capita": ("NY.GDP.PCAP.CD", "$"),
    "gdp_growth": ("NY.GDP.MKTP.KD.ZG", "%"),
    "gdp_ppp": ("NY.GDP.MKTP.PP.CD", "$"),
    "gdp_per_capita_ppp": ("NY.GDP.PCAP.PP.CD", "$"),
    "gni": ("NY.GNP.MKTP.CD", "$"),
    "gni_per_capita": ("NY.GNP.PCAP.CD", "$"),
    "gni_per_capita_ppp": ("NY.GNP.PCAP.PP.CD", "$"),
    "real_gdp_per_capita": ("NY.GDP.PCAP.KD", "$"),
    "capital_formation": ("NE.GDI.TOTL.CD", "$"),
    "adjusted_net_savings": ("NY.ADJ.SVNG.CD", "$"),
    "gross_savings": ("NY.GNS.ICTR.ZS", "%"),
    "real_gdp": ("NY.GDP.MKTP.KD", "$"),
    "real_gdp_growth": ("NY.GDP.MKTP.KD.ZG", "%"),

    "inflation": ("FP.CPI.TOTL.ZG", "%"),
    "inflation_eop": ("FP.CPI.TOTL.EG.ZG", "%"),
    "inflation_gdp_deflator": ("NY.GDP.DEFL.KD.ZG", "%"),
    "gdp_deflator": ("NY.GDP.DEFL.KD.ZG", "%"),
    "money_supply": ("FM.LBL.BMNY.CN", "$"),
    "broad_money": ("FM.LBL.BMNY.CN", "$"),
    "money_supply_growth": ("FM.LBL.BMNY.ZG", "%"),
    "broad_money_growth": ("FM.LBL.BMNY.ZG", "%"),
    "interest_rate": ("FR.INR.LEND", "%"),
    "real_interest_rate": ("FR.INR.RINR", "%"),
    "exchange_rate": ("PA.NUS.FCRF", ""),
    "inflation_food": ("FP.CPI.FOOD.ZG", "%"),
    "inflation_energy": ("FP.CPI.ENGY.ZG", "%"),

    "unemployment": ("SL.UEM.TOTL.ZS", "%"),
    "employment": ("SL.EMP.TOTL", ""),
    "youth_unemployment": ("SL.UEM.1524.ZS", "%"),
    "labor_force_participation": ("SL.TLF.CACT.ZS", "%"),
    "employment_ratio_15_plus": ("SL.EMP.TOTL.SP.ZS", "%"),
    "labor_force": ("SL.TLF.TOTL.IN", ""),
    "labor_productivity": ("SL.GDP.PCAP.EM.KD", "$"),
    "self_employment": ("SL.EMP.SELF.ZS", "%"),
    "wage_salaried_workers": ("SL.EMP.WORK.ZS", "%"),

    "Total_population": ("SP.POP.TOTL", ""),
    "population_growth": ("SP.POP.GROW", "%"),
    "urban_population": ("SP.URB.TOTL.IN.ZS", "%"),
    "population_density": ("EN.POP.DNST", "p/km²"),
    "fertility_rate": ("SP.DYN.TFRT.IN", "births/woman"),
    "life_expectancy": ("SP.DYN.LE00.IN", "years"),
    "mortality_rate_infant": ("SP.DYN.IMRT.IN", "‰"),
    "mortality_rate_under5": ("SH.DYN.MORT", "‰"),
    "age_dependency_ratio": ("SP.POP.DPND", "%"),
    "refugee_population": ("SM.POP.REFG", ""),
    "net_migration": ("SM.POP.NETM", ""),
    "birth_rate": ("SP.DYN.CBRT.IN", "per 1k"),

    "literacy_rate": ("SE.ADT.LITR.ZS", "%"),
    "primary_completion_rate": ("SE.PRM.CMPT.ZS", "%"),
    "school_enrollment_secondary": ("SE.SEC.ENRR", "%"),
    "education_expenditure_gdp": ("SE.XPD.TOTL.GD.ZS", "%"),
    "school_enrollment_tertiary": ("SE.TER.ENRR", "%"),
    "pupil_teacher_ratio": ("SE.PRM.ENRL.TC.ZS", ""),
    "years_of_schooling": ("SE.ADT.SCHO.MD.YS", "years"),
    "pisa_math_score": ("LO.PISA.MATH", "score"),
    "out_of_school_children": ("SE.PRM.UNER", ""),

    "exports": ("NE.EXP.GNFS.CD", "$"),
    "imports": ("NE.IMP.GNFS.CD", "$"),
    "exports_gdp": ("NE.EXP.GNFS.ZS", "%"),
    "imports_gdp": ("NE.IMP.GNFS.ZS", "%"),
    "trade_gdp": ("NE.TRD.GNFS.ZS", "%"),
    "trade_balance": ("NE.RSB.GNFS.CD", "$"),
    "current_account_balance_gdp": ("BN.CAB.XOKA.GD.ZS", "%"),
    "terms_of_trade": ("TT.PRI.MRCH.XD.WD", ""),
    "merchandise_trade": ("TG.VAL.TOTL.GD.ZS", "%"),
    "high_tech_exports": ("TX.VAL.TECH.MF.ZS", "%"),
    "foreign_direct_investment": ("BX.KLT.DINV.WD.GD.ZS", "%"),
    "foreign_investment_net": ("BX.KLT.DINV.CD.WD", "$"),
    "remittances": ("BX.TRF.PWKR.CD.DT", "$"),
    "reserves": ("FI.RES.TOTL.CD", "$"),
    "tourism": ("ST.INT.ARVL", ""),
    "tourism_receipts": ("ST.INT.RCPT.CD", "$"),
    "tariff_rate": ("TM.TAX.MRCH.SM.AR.ZS", "%"),
    "net_international_investment": ("BN.CAB.XOKA.CD", "$"),

    "tax_revenue": ("GC.TAX.TOTL.CD", "$"),
    "tax_revenue_gdp": ("GC.TAX.TOTL.GD.ZS", "%"),
    "government_expenditure_gdp": ("NE.CON.GOVT.ZS", "%"),
    "government_revenue_gdp": ("GC.REV.XGRT.GD.ZS", "%"),
    "fiscal_balance": ("GC.BAL.CASH.GD.ZS", "%"),
    "primary_balance": ("GC.BAL.CASH.GD.ZS", "%"),
    "debt_to_gdp": ("GC.DOD.TOTL.GD.ZS", "%"),
    "debt": ("DT.DOD.DECT.CD", "$"),
    "military_expenditure": ("MS.MIL.XPND.GD.ZS", "%"),
    "debt_service": ("DT.TDS.DECT.GN.ZS", "%"),
    "foreign_aid": ("DT.ODA.ALLD.CD", "$"),
    "external_debt_gni": ("DT.DOD.DECT.GN.ZS", "%"),
    "subsidies": ("GC.XPN.SUBT.CN", "$"),
    "social_spending": ("SE.XPD.TOTL.GB.ZS", "%"),
    "pension_spending": ("SH.XPD.PENN.ZS", "%"),

    "stock_market": ("CM.MKT.LCAP.CD", "$"),
    "stock_market_gdp": ("CM.MKT.LCAP.GD.ZS", "%"),
    "credit_to_private_sector_gdp": ("FS.AST.PRVT.GD.ZS", "%"),
    "bank_capital_to_assets": ("FB.BNK.CAPA.ZS", "%"),
    "bank_nonperforming_loans": ("FB.AST.NPER.ZS", "%"),
    "liquid_assets_to_deposits": ("FB.LBL.DPTY.ZS", "%"),
    "deposit_interest_rate": ("FR.INR.DPST", "%"),
    "credit_growth": ("FS.AST.PRVT.GD.ZS", "%"),
    "house_price_index": ("EQ.HPI.PC", "%"),

    "poverty_rate": ("SI.POV.DDAY", "%"),
    "poverty_rate_national": ("SI.POV.NAHC", "%"),
    "gini_index": ("SI.POV.GINI", ""),
    "income_share_bottom_20_per_cent": ("SI.DST.FRST.20", "%"),
    "income_share_top_10_per_cent": ("SI.DST.10TH.10", "%"),
    "human_development_index": ("UNDP.HDI.XD", ""),
    "poverty_gap": ("SI.POV.GAPS", ""),
    "multidimensional_poverty": ("SI.SPR.MDIM", "%"),

    "health_expenditure_per_capita": ("SH.XPD.CHEX.PC.CD", "$"),
    "health_expenditure_gdp": ("SH.XPD.CHEX.GD.ZS", "%"),
    "physicians_per_1000": ("SH.MED.PHYS.ZS", ""),
    "hospital_beds_per_1000": ("SH.MED.BEDS.ZS", ""),
    "immunization_dpt": ("SH.IMM.IDPT", "%"),
    "undernourishment": ("SN.ITK.DEFC.ZS", "%"),
    "life_expectancy_female": ("SP.DYN.LE00.FE.IN", "years"),
    "life_expectancy_male": ("SP.DYN.LE00.MA.IN", "years"),
    "hiv_prevalence": ("SH.DYN.AIDS.ZS", "%"),
    "sanitation_access": ("SH.STA.ACSN", "%"),
    "maternal_mortality": ("SH.STA.MMRT", "per 100k"),

    "internet_usage": ("IT.NET.USER.ZS", "%"),
    "mobile_subscriptions": ("IT.CEL.SETS.P2", "per 100"),
    "fixed_broadband": ("IT.NET.BBND.P2", "per 100"),
    "electricity_access": ("EG.ELC.ACCS.ZS", "%"),
    "electricity_production": ("EG.ELC.PROD.KH", "kWh"),
    "logistics_performance": ("LP.LPI.OVRL.XQ", ""),
    "roads_paved": ("IS.ROD.PAVE.ZS", "%"),
    "rail_lines": ("IS.RRS.TOTL.KM", "km"),
    "air_transport": ("IS.AIR.PSGR", ""),

    "energy_consumption": ("EG.USE.PCAP.KG.OE", "kg oil eq."),
    "renewable_energy": ("EG.FEC.RNEW.ZS", "%"),
    "co2_emissions": ("EN.ATM.CO2E.PC", "tons"),
    "forest_area": ("AG.LND.FRST.ZS", "%"),
    "clean_fuel_access": ("EG.CFT.ACCS.ZS", "%"),
    "pm25_air_pollution": ("EN.ATM.PM25.MC.M3", "µg/m³"),
    "freshwater_withdrawals": ("ER.H2O.FWST.ZS", "%"),
    "renewable_electricity": ("EG.ELC.RNEW.ZS", "%"),
    "methane_emissions": ("EN.ATM.METH.PC", "kt CO2 eq."),
    "nitrous_oxide_emissions": ("EN.ATM.NOXE.PC", "kt CO2 eq."),
    "co2_intensity": ("EN.ATM.CO2E.PP.GD", "kg/GDP"),

    "agriculture_gdp": ("NV.AGR.TOTL.ZS", "%"),
    "industry_gdp": ("NV.IND.TOTL.ZS", "%"),
    "manufacturing_gdp": ("NV.IND.MANF.ZS", "%"),
    "services_gdp": ("NV.SRV.TOTL.ZS", "%"),
    "exports_ict_goods": ("TX.VAL.ICTG.ZS.UN", "%"),
    "r_and_d_expenditure_gdp": ("GB.XPD.RSDV.GD.ZS", "%"),
    "mining_gdp": ("NV.IND.MINE.ZS", "%"),
    "construction_gdp": ("NV.IND.CONS.ZS", "%"),
    "food_production_index": ("AG.PRD.FOOD.XD", "2004-2006=100"),

    "corruption_control": ("CC.EST", ""),
    "government_effectiveness": ("GE.EST", ""),
    "political_stability": ("PV.EST", ""),
    "regulatory_quality": ("RQ.EST", ""),
    "rule_of_law": ("RL.EST", ""),
    "voice_accountability": ("VA.EST", ""),
    "homicide_rate": ("VC.IHR.PSRC.P5", "per 100k"),
    "gender_parity_secondary_education": ("SE.ENR.SECO.FM.ZS", "%"),
    "women_in_parliament": ("SG.GEN.PARL.ZS", "%"),
    "doing_business_index": ("IC.BUS.EASE.XQ", ""),
    "accountability_index": ("CC.ACC", ""),
    "judicial_independence": ("RL.JUD.IND", ""),

    "time_to_start_business": ("IC.REG.DURS", "days"),
    "new_business_density": ("IC.BUS.NDNS.ZS", "per 1k"),
    "investment_gdp": ("NE.GDI.TOTL.ZS", "%"),
    "total_investment": ("NE.GDI.TOTL.ZS", "%"),
    "fdi_inflows": ("BX.KLT.DINV.CD.WD", "$"),
    "time_to_resolve_insolvency": ("IC.ISV.DURS", "years"),
    "commercial_bank_branches": ("FB.CBK.BRCH.P5", "per 100k"),
    "gdp_per_person_employed": ("NY.GDP.PCAP.KD", "$"),
    "ease_doing_business": ("IC.BUS.EASE.XQ", ""),
    "startup_procedures": ("IC.REG.PROC", ""),
    "household_consumption": ("NE.CON.PRVT.CD", "$"),

    "oil_price": ("EP.PMP.SGAS.CD", "$/bbl"),
    "food_price_index": ("FP.CPI.TOTL", "2010=100"),
    "fossil_fuel_subsidies": ("GC.XPN.TRFT.CN", "$"),
    "renewable_energy_investment": ("EG.ELC.RNEW.ZS", "%"),
    "disaster_related_losses": ("GFDD.EMI.GDP.ZS", "%"),

    "stock_market_index": ("CM.MKT.INDX.ZG", "%"),
    "bond_yield": ("FR.INR.BOND", "%"),
    "sovereign_cds_spread": ("GFDD.SM.01", "bps"),
}

forecast_supported_indicators = {
    "gdp": "NGDPD",
    "gdp_per_capita": "NGDPDPC",
    "gdp_growth": "NGDP_RPCH",
    "gdp_ppp": "PPPGDP",
    "gdp_per_capita_ppp": "PPPPC",
    "real_gdp_per_capita": "NGDPRPPPPC",
    "gni": "NYGNP",
    "gross_savings": "NGSD_NGDP",

    "inflation": "PCPIPCH",
    "inflation_eop": "PCPIEPCH",
    "gdp_deflator": "NGDP_D",
    "inflation_food": "PCPIF",
    "inflation_energy": "PCPIEN",

    "unemployment": "LUR",
    "employment": "LE",
    "labor_force": "LF",
    "labor_productivity": "LPROD",

    "current_account_balance_gdp": "BCA_NGDPD",
    "exports": "TXG",
    "imports": "TMG",
    "trade_balance": "TBG",
    "reserves": "RES",
    "remittances": "REMITT",
    "current_account_balance": "NIIP",

    "government_revenue_gdp": "GGR_NGDP",
    "government_expenditure_gdp": "GGX_NGDP",
    "debt_to_gdp": "GGXWDG_NGDP",
    "fiscal_balance": "GGB_NGDP",
    "primary_balance": "GGPBNGDP",
    "tax_revenue": "GGRT",
    "social_spending": "SSPEND",
    "pension_spending": "PENSPEND",

    "interest_rate": "IR",
    "broad_money": "BM",
    "broad_money_growth": "BMG",
    "exchange_rate": "EXCH",
    "credit_growth": "CREDG",
    "house_price_index": "HPI",

    "total_investment": "INV",
    "capital_formation": "CF",
    "household_consumption": "HCONS",

    "oil_price": "OILPRICE",
    "food_price_index": "FOODINDEX",

    "fossil_fuel_subsidies": "FFSUB",
    "renewable_energy_investment": "RENINV",

    "stock_market_index": "SMINDEX",
    "bond_yield": "BONYIELD",
    "sovereign_cds_spread": "CDSSPREAD"
}

def convert_iso2_to_iso3(iso2_code):
    """Convert ISO2 country code to ISO3 country code using pycountry."""
    try:
        country = pycountry.countries.get(alpha_2=iso2_code.upper())
        if country:
            return country.alpha_3
    except (KeyError, AttributeError):
        pass

    return iso2_code.upper()

@cache.memoize(timeout=86400)
def get_country_name(country_code):
    try:
        country = pycountry.countries.get(alpha_2=country_code)
        if country:
            return country.name

        country = pycountry.countries.get(alpha_3=country_code)
        if country:
            return country.name

        return country_code
    except (KeyError, AttributeError, LookupError):
        return country_code

def slugify(text):
    import re
    text = text.lower()
    text = re.sub(r'[^a-z0-9]+', '-', text).strip('-')
    return text

COUNTRY_SLUG_TO_CODE = {
    slugify(country.name): country.alpha_3
    for country in list(pycountry.countries)
}

def get_country_code_from_slug(country_slug):
    return COUNTRY_SLUG_TO_CODE.get(country_slug)

@app.route('/favicon.ico')
def favicon():
    return redirect(url_for('static', filename='favicon.ico'))

@app.route('/robots.txt')
def robots_txt():
    return send_from_directory(os.path.join(app.root_path, 'static'), 'robots.txt')

@cache.memoize(timeout=86400)
def get_imf_forecast_data(indicator, country_iso3):
    try:
        current_year = datetime.now().year
        url = f"https://www.imf.org/external/datamapper/api/v1/{indicator}/{country_iso3}"
        response = requests.get(url, timeout=10)

        if response.status_code != 200:
            return {}

        data = response.json()
        if not data or 'values' not in data or indicator not in data['values'] or country_iso3 not in data['values'][indicator]:
            return {}

        values = {}
        try:
            country_data = data['values'][indicator][country_iso3]

            all_years = sorted([int(year) for year in country_data.keys()])

            forecast_years = [year for year in all_years
                            if year >= current_year and
                            year <= current_year + 5]

            for year in forecast_years:
                value = country_data.get(str(year))
                if value is not None:
                    try:
                        value = float(value)

                        if indicator == 'NGDPD':
                            value = value * 1_000_000_000

                        values[year] = {"value": value, "type": "forecast"}
                    except (ValueError, TypeError):
                        continue

            return values

        except KeyError:
            return {}

    except Exception:
        return {}

RANKINGS_CACHE_DIR = storage.subdir('rankings')

def get_cached_rankings(indicator, year):
    """Get rankings from cache if available and not expired."""
    cache_file = os.path.join(RANKINGS_CACHE_DIR, f'{indicator}_{year}.json')

    if os.path.exists(cache_file):
        file_modified_time = datetime.fromtimestamp(os.path.getmtime(cache_file))
        if datetime.now() - file_modified_time < timedelta(days=30):
            try:
                with open(cache_file) as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Error reading cache file: {e}")

    return None

def save_rankings_to_cache(indicator, year, rankings):
    """Save rankings to cache."""
    cache_file = os.path.join(RANKINGS_CACHE_DIR, f'{indicator}_{year}.json')
    try:
        with open(cache_file, 'w') as f:
            json.dump(rankings, f)
    except Exception as e:
        logger.error(f"Error saving to cache: {e}")

@cache.memoize(timeout=86400)
@optimize_memory
def get_global_data(indicator, year):
    """Get global data for an indicator for a specific year to calculate rankings."""
    cached_rankings = get_cached_rankings(indicator, year)
    if cached_rankings:
        return cached_rankings

    try:
        # per_page=500 fetches all ~265 countries in one request. Without it the
        # World Bank pages at 50, so this took six sequential round trips -- and
        # get_data() calls this to rank a single country, so every country page
        # paid for it.
        url = (f"https://api.worldbank.org/v2/country/all/indicator/{codes[indicator]}"
               f"?format=json&date={year}&per_page=500")
        wb_response = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=15)

        if wb_response.status_code == 200:
            response = wb_response.json()

            total_pages = response[0]['pages'] if isinstance(response, list) and len(response) > 0 else 1
            all_data = response[1] if isinstance(response, list) and len(response) > 1 else []

            for page in range(2, total_pages + 1):
                url = (f"https://api.worldbank.org/v2/country/all/indicator/{codes[indicator]}"
                       f"?format=json&date={year}&per_page=500&page={page}")
                page_response = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=15)
                if page_response.status_code == 200:
                    page_data = page_response.json()
                    if isinstance(page_data, list) and len(page_data) > 1:
                        all_data.extend(page_data[1])
            valid_data = [item for item in all_data if item["value"] is not None]
            sorted_data = sorted(valid_data, key=lambda x: x["value"], reverse=True)
            filtered_sorted_data = []
            for item in sorted_data:
                country_code = item["countryiso3code"]
                if country_code and not get_country_name(country_code) == country_code:
                    filtered_sorted_data.append(item)

            rankings = {}
            for i, item in enumerate(filtered_sorted_data):
                country_code = item["countryiso3code"]
                rankings[country_code] = {
                    "rank": i + 1,
                    "total": len(filtered_sorted_data),
                    "value": item["value"]
                }

            save_rankings_to_cache(indicator, year, rankings)
            return rankings

        logger.warning("rankings: %s %s returned HTTP %s", indicator, year, wb_response.status_code)
        return {}
    except Exception:
        logger.exception("rankings: %s %s failed", indicator, year)
        return {}

@cache.memoize(timeout=86400)
def get_data(indicator, country_code, years):
    """Get historical and forecast data for a specific indicator and country."""
    try:
        values = {}

        # Get historical data from World Bank
        url = f"https://api.worldbank.org/v2/country/{country_code}/indicator/{codes[indicator]}?format=json&date={min(years)}:{max(years)}"
        wb_response = requests.get(url, headers={"User-Agent": "EconScope"})

        if wb_response.status_code == 200:
            response = wb_response.json()

            if isinstance(response, list) and len(response) > 1:
                for item in response[1]:
                    year = int(item["date"])
                    value = item["value"]
                    if value is not None:
                        values[year] = {
                            "value": value,
                            "type": "historical"
                        }
        if indicator in forecast_supported_indicators:
            imf_country_code = convert_iso2_to_iso3(country_code)
            forecast_data = get_imf_forecast_data(forecast_supported_indicators[indicator], imf_country_code)
            if forecast_data:
                for data in forecast_data.values():
                    data["ranking"] = {}
                values.update(forecast_data)

        historical_years = [year for year, data in values.items() if data["type"] == "historical"]
        if historical_years:
            latest_year = max(historical_years)

            iso3_code = convert_iso2_to_iso3(country_code)

            global_data = get_global_data(indicator, latest_year)

            ranking_data = {}
            if iso3_code in global_data:
                ranking_data = global_data[iso3_code]
            elif country_code in global_data:
                ranking_data = global_data[country_code]

            if ranking_data:
                values[latest_year]["ranking"] = ranking_data

        return values
    except Exception:
        return {}

seo_metadata = {
    'home': {
        'title': 'EconScope - Free Global Economic Data & Analysis Platform',
        'description': 'Free economic data platform. Compare countries, analyze GDP, inflation, unemployment trends. Interactive charts, policy simulator & market insights.'
    },
    'index': {
        'title': 'World Economic Indicators Map - Interactive Global Data Visualization',
        'description': 'Interactive world map of economic indicators. Visualize GDP, inflation, unemployment by country. Free real-time global economic data & trends.'
    },
    'about': {
        'title': 'About EconScope - Free Economic Analysis & Data Platform',
        'description': 'EconScope makes economic data accessible. Free platform for students, analysts & economists to explore global GDP, trade, inflation & more.'
    },
    'compare': {
        'title': 'Compare Countries Economic Data - GDP, Inflation & More',
        'description': 'Compare economic indicators across countries. Side-by-side GDP, inflation, unemployment charts. Free tool to analyze global economic performance.'
    },
    'correlations': {
        'title': 'Economic Correlation Analysis - Compare Indicators & Countries',
        'description': 'Analyze correlations between economic indicators. Discover relationships between GDP, inflation, unemployment. Free data visualization tool.'
    },
    'rankings': {
        'title': 'Global Economic Rankings by Country - GDP, Trade & Growth',
        'description': 'Country rankings by economic indicators. Compare GDP, unemployment, trade balance, inflation rates. Historical & current global rankings.'
    },
    'policy_simulator': {
        'title': 'Economic Policy Simulator - Test Fiscal & Monetary Policy Impact',
        'description': 'Simulate economic policy changes. Test impact of government spending, interest rates on GDP & unemployment. Free interactive policy tool.'
    },
    'register': {
        'title': 'Register - Create Free EconScope Account',
        'description': 'Create free account to save portfolios, track investments & access premium economic analysis features. Sign up for EconScope today.'
    },
    'login': {
        'title': 'Login - Access Your EconScope Account',
        'description': 'Log in to manage portfolios, view market data & track your economic analysis. Access your EconScope account securely.'
    },
    'portfolio': {
        'title': 'Investment Portfolio Tracker - Stocks & Crypto Analysis',
        'description': 'Track stock & cryptocurrency portfolios. Real-time prices, performance analytics & market insights. Free investment portfolio manager.'
    },
    'simulator': {
        'title': 'Paper Trading Simulator - Practice Stock & Crypto Investing',
        'description': 'Free paper trading simulator. Practice investing in stocks & crypto without risk. Real market data, virtual portfolio & performance tracking.'
    },
    'fire_calculator': {
        'title': 'FIRE Calculator - Financial Independence & Early Retirement Planner',
        'description': 'Calculate your FIRE number, years to retirement, and safe withdrawal rate. Monte Carlo simulation with geographic arbitrage analysis using World Bank PPP data.'
    },
    'inflation_calculator': {
        'title': 'Personal Inflation Calculator - Your Real Cost of Living vs CPI',
        'description': 'Build your personal spending basket and compare your actual inflation rate to official CPI. Calculate real purchasing power across 9 categories for 9 countries.'
    },
    'cost_of_living': {
        'title': 'Cost of Living by City 2025 - Compare 32 Global Cities',
        'description': 'Compare cost of living across 32 major cities worldwide. Salary equivalence calculator, monthly expense estimates, and purchasing power comparison. Free data.'
    },
    'cost_of_living_compare': {
        'title': 'Cost of Living Salary Equivalence Calculator - City Comparison',
        'description': 'Calculate what salary you need in another city to maintain your lifestyle. PPP-adjusted cost of living comparison with detailed expense breakdown.'
    },
    'stock_screener': {
        'title': 'Macro Stock Market Screener - Filter by Economic Health Score',
        'description': 'Screen 15 global stock markets by macro economic health score. GDP growth, inflation, unemployment trends mapped to ETF recommendations. Free macro investing tool.'
    },
    'economic_calendar': {
        'title': 'Economic Calendar 2026 - FOMC, CPI, NFP, GDP & Central Bank Events',
        'description': 'Track 100+ high-impact economic events: US Federal Reserve FOMC, CPI, NFP, PCE; ECB; Bank of England; Bank of Japan. Countdown timers and importance ratings.'
    },
    'chartbook': {
        'title': 'Global Economic Chartbook - 22 Interactive Charts Powered by World Bank',
        'description': 'Browse 22 interactive charts covering GDP growth, inflation history, unemployment trends, trade, poverty, demographics and more. Live World Bank data, free to embed.'
    },
    'country_profile': {
        'title': 'Country Economic Profiles - 190+ Countries with Full Macro Data',
        'description': 'Deep-dive economic profiles: 20-year time series, IMF forecasts, trade flows, demographic data, and composite health scores for every country. Powered by World Bank.'
    },
    'privacy_policy': {
        'title': 'Privacy Policy - EconScope Data Protection & Security',
        'description': 'EconScope privacy policy. Learn how we protect your data, handle cookies & ensure security. GDPR compliant economic analysis platform.'
    }
}

def generate_structured_data(page_type, **kwargs):
    """Generate JSON-LD structured data for different page types"""
    base_org = {
        "@type": "Organization",
        "name": "EconScope",
        "url": "https://econscope.xyz"
    }

    if page_type == 'country':
        country_name = kwargs.get('country_name', '')
        indicators_str = kwargs.get('indicators_str', 'economic indicators')
        return {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": f"{country_name} Economic Data",
            "description": f"Historical economic data for {country_name} including {indicators_str}",
            "url": f"https://econscope.xyz{kwargs.get('url', '')}",
            "keywords": f"{country_name}, economic data, GDP, inflation, unemployment, economic indicators",
            "creator": base_org,
            "provider": base_org,
            "temporalCoverage": f"{kwargs.get('start_year', '1960')}/{kwargs.get('end_year', datetime.now().year)}",
            "spatialCoverage": {
                "@type": "Place",
                "name": country_name
            }
        }

    elif page_type == 'rankings':
        indicator = kwargs.get('indicator', 'Economic Indicator')
        year = kwargs.get('year', datetime.now().year)
        return {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": f"Global {indicator} Rankings {year}",
            "description": f"Country rankings by {indicator} for the year {year}",
            "url": f"https://econscope.xyz{kwargs.get('url', '')}",
            "keywords": f"{indicator}, country rankings, global economics, {year}",
            "creator": base_org,
            "provider": base_org,
            "temporalCoverage": str(year)
        }

    elif page_type == 'comparison':
        countries = kwargs.get('countries', [])
        indicators = kwargs.get('indicators', [])
        return {
            "@context": "https://schema.org",
            "@type": "AnalysisNewsArticle",
            "headline": f"Economic Comparison: {' vs '.join(countries[:3])}",
            "description": f"Comparative analysis of {', '.join(indicators[:3])} across {', '.join(countries[:3])}",
            "url": f"https://econscope.xyz{kwargs.get('url', '')}",
            "keywords": f"{', '.join(countries)}, {', '.join(indicators)}, economic comparison",
            "author": base_org,
            "publisher": base_org,
            "datePublished": datetime.now().isoformat(),
            "dateModified": datetime.now().isoformat()
        }

    elif page_type == 'correlation':
        country = kwargs.get('country', '')
        indicator1 = kwargs.get('indicator1', '')
        indicator2 = kwargs.get('indicator2', '')
        return {
            "@context": "https://schema.org",
            "@type": "AnalysisNewsArticle",
            "headline": f"Correlation Analysis: {indicator1} vs {indicator2} in {country}",
            "description": f"Statistical correlation between {indicator1} and {indicator2} for {country}",
            "url": f"https://econscope.xyz{kwargs.get('url', '')}",
            "keywords": f"{country}, {indicator1}, {indicator2}, correlation, economic analysis",
            "author": base_org,
            "publisher": base_org,
            "datePublished": datetime.now().isoformat(),
            "dateModified": datetime.now().isoformat()
        }

    return None

@app.route("/")
def home():
    metadata = seo_metadata.get('home', {})
    home_sd = {
        '@context': 'https://schema.org',
        '@type': 'WebPage',
        'name': 'EconScope - Free Global Economic Data & Analysis',
        'description': 'Free interactive platform for macroeconomic analysis. Compare 190+ countries, explore GDP, inflation, unemployment trends.',
        'url': 'https://econscope.xyz/',
        'isPartOf': {'@type': 'WebSite', 'name': 'EconScope', 'url': 'https://econscope.xyz'}
    }
    return render_template("home.html", is_homepage=True, meta_title=metadata.get('title'), meta_description=metadata.get('description'), structured_data=json.dumps(home_sd))

@app.route("/map")
def index():
    metadata = seo_metadata.get('index', {})
    log_activity(
        activity_type="view_map",
        details="Viewed map"
    )
    return render_template("index.html", valid_indicators=codes.keys(), current_year=datetime.now().year, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

Max_work_load = 100

@app.route("/country", methods=["GET", "POST"])
def country_form_submit():
    if request.method == "POST":
        country_code = request.form.get("country").upper()
        start_year = request.form.get("start_year")
        end_year = request.form.get("end_year")
        indicators = request.form.getlist("indicators")

        country_name = get_country_name(country_code)
        if country_name and country_name != country_code:
            country_slug = slugify(country_name)

            indicators_slug = '&'.join(sorted([slugify(i) for i in indicators])) if indicators else 'default'

            return redirect(url_for('country_seo',
                                    country_name_slug=country_slug,
                                    indicators_slug=indicators_slug,
                                    start_year=start_year,
                                    end_year=end_year))
        else:
            flash(f"Country code {country_code} not found.", "danger")
            return redirect(url_for('index'))
    else:
        return redirect(url_for('index'))

@app.route("/country/<country_name_slug>")
@app.route("/country/<country_name_slug>/<indicators_slug>/<int:start_year>/<int:end_year>")
def country_seo(country_name_slug, indicators_slug=None, start_year=None, end_year=None):
    country_code = get_country_code_from_slug(country_name_slug)
    if not country_code:
        flash(f"Country not found for {country_name_slug}.", "danger")
        return redirect(url_for('index'))

    country_name = get_country_name(country_code)
    if not country_name or country_name == country_code:
        flash(f"Country code {country_code} not found.", "danger")
        return redirect(url_for('index'))

    current_year = datetime.now().year
    if start_year is None:
        start_year = 1960
    if end_year is None:
        end_year = current_year

    default_indicators = ["gdp", "gdp_growth", "gdp_per_capita", "inflation", "unemployment"]
    if indicators_slug and indicators_slug != 'default':
        parsed_indicators = []
        indicator_slugs_list = [slugify(s) for s in indicators_slug.split('&')]
        for indicator_key in codes_raw.keys():
            if slugify(indicator_key) in indicator_slugs_list:
                parsed_indicators.append(indicator_key)
        indicators = sorted(list(set(parsed_indicators)))
    else:
        indicators = default_indicators

    if not indicators:
        indicators = default_indicators

    years = list(range(start_year, end_year + 5))

    log_activity(
        activity_type="view_country_seo",
        details=f"Viewed SEO page for {country_name} ({country_code})"
    )

    with ThreadPoolExecutor() as executor:
        futures = {executor.submit(get_data, indicator, country_code, years): indicator for indicator in indicators}

        results = {indicator: [] for indicator in indicators}
        for future in futures:
            indicator = futures[future]
            values = future.result()
            for year in years:
                if year in values:
                    data = values[year]
                    result_item = {
                        "year": year,
                        "value": data["value"],
                        "type": data["type"]
                    }
                    if "ranking" in data and data["ranking"]:
                        result_item["ranking"] = data["ranking"]
                    results[indicator].append(result_item)

    units = {indicator: codes_raw[indicator][1] for indicator in indicators}

    meta_title = f"{country_name} Economic Data & Statistics - EconScope"
    indicators_display = ', '.join([i.replace('_', ' ').title() for i in indicators[:3]])
    meta_description = f"{country_name} economic data: {indicators_display}. View historical trends {start_year}-{end_year}. Free interactive charts & analysis."

    structured_data = generate_structured_data(
        'country',
        country_name=country_name,
        indicators_str=indicators_display,
        url=request.path,
        start_year=start_year,
        end_year=end_year
    )

    try:
        _c = pycountry.countries.get(alpha_3=country_code)
        country_code_alpha2 = _c.alpha_2 if _c else country_code[:2]
    except Exception:
        country_code_alpha2 = country_code[:2]

    return render_template(
        "country.html",
        country=country_name,
        country_code=country_code,
        country_code_alpha2=country_code_alpha2,
        indicators=indicators,
        data_series=results,
        years=years,
        units=units,
        meta_title=meta_title,
        meta_description=meta_description,
        structured_data=json.dumps(structured_data) if structured_data else None
    )

@app.route("/about")
def about():
    metadata = seo_metadata.get('about', {})
    return render_template("about.html", meta_title=metadata.get('title'), meta_description=metadata.get('description'))

@app.route("/compare")
def compare():
    metadata = seo_metadata.get('compare', {})
    log_activity(
        activity_type="view_compare_page",
        details="Viewed Compare page"
    )
    country_data_for_js = {}
    iso3_to_iso2_map = {}
    for c in pycountry.countries:
        country_data_for_js[c.alpha_2] = {
            'name': c.name,
            'alpha_3': c.alpha_3
        }
        iso3_to_iso2_map[c.alpha_3] = c.alpha_2

    return render_template("compare.html",
                           valid_indicators=codes.keys(),
                           current_year=datetime.now().year,
                           meta_title=metadata.get('title'),
                           meta_description=metadata.get('description'),
                           country_data_for_js=json.dumps(country_data_for_js),
                           iso3_to_iso2_map_js=json.dumps(iso3_to_iso2_map))


@app.route("/compare/country", methods=["GET", "POST"])
@app.route("/compare/<countries_slug>/<indicators_slug>/<int:start_year>/<int:end_year>", methods=["GET"])
def compare_countries(countries_slug=None, indicators_slug=None, start_year=None, end_year=None):
    default_indicators = ["gdp", "gdp_per_capita", "gdp_growth", "inflation", "unemployment"]
    if request.method == "POST":
        countries = []
        for i in range(1, 11):
            code = request.form.get(f"country{i}")
            if code:
                countries.append(code.upper())

        start_year_form = request.form.get("start_year")
        end_year_form = request.form.get("end_year")
        indicators_form = request.form.getlist("indicators")

        if not countries or not start_year_form or not end_year_form:
            flash("Please select at least one country and a valid year range.", "danger")
            return redirect(url_for('compare'))

        if not start_year_form.isdigit() or not end_year_form.isdigit():
            flash("Start and End years must be valid numbers.", "danger")
            return redirect(url_for('compare'))

        start_year_form = int(start_year_form)
        end_year_form = int(end_year_form)

        if not indicators_form:
            indicators_form = default_indicators

        indicators_form = sorted(list(set(indicators_form)))

        return redirect(url_for('compare_countries',
                                countries_slug='-vs-'.join([slugify(get_country_name(c)) for c in countries]),
                                indicators_slug='&'.join([slugify(i) for i in indicators_form]) if indicators_form else 'default',
                                start_year=start_year_form,
                                end_year=end_year_form))

    if not countries_slug or not start_year or not end_year:
        flash("Invalid comparison URL.", "danger")
        return redirect(url_for('compare'))

    countries = []
    country_slugs_list = countries_slug.split('-vs-')
    for slug in country_slugs_list:
        code = get_country_code_from_slug(slug)
        if code:
            countries.append(code)
    countries = sorted(list(set(countries)))

    parsed_indicators = []
    if indicators_slug and indicators_slug != 'default':
        indicator_slugs_in_url = [slugify(s) for s in indicators_slug.split('&')]
        for indicator_key in codes_raw.keys():
            if slugify(indicator_key) in indicator_slugs_in_url:
                parsed_indicators.append(indicator_key)
        indicators = sorted(list(set(parsed_indicators)))
    else:
        indicators = default_indicators

    indicators = sorted(list(set(indicators)))

    if not countries:
        flash("Invalid countries in the URL.", "danger")
        return redirect(url_for('compare'))

    if len(countries) * len(indicators) > Max_work_load:
        flash("Too many countries or indicators selected for direct comparison. Please use the form.", "danger")
        return redirect(url_for('compare'))

    current_year = datetime.now().year
    if end_year >= current_year and any(i in forecast_supported_indicators for i in indicators):
        forecast_end_year = current_year + 5
        years = list(range(start_year, forecast_end_year + 1))
    else:
        years = list(range(start_year, end_year + 1))

    country_names = {}
    country_codes_map = {}
    for country_code in countries:
        country_name = get_country_name(country_code)
        if not country_name:
            country_name = country_code
        country_names[country_code] = country_name
        country_codes_map[country_name] = country_code

    display_countries = list(country_names.values())

    with ThreadPoolExecutor() as executor:
        futures = {}
        for country_code in countries:
            for indicator in indicators:
                futures[executor.submit(get_data, indicator, country_code, years)] = (country_code, indicator)

        data_series = {country_names[country_code]: {indicator: [] for indicator in indicators} for country_code in countries}

        for future in futures:
            country_code, indicator = futures[future]
            values = future.result()
            country_name = country_names[country_code]

            for year in years:
                if year in values:
                    data = values[year]
                    result_item = {
                        "year": year,
                        "value": data["value"],
                        "type": data["type"]
                    }
                    if "ranking" in data and data["ranking"]:
                        result_item["ranking"] = data["ranking"]
                    data_series[country_name][indicator].append(result_item)

    log_activity("compare_countries_seo", f"Compared data for {', '.join(display_countries)} | {countries_slug} | {indicators_slug} | {start_year} | {end_year}")
    units = {indicator: codes_raw[indicator][1] for indicator in indicators}

    country_names_str = " vs ".join(display_countries)
    indicators_str = ", ".join([i.replace('_', ' ').title() for i in indicators[:3]])
    meta_title = f"{country_names_str}: {indicators_str} Comparison ({start_year}–{end_year}) | EconScope"
    meta_description = (
        f"Side-by-side comparison of {country_names_str} across {indicators_str} "
        f"from {start_year} to {end_year}. "
        f"Interactive charts, historical data tables, and free export — powered by World Bank data on EconScope."
    )

    structured_data = generate_structured_data(
        'comparison',
        countries=display_countries,
        indicators=[i.replace('_', ' ').title() for i in indicators],
        url=request.path
    )

    return render_template("compare_countries.html",
                           countries=display_countries,
                           country_codes=country_codes_map,
                           indicators=indicators,
                           data_series=data_series,
                           years=years,
                           units=units,
                           meta_title=meta_title,
                           meta_description=meta_description,
                           structured_data=json.dumps(structured_data) if structured_data else None)


def _generate_sitemap_header():
    return '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'

def _generate_sitemap_footer():
    return '</urlset>\n'

def _generate_url_entry(loc, lastmod, priority):
    return f'  <url><loc>{loc}</loc><lastmod>{lastmod}</lastmod><priority>{priority}</priority></url>\n'

def generate_sitemap_static_and_countries(base_url):
    """Generates sitemap for static pages and individual country pages."""
    sitemap_content = _generate_sitemap_header()
    lastmod = datetime.now().strftime('%Y-%m-%d')
    base_url = base_url.rstrip('/')

    static_urls = {
        '/': '1.0', '/about': '0.8', '/compare': '0.9', '/correlations': '0.9',
        '/rankings': '0.9', '/policy_simulator': '0.7', '/map': '0.8',
        '/chartbook': '0.9', '/fire-calculator': '0.8', '/inflation-calculator': '0.8',
        '/cost-of-living': '0.8', '/cost-of-living/compare': '0.7',
        '/stock-screener': '0.8', '/economic-calendar': '0.9'
    }
    for url, priority in static_urls.items():
        sitemap_content += _generate_url_entry(f"{base_url}{url}", lastmod, priority)

    all_countries = list(pycountry.countries)
    top_country_codes = ['USA','CHN','DEU','JPN','GBR','IND','FRA','BRA','ITA','CAN',
                         'KOR','RUS','ESP','AUS','MEX','IDN','NLD','SAU','CHE','ARG',
                         'TWN','SWE','BEL','POL','NOR','AUT','ARE','ISR','SGP']
    for code in top_country_codes:
        sitemap_content += _generate_url_entry(f'{base_url}/country-profile/{code}', lastmod, '0.9')
    for country in all_countries:
        country_slug = slugify(country.name)
        sitemap_content += _generate_url_entry(f'{base_url}/country/{country_slug}', lastmod, '0.8')
    sitemap_content += _generate_sitemap_footer()
    return sitemap_content

def generate_sitemap_rankings(base_url):
    """Generates sitemap for rankings pages."""
    sitemap_content = _generate_sitemap_header()
    lastmod = datetime.now().strftime('%Y-%m-%d')
    base_url = base_url.rstrip('/')

    all_indicators = list(codes.keys())
    # World Bank data lags 1-2 years, so don't advertise URLs with no data.
    current_year_sitemap = datetime.now().year - 2

    for indicator in all_indicators:
        indicator_slug = slugify(indicator)
        ranking_url_path = f"/rankings/{indicator_slug}/{current_year_sitemap}"
        sitemap_content += _generate_url_entry(f"{base_url}{ranking_url_path}", lastmod, "0.7")

    sitemap_content += _generate_sitemap_footer()
    return sitemap_content

def generate_sitemap_analysis(base_url):
    """Generates sitemap for compare and correlation pages."""
    sitemap_content = _generate_sitemap_header()
    lastmod = datetime.now().strftime('%Y-%m-%d')
    base_url = base_url.rstrip('/')

    popular_country_codes = ["US", "CN", "DE", "JP", "GB", "IN", "BR", "CA"]
    popular_comparison_indicators = [
        'gdp', 'gdp_per_capita', 'gdp_growth', 'inflation', 'unemployment',
        'debt_to_gdp', 'trade_gdp', 'exports_gdp', 'imports_gdp',
        'Total_population', 'life_expectancy', 'internet_usage',
        'co2_emissions', 'renewable_energy', 'government_expenditure_gdp',
        'tax_revenue_gdp', 'foreign_direct_investment', 'stock_market_gdp'
    ]

    for r in range(2, 3):
        for country_combo_codes in combinations(popular_country_codes, r):
            country_slugs = sorted([slugify(get_country_name(c)) for c in country_combo_codes])
            for indicator in popular_comparison_indicators:
                indicator_slugs_str = slugify(indicator)
                start_year_sitemap = 1960
                end_year_sitemap = datetime.now().year - 2
                compare_url_path = f"/compare/{'-vs-'.join(country_slugs)}/{indicator_slugs_str}/{start_year_sitemap}/{end_year_sitemap}"
                sitemap_content += _generate_url_entry(f"{base_url}{compare_url_path}", lastmod, "0.6")

    popular_indicators = ['gdp', 'gdp_per_capita', 'inflation', 'unemployment', 'trade_gdp', 'debt_to_gdp']
    current_year_sitemap = datetime.now().year - 2
    for country_code in popular_country_codes:
        country_slug = slugify(get_country_name(country_code))
        for indicator1, indicator2 in combinations(popular_indicators, 2):
            indicator1_slug = slugify(indicator1)
            indicator2_slug = slugify(indicator2)
            correlation_url_path = f"/correlations/{country_slug}/{indicator1_slug}-vs-{indicator2_slug}/2000/{current_year_sitemap}"
            sitemap_content += _generate_url_entry(f"{base_url}{correlation_url_path}", lastmod, "0.5")

    sitemap_content += _generate_sitemap_footer()
    return sitemap_content

SITEMAP_GENERATORS = {
    'main': generate_sitemap_static_and_countries,
    'rankings': generate_sitemap_rankings,
    'analysis': generate_sitemap_analysis,
}

def generate_sitemap_index(base_url):
    """Generates the sitemap index file."""
    sitemap_index = '<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    lastmod = datetime.now().strftime('%Y-%m-%d')
    base_url = base_url.rstrip('/')
    for part_name in SITEMAP_GENERATORS:
        filename = f"sitemap-{part_name}.xml"
        sitemap_index += f'  <sitemap><loc>{base_url}/{filename}</loc><lastmod>{lastmod}</lastmod></sitemap>\n'
    sitemap_index += '</sitemapindex>\n'
    return sitemap_index


@app.route("/sitemap.xml")
@app.route("/sitemap_for_google.xml")
def sitemap_index_route():
    """Serves the cached sitemap index."""
    xml = cache.get('sitemap_index_xml')
    if not xml:
        base_url = os.environ.get('BASE_URL', 'https://econscope.xyz')
        xml = generate_sitemap_index(base_url)
        cache.set('sitemap_index_xml', xml, timeout=86400)
    return Response(xml, mimetype="application/xml")

@app.route("/sitemap-<part_name>.xml")
def sitemap_part_route(part_name):
    """Serves a part of the sitemap."""
    generator_func = SITEMAP_GENERATORS.get(part_name)
    if not generator_func:
        return "Not Found", 404

    filename = f"sitemap-{part_name}.xml"
    cache_key = f"sitemap_{filename}"
    xml = cache.get(cache_key)

    if not xml:
        base_url = os.environ.get('BASE_URL', 'https://econscope.xyz')
        xml = generator_func(base_url)
        cache.set(cache_key, xml, timeout=86400)

    return Response(xml, mimetype="application/xml")

@app.route("/correlations", methods=["GET"])

def correlations():
    metadata = seo_metadata.get('correlations', {})
    log_activity(
        activity_type="view_correlations_page",
        details="Viewed Correlations Page"
    )
    country_list = sorted([(c.alpha_3, c.name) for c in pycountry.countries], key=lambda x: x[1])
    corr_sd = {
        '@context': 'https://schema.org',
        '@type': 'WebPage',
        'name': 'Economic Correlations Explorer',
        'url': 'https://econscope.xyz/correlations',
        'breadcrumb': {'@type': 'BreadcrumbList', 'itemListElement': [
            {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
            {'@type': 'ListItem', 'position': 2, 'name': 'Correlations', 'item': 'https://econscope.xyz/correlations'}
        ]}
    }
    return render_template("correlations.html", valid_indicators=codes.keys(), current_year=datetime.now().year, countries=country_list, meta_title=metadata.get('title'), meta_description=metadata.get('description'), structured_data=json.dumps(corr_sd))

@app.route("/correlations/analyze", methods=["POST"])
def analyze_correlations_submit():
    country_code = request.form.get("country")
    start_year = request.form.get("start_year")
    end_year = request.form.get("end_year")
    indicator1 = request.form.get("indicator1")
    indicator2 = request.form.get("indicator2")

    if not all([country_code, start_year, end_year, indicator1, indicator2]):
        flash("Please fill out all fields.", "danger")
        return redirect(url_for('correlations'))

    country_name = get_country_name(country_code)
    if not country_name or country_name == country_code:
        flash(f"Invalid country code: {country_code}", "danger")
        return redirect(url_for('correlations'))

    country_slug = slugify(country_name)
    indicator1_slug = slugify(indicator1)
    indicator2_slug = slugify(indicator2)

    return redirect(url_for('correlation_seo',
                            country_name_slug=country_slug,
                            indicator1_slug=indicator1_slug,
                            indicator2_slug=indicator2_slug,
                            start_year=start_year,
                            end_year=end_year))

@app.route("/correlations/<country_name_slug>/<indicator1_slug>-vs-<indicator2_slug>/<int:start_year>/<int:end_year>")
def correlation_seo(country_name_slug, indicator1_slug, indicator2_slug, start_year, end_year):
    country_code = get_country_code_from_slug(country_name_slug)
    if not country_code:
        flash(f"Country not found for {country_name_slug}.", "danger")
        return redirect(url_for('correlations'))

    indicator1 = next((key for key in codes_raw.keys() if slugify(key) == indicator1_slug), None)
    indicator2 = next((key for key in codes_raw.keys() if slugify(key) == indicator2_slug), None)

    if not indicator1 or not indicator2:
        flash("Invalid indicators in URL.", "danger")
        return redirect(url_for('correlations'))

    country_name = get_country_name(country_code)
    years = list(range(start_year, end_year + 1))

    with ThreadPoolExecutor() as executor:
        future1 = executor.submit(get_data, indicator1, country_code, years)
        future2 = executor.submit(get_data, indicator2, country_code, years)
        data1 = future1.result()
        data2 = future2.result()

    aligned_data = {}
    for year in years:
        val1 = data1.get(year, {}).get('value')
        val2 = data2.get(year, {}).get('value')
        if val1 is not None and val2 is not None:
            aligned_data[year] = {"indicator1": val1, "indicator2": val2}

    scatter_data = [{"year": y, "x": v["indicator1"], "y": v["indicator2"]} for y, v in aligned_data.items()]
    correlation = None
    if len(scatter_data) > 1:
        x_values = [d['x'] for d in scatter_data]
        y_values = [d['y'] for d in scatter_data]
        correlation = np.corrcoef(x_values, y_values)[0, 1]

    log_activity("view_correlation_seo", f"Viewed correlation for {country_name} between {indicator1} and {indicator2} | {country_name_slug} | {indicator1_slug} | {indicator2_slug} | {start_year} | {end_year}")

    indicator1_display = indicator1.replace('_', ' ').title()
    indicator2_display = indicator2.replace('_', ' ').title()
    meta_title = f"{indicator1_display} vs {indicator2_display} in {country_name} ({start_year}–{end_year}) | EconScope"

    if pd.isna(correlation):
        correlation = 0

    corr_desc = "strong positive" if correlation > 0.7 else "positive" if correlation > 0.3 else "weak" if correlation > -0.3 else "negative"
    corr_coeff_str = f"{correlation:.2f}" if correlation != 0 else "N/A"
    meta_description = (
        f"Does {indicator1_display} predict {indicator2_display} in {country_name}? "
        f"Explore the {corr_desc} correlation (r={corr_coeff_str}) from {start_year} to {end_year}. "
        f"Interactive scatter plot, year-by-year data table, and trend analysis — free on EconScope."
    )

    structured_data = generate_structured_data(
        'correlation',
        country=country_name,
        indicator1=indicator1_display,
        indicator2=indicator2_display,
        url=request.path
    )

    return render_template("correlation_results.html",
                           country=country_name,
                           indicator1=indicator1,
                           indicator2=indicator2,
                           correlation=correlation,
                           scatter_data=scatter_data,
                           years=sorted(aligned_data.keys()),
                           is_two_countries=False,
                           meta_title=meta_title,
                           meta_description=meta_description,
                           structured_data=json.dumps(structured_data) if structured_data else None)

@app.route("/correlations/analyze_two_countries", methods=["POST"])
def analyze_two_countries_submit():
    country1_code = request.form.get("country1")
    country2_code = request.form.get("country2")
    start_year = request.form.get("start_year")
    end_year = request.form.get("end_year")
    indicator1 = request.form.get("indicator1")
    indicator2 = request.form.get("indicator2")

    if not all([country1_code, country2_code, start_year, end_year, indicator1, indicator2]):
        flash("Please fill out all fields.", "danger")
        return redirect(url_for('correlations'))

    country1_name = get_country_name(country1_code)
    country2_name = get_country_name(country2_code)

    if not country1_name or country1_name == country1_code or not country2_name or country2_name == country2_code:
        flash("Invalid country code provided.", "danger")
        return redirect(url_for('correlations'))

    country1_slug = slugify(country1_name)
    country2_slug = slugify(country2_name)
    indicator1_slug = slugify(indicator1)
    indicator2_slug = slugify(indicator2)

    return redirect(url_for('correlation_two_countries_seo',
                            country1_slug=country1_slug,
                            country2_slug=country2_slug,
                            indicator1_slug=indicator1_slug,
                            indicator2_slug=indicator2_slug,
                            start_year=start_year,
                            end_year=end_year))

@app.route("/correlations/<country1_slug>-vs-<country2_slug>/<indicator1_slug>-vs-<indicator2_slug>/<int:start_year>/<int:end_year>")
def correlation_two_countries_seo(country1_slug, country2_slug, indicator1_slug, indicator2_slug, start_year, end_year):
    country1_code = get_country_code_from_slug(country1_slug)
    country2_code = get_country_code_from_slug(country2_slug)
    if not country1_code or not country2_code:
        flash("Country not found in URL.", "danger")
        return redirect(url_for('correlations'))

    indicator1 = next((key for key in codes_raw.keys() if slugify(key) == indicator1_slug), None)
    indicator2 = next((key for key in codes_raw.keys() if slugify(key) == indicator2_slug), None)
    if not indicator1 or not indicator2:
        flash("Invalid indicators in URL.", "danger")
        return redirect(url_for('correlations'))

    country1_name = get_country_name(country1_code)
    country2_name = get_country_name(country2_code)
    years = list(range(start_year, end_year + 1))

    with ThreadPoolExecutor() as executor:
        future1 = executor.submit(get_data, indicator1, country1_code, years)
        future2 = executor.submit(get_data, indicator2, country2_code, years)
        data1 = future1.result()
        data2 = future2.result()

    aligned_data = {}
    for year in years:
        val1 = data1.get(year, {}).get('value')
        val2 = data2.get(year, {}).get('value')
        if val1 is not None and val2 is not None:
            aligned_data[year] = {"indicator1": val1, "indicator2": val2}

    scatter_data = [{"year": y, "x": v["indicator1"], "y": v["indicator2"]} for y, v in aligned_data.items()]
    correlation = None
    if len(scatter_data) > 1:
        x_values = [d['x'] for d in scatter_data]
        y_values = [d['y'] for d in scatter_data]
        correlation = np.corrcoef(x_values, y_values)[0, 1]

    log_activity("compare_countries_correlation_seo", f"Compared {indicator1} in {country1_name} with {indicator2} in {country2_name} | {country1_slug} | {country2_slug} | {indicator1_slug} | {indicator2_slug} | {start_year} | {end_year}")

    meta_title = f"Correlation: {indicator1.replace('_', ' ').title()} in {country1_name} vs {indicator2.replace('_', ' ').title()} in {country2_name}"
    meta_description = (
        f"Compare {indicator1.replace('_', ' ').title()} in {country1_name} against "
        f"{indicator2.replace('_', ' ').title()} in {country2_name} from {start_year} to {end_year}. "
        f"Interactive scatter plot, year-by-year breakdown, and correlation coefficient — free on EconScope."
    )

    return render_template("correlation_results.html",
                           country=f"{country1_name} vs {country2_name}",
                           indicator1=f"{indicator1} ({country1_name})",
                           indicator2=f"{indicator2} ({country2_name})",
                           correlation=correlation,
                           scatter_data=scatter_data,
                           years=sorted(aligned_data.keys()),
                           is_two_countries=True,
                           meta_title=meta_title,
                           meta_description=meta_description)

@app.route("/rankings")
def rankings():
    metadata = seo_metadata.get('rankings', {})
    current_year = datetime.now().year
    log_activity(
        activity_type="view_rankings_page",
        details="Viewed Rankings Page"
    )
    rank_sd = {
        '@context': 'https://schema.org',
        '@type': 'WebPage',
        'name': 'Global Economic Rankings',
        'url': 'https://econscope.xyz/rankings',
        'breadcrumb': {'@type': 'BreadcrumbList', 'itemListElement': [
            {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
            {'@type': 'ListItem', 'position': 2, 'name': 'Rankings', 'item': 'https://econscope.xyz/rankings'}
        ]}
    }
    return render_template("rankings.html", current_year=current_year, valid_indicators=codes.keys(), meta_title=metadata.get('title'), meta_description=metadata.get('description'), structured_data=json.dumps(rank_sd))


@app.route("/rankings/<indicator_slug>/<int:year>")
def rankings_seo(indicator_slug, year):
    requested_year = year
    indicator = None
    for indicator_key in codes_raw.keys():
        if slugify(indicator_key) == indicator_slug:
            indicator = indicator_key
            break

    if not indicator:
        flash(f"Indicator not found for {indicator_slug}.", "danger")
        return redirect(url_for('rankings'))

    rankings_data = get_global_data(indicator, year)

    if not rankings_data:
        for i in range(1, 11):
            temp_year = year - i
            rankings_data = get_global_data(indicator, temp_year)
            if rankings_data:
                year = temp_year
                break

    if rankings_data and year != requested_year:
        return redirect(url_for('rankings_seo', indicator_slug=indicator_slug, year=year), 301)
    if not rankings_data:
        flash("No data available for the selected indicator and year range.", "danger")
        return redirect(url_for('rankings'))

    rankings_list = []
    countries = []
    values = []

    sorted_rankings = sorted([(code, data) for code, data in rankings_data.items()],
                             key=lambda x: x[1]["rank"])

    for code, data in sorted_rankings:
        country_name = get_country_name(code)
        rankings_list.append({
            "rank": data["rank"],
            "name": country_name,
            "iso3": code,
            "value": data["value"],
            "slug": slugify(country_name)
        })

        if len(countries) < 20:
            countries.append(country_name)
            values.append(data["value"])

    indicator_info = get_indicator_info(indicator)
    data_source = "World Bank Development Indicators"
    indicator_unit = codes_raw[indicator][1]
    indicator_name_display = indicator.replace('_', ' ').title()
    log_activity("view_ranking_seo", f"Viewed rankings for {indicator_name_display} in {year} | {indicator_slug} | {year}")

    meta_title = f"{indicator_name_display} by Country {year} - World Rankings | EconScope"
    top_countries = ', '.join([r['name'] for r in rankings_list[:3]])
    unit = codes_raw.get(indicator, (None, ''))[1]
    unit_str = f" ({unit})" if unit else ""
    meta_description = (
        f"World {indicator_name_display}{unit_str} rankings for {year}. "
        f"Top countries: {top_countries}. "
        f"Compare all {len(rankings_list)} countries with interactive charts, "
        f"historical trends and free data export. Updated with latest World Bank data."
    )

    structured_data = generate_structured_data(
        'rankings',
        indicator=indicator_name_display,
        year=year,
        url=request.path
    )

    return render_template("rankings_results.html",
                           indicator=indicator,
                           year=year,
                           rankings=rankings_list,
                           countries=countries,
                           values=values,
                           indicator_info=indicator_info,
                           data_source=data_source,
                           meta_title=meta_title,
                           meta_description=meta_description,
                           indicator_unit=indicator_unit,
                           structured_data=json.dumps(structured_data) if structured_data else None)


@cache.memoize(timeout=86400)
def get_indicator_info(indicator):
    """Fetch indicator information from the World Bank API."""
    try:
        indicator_code = codes_raw.get(indicator, (None, None))[0]
        if not indicator_code:
            return f"Data for {indicator.replace('_', ' ').title()}"

        url = f"https://api.worldbank.org/v2/indicator/{indicator_code}?format=json"
        response = requests.get(url, timeout=10)

        if response.status_code == 200:
            data = response.json()
            if isinstance(data, list) and len(data) > 1 and data[1]:
                description = data[1][0].get('sourceNote')
                if description:
                    return description
    except Exception as e:
        logger.error(f"Error fetching indicator info for {indicator}: {e}")

    indicator_descriptions = {
        "gdp": "Gross Domestic Product (GDP) is the total value of all goods and services produced in a country in a specific time period.",
        "gdp_per_capita": "GDP per capita is the GDP divided by the total population, providing an average measure of economic output per person.",
        "gdp_growth": "GDP growth rate shows the year-over-year percentage change in a country's economic output.",
        "inflation": "Inflation measures the annual percentage change in the general price level of goods and services.",
        "unemployment": "Unemployment rate represents the percentage of the labor force that is jobless and actively seeking employment.",
        "population": "Total population count of a country or region.",
        "life_expectancy": "Average number of years a newborn is expected to live if mortality patterns remain constant.",
        "foreign_investment_net": "Is the net inflow of foreign direct invesment in a country.",
        "exports_gdp": "Exports as a percentage of GDP measures the value of goods and services sold to other countries relative to economic output.",
        "imports_gdp": "Imports as a percentage of GDP measures the value of goods and services purchased from other countries relative to economic output.",
        "gini_index": "The Gini index measures income inequality, with higher values indicating greater inequality.",
        "poverty_rate": "Percentage of the population living below the national poverty line.",
        "debt": "Government debt as a percentage of GDP indicates the level of a country's indebtedness relative to its economic output."
    }
    return indicator_descriptions.get(indicator, f"Data for {indicator.replace('_', ' ').title()}")

@app.template_filter('format_number')
def format_number(value):
    if value is None:
        return "N/A"

    if isinstance(value, (int, float)):
        sign = "-" if value < 0 else ""
        abs_value = abs(value)

        if abs_value >= 1_000_000_000_000:
            return f"{sign}{abs_value/1_000_000_000_000:.2f} trillion"
        elif abs_value >= 1_000_000_000:
            return f"{sign}{abs_value/1_000_000_000:.2f} billion"
        elif abs_value >= 1_000_000:
            return f"{sign}{abs_value/1_000_000:.2f} million"
        elif abs_value >= 1000:
            return f"{sign}{abs_value:,.0f}"
        elif abs_value % 1 == 0:
            return f"{sign}{abs_value:.0f}"
        else:
            return f"{sign}{abs_value:.2f}"

    return str(value)
@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    form = RegistrationForm()
    if request.method == "POST":
        if form.validate_on_submit():
            try:
                username = form.username.data.lower()
                email = form.email.data.lower()

                existing_user = User.query.filter(db.func.lower(User.username) == username).first()
                if existing_user:
                    flash('Username already taken. Please choose a different one.', 'danger')
                    metadata = seo_metadata.get('register', {})
                    return render_template('register.html', form=form, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

                existing_email = User.query.filter(db.func.lower(User.email) == email).first()
                if existing_email:
                    flash('Email already registered. Please use a different one or login.', 'danger')
                    metadata = seo_metadata.get('register', {})
                    return render_template('register.html', form=form, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

                user = User(username=username, email=email)
                user.set_password(form.password.data)
                db.session.add(user)
                db.session.commit()
                flash('Your account has been created! You can now log in.', 'success')
                return redirect(url_for('login'))
            except Exception as e:
                flash(f'Error creating account: {str(e)}', 'danger')
        else:
            if form.errors:
                flash('Please check your information and try again.', 'danger')

    metadata = seo_metadata.get('register', {})
    return render_template('register.html', form=form, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    form = LoginForm()
    if request.method == "POST":
        # Disabled unless all three ADMIN_* vars are set. Never fall back to a
        # default credential: this source is public, so a default is a backdoor.
        admin_email = (os.environ.get('ADMIN_EMAIL') or '').strip().lower()
        admin_password = os.environ.get('ADMIN_PASSWORD') or ''
        admin_username = (os.environ.get('ADMIN_USERNAME') or '').strip().lower()
        admin_login_enabled = bool(admin_email and admin_password and admin_username)

        identifier = request.form.get('identifier', '').lower()

        # compare_digest avoids leaking the password through timing.
        if (
            admin_login_enabled
            and identifier in (admin_email, admin_username)
            and hmac.compare_digest(request.form.get('password', ''), admin_password)
        ):
            user = User.query.filter(db.func.lower(User.username) == admin_username).first()

            if not user:
                user = User(username=admin_username, email=admin_email)
                user.set_password(admin_password)
                user.created_at = datetime.utcnow()
                db.session.add(user)
                db.session.commit()
                logger.info('Admin account created during login')

            login_user(user, remember=True)
            user.last_login = datetime.utcnow()
            db.session.commit()
            return redirect(url_for('admin_dashboard'))

        if form.validate_on_submit():
            identifier = form.identifier.data.lower()

            user = User.query.filter(db.func.lower(User.email) == identifier).first()

            if not user:
                user = User.query.filter(db.func.lower(User.username) == identifier).first()

            if user and user.check_password(form.password.data):
                login_user(user, remember=form.remember.data)
                user.last_login = datetime.utcnow()
                db.session.commit()

                next_url = request.args.get('next', '/')
                if not next_url.startswith('/') or next_url.startswith('//'):
                    next_url = '/'
                return redirect(next_url)
            else:
                flash('Login unsuccessful. Please check email/username and password.', 'danger')
        else:
            if form.errors:
                flash('Please check your email/username and password and try again.', 'danger')

    metadata = seo_metadata.get('login', {})
    return render_template('login.html', form=form, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

@app.route("/logout")
def logout():
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('home'))

def format_activity_for_display(activity):
    """Format activity log entry into user-friendly display with link
    Returns None for activities that should be hidden"""
    import re

    activity_type = activity.activity_type
    details = activity.details or ""

    if activity_type.startswith("view_") and activity_type not in ["view_correlation_seo", "view_ranking_seo", "view_country_seo"]:
        return None

    portfolio_activities = [
        "create_portfolio", "delete_portfolio", "edit_portfolio",
        "add_holding", "delete_holding", "edit_holding",
        "increment_holding_shares", "decrement_holding_shares"
    ]
    if activity_type in portfolio_activities:
        return None

    paper_trading_activities = ["paper_trade_buy", "paper_trade_sell"]
    if activity_type in paper_trading_activities:
        return None

    message = details
    link = None
    icon = "fa-circle"

    def get_country_slug_from_code(country_code):
        try:
            country = pycountry.countries.get(alpha_3=country_code)
            if country:
                return slugify(country.name)
        except (KeyError, AttributeError, LookupError):
            logger.debug("could not slugify country code %s", country_code)
        return None

    if activity_type == "view_country_seo":
        match = re.search(r'\(([A-Z]{3})\)', details)
        country_code = match.group(1) if match else None
        country_name = re.search(r'for (.+) \(', details)
        country_name = country_name.group(1) if country_name else "a country"
        message = f"Analyzed {country_name}"
        if country_code:
            country_slug = get_country_slug_from_code(country_code)
            if country_slug:
                link = url_for('country_seo', country_name_slug=country_slug)
        icon = "fa-flag"

    elif activity_type == "compare_countries_seo":
        parts = details.split(' | ')
        if len(parts) == 5:
            countries_text = re.search(r'for (.+)$', parts[0])
            countries_slug = parts[1]
            indicators_slug = parts[2]
            start_year = parts[3]
            end_year = parts[4]
            message = f"Compared {countries_text.group(1)}" if countries_text else "Compared countries"
            link = url_for('compare_countries',
                          countries_slug=countries_slug,
                          indicators_slug=indicators_slug,
                          start_year=int(start_year),
                          end_year=int(end_year))
        else:
            countries = re.search(r'for (.+) via', details)
            message = f"Compared {countries.group(1)}" if countries else "Compared countries"
            link = url_for('compare')
        icon = "fa-balance-scale"

    elif activity_type == "view_correlation_seo":
        parts = details.split(' | ')
        if len(parts) == 6:
            match = re.search(r'for (.+) between (.+) and (.+)$', parts[0])
            country_name = match.group(1) if match else "country"
            country_slug = parts[1]
            ind1_slug = parts[2]
            ind2_slug = parts[3]
            start_year = parts[4]
            end_year = parts[5]
            message = f"Analyzed correlation in {country_name}"
            link = url_for('correlation_seo',
                          country_name_slug=country_slug,
                          indicator1_slug=ind1_slug,
                          indicator2_slug=ind2_slug,
                          start_year=int(start_year),
                          end_year=int(end_year))
        else:
            logger.info("Skipping old format correlation activity:", details)
            return None
        icon = "fa-chart-line"

    elif activity_type == "compare_countries_correlation_seo":
        parts = details.split(' | ')
        if len(parts) == 7:
            match = re.search(r'Compared (.+) in (.+) with (.+) in (.+)$', parts[0])
            if match:
                ind1, country1, ind2, country2 = match.groups()
                message = f"Compared {ind1} in {country1} vs {ind2} in {country2}"
            else:
                message = "Compared indicators across countries"
            country1_slug = parts[1]
            country2_slug = parts[2]
            ind1_slug = parts[3]
            ind2_slug = parts[4]
            start_year = parts[5]
            end_year = parts[6]
            link = url_for('correlation_two_countries_seo',
                          country1_slug=country1_slug,
                          country2_slug=country2_slug,
                          indicator1_slug=ind1_slug,
                          indicator2_slug=ind2_slug,
                          start_year=int(start_year),
                          end_year=int(end_year))
        else:
            return None
        icon = "fa-chart-line"

    elif activity_type == "view_ranking_seo":
        parts = details.split(' | ')
        if len(parts) == 3:
            match = re.search(r'for (.+) in (\d+)$', parts[0])
            indicator_name = match.group(1) if match else "indicator"
            year_display = match.group(2) if match else parts[2]
            indicator_slug = parts[1]
            year = parts[2]
            message = f"Viewed {year_display} rankings for {indicator_name}"
            link = url_for('rankings_seo', indicator_slug=indicator_slug, year=int(year))
        else:
            match = re.search(r'for (.+) in (\d+)', details)
            message = f"Viewed {match.group(2)} rankings for {match.group(1)}" if match else "Viewed country rankings"
            link = url_for('rankings')
        icon = "fa-trophy"

    elif activity_type == "run_policy_simulation":
        return None

    else:
        return None

    return {
        'message': message,
        'link': link,
        'icon': icon,
        'timestamp': activity.timestamp
    }

@app.route("/profile")
@login_required
def profile():
    """User profile page"""
    portfolios = StockPortfolio.query.filter_by(user_id=current_user.id).all()
    recent_activities_raw = ActivityLog.query.filter_by(user_id=current_user.id)\
        .order_by(ActivityLog.timestamp.desc())\
        .limit(20)\
        .all()

    recent_activities = [
        format_activity_for_display(activity)
        for activity in recent_activities_raw
    ]
    recent_activities = [a for a in recent_activities if a is not None][:10]

    return render_template('profile.html',
                         portfolios=portfolios,
                         recent_activities=recent_activities)


@app.route('/api/admin/analytics')
@login_required
def admin_analytics_api():
    """JSON endpoint for admin dashboard charts."""
    if not current_user.is_authenticated or current_user.username != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
    from datetime import datetime, timedelta

    from sqlalchemy import func
    now = datetime.utcnow()

    days_30 = [(now - timedelta(days=i)).date() for i in range(29, -1, -1)]
    daily_raw = db.session.query(
        func.date(ActivityLog.timestamp).label('day'),
        func.count(ActivityLog.id).label('cnt')
    ).filter(ActivityLog.timestamp >= now - timedelta(days=30)).group_by('day').all()
    daily_map = {r.day: r.cnt for r in daily_raw}
    daily_labels = [str(d) for d in days_30]
    daily_values = [daily_map.get(str(d), 0) for d in days_30]

    type_raw = db.session.query(
        ActivityLog.activity_type,
        func.count(ActivityLog.id).label('cnt')
    ).group_by(ActivityLog.activity_type).order_by(func.count(ActivityLog.id).desc()).limit(15).all()
    type_labels = [r.activity_type or 'unknown' for r in type_raw]
    type_values = [r.cnt for r in type_raw]

    hour_raw = db.session.query(
        func.strftime('%H', ActivityLog.timestamp).label('hr'),
        func.count(ActivityLog.id).label('cnt')
    ).group_by('hr').all()
    hour_map = {int(r.hr): r.cnt for r in hour_raw if r.hr}
    hour_labels = list(range(24))
    hour_values = [hour_map.get(h, 0) for h in hour_labels]

    user_raw = db.session.query(
        func.date(User.created_at).label('day'),
        func.count(User.id).label('cnt')
    ).filter(User.created_at >= now - timedelta(days=30)).group_by('day').all()
    user_map = {r.day: r.cnt for r in user_raw}
    user_values = [user_map.get(str(d), 0) for d in days_30]
    total_before = db.session.query(func.count(User.id)).filter(
        User.created_at < now - timedelta(days=30)
    ).scalar() or 0
    running = total_before
    user_cumulative = []
    for v in user_values:
        running += v
        user_cumulative.append(running)

    top_raw = db.session.query(
        ActivityLog.activity_type,
        func.count(ActivityLog.id).label('cnt')
    ).filter(ActivityLog.timestamp >= now - timedelta(days=7)).group_by(
        ActivityLog.activity_type
    ).order_by(func.count(ActivityLog.id).desc()).limit(10).all()
    top_labels = [r.activity_type or 'unknown' for r in top_raw]
    top_values = [r.cnt for r in top_raw]

    total_users = db.session.query(func.count(User.id)).scalar() or 0
    total_events = db.session.query(func.count(ActivityLog.id)).scalar() or 0
    new_7d = db.session.query(func.count(User.id)).filter(
        User.created_at >= now - timedelta(days=7)).scalar() or 0
    active_7d = db.session.query(func.count(func.distinct(ActivityLog.user_id))).filter(
        ActivityLog.timestamp >= now - timedelta(days=7)).scalar() or 0
    events_today = db.session.query(func.count(ActivityLog.id)).filter(
        func.date(ActivityLog.timestamp) == str(now.date())).scalar() or 0
    events_7d = db.session.query(func.count(ActivityLog.id)).filter(
        ActivityLog.timestamp >= now - timedelta(days=7)).scalar() or 0

    return jsonify({
        'kpi': {
            'total_users': total_users,
            'total_events': total_events,
            'new_users_7d': new_7d,
            'active_users_7d': active_7d,
            'events_today': events_today,
            'events_7d': events_7d,
        },
        'daily': {'labels': daily_labels, 'values': daily_values},
        'user_growth': {'labels': daily_labels, 'values': user_cumulative},
        'by_type': {'labels': type_labels, 'values': type_values},
        'by_hour': {'labels': hour_labels, 'values': hour_values},
        'top_pages': {'labels': top_labels, 'values': top_values},
    })

@app.route("/admin/dashboard")
@login_required
def admin_dashboard():
    if current_user.username != 'admin':
        flash('Access denied. Admin privileges required.', 'danger')
        return redirect(url_for('home'))

    page = request.args.get('page', 1, type=int)
    activity_type = request.args.get('activity_type', '')

    query = ActivityLog.query

    if activity_type:
        query = query.filter(ActivityLog.activity_type == activity_type)

    pagination = query.order_by(ActivityLog.timestamp.desc()).paginate(page=page, per_page=20, error_out=False)
    activities = pagination.items

    anonymous_count = db.session.query(ActivityLog.ip_address).filter(ActivityLog.is_anonymous == True).distinct().count()
    stats = {
        'total_users': User.query.count(),
        'total_activities': ActivityLog.query.count(),
        'new_users_30d': User.query.filter(User.created_at >= datetime.utcnow() - timedelta(days=30)).count(),
        'active_users_7d': db.session.query(ActivityLog.user_id).distinct().filter(ActivityLog.timestamp >= datetime.utcnow() - timedelta(days=7), ActivityLog.is_anonymous == False).count(),
        'anonymous_users_7d': db.session.query(ActivityLog.ip_address).distinct().filter(ActivityLog.timestamp >= datetime.utcnow() - timedelta(days=7), ActivityLog.is_anonymous == True).count(),
        'total_anonymous_users': anonymous_count
    }

    active_users_subquery = db.session.query(
        ActivityLog.user_id,
        db.func.count(ActivityLog.id).label('activity_count'),
        db.func.max(ActivityLog.timestamp).label('last_active')
    ).group_by(ActivityLog.user_id).subquery()

    active_users = db.session.query(
        User.username,
        active_users_subquery.c.activity_count,
        active_users_subquery.c.last_active
    ).join(active_users_subquery, User.id == active_users_subquery.c.user_id)\
    .order_by(active_users_subquery.c.activity_count.desc()).limit(10).all()

    feature_counts = db.session.query(
        ActivityLog.activity_type,
        db.func.count(ActivityLog.id).label('count')
    ).group_by(ActivityLog.activity_type).all()

    total_activities = sum(count for _, count in feature_counts)
    popular_features = [
        {
            'name': activity_type.replace('_', ' ').title(),
            'count': count,
            'percentage': round((count / total_activities) * 100, 1) if total_activities > 0 else 0
        }
        for activity_type, count in feature_counts
    ]
    popular_features.sort(key=lambda x: x['count'], reverse=True)

    all_users = User.query.filter(User.username != 'admin').order_by(User.created_at.desc()).all()

    return render_template('admin_dashboard.html',
                          activities=activities,
                          pagination=pagination,
                          stats=stats,
                          active_users=active_users,
                          popular_features=popular_features,
                          all_users=all_users,
                          recent_activities=activities,
                          users=all_users,
                          User=User)

@app.route("/admin/delete_user/<int:user_id>", methods=['POST'])
@login_required
def admin_delete_user(user_id):
    if current_user.username != 'admin':
        flash('Access denied. Admin privileges required.', 'danger')
        return redirect(url_for('home'))

    user_to_delete = User.query.get_or_404(user_id)
    if user_to_delete.username == 'admin':
        flash('Cannot delete the admin account.', 'danger')
        return redirect(url_for('admin_dashboard'))

    StockPortfolio.query.filter_by(user_id=user_id).delete()
    PaperPortfolio.query.filter_by(user_id=user_id).delete()
    ActivityLog.query.filter_by(user_id=user_id).delete()

    db.session.delete(user_to_delete)
    db.session.commit()
    flash(f'User {user_to_delete.username} has been deleted.', 'success')
    return redirect(url_for('admin_dashboard'))

def log_activity(activity_type, details=None):
    """Log user activity with robust error handling to prevent failures"""
    try:
        if current_user.is_authenticated and current_user.username == 'admin':
            return

        if current_user.is_authenticated:
            activity = ActivityLog(
                user_id=current_user.id,
                activity_type=activity_type,
                details=details,
                is_anonymous=False
            )
        else:
            ip_address = request.remote_addr
            if request.headers.get('X-Forwarded-For'):
                ip_address = request.headers.get('X-Forwarded-For').split(',')[0].strip()

            activity = ActivityLog(
                user_id=None,
                activity_type=activity_type,
                details=details,
                ip_address=ip_address,
                is_anonymous=True
            )

        try:
            db.session.add(activity)
            db.session.commit()
            logger.info(f"Activity logged: {activity_type}")
        except Exception as e:
            db.session.rollback()
            logger.error(f"Failed to commit activity log: {str(e)}")
    except Exception as e:
        logger.error(f"Error in activity logging: {str(e)}")
        # Do not re-raise the exception, let the app continue

def verify_activity_log_table():
    """Check if ActivityLog table exists with the expected structure and repair if needed"""
    try:
        ActivityLog.query.limit(1).all()
        logger.info("✅ ActivityLog table verified successfully")
        return True
    except Exception as e:
        logger.error(f"⚠️ ActivityLog table check failed: {str(e)}")

        try:
            logger.info("Attempting to repair ActivityLog table...")
            activity_log_table = ActivityLog.__table__
            activity_log_table.drop(db.engine, checkfirst=True)
            activity_log_table.create(db.engine)
            logger.info("✅ ActivityLog table repaired successfully")
            return True
        except Exception as repair_error:
            logger.error(f"❌ Failed to repair ActivityLog table: {str(repair_error)}")
            return False

def validate_indicators_parallel():
    """Validate World Bank API indicators in parallel with a circuit breaker for API outages."""
    import threading

    validated_codes = {}

    failure_lock = threading.Lock()
    consecutive_failures = 0
    api_is_down = False
    MAX_CONSECUTIVE_FAILURES = 10

    def test_wb_indicator(item):
        nonlocal consecutive_failures, api_is_down

        if api_is_down:
            return None

        code_name, (code_value, _) = item
        for year_offset in range(5):
            if api_is_down:
                return None

            test_year_attempt = datetime.now().year - 2 - year_offset
            try:
                url = f"https://api.worldbank.org/v2/country/all/indicator/{code_value}?format=json&date={test_year_attempt}&per_page=1"
                response = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=5)
                if response.status_code == 200:
                    data = response.json()
                    if data and isinstance(data, list) and len(data) > 1 and data[1]:
                        with failure_lock:
                            consecutive_failures = 0
                        return code_name, code_value
            except requests.exceptions.RequestException:
                with failure_lock:
                    consecutive_failures += 1
                    logger.error(f"Indicator validation request failed ({consecutive_failures}/{MAX_CONSECUTIVE_FAILURES}) code e")
                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES and not api_is_down:
                        logger.info("World Bank API appears to be down. Aborting further indicator checks.")
                        api_is_down = True
                continue
        return None

    is_development = os.environ.get('FLASK_ENV') == 'development' or os.environ.get('FLASK_DEBUG') == '1'
    if is_development and os.environ.get('SKIP_INDICATOR_TEST', '0') == '1':
        logger.info(f"Development mode: Using all {len(codes_raw)} indicators without testing")
        return {name: code for name, (code, _) in codes_raw.items()}

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {executor.submit(test_wb_indicator, item): item[0] for item in codes_raw.items()}

        for future in as_completed(futures):
            if api_is_down:
                break

            result = future.result()
            if result:
                code_name, code_value = result
                validated_codes[code_name] = code_value

    if api_is_down:
        logger.warning("Fallback: Using all indicators since the World Bank API appears to be down.")
        return {name: code for name, (code, _) in codes_raw.items()}

    if not validated_codes:
        logger.warning("Warning: No valid indicators found after checking. Falling back to all indicators.")
        return {name: code for name, (code, _) in codes_raw.items()}

    logger.info(f"Filtered {len(codes_raw)} raw indicators to {len(validated_codes)} valid indicators")
    return validated_codes

class _LazyIndicatorCodes(Mapping):
    """Defer indicator validation until first use.

    Validation probes ~178 World Bank endpoints. Doing that at import time made
    the module slow to load, impossible to import offline, and forced every test
    run to hit the network. Behaves as a plain read-only dict once populated.
    """

    def __init__(self, loader):
        self._loader = loader
        self._data = None

    def _ensure(self):
        if self._data is None:
            self._data = self._loader()
            logger.info("validated %d World Bank indicators", len(self._data))
        return self._data

    def __getitem__(self, key):
        return self._ensure()[key]

    def __iter__(self):
        return iter(self._ensure())

    def __len__(self):
        return len(self._ensure())


codes = _LazyIndicatorCodes(validate_indicators_parallel)

policy_indicators = {
    'government_expenditure': 'NE.CON.GOVT.ZS',
    'tax_revenue': 'GC.TAX.TOTL.GD.ZS',
    'interest_rate': 'FR.INR.LEND',
    'inflation': 'FP.CPI.TOTL.ZG',

    'gdp_growth': 'NY.GDP.MKTP.KD.ZG',
    'unemployment': 'SL.UEM.TOTL.ZS',
    'inflation_rate': 'FP.CPI.TOTL.ZG',
}

seo_indicators = [
    "gdp", "gdp_per_capita", "gdp_growth", "inflation", "unemployment",
    "Total_population", "life_expectancy", "foreign_investment_net",
    "exports_gdp", "imports_gdp", "gini_index", "poverty_rate"
]

policy_feature_sets = {
    'gdp_growth': ['government_expenditure', 'tax_revenue', 'interest_rate', 'inflation'],
    'unemployment': ['government_expenditure', 'tax_revenue', 'interest_rate', 'inflation', 'gdp_growth'],
    'inflation_rate': ['government_expenditure', 'tax_revenue', 'interest_rate']
}

@optimize_memory
def collect_policy_data(country_code, start_year=1960, end_year=None):
    """Collect historical economic policy data for a country with lagged variables

    Uses a wider time range and includes lagged variables to better capture cause-effect relationships.
    """
    try:
        if end_year is None:
            end_year = datetime.now().year - 1

        start_year = start_year - 3
        data = {}
    except Exception as e:
        logger.error(f"Error initializing data collection for {country_code}: {e}")
        return None

    for indicator_name, indicator_code in policy_indicators.items():
        indicator_data = {}
        try:
            url = f"https://api.worldbank.org/v2/country/{country_code}/indicator/{indicator_code}?format=json&per_page=100&date={start_year}:{end_year}"
            response = requests.get(url, timeout=30)
            if response.status_code == 200:
                result = response.json()
                if len(result) > 1 and result[1]:
                    for entry in result[1]:
                        if entry['value'] is not None:
                            indicator_data[int(entry['date'])] = float(entry['value'])
            response.close()
        except Exception as e:
            logger.error(f"Error fetching {indicator_name} data for {country_code}: {e}")

        data[indicator_name] = indicator_data

        if len(data) % 3 == 0:
            gc.collect()

    rows = []
    for year in range(start_year + 3, end_year + 1):
        row = {'year': year}
        has_data = False

        for indicator, values in data.items():
            if year in values:
                row[indicator] = values[year]
                has_data = True

                for lag in range(1, 4):
                    prev_year = year - lag
                    if prev_year in values:
                        row[f"{indicator}_lag{lag}"] = values[prev_year]
                    else:
                        row[f"{indicator}_lag{lag}"] = None

        if has_data:
            rows.append(row)

    df = pd.DataFrame(rows)


    if 'interest_rate' in df.columns and 'inflation' in df.columns:
        df['real_interest_rate'] = df['interest_rate'] - df['inflation']

    if 'government_expenditure' in df.columns and 'interest_rate' in df.columns:
        df['fiscal_monetary_mix'] = df['government_expenditure'] * df['interest_rate']

    if 'tax_revenue' in df.columns and 'interest_rate' in df.columns:
        df['tax_monetary_mix'] = df['tax_revenue'] * df['interest_rate']

    if 'government_expenditure' in df.columns and 'tax_revenue' in df.columns:
        df['fiscal_balance_proxy'] = df['tax_revenue'] - df['government_expenditure']


    logger.info(f"Collected data for {country_code}: {len(df)} years with indicators: {list(df.columns)}")

    gc.collect()

    return df

def train_policy_models(country_code):
    """Train regression models for policy simulation with improved temporal awareness"""

    try:
        logger.info(f"Collecting data for {country_code}")
        df = collect_policy_data(country_code)

        if df is None or len(df) < 8:
            logger.info(f"Insufficient data for {country_code}: only {len(df) if df is not None else 0} years available")
            return None
    except Exception as e:
        logger.error(f"Error collecting data for {country_code}: {e}")
        return None

    feature_candidates = {
        'gdp_growth': [
            'government_expenditure', 'tax_revenue', 'interest_rate', 'inflation',
            'gdp_growth_lag1', 'gdp_growth_lag2', 'gdp_growth_lag3',
            'inflation_lag1', 'inflation_lag2',
            'government_expenditure_lag1', 'government_expenditure_lag2',
            'tax_revenue_lag1', 'interest_rate_lag1',
            'real_interest_rate', 'fiscal_monetary_mix', 'tax_monetary_mix',
            'fiscal_balance_proxy'
        ],
        'unemployment': [
            'government_expenditure', 'tax_revenue', 'interest_rate', 'inflation', 'gdp_growth',
            'unemployment_lag1', 'unemployment_lag2', 'unemployment_lag3',
            'gdp_growth_lag1', 'gdp_growth_lag2',
            'government_expenditure_lag1', 'interest_rate_lag1',
            'real_interest_rate', 'fiscal_monetary_mix', 'fiscal_balance_proxy'
        ],
        'inflation': [
            'government_expenditure', 'tax_revenue', 'interest_rate', 'gdp_growth', 'unemployment',
            'inflation_lag1', 'inflation_lag2', 'inflation_lag3',
            'gdp_growth_lag1', 'gdp_growth_lag2',
            'interest_rate_lag1', 'government_expenditure_lag1',
            'real_interest_rate', 'fiscal_monetary_mix'
        ]
    }

    models = {}
    available_columns = set(df.columns) - {'year'}
    logger.info(f"Available indicators: {available_columns}")

    for target_var, candidate_features in feature_candidates.items():
        if target_var not in df.columns:
            logger.info(f"Target variable {target_var} not available for {country_code}")
            continue

        features = [f for f in candidate_features if f in df.columns]

        if len(features) < 3:
            logger.info(f"Not enough features available for {target_var} model")
            continue

        logger.info(f"Training {target_var} model with features: {features}")

        df_model = df.copy()

        lag_cols = [col for col in features if 'lag' in col]
        if lag_cols:
            df_model[lag_cols] = df_model[lag_cols].ffill()

        non_lag_cols = [col for col in features if 'lag' not in col]
        if non_lag_cols:
            df_model[non_lag_cols] = df_model[non_lag_cols].fillna(df_model[non_lag_cols].mean())

        df_model = df_model.dropna(subset=features + [target_var])

        if len(df_model) < 8:
            logger.info(f"Insufficient complete data for {target_var} model: only {len(df_model)} complete data points")
            continue

        X = df_model[features].values
        y = df_model[target_var].values

        scaler = StandardScaler()
        X_scaled = scaler.fit_transform(X)

        model = ElasticNet(
            alpha=0.5,
            l1_ratio=0.5,
            max_iter=10000,
            random_state=42
        )

        model.fit(X_scaled, y)

        coefficients = model.coef_
        feature_coefs = [(features[i], coefficients[i]) for i in range(len(coefficients))]
        feature_coefs.sort(key=lambda x: abs(x[1]), reverse=True)
        logger.info(f"Top {min(10, len(features))} feature coefficients for {target_var}:")
        for feature, coef in feature_coefs[:min(10, len(features))]:
            logger.info(f"  - {feature}: {coef:.4f}")

        y_pred = model.predict(X_scaled)
        r2 = r2_score(y, y_pred)
        logger.info(f"R² score for {target_var}: {r2:.4f}")

        model_data = {
            'model': model,
            'scaler': scaler,
            'features': features,
            'model_type': 'elastic_net'
        }

        db_model = PolicySimulationModel(
            country_code=country_code,
            target_variable=target_var,
            features=json.dumps(features),
            r_squared=r2,
            sample_size=len(df_model),
            model_type='elastic_net'
        )

        db_model.store_model(model_data)

        db.session.add(db_model)
        db.session.commit()

        logger.info(f"Trained {target_var} model for {country_code} with R² = {r2:.4f} using {len(df_model)} data points")

        models[target_var] = {
            'model': model,
            'scaler': scaler,
            'features': features,
            'r_squared': r2,
            'sample_size': len(df_model),
            'model_type': 'elastic_net'
        }

        del X, y, X_scaled, y_pred, df_model
        gc.collect()

    del df
    gc.collect()

    return models

def get_current_policy_values(country_code):
    """Get current values for policy variables"""
    current_year = datetime.now().year - 1

    # Map policy indicator names to actual World Bank codes
    policy_indicator_mapping = {
        'government_expenditure': 'NE.CON.GOVT.ZS',
        'tax_revenue': 'GC.TAX.TOTL.GD.ZS',
        'interest_rate': 'FR.INR.LEND',
        'inflation': 'FP.CPI.TOTL.ZG'
    }

    current_values = {}

    for lever, wb_code in policy_indicator_mapping.items():
        try:
            # Directly call World Bank API instead of using get_data
            url = f"https://api.worldbank.org/v2/country/{country_code}/indicator/{wb_code}?format=json&per_page=10&date={current_year-2}:{current_year}"
            response = requests.get(url, timeout=10)

            if response.status_code == 200:
                result = response.json()
                if len(result) > 1 and result[1]:
                    for entry in result[1]:
                        if entry['value'] is not None:
                            current_values[lever] = float(entry['value'])
                            break

            response.close()
        except Exception as e:
            logger.error(f"Error fetching {lever} for {country_code}: {e}")

        if lever not in current_values:
            defaults = {
                'government_expenditure': 20.0,
                'tax_revenue': 15.0,
                'interest_rate': 5.0,
                'inflation': 2.0
            }
            current_values[lever] = defaults[lever]

    return current_values

@app.route("/policy-simulator")
@app.route("/policy_simulator")
def policy_simulator():
    """Policy simulation page"""
    country_list = [(country.alpha_3, country.name) for country in list(pycountry.countries)]
    country_list.sort(key=lambda x: x[1])
    log_activity(
        activity_type="view_policy_simulator",
        details="Viewed Policy Simulator"
    )
    metadata = seo_metadata.get('policy_simulator', {})
    return render_template("policy_simulator.html", countries=country_list, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

@app.route("/api/policy_simulator/models/<country_code>")
def get_policy_models(country_code):
    """Get policy simulation models for a country"""

    existing_models = PolicySimulationModel.query.filter_by(country_code=country_code).all()

    if existing_models:
        needs_retrain = False
        for model in existing_models:
            if model.model_type != 'elastic_net':
                logger.info(f"Found old model type '{model.model_type}' for {country_code}, will retrain")
                needs_retrain = True
                break

        if needs_retrain:
            logger.info(f"Deleting old models for {country_code}")
            PolicySimulationModel.query.filter_by(country_code=country_code).delete()
            db.session.commit()
            existing_models = []

    if not existing_models or len(existing_models) < 2:
        logger.info(f"Training new models for {country_code}")
        try:
            trained_models = train_policy_models(country_code)
            if not trained_models:
                return jsonify({'error': f'Unable to train economic models for {country_code}. This usually means there is insufficient historical economic data available from the World Bank for this country.'}), 400
        except Exception as e:
            logger.error(f"Error training models for {country_code}: {e}")
            return jsonify({'error': 'An unexpected error occurred while training the economic models. The issue has been logged.'}), 500

        existing_models = PolicySimulationModel.query.filter_by(country_code=country_code).all()

        if not existing_models:
            return jsonify({'error': f'No economic models could be trained for {country_code}. This country may not have sufficient historical economic data.'}), 400

    models_data = {}
    for model in existing_models:
        models_data[model.target_variable] = {
            'r_squared': model.r_squared,
            'sample_size': model.sample_size,
            'features': model.get_features_list()
        }

    current_values = get_current_policy_values(country_code)

    return jsonify({
        'models': models_data,
        'current_values': current_values
    })

# CSRF-exempt on purpose: unauthenticated and read-only. Runs a regression over
# public World Bank data. No session or database state to forge.
@csrf.exempt
@app.route("/api/policy_simulator/predict/<country_code>", methods=['POST'])
@optimize_memory
def predict_policy_outcomes(country_code):
    """Predict outcomes based on policy inputs"""
    try:
        from econscope.models import PolicySimulationModel

        policy_inputs = request.json

        if 'inflation' not in policy_inputs:
            current_values = get_current_policy_values(country_code)
            if 'inflation' in current_values:
                policy_inputs['inflation'] = current_values['inflation']

        current_values = get_current_policy_values(country_code)

        models = PolicySimulationModel.query.filter_by(country_code=country_code).all()
        if not models:
            return jsonify({'error': 'No economic models are available for this country. This may be due to insufficient historical economic data from the World Bank.'}), 404

        predictions = {}
        baseline = {}
        model_info = {}

        for db_model in models:
            target_var = db_model.target_variable
            model_data = db_model.load_model()

            if not model_data:
                continue

            model = model_data['model']
            scaler = model_data['scaler']
            features = model_data['features']

            model_type = 'linear'
            if 'model_type' in model_data:
                model_type = model_data['model_type']
            elif hasattr(model, 'estimators_') and hasattr(model, 'n_estimators'):
                model_type = 'random_forest'

            X_pred = []
            feature_values = {}

            if 'government_expenditure' in policy_inputs and 'government_expenditure' in current_values:
                feature_values['government_expenditure'] = policy_inputs['government_expenditure']
                feature_values['government_expenditure_lag1'] = current_values['government_expenditure']
                feature_values['government_expenditure_lag2'] = current_values.get('government_expenditure_lag1', current_values['government_expenditure'])

            if 'tax_revenue' in policy_inputs and 'tax_revenue' in current_values:
                feature_values['tax_revenue'] = policy_inputs['tax_revenue']
                feature_values['tax_revenue_lag1'] = current_values['tax_revenue']

            if 'interest_rate' in policy_inputs and 'interest_rate' in current_values:
                feature_values['interest_rate'] = policy_inputs['interest_rate']
                feature_values['interest_rate_lag1'] = current_values['interest_rate']

            for key in policy_inputs:
                if key not in feature_values:
                    feature_values[key] = policy_inputs[key]

            if 'interest_rate' in feature_values and 'inflation' in feature_values:
                feature_values['real_interest_rate'] = feature_values['interest_rate'] - feature_values['inflation']

            if 'government_expenditure' in feature_values and 'interest_rate' in feature_values:
                feature_values['fiscal_monetary_mix'] = feature_values['government_expenditure'] * feature_values['interest_rate']

            if 'tax_revenue' in feature_values and 'interest_rate' in feature_values:
                feature_values['tax_monetary_mix'] = feature_values['tax_revenue'] * feature_values['interest_rate']

            if 'government_expenditure' in feature_values and 'tax_revenue' in feature_values:
                feature_values['fiscal_balance_proxy'] = feature_values['tax_revenue'] - feature_values['government_expenditure']

            for key in features:
                if key not in feature_values:
                    if key in current_values:
                        feature_values[key] = current_values[key]
                    elif key.endswith('_lag1'):
                        base_feature = key.replace('_lag1', '')
                        if base_feature in current_values:
                            feature_values[key] = current_values[base_feature]
                        else:
                            feature_values[key] = 0.0
                    else:
                        feature_values[key] = 0.0

            for feature in features:
                X_pred.append(feature_values[feature])

            logger.info(f"Prediction inputs for {target_var}:")
            for feat, val in feature_values.items():
                logger.info(f"  - {feat}: {val}")

            X_pred_scaled = scaler.transform([X_pred])

            try:
                prediction = model.predict(X_pred_scaled)[0]
            except AttributeError as e:
                # Handle the case where older scikit-learn versions don't have monotonic_cst (RF only)
                if 'monotonic_cst' in str(e):
                    logger.info("Using compatibility mode for older scikit-learn version")
                    prediction = 0
                    for estimator in model.estimators_:
                        prediction += estimator.predict(X_pred_scaled)[0]
                    prediction /= len(model.estimators_)
                else:
                    raise

            prediction_lower = None
            prediction_upper = None

            if model_type == 'elastic_net':
                interval_width = abs(prediction) * 0.15
                prediction_lower = prediction - interval_width
                prediction_upper = prediction + interval_width
                logger.info(f"Prediction for {target_var}: {prediction:.2f}, 90% CI (approx): [{prediction_lower:.2f}, {prediction_upper:.2f}]")

            elif model_type == 'random_forest' and hasattr(model, 'estimators_'):
                tree_predictions = []
                for estimator in model.estimators_:
                    tree_pred = estimator.predict(X_pred_scaled)[0]
                    tree_predictions.append(tree_pred)

                tree_predictions = np.array(tree_predictions)

                prediction_lower = np.percentile(tree_predictions, 5)
                prediction_upper = np.percentile(tree_predictions, 95)

                logger.info(f"Prediction for {target_var}: {prediction:.2f} (mean), 90% CI: [{prediction_lower:.2f}, {prediction_upper:.2f}]")
            else:
                logger.info(f"Prediction for {target_var}: {prediction:.2f}")

            if target_var == 'unemployment':
                prediction = max(3, prediction)
                if prediction_lower is not None:
                    prediction_lower = max(3, prediction_lower)
                    prediction_upper = max(3, prediction_upper)
            elif target_var == 'inflation_rate':
                prediction = max(-5, min(30, prediction))
                if prediction_lower is not None:
                    prediction_lower = max(-5, min(30, prediction_lower))
                    prediction_upper = max(-5, min(30, prediction_upper))
            elif target_var == 'gdp_growth':
                prediction = max(-15, min(25, prediction))
                if prediction_lower is not None:
                    prediction_lower = max(-15, min(25, prediction_lower))
                    prediction_upper = max(-15, min(25, prediction_upper))

            predictions[target_var] = {
                'value': prediction,
                'lower': prediction_lower,
                'upper': prediction_upper
            }

            baseline_feature_values = {}

            if 'government_expenditure' in current_values:
                baseline_feature_values['government_expenditure'] = current_values['government_expenditure']
                baseline_feature_values['government_expenditure_lag1'] = current_values['government_expenditure']
                baseline_feature_values['government_expenditure_lag2'] = current_values.get('government_expenditure_lag1', current_values['government_expenditure'])

            if 'tax_revenue' in current_values:
                baseline_feature_values['tax_revenue'] = current_values['tax_revenue']
                baseline_feature_values['tax_revenue_lag1'] = current_values['tax_revenue']

            if 'interest_rate' in current_values:
                baseline_feature_values['interest_rate'] = current_values['interest_rate']
                baseline_feature_values['interest_rate_lag1'] = current_values['interest_rate']

            for key in current_values:
                if key not in baseline_feature_values:
                    baseline_feature_values[key] = current_values[key]

            if 'interest_rate' in baseline_feature_values and 'inflation' in baseline_feature_values:
                baseline_feature_values['real_interest_rate'] = baseline_feature_values['interest_rate'] - baseline_feature_values['inflation']

            if 'government_expenditure' in baseline_feature_values and 'interest_rate' in baseline_feature_values:
                baseline_feature_values['fiscal_monetary_mix'] = baseline_feature_values['government_expenditure'] * baseline_feature_values['interest_rate']

            if 'tax_revenue' in baseline_feature_values and 'interest_rate' in baseline_feature_values:
                baseline_feature_values['tax_monetary_mix'] = baseline_feature_values['tax_revenue'] * baseline_feature_values['interest_rate']

            if 'government_expenditure' in baseline_feature_values and 'tax_revenue' in baseline_feature_values:
                baseline_feature_values['fiscal_balance_proxy'] = baseline_feature_values['tax_revenue'] - baseline_feature_values['government_expenditure']

            X_baseline = []
            for feature in features:
                if feature in baseline_feature_values:
                    X_baseline.append(baseline_feature_values[feature])
                elif feature.endswith('_lag1'):
                    base_feature = feature.replace('_lag1', '')
                    if base_feature in current_values:
                        X_baseline.append(current_values[base_feature])
                    else:
                        X_baseline.append(0.0)
                elif feature.endswith('_lag2') or feature.endswith('_lag3'):
                    base_feature = feature.replace('_lag2', '').replace('_lag3', '')
                    if base_feature in current_values:
                        X_baseline.append(current_values[base_feature])
                    else:
                        X_baseline.append(0.0)
                else:
                    X_baseline.append(0.0)

            X_baseline_scaled = scaler.transform([X_baseline])

            baseline_pred = model.predict(X_baseline_scaled)[0]

            baseline_lower = None
            baseline_upper = None

            if model_type == 'elastic_net':
                interval_width = abs(baseline_pred) * 0.15
                baseline_lower = baseline_pred - interval_width
                baseline_upper = baseline_pred + interval_width

            elif model_type == 'random_forest' and hasattr(model, 'estimators_'):
                baseline_tree_predictions = []
                for estimator in model.estimators_:
                    tree_pred = estimator.predict(X_baseline_scaled)[0]
                    baseline_tree_predictions.append(tree_pred)
                baseline_tree_predictions = np.array(baseline_tree_predictions)
                baseline_lower = np.percentile(baseline_tree_predictions, 5)
                baseline_upper = np.percentile(baseline_tree_predictions, 95)

            if target_var == 'unemployment':
                baseline_pred = max(3, baseline_pred)
                if baseline_lower is not None:
                    baseline_lower = max(3, baseline_lower)
                    baseline_upper = max(3, baseline_upper)
            elif target_var == 'inflation_rate':
                baseline_pred = max(-5, min(30, baseline_pred))
                if baseline_lower is not None:
                    baseline_lower = max(-5, min(30, baseline_lower))
                    baseline_upper = max(-5, min(30, baseline_upper))
            elif target_var == 'gdp_growth':
                baseline_pred = max(-15, min(25, baseline_pred))
                if baseline_lower is not None:
                    baseline_lower = max(-15, min(25, baseline_lower))
                    baseline_upper = max(-15, min(25, baseline_upper))

            baseline[target_var] = {
                'value': baseline_pred,
                'lower': baseline_lower,
                'upper': baseline_upper
            }

            model_info[target_var] = {
                'r_squared': db_model.r_squared,
                'sample_size': db_model.sample_size,
                'model_type': model_type
            }

        try:
            policy_changes = {k: v for k, v in policy_inputs.items() if k in current_values and abs(v - current_values[k]) > 0.01}
            details = f"Simulated {country_code} with changes: {policy_changes}"
            log_activity(activity_type="run_policy_simulation", details=details)
        except Exception as e:
            # Log the error but don't let it disrupt the prediction process
            logger.error(f"Warning: Failed to log policy simulation activity: {str(e)}")

        if 'inflation_rate' in predictions:
            predictions['inflation'] = predictions.pop('inflation_rate')

        if 'inflation_rate' in baseline:
            baseline['inflation'] = baseline.pop('inflation_rate')

        if 'inflation_rate' in model_info:
            model_info['inflation'] = model_info.pop('inflation_rate')

        return jsonify({
            'predictions': predictions,
            'baseline': baseline,
            'model_info': model_info
        })
    except Exception as e:
        logger.error(f"Error during prediction for {country_code}: {e}")
        return jsonify({'error': 'An unexpected error occurred during the simulation. The issue has been logged.'}), 500

from urllib.parse import urlparse


def safe_redirect(default='portfolio_dashboard'):
    ref = request.referrer
    if ref:
        ref_url = urlparse(ref)
        if ref_url.netloc == '' or ref_url.netloc == request.host:
            return redirect(ref)
    return redirect(url_for(default))

@app.route('/portfolio/create', methods=['POST'])
@login_required
def create_portfolio():
    """Create a new portfolio"""
    name = request.form.get('name')
    description = request.form.get('description')

    if not name:
        flash('Portfolio name is required', 'danger')
        return safe_redirect()

    portfolio = StockPortfolio(
        user_id=current_user.id,
        name=name,
        description=description
    )

    db.session.add(portfolio)
    db.session.commit()
    log_activity('create_portfolio', f"Created portfolio '{name}'")
    flash('Portfolio created successfully', 'success')
    return safe_redirect()

@app.route('/portfolio/<int:portfolio_id>/delete', methods=['POST'])
@login_required
def delete_portfolio(portfolio_id):
    """Delete a portfolio"""
    portfolio = StockPortfolio.query.get_or_404(portfolio_id)

    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return redirect(url_for('portfolio_dashboard'))
    pname = portfolio.name
    db.session.delete(portfolio)
    db.session.commit()
    log_activity('delete_portfolio', f"Deleted portfolio '{pname}' (ID: {portfolio_id})")
    flash('Portfolio deleted successfully', 'success')
    return redirect(url_for('portfolio_dashboard'))

@app.route('/portfolio/<int:portfolio_id>/edit', methods=['POST'])
@login_required
def edit_portfolio(portfolio_id):
    """Edit a portfolio"""
    portfolio = StockPortfolio.query.get_or_404(portfolio_id)

    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return safe_redirect()

    name = request.form.get('name')
    description = request.form.get('description')

    if not name:
        flash('Portfolio name is required', 'danger')
        return safe_redirect()
    old_name = portfolio.name
    portfolio.name = name
    portfolio.description = description
    db.session.commit()
    log_activity('edit_portfolio', f"Edited portfolio '{old_name}' to '{name}' (ID: {portfolio_id})")
    flash('Portfolio updated successfully', 'success')
    return safe_redirect()

@app.route('/holding/add', methods=['POST'])
@login_required
def add_holding():
    """Add a stock or cryptocurrency to a portfolio"""
    portfolio_id = request.form.get('portfolio_id')
    symbol = request.form.get('symbol')
    dollar_amount = request.form.get('dollar_amount')
    shares_input = request.form.get('shares')
    average_price = request.form.get('average_price')
    is_crypto = request.form.get('is_crypto') == 'true'

    portfolio = StockPortfolio.query.get_or_404(portfolio_id)

    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return safe_redirect()

    if is_crypto:
        try:
            coin_id = request.form.get('coin_id')
            if not coin_id:
                flash('Invalid cryptocurrency: missing coin ID', 'danger')
                return safe_redirect()

            current_price = get_coingecko_price(coin_id)
            if not current_price:
                flash('Unable to fetch cryptocurrency price.', 'danger')
                return safe_redirect()
        except Exception:
            flash('Error fetching cryptocurrency price.', 'danger')
            return safe_redirect()
    else:
        current_price = get_finnhub_price(symbol)
        if not current_price:
            current_price = get_fmp_price(symbol)
        if not current_price:
            flash(f'Could not find stock "{symbol}". Please verify the symbol is correct and try again. Common issues: 1) Symbol is misspelled 2) Stock is not publicly traded 3) Stock is listed on a non-US exchange', 'danger')
            return safe_redirect()

    if dollar_amount:
        dollar_amount = float(dollar_amount)
        shares = dollar_amount / current_price
    elif shares_input:
        shares = float(shares_input)
    else:
        flash('Please provide either a dollar amount or number of shares', 'danger')
        return safe_redirect()

    if not average_price or average_price.strip() == '':
        average_price = current_price
    else:
        average_price = float(average_price)

    if is_crypto:
        symbol = coin_id

    initial_value = shares * average_price

    holding = StockHolding(
        portfolio_id=portfolio_id,
        symbol=symbol.lower() if is_crypto else symbol.upper(),
        shares=shares,
        average_price=average_price,
        current_price=current_price,
        initial_value=initial_value,
        is_crypto=is_crypto
    )

    db.session.add(holding)
    db.session.commit()

    asset_type = 'cryptocurrency' if is_crypto else 'stock'
    log_activity('add_holding', f"Added {shares} {'units' if is_crypto else 'shares'} of {symbol} at ${average_price:.2f} to portfolio ID {portfolio_id}")
    flash(f'{asset_type.capitalize()} added successfully', 'success')
    return safe_redirect()

@app.route('/holding/<int:holding_id>/delete', methods=['POST'])
@login_required
def delete_holding(holding_id):
    """Delete a stock holding"""
    holding = StockHolding.query.get_or_404(holding_id)
    portfolio = StockPortfolio.query.get(holding.portfolio_id)

    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return safe_redirect()
    hsymbol = holding.symbol
    db.session.delete(holding)
    db.session.commit()
    log_activity('delete_holding', f"Deleted holding {hsymbol} (ID: {holding_id}) from portfolio ID {portfolio.id}")
    flash('Stock holding deleted successfully', 'success')
    return safe_redirect()

@app.route('/holding/<int:holding_id>/edit', methods=['POST'])
@login_required
def edit_holding(holding_id):
    """Edit a stock holding"""
    holding = StockHolding.query.get_or_404(holding_id)
    portfolio = StockPortfolio.query.get(holding.portfolio_id)

    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return safe_redirect()

    old_shares = holding.shares
    old_price = holding.average_price
    shares = float(request.form.get('shares'))
    average_price = float(request.form.get('average_price'))

    holding.shares = shares
    holding.average_price = average_price
    db.session.commit()
    log_activity('edit_holding', f"Edited holding {holding.symbol} (ID: {holding_id}) in portfolio ID {portfolio.id}: shares {old_shares}→{shares}, avg price {old_price}→{average_price}")
    flash('Stock holding updated successfully', 'success')
    return safe_redirect()

@app.route('/holding/<int:holding_id>/increment', methods=['POST'])
@login_required
def increment_holding_shares(holding_id):
    """Increment shares for a holding by 1 (or step)"""
    holding = StockHolding.query.get_or_404(holding_id)
    portfolio = StockPortfolio.query.get(holding.portfolio_id)
    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return safe_redirect()
    step = float(request.form.get('step', 1))
    old_shares = holding.shares
    holding.shares += step
    db.session.commit()
    log_activity('increment_holding_shares', f"Incremented shares of {holding.symbol} (ID: {holding_id}) in portfolio ID {portfolio.id}: {old_shares}→{holding.shares}")
    flash(f"Added {step} share(s) to {holding.symbol}.", 'success')
    return safe_redirect()

@app.route('/holding/<int:holding_id>/decrement', methods=['POST'])
@login_required
def decrement_holding_shares(holding_id):
    """Decrement shares for a holding by 1 (or step, but not below zero)"""
    holding = StockHolding.query.get_or_404(holding_id)
    portfolio = StockPortfolio.query.get(holding.portfolio_id)
    if portfolio.user_id != current_user.id:
        flash('Unauthorized', 'danger')
        return safe_redirect()
    step = float(request.form.get('step', 1))
    old_shares = holding.shares
    holding.shares = max(0, holding.shares - step)
    db.session.commit()
    log_activity('decrement_holding_shares', f"Decremented shares of {holding.symbol} (ID: {holding_id}) in portfolio ID {portfolio.id}: {old_shares}→{holding.shares}")
    flash(f"Removed {step} share(s) from {holding.symbol}.", 'success')
    return safe_redirect()

def serialize_holding(holding):
    return {
        'id': holding.id,
        'symbol': holding.symbol,
        'shares': holding.shares,
        'average_price': holding.average_price,
        'current_price': getattr(holding, 'current_price', None),
        'current_value': holding.current_value,
        'gain_loss': holding.gain_loss,
        'gain_loss_percentage': holding.gain_loss_percentage,
        'is_crypto': holding.is_crypto,
        'type': 'cryptocurrency' if holding.is_crypto else 'stock'
    }


def get_twelvedata_history(symbol, start_date, end_date):
    if not TWELVE_DATA_API_KEY:
        return []

    symbol_map = {
        '^GSPC': 'SPX',
        '^IXIC': 'IXIC',
        '^DJI': 'DJI',
        'FTSE': 'FTSE',
        'DAX': 'DAX',
        'N225': 'N225',
        'HSI': 'HSI',
        'STOXX50E': 'STOXX50E',
        'SPX': 'SPX',
        'TSX': 'TSX',
    }
    api_symbol = symbol_map.get(symbol.upper(), symbol.upper())

    start_str = start_date.strftime('%Y-%m-%d')
    end_str = end_date.strftime('%Y-%m-%d')

    url = f"https://api.twelvedata.com/time_series?symbol={api_symbol}&interval=1day&start_date={start_str}&end_date={end_str}&apikey={TWELVE_DATA_API_KEY}"

    try:
        logger.info(f"Requesting Twelve Data history for {api_symbol} from {start_str} to {end_str}")
        response = requests.get(url, timeout=10)
        logger.info(f"Response status: {response.status_code}")

        if response.status_code == 200:
            data = response.json()
            if 'values' in data:
                result = []
                for v in reversed(data['values']):
                    candle = {
                        'date': v['datetime'].split()[0],
                        'open': float(v['open']),
                        'high': float(v['high']),
                        'low': float(v['low']),
                        'close': float(v['close']),
                        'volume': float(v['volume'])
                    }
                    result.append(candle)
                if not result:
                    logger.info("No data points found in response")
                    return [{'error': 'No data available for this symbol and range (Twelve Data).'}]
                return result
            elif 'message' in data:
                logger.error(f"Twelve Data error: {data['message']}")
                return [{'error': data['message']}]
            else:
                logger.info(f"Twelve Data returned no values for {api_symbol}")
                return [{'error': 'No data available for this symbol and range (Twelve Data).'}]
        else:
            logger.info(f"Twelve Data returned status code {response.status_code} for {api_symbol}")
            return [{'error': f'API returned status code {response.status_code}'}]
    except Exception as e:
        logger.error(f"Exception fetching Twelve Data history for {api_symbol}: {e}")
        return [{'error': f'Error fetching data: {str(e)}'}]

@app.route('/portfolio')
@login_required
def portfolio_dashboard():
    portfolios = StockPortfolio.query.filter_by(user_id=current_user.id).all()

    symbol = request.args.get('symbol')
    if symbol:
        return redirect(url_for('advanced_chart', symbol=symbol))

    metadata = seo_metadata.get('portfolio', {})
    return render_template('portfolio.html', portfolios=portfolios, serialize_holding=serialize_holding, meta_title=metadata.get('title'), meta_description=metadata.get('description'))

@app.route('/api/portfolio/history/<symbol>')
@login_required
@cache.memoize(timeout=3600)
def api_portfolio_history(symbol):
    """Get historical price data for a stock or cryptocurrency"""
    try:
        days = int(request.args.get('days', 30))
    except Exception:
        days = 30

    end_date = datetime.utcnow()
    start_date = end_date - timedelta(days=days)

    holding = StockHolding.query.filter_by(symbol=symbol).first()
    if holding and holding.is_crypto:
        data = get_coingecko_history(symbol, start_date, end_date)
    else:
        data = get_twelvedata_history(symbol, start_date, end_date)
        if data and data[0].get('error'):
            data = get_fmp_history(symbol, start_date, end_date)

    return jsonify(data)

@app.route('/api/news')
@cache.cached(timeout=3600)
@optimize_memory
def api_news():
    """Return latest finance news from NewsAPI.org (API key required)"""
    if not NEWSAPI_KEY:
        return jsonify({'articles': [], 'error': 'NEWSAPI_KEY is not set in environment.'}), 500
    try:
        url = (
            'https://newsapi.org/v2/top-headlines?'
            'category=business&language=en&country=us&pageSize=100&apiKey=' + NEWSAPI_KEY
        )
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            articles = []
            for item in data.get('articles', [])[:20]:
                articles.append({
                    'title': item.get('title'),
                    'publishedDate': item.get('publishedAt'),
                    'site': item.get('source', {}).get('name'),
                    'url': item.get('url'),
                    'text': item.get('description'),
                    'image': item.get('urlToImage'),
                    'content': item.get('content')
                })
            response.close()
            gc.collect()
            return jsonify({'articles': articles})
        else:
            return jsonify({'articles': [], 'error': 'Failed to fetch news'}), 502
    except Exception as e:
        return jsonify({'articles': [], 'error': str(e)}), 500

@app.route('/api/crypto/search')
@login_required
@cache.cached(timeout=3600)
def api_crypto_search():
    """Search for cryptocurrencies using CoinGecko API"""
    query = request.args.get('q', '')
    if not query:
        coins = get_trending_coins()
    else:
        coins = search_coingecko_coins(query)
    return jsonify(coins)

@app.route('/api/crypto/history/<coin_id>')
@login_required
@cache.memoize(timeout=3600)
def api_crypto_history(coin_id):
    """Get historical price data for a cryptocurrency"""
    try:
        days = int(request.args.get('days', 30))
    except Exception:
        days = 30
    end_date = datetime.utcnow()
    start_date = end_date - timedelta(days=days)
    data = get_coingecko_history(coin_id, start_date, end_date)
    return jsonify(data)

@app.route('/advanced-chart')
@login_required
def advanced_chart():
    symbol = request.args.get('symbol', '')
    return render_template('advanced_chart.html', symbol=symbol, meta_title=symbol.upper() + ' Chart')

@app.route('/api/chart_data/<symbol>/<interval>')
@login_required
@cache.memoize(timeout=3600)
@optimize_memory
def get_chart_data(symbol, interval):
    try:
        now = datetime.now(timezone.utc)
        end_date = now.replace(hour=0, minute=0, second=0, microsecond=0)

        if interval == '1W':
            start_date = end_date - timedelta(weeks=1)
            group = 'day'
        elif interval == '1M':
            start_date = end_date - timedelta(days=30)
            group = 'day'
        elif interval == '3M':
            start_date = end_date - timedelta(days=90)
            group = 'day'
        elif interval == '1Y':
            start_date = end_date - timedelta(days=365)
            group = 'day'
        elif interval == 'ALL':
            start_date = end_date - timedelta(days=1825)
            group = 'day'
        elif interval == '4H':
            start_date = end_date - timedelta(days=7)
            group = '4h'
        elif interval == '1H':
            start_date = end_date - timedelta(days=2)
            group = '1h'
        else:
            start_date = end_date - timedelta(days=30)
            group = 'day'

        start_date = start_date.replace(tzinfo=None)
        end_date = end_date.replace(tzinfo=None)

        logger.info(f"Fetching data for {symbol} from {start_date.strftime('%Y-%m-%d')} to {end_date.strftime('%Y-%m-%d')} (interval: {interval}, group: {group})")

        holding = StockHolding.query.filter(
            func.lower(StockHolding.symbol) == func.lower(symbol),
            StockHolding.is_crypto == True
        ).first()

        if not holding:
            holding = PaperHolding.query.filter(
                func.lower(PaperHolding.symbol) == func.lower(symbol),
                PaperHolding.is_crypto == True
            ).first()

        if holding and holding.is_crypto:
            logger.info(f"Using CoinGecko API for cryptocurrency {symbol}")
            max_days = 90
            if (end_date - start_date).days > max_days:
                start_date = end_date - timedelta(days=max_days)
            data = get_coingecko_history(symbol.lower(), start_date, end_date)
            if not data or (isinstance(data, list) and data[0].get('error')):
                return jsonify({'error': 'No cryptocurrency data at this time. Please try again later.'})

            from collections import defaultdict
            grouped = defaultdict(list)
            for item in data:
                try:
                    dt = datetime.strptime(item['date'], '%Y-%m-%d') if len(item['date']) == 10 else datetime.strptime(item['date'], '%Y-%m-%d %H:%M:%S')
                    price = item['close']
                    try:
                        price = float(price)
                    except (TypeError, ValueError):
                        continue
                    if price is None or price != price:
                        continue
                    if group == 'day':
                        key = dt.strftime('%Y-%m-%d')
                    elif group == '4h':
                        key = dt.strftime('%Y-%m-%d %H')
                        hour = int(dt.strftime('%H'))
                        key = dt.strftime('%Y-%m-%d') + f' {hour//4*4:02d}:00'
                    elif group == '1h':
                        key = dt.strftime('%Y-%m-%d %H:00')
                    else:
                        key = dt.strftime('%Y-%m-%d')
                    grouped[key].append((dt, price))
                except Exception as e:
                    logger.error(f"Error grouping CoinGecko data: {e}")
                    continue
            candles = []
            for values in grouped.values():
                values.sort(key=lambda x: x[0])
                opens = [p for _, p in values]
                o = opens[0]
                h = max(opens)
                low = min(opens)
                c = opens[-1]
                dt = values[-1][0]
                candle = {
                    'time': dt.strftime('%Y-%m-%dT%H:%M:%S') if group != 'day' else dt.strftime('%Y-%m-%d'),
                    'open': o,
                    'high': h,
                    'low': low,
                    'close': c,
                    'volume': 0
                }
                candles.append(candle)
        else:
            logger.info(f"Using Twelve Data API for stock {symbol}")
            data = get_twelvedata_history(symbol, start_date, end_date)
            if not data or (isinstance(data, list) and data[0].get('error')):
                return jsonify({'error': 'No stock data available'})

            candles = []
            for item in data:
                try:
                    if isinstance(item['date'], str):
                        if 'T' in item['date']:
                            dt = datetime.strptime(item['date'], '%Y-%m-%dT%H:%M:%S')
                        elif ' ' in item['date']:
                            dt = datetime.strptime(item['date'], '%Y-%m-%d %H:%M:%S')
                        else:
                            dt = datetime.strptime(item['date'], '%Y-%m-%d')
                    else:
                        dt = item['date']

                    formatted_time = dt.strftime('%Y-%m-%dT%H:%M:%S')

                    candle = {
                        'time': formatted_time,
                        'open': float(item.get('open', item['close'])),
                        'high': float(item.get('high', item['close'])),
                        'low': float(item.get('low', item['close'])),
                        'close': float(item['close']),
                        'volume': float(item.get('volume', 0))
                    }
                    candles.append(candle)
                except (ValueError, KeyError) as e:
                    logger.error(f"Error processing stock candle data: {e}")
                    continue

        if not candles:
            return jsonify({'error': 'No data available for the specified time range'})

        candles.sort(key=lambda x: x['time'])

        filtered_candles = [c for c in candles if all(
            k in c and c[k] is not None and isinstance(c[k], (int, float)) and c[k] == c[k]
            for k in ['open', 'high', 'low', 'close']
        )]

        if not filtered_candles:
            return jsonify({'error': 'No valid data available after filtering. Please try a different time range.'})

        log_activity('view_chart', f"Viewed chart for {symbol} ({interval})")

        return jsonify({
            'candles': filtered_candles,
            'symbol': symbol
        })
    except Exception as e:
        logger.error(f"Error in get_chart_data: {e}")
        return jsonify({'error': str(e)})

@app.route('/api/portfolio/value_history')
@login_required
def get_portfolio_value_history():
    try:
        portfolios = StockPortfolio.query.filter_by(user_id=current_user.id).all()

        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(days=30)

        daily_values = []

        current_date = start_date
        while current_date <= end_date:
            date_str = current_date.strftime('%Y-%m-%d')
            total_value = 0

            for portfolio in portfolios:
                for holding in portfolio.holdings:
                    if holding.is_crypto:
                        price_data = get_coingecko_history(holding.symbol, current_date, current_date + timedelta(days=1))
                    else:
                        price_data = get_twelvedata_history(holding.symbol, current_date, current_date + timedelta(days=1))

                    if price_data and not isinstance(price_data, list):
                        price = float(price_data[0].get('close', 0))
                        total_value += price * holding.shares

            daily_values.append({
                'date': date_str,
                'value': total_value
            })

            current_date += timedelta(days=1)

        return jsonify(daily_values)
    except Exception as e:
        logger.error(f"Error getting portfolio value history: {e}")
        return jsonify({'error': str(e)})


def serialize_paper_holding(holding):
    return {
        'id': holding.id,
        'symbol': holding.symbol,
        'shares': holding.shares,
        'purchase_price': holding.purchase_price,
        'current_price': getattr(holding, 'current_price', None),
        'current_value': holding.current_value,
        'gain_loss': holding.gain_loss,
        'gain_loss_percentage': holding.gain_loss_percentage,
        'is_crypto': holding.is_crypto,
        'type': 'cryptocurrency' if holding.is_crypto else 'stock'
    }

@app.route('/simulator')
@login_required
def simulator():
    portfolio = current_user.paper_portfolio
    if not portfolio:
        portfolio = PaperPortfolio(user_id=current_user.id)
        db.session.add(portfolio)
        db.session.commit()
        flash('Welcome to the Paper Trading Simulator! We have started you with $100,000.', 'success')

    all_portfolios = PaperPortfolio.query.join(User).filter(User.username != 'admin').options(db.joinedload(PaperPortfolio.user)).all()

    leaderboard = []
    for p in all_portfolios:
        if p.user:
            leaderboard.append({
                'user_id': p.user.id,
                'username': p.user.username,
                'value': p.total_value
            })

    leaderboard.sort(key=lambda x: x['value'], reverse=True)

    current_user_rank = -1
    for i, entry in enumerate(leaderboard):
        if entry['user_id'] == current_user.id:
            current_user_rank = i + 1
            break

    top_n_leaderboard = leaderboard[:1]

    metadata = seo_metadata.get('simulator', {})
    return render_template('simulator.html',
                           portfolio=portfolio,
                           serialize_holding=serialize_paper_holding,
                           leaderboard=top_n_leaderboard,
                           current_user_rank=current_user_rank,
                           meta_title=metadata.get('title'),
                           meta_description=metadata.get('description'))

@app.route('/simulator/buy', methods=['POST'])
@login_required
def paper_buy():
    portfolio = current_user.paper_portfolio
    if not portfolio:
        return jsonify({'error': 'No paper portfolio found'}), 404

    symbol = request.form.get('symbol')
    dollar_amount = request.form.get('dollar_amount')
    shares_input = request.form.get('shares')
    is_crypto = request.form.get('is_crypto') == 'true'
    coin_id = request.form.get('coin_id') if is_crypto else None

    if is_crypto:
        if not coin_id:
            flash('Invalid cryptocurrency: missing coin ID.', 'danger')
            return safe_redirect('simulator')
        price = get_coingecko_price(coin_id)
        symbol = coin_id
    else:
        price = get_finnhub_price(symbol) or get_fmp_price(symbol)


    if not price:
        flash(f'Could not fetch price for {symbol}.', 'danger')
        return safe_redirect('simulator')

    if dollar_amount:
        dollar_amount = float(dollar_amount)
        shares = dollar_amount / price
    elif shares_input:
        shares = float(shares_input)
    else:
        flash('Please provide either a dollar amount or number of shares', 'danger')
        return safe_redirect('simulator')

    total_cost = shares * price
    if portfolio.cash < total_cost:
        flash(f'You do not have enough cash to complete this transaction. You need ${total_cost:.2f} but only have ${portfolio.cash:.2f}.', 'danger')
        return safe_redirect('simulator')

    if is_crypto:
        symbol = symbol.lower()

    holding = PaperHolding.query.filter_by(portfolio_id=portfolio.id, symbol=symbol).first()
    if holding:
        new_total_shares = holding.shares + shares
        new_avg_price = ((holding.shares * holding.purchase_price) + (shares * price)) / new_total_shares
        holding.shares = new_total_shares
        holding.purchase_price = new_avg_price
        holding.current_price = price
    else:
        holding = PaperHolding(
            portfolio_id=portfolio.id,
            symbol=symbol,
            shares=shares,
            purchase_price=price,
            is_crypto=is_crypto,
            current_price=price
        )
        db.session.add(holding)

    portfolio.cash -= total_cost
    db.session.commit()
    log_activity('paper_trade_buy', f"Bought {shares} of {symbol} at ${price:.2f}")
    flash(f'Successfully bought {shares} shares of {symbol}', 'success')
    return safe_redirect('simulator')

@app.route('/simulator/sell', methods=['POST'])
@login_required
def paper_sell():
    portfolio = current_user.paper_portfolio
    if not portfolio:
        return jsonify({'error': 'No paper portfolio found'}), 404

    holding_id = int(request.form.get('holding_id'))
    sell_percentage = float(request.form.get('sell_percentage'))

    holding = PaperHolding.query.get_or_404(holding_id)
    if holding.portfolio_id != portfolio.id:
        flash('Unauthorized.', 'danger')
        return safe_redirect('simulator')

    shares_to_sell = holding.shares * (sell_percentage / 100)

    if shares_to_sell <= 0:
        flash('You must sell a positive amount of shares.', 'danger')
        return safe_redirect('simulator')

    if shares_to_sell > holding.shares:
        shares_to_sell = holding.shares

    if holding.is_crypto:
        price = get_coingecko_price(holding.symbol)
    else:
        price = get_finnhub_price(holding.symbol) or get_fmp_price(holding.symbol)

    if not price:
        flash(f'Could not fetch price for {holding.symbol}.', 'danger')
        return safe_redirect('simulator')

    proceeds = shares_to_sell * price
    portfolio.cash += proceeds

    if abs(shares_to_sell - holding.shares) < 1e-9:
        db.session.delete(holding)
    else:
        holding.shares -= shares_to_sell

    db.session.commit()
    log_activity('paper_trade_sell', f"Sold {shares_to_sell} ({sell_percentage}%) of {holding.symbol} at ${price:.2f}")
    flash(f'Successfully sold {sell_percentage}% of {holding.symbol}', 'success')
    return safe_redirect('simulator')

@app.route('/api/market_snapshot')
@cache.cached(timeout=3600)
@optimize_memory
def api_market_snapshot():
    """Return latest prices for suggested stocks and cryptos for homepage columns."""
    import concurrent.futures

    CACHE_DIR = storage.subdir('market')
    SNAPSHOT_CACHE_FILE = os.path.join(CACHE_DIR, 'market_snapshot.json')

    if os.path.exists(SNAPSHOT_CACHE_FILE):
        try:
            file_mod_time = datetime.fromtimestamp(os.path.getmtime(SNAPSHOT_CACHE_FILE))
            if datetime.now() - file_mod_time < timedelta(days=1):
                with open(SNAPSHOT_CACHE_FILE) as f:
                    return jsonify(json.load(f))
        except (OSError, json.JSONDecodeError) as e:
            logger.error(f"Cache read error: {e}. Re-fetching data.")

    stock_list = [
        ("AAPL", "Apple Inc."), ("MSFT", "Microsoft Corporation"),
        ("GOOGL", "Alphabet Inc."), ("TSLA", "Tesla Inc."),
        ("META", "Meta Platforms Inc."), ("BRK-B", "Berkshire Hathaway Inc."),
        ("JPM", "JPMorgan Chase & Co."), ("V", "Visa Inc."),
        ("JNJ", "Johnson & Johnson"), ("WMT", "Walmart Inc."),
        ("PG", "Procter & Gamble Co."), ("MA", "Mastercard Inc."),
        ("UNH", "UnitedHealth Group Inc."), ("HD", "Home Depot Inc."),
        ("BAC", "Bank of America Corp."), ("XOM", "Exxon Mobil Corporation"),
        ("PFE", "Pfizer Inc."), ("DIS", "Walt Disney Co.")
    ]
    crypto_list = [
        ("bitcoin", "BTC - Bitcoin"), ("ethereum", "ETH - Ethereum"),
        ("tether", "USDT - Tether"), ("binancecoin", "BNB - Binance Coin"),
        ("ripple", "XRP - XRP"), ("usd-coin", "USDC - USD Coin"),
        ("solana", "SOL - Solana"), ("cardano", "ADA - Cardano"),
        ("dogecoin", "DOGE - Dogecoin"), ("tron", "TRX - TRON"),
        ("polkadot", "DOT - Polkadot"), ("matic-network", "MATIC - Polygon"),
        ("litecoin", "LTC - Litecoin"), ("shiba-inu", "SHIB - Shiba Inu"),
        ("avalanche-2", "AVAX - Avalanche"), ("dai", "DAI - Dai"),
        ("uniswap", "UNI - Uniswap"), ("chainlink", "LINK - Chainlink"),
        ("cosmos", "ATOM - Cosmos"), ("stellar", "XLM - Stellar")
    ]

    def fetch_stock(symbol, name):
        current_price = get_finnhub_price(symbol)
        if current_price is None:
            current_price = get_fmp_price(symbol)

        change = None
        if current_price:
            end_date = datetime.now()
            start_date = end_date - timedelta(days=8)
            history = get_twelvedata_history(symbol, start_date, end_date)

            if history and 'error' not in history[0] and len(history) > 1:
                past_price = history[0]['close']
                if past_price > 0:
                    change = ((current_price - past_price) / past_price) * 100

        return {"symbol": symbol, "name": name, "price": current_price, "change": change}

    crypto_ids = [c[0] for c in crypto_list]
    try:
        url = f'https://api.coingecko.com/api/v3/simple/price?ids={"%2C".join(crypto_ids)}&vs_currencies=usd&include_24hr_change=true'
        resp = requests.get(url, timeout=10)
        cg_data = resp.json() if resp.status_code == 200 else {}
    except Exception:
        cg_data = {}

    cryptos = []
    for cid, label in crypto_list:
        entry = cg_data.get(cid, {})
        price = entry.get('usd')
        change = entry.get('usd_24h_change')
        cryptos.append({"id": cid, "name": label, "price": price, "change": change})

    stocks = []
    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = {executor.submit(fetch_stock, symbol, name): symbol for symbol, name in stock_list}
        for future in concurrent.futures.as_completed(futures):
            stocks.append(future.result())

    stocks.sort(key=lambda x: (x['symbol']))
    cryptos.sort(key=lambda x: x['name'])

    data_to_cache = {"stocks": stocks, "cryptos": cryptos}
    try:
        with open(SNAPSHOT_CACHE_FILE, 'w') as f:
            json.dump(data_to_cache, f)
    except OSError as e:
        logger.error(f"Cache write error: {e}")

    return jsonify(data_to_cache)

@app.route('/account/delete', methods=['POST'])
@login_required
def delete_account():
    """Permanently delete a user's account and all associated data."""
    password = request.form.get('password')

    if not current_user.check_password(password):
        flash('Incorrect password. Account deletion failed.', 'danger')
        return redirect(url_for('profile'))

    user_id = current_user.id
    username = current_user.username

    logout_user()

    user_to_delete = User.query.get(user_id)
    if user_to_delete:
        StockPortfolio.query.filter_by(user_id=user_id).delete()
        PaperPortfolio.query.filter_by(user_id=user_id).delete()
        ActivityLog.query.filter_by(user_id=user_id).delete()

        db.session.delete(user_to_delete)
        db.session.commit()

        logger.info(f"User {username} (ID: {user_id}) has been deleted.")
        flash('Your account has been permanently deleted.', 'success')
    else:
        flash('Could not find user to delete.', 'danger')

    return redirect(url_for('home'))

@app.route('/privacy_policy')
def privacy_policy():
    metadata = seo_metadata.get('privacy_policy', {})
    return render_template('privacy_policy.html', meta_title=metadata.get('title'), meta_description=metadata.get('description'))

@app.route('/admin/clear-cache', methods=['POST'])
@login_required
def admin_clear_cache():
    """Clear all application caches - admin only"""
    if current_user.username != 'admin':
        flash('Access denied. Admin privileges required.', 'danger')
        return redirect(url_for('home'))

    try:
        try:
            cache.clear()
        except Exception as cache_error:
            # Log but don't fail - cache.clear() may fail on directories
            logger.error(f"Warning during cache.clear(): {cache_error}")

        cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cache')

        snapshot_file = os.path.join(cache_dir, 'market_snapshot.json')
        if os.path.exists(snapshot_file):
            try:
                os.remove(snapshot_file)
            except Exception as e:
                logger.error(f"Error deleting snapshot file: {e}")

        if os.path.exists(cache_dir):
            for item in os.listdir(cache_dir):
                item_path = os.path.join(cache_dir, item)
                try:
                    if os.path.isfile(item_path):
                        os.remove(item_path)
                except Exception as e:
                    logger.error(f"Error deleting {item_path}: {e}")

        if os.path.exists(RANKINGS_CACHE_DIR):
            for filename in os.listdir(RANKINGS_CACHE_DIR):
                file_path = os.path.join(RANKINGS_CACHE_DIR, filename)
                try:
                    if os.path.isfile(file_path):
                        os.remove(file_path)
                except Exception as e:
                    logger.error(f"Error deleting {file_path}: {e}")

        flash('All caches cleared successfully', 'success')
        log_activity('admin_clear_cache', 'Cleared all application caches')
    except Exception as e:
        flash(f'Error clearing cache: {str(e)}', 'danger')

    return redirect(url_for('admin_dashboard'))

@app.route('/admin/cleanup-memory', methods=['POST'])
@login_required
def admin_cleanup_memory():
    """Manually trigger memory cleanup - admin only"""
    if current_user.username != 'admin':
        flash('Access denied. Admin privileges required.', 'danger')
        return redirect(url_for('home'))

    try:
        before_count = len(gc.get_objects())
        gc.collect()
        after_count = len(gc.get_objects())

        message = f'Memory cleanup completed. Objects before: {before_count}, after: {after_count}, freed: {before_count - after_count}'
        logger.info(message)
        flash(f'Memory cleanup successful. {before_count - after_count} objects freed.', 'success')
        log_activity('admin_cleanup_memory', message)
    except Exception as e:
        flash(f'Error during memory cleanup: {str(e)}', 'danger')

    return redirect(url_for('admin_dashboard'))

@app.route('/admin/restart_server', methods=['POST'])
@login_required
def admin_restart_server():
    """Restart the server - admin only"""
    if current_user.username != 'admin':
        flash('Access denied. Admin privileges required.', 'danger')
        return redirect(url_for('home'))

    def delayed_restart():
        import time
        time.sleep(1)
        logger.info("--- ADMIN: RESTARTING SERVER ---")
        os.kill(os.getpid(), signal.SIGHUP)

    import threading
    threading.Thread(target=delayed_restart).start()

    flash('Server restart initiated. It may take a moment to come back online.', 'info')
    return redirect(url_for('admin_dashboard'))


COICOP_WEIGHTS = {
    "housing":    {"name": "Housing & Rent",     "default_weight": 0.26, "wb_weight": 0.26},
    "food":       {"name": "Food & Groceries",   "default_weight": 0.16, "wb_weight": 0.16},
    "transport":  {"name": "Transport",          "default_weight": 0.14, "wb_weight": 0.14},
    "utilities":  {"name": "Utilities",          "default_weight": 0.07, "wb_weight": 0.07},
    "healthcare": {"name": "Healthcare",         "default_weight": 0.07, "wb_weight": 0.07},
    "other":      {"name": "Other / Recreation", "default_weight": 0.30, "wb_weight": 0.30},
}

@app.route('/inflation-calculator')
@optimize_memory
def inflation_calculator():
    """Personal inflation impact calculator."""
    countries = sorted(
        [(c.alpha_3, c.name) for c in pycountry.countries],
        key=lambda x: x[1]
    )
    return render_template(
        'inflation_calculator.html',
        countries=countries,
        coicop_weights=COICOP_WEIGHTS,
        current_year=datetime.now().year,
        meta_title='Personal Inflation Calculator - Your Real Cost of Living Increase',
        meta_description='Calculate your personal inflation rate vs official CPI. Enter spending across housing, food, transport & more to see real purchasing power loss.',
        structured_data=json.dumps({
            '@context': 'https://schema.org',
            '@type': 'WebApplication',
            'name': 'Personal Inflation Calculator',
            'description': 'Calculate your personal inflation rate vs official CPI across 9 spending categories for 9 countries.',
            'url': 'https://econscope.xyz/inflation-calculator',
            'applicationCategory': 'FinanceApplication',
            'operatingSystem': 'Web Browser',
            'offers': {'@type': 'Offer', 'price': '0', 'priceCurrency': 'USD'},
            'breadcrumb': {
                '@type': 'BreadcrumbList',
                'itemListElement': [
                    {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
                    {'@type': 'ListItem', 'position': 2, 'name': 'Inflation Calculator', 'item': 'https://econscope.xyz/inflation-calculator'}
                ]
            }
        })
    )

@app.route('/api/inflation-cpi-series/<country_code>/<int:base_year>')
@cache.memoize(timeout=86400)
def api_inflation_cpi_series(country_code, base_year):
    """Return annual CPI index values (not rate) for rebasing personal basket calculations."""
    try:
        current_year = datetime.now().year
        url = (f"https://api.worldbank.org/v2/country/{country_code}/indicator/FP.CPI.TOTL"
               f"?format=json&date={base_year}:{current_year}&per_page=100")
        resp = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=10)
        if resp.status_code != 200:
            return jsonify({'error': 'Failed to fetch CPI data'}), 500
        data = resp.json()
        cpi = {}
        if isinstance(data, list) and len(data) > 1 and data[1]:
            for item in data[1]:
                if item['value'] is not None:
                    cpi[int(item['date'])] = float(item['value'])
        if not cpi:
            return jsonify({'error': 'No CPI data available for this country/period'}), 404
        return jsonify({'cpi': cpi, 'country': country_code, 'base_year': base_year})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/price-levels')
def api_price_levels():
    """Comparative price levels by country, USA = 100, from World Bank ICP data."""
    try:
        return jsonify(price_levels.get_price_levels())
    except Exception as exc:
        logger.exception("price level table unavailable")
        return jsonify({'error': 'Price level data is temporarily unavailable', 'detail': str(exc)}), 503


@app.route('/cost-of-living')
@optimize_memory
def cost_of_living():
    log_activity('view_cost_of_living', 'Viewed cost of living rankings')
    return render_template(
        'cost_of_living.html',
        meta_title='Cost of Living by Country - World Bank Price Levels | EconScope',
        meta_description='Compare price levels across 199 countries using World Bank International Comparison Program data. See where your money goes further, with USA = 100.'
    )


@app.route('/cost-of-living/compare')
@optimize_memory
def cost_of_living_compare():
    log_activity('view_cost_of_living_compare', 'Viewed salary equivalence')
    return render_template(
        'cost_of_living_compare.html',
        meta_title='PPP Salary Equivalence Calculator - EconScope',
        meta_description='Convert a salary between countries using World Bank purchasing power parity data. See what you would need to earn abroad to match your current standard of living.',
        structured_data=json.dumps({
            '@context': 'https://schema.org',
            '@type': 'WebApplication',
            'name': 'PPP Salary Equivalence Calculator',
            'description': 'Convert salaries between countries using World Bank purchasing power parity data.',
            'url': 'https://econscope.xyz/cost-of-living/compare',
            'applicationCategory': 'FinanceApplication',
            'operatingSystem': 'Web Browser',
            'offers': {'@type': 'Offer', 'price': '0', 'priceCurrency': 'USD'},
            'breadcrumb': {
                '@type': 'BreadcrumbList',
                'itemListElement': [
                    {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
                    {'@type': 'ListItem', 'position': 2, 'name': 'Cost of Living', 'item': 'https://econscope.xyz/cost-of-living'}
                ]
            }
        })
    )

@app.route('/api/ppp-compare/<country_a>/<country_b>')
@cache.memoize(timeout=86400)
def api_ppp_compare(country_a, country_b):
    """Fetch latest PPP conversion factor and GDP per capita PPP for two countries."""
    result = {}
    current_year = datetime.now().year
    for code in [country_a, country_b]:
        entry = {}
        for indicator, key in [('PA.NUS.PRVT.PP', 'ppp_factor'), ('NY.GDP.PCAP.PP.KD', 'gdp_per_capita_ppp')]:
            try:
                url = (f"https://api.worldbank.org/v2/country/{code}/indicator/{indicator}"
                       f"?format=json&date={current_year-10}:{current_year}&per_page=20")
                resp = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=10)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list) and len(data) > 1:
                        for item in data[1]:
                            if item['value'] is not None:
                                entry[key] = float(item['value'])
                                entry[f'{key}_year'] = int(item['date'])
                                break
            except Exception:
                pass
        result[code] = entry
    return jsonify(result)

@app.route('/api/top-ppp-countries')
@cache.memoize(timeout=86400)
def api_top_ppp_countries():
    """Return top countries by GDP per capita PPP to USD ratio (best value)."""
    try:
        current_year = datetime.now().year
        url = (f"https://api.worldbank.org/v2/country/all/indicator/NY.GDP.PCAP.PP.KD"
               f"?format=json&date={current_year-2}&per_page=300&mrv=1")
        resp = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=15)
        if resp.status_code != 200:
            return jsonify([])
        data = resp.json()
        countries_data = []
        if isinstance(data, list) and len(data) > 1:
            for item in data[1]:
                if item['value'] and item['countryiso3code']:
                    name = get_country_name(item['countryiso3code'])
                    if name and name != item['countryiso3code']:
                        countries_data.append({
                            'code': item['countryiso3code'],
                            'name': name,
                            'gdp_per_capita_ppp': round(float(item['value']), 0)
                        })
        countries_data.sort(key=lambda x: x['gdp_per_capita_ppp'], reverse=True)
        return jsonify(countries_data[:30])
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _compute_health_score(gdp_growth, inflation, unemployment, debt_to_gdp, life_expectancy):
    """Compute composite Economic Health Score 0-100."""
    scores = {}
    if gdp_growth is not None:
        scores['gdp_growth'] = max(0.0, min(100.0, (gdp_growth + 2) / 10 * 100))
    if inflation is not None:
        scores['inflation'] = max(0.0, min(100.0, 100 - abs(inflation - 2.0) * 8))
    if unemployment is not None:
        scores['unemployment'] = max(0.0, min(100.0, (20 - unemployment) / 20 * 100))
    if debt_to_gdp is not None:
        scores['debt_to_gdp'] = max(0.0, min(100.0, (150 - debt_to_gdp) / 150 * 100))
    if life_expectancy is not None:
        scores['life_expectancy'] = max(0.0, min(100.0, (life_expectancy - 50) / 40 * 100))

    weights = {'gdp_growth': 0.25, 'inflation': 0.20, 'unemployment': 0.20,
               'debt_to_gdp': 0.15, 'life_expectancy': 0.20}
    total_weight = sum(weights[k] for k in scores)
    if total_weight == 0:
        return None
    weighted = sum(scores[k] * weights[k] for k in scores) / total_weight
    return round(weighted, 1)

@app.route('/country-profile/<country_code>')
@optimize_memory
def country_profile(country_code):
    """Rich economic profile page per country."""
    if country_code != country_code.upper():
        return redirect(url_for('country_profile', country_code=country_code.upper()), 301)
    country_code = country_code.upper()
    country_name = get_country_name(country_code)
    if not country_name or country_name == country_code:
        try:
            c = pycountry.countries.get(alpha_2=country_code)
            if c:
                country_code = c.alpha_3
                country_name = c.name
            else:
                flash(f'Country {country_code} not found.', 'danger')
                return redirect(url_for('home'))
        except Exception:
            flash(f'Country {country_code} not found.', 'danger')
            return redirect(url_for('home'))

    current_year = datetime.now().year
    profile_indicators = [
        'gdp', 'gdp_per_capita', 'gdp_growth', 'inflation', 'unemployment',
        'debt_to_gdp', 'life_expectancy', 'trade_balance', 'exports_gdp',
        'imports_gdp', 'foreign_direct_investment', 'government_expenditure_gdp'
    ]
    years = list(range(current_year - 20, current_year + 1))

    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = {executor.submit(get_data, ind, country_code, years): ind
                   for ind in profile_indicators if ind in codes}

    profile_data = {}
    for future, ind in futures.items():
        try:
            profile_data[ind] = future.result()
        except Exception:
            profile_data[ind] = {}

    def latest_value(ind):
        d = profile_data.get(ind, {})
        if not d:
            return None
        for yr in range(current_year, current_year - 10, -1):
            if yr in d and d[yr].get('value') is not None:
                return d[yr]['value']
        return None

    def series_for(ind, n_years=20):
        d = profile_data.get(ind, {})
        pts = []
        for yr in sorted(d.keys()):
            if d[yr].get('value') is not None:
                pts.append({'year': yr, 'value': d[yr]['value'], 'type': d[yr].get('type', 'historical')})
        return pts[-n_years:] if len(pts) > n_years else pts

    gdp_growth_val    = latest_value('gdp_growth')
    inflation_val     = latest_value('inflation')
    unemployment_val  = latest_value('unemployment')
    debt_gdp_val      = latest_value('debt_to_gdp')
    life_exp_val      = latest_value('life_expectancy')

    health_score = _compute_health_score(gdp_growth_val, inflation_val, unemployment_val,
                                          debt_gdp_val, life_exp_val)

    profile_summary = {
        'gdp':                    latest_value('gdp'),
        'gdp_per_capita':         latest_value('gdp_per_capita'),
        'gdp_growth':             gdp_growth_val,
        'inflation':              inflation_val,
        'unemployment':           unemployment_val,
        'debt_to_gdp':            debt_gdp_val,
        'life_expectancy':        life_exp_val,
        'trade_balance':          latest_value('trade_balance'),
        'fdi':                    latest_value('foreign_direct_investment'),
        'govt_expenditure_gdp':   latest_value('government_expenditure_gdp'),
    }

    chart_series = {
        'gdp':          series_for('gdp', 20),
        'gdp_growth':   series_for('gdp_growth', 20),
        'inflation':    series_for('inflation', 10),
        'unemployment': series_for('unemployment', 10),
        'debt_to_gdp':  series_for('debt_to_gdp', 10),
        'life_expectancy': series_for('life_expectancy', 20),
    }

    imf_gdp_forecast = {}
    imf_inf_forecast = {}
    try:
        imf_gdp_forecast = get_imf_forecast_data('NGDP_RPCH', country_code)
    except Exception:
        pass
    try:
        imf_inf_forecast = get_imf_forecast_data('PCPIPCH', country_code)
    except Exception:
        pass

    log_activity('view_country_profile', f'Viewed profile for {country_name} ({country_code})')

    meta_title = f"{country_name} Economic Profile & Indicators - EconScope"
    meta_description = (f"Full economic profile of {country_name}: GDP, inflation, unemployment, "
                        f"debt, trade balance and more. Health Score: {health_score}/100.")

    return render_template(
        'country_profile.html',
        country_code=country_code,
        country_name=country_name,
        profile_summary=profile_summary,
        chart_series=chart_series,
        health_score=health_score,
        imf_gdp_forecast=imf_gdp_forecast,
        imf_inf_forecast=imf_inf_forecast,
        units={ind: codes_raw[ind][1] for ind in profile_indicators if ind in codes_raw},
        country_flags={},
        meta_title=meta_title,
        meta_description=meta_description
    )


@app.route('/api/chartbook/<indicator_key>/<country_code>')
@cache.memoize(timeout=7200)
def api_chartbook_series(indicator_key, country_code):
    """JSON API: return a time series for the chartbook. Used by JS fetch."""
    if indicator_key not in codes:
        return jsonify({'error': 'Unknown indicator'}), 404
    current_year = datetime.now().year
    years = list(range(current_year - 25, current_year + 1))
    try:
        data = get_data(indicator_key, country_code.upper(), years)
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    series = [
        {'year': yr, 'value': data[yr]['value']}
        for yr in sorted(data.keys())
        if data[yr].get('value') is not None
    ]
    return jsonify({'indicator': indicator_key, 'country': country_code, 'series': series})

@app.route('/api/country-profile/<country_code>')
@cache.memoize(timeout=3600)
def api_country_profile(country_code):
    country_code = country_code.upper()
    country_name = get_country_name(country_code)
    if not country_name or country_name == country_code:
        try:
            c = pycountry.countries.get(alpha_2=country_code)
            if c:
                country_code = c.alpha_3
                country_name = c.name
            else:
                return jsonify({'error': 'Country not found'}), 404
        except Exception:
            return jsonify({'error': 'Country not found'}), 404
    current_year = datetime.now().year
    api_indicators = [
        'gdp', 'gdp_per_capita', 'gdp_growth', 'inflation', 'unemployment',
        'youth_unemployment', 'interest_rate', 'debt_to_gdp', 'government_expenditure_gdp',
        'Total_population', 'life_expectancy', 'health_expenditure_gdp',
        'exports_gdp', 'imports_gdp', 'foreign_direct_investment',
        'current_account_balance_gdp', 'trade_gdp'
    ]
    years_range = list(range(current_year - 22, current_year + 1))
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = {executor.submit(get_data, ind, country_code, years_range): ind
                   for ind in api_indicators if ind in codes}
    profile_data = {}
    for future, ind in futures.items():
        try:
            profile_data[ind] = future.result()
        except Exception:
            profile_data[ind] = {}
    def latest_value(ind):
        d = profile_data.get(ind, {})
        for yr in range(current_year, current_year - 10, -1):
            if yr in d and d[yr].get('value') is not None:
                return d[yr]['value']
        return None
    def series_for(ind, n=20):
        d = profile_data.get(ind, {})
        pts = [{'year': yr, 'value': d[yr]['value']}
               for yr in sorted(d.keys()) if d[yr].get('value') is not None]
        return pts[-n:] if len(pts) > n else pts
    health_score = _compute_health_score(
        latest_value('gdp_growth'), latest_value('inflation'),
        latest_value('unemployment'), latest_value('debt_to_gdp'),
        latest_value('life_expectancy')
    )
    snapshot = {k: latest_value(k) for k in [
        'gdp','gdp_per_capita','gdp_growth','inflation','unemployment',
        'debt_to_gdp','Total_population','life_expectancy','trade_gdp','foreign_direct_investment'
    ]}
    series = {k: series_for(k) for k in api_indicators}
    forecasts, forecast_years = {}, []
    try:
        gdp_fc = get_imf_forecast_data('NGDP_RPCH', country_code)
        inf_fc = get_imf_forecast_data('PCPIPCH', country_code)
        if gdp_fc:
            forecasts['gdp_growth'] = gdp_fc
            forecast_years = sorted([y for y in gdp_fc if isinstance(y, int) and y >= current_year])[:5]
        if inf_fc:
            forecasts['inflation'] = inf_fc
    except Exception:
        pass
    return jsonify({
        'country_code': country_code, 'country_name': country_name,
        'health_score': health_score, 'snapshot': snapshot,
        'series': series, 'forecasts': forecasts, 'forecast_years': forecast_years
    })

@app.route('/sitemap-profiles.xml')
def sitemap_profiles():
    """Sitemap listing all country profile pages."""
    xml = cache.get('sitemap_profiles_xml')
    if xml:
        return Response(xml, mimetype='application/xml')
    base_url = os.environ.get('BASE_URL', 'https://econscope.xyz')
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    lastmod = datetime.now().strftime('%Y-%m-%d')
    for c in pycountry.countries:
        lines.append(f'  <url><loc>{base_url}/country-profile/{c.alpha_3}</loc>'
                     f'<lastmod>{lastmod}</lastmod><changefreq>monthly</changefreq>'
                     f'<priority>0.7</priority></url>')
    lines.append('</urlset>')
    xml = '\n'.join(lines)
    cache.set('sitemap_profiles_xml', xml, timeout=86400)
    return Response(xml, mimetype='application/xml')


EXCHANGE_COUNTRY_MAP = {
    'NASDAQ': 'USA', 'NYSE': 'USA', 'AMEX': 'USA',
    'LSE': 'GBR', 'TSX': 'CAN', 'ASX': 'AUS',
    'NSE': 'IND', 'BSE': 'IND', 'TSE': 'JPN',
    'HKEX': 'HKG', 'SSE': 'CHN', 'SZSE': 'CHN',
    'KRX': 'KOR', 'SGX': 'SGP', 'XETRA': 'DEU',
    'EURONEXT': 'FRA', 'SIX': 'CHE', 'BME': 'ESP',
    'Borsa Italiana': 'ITA', 'BM&FBovespa': 'BRA',
}

@cache.memoize(timeout=86400)
def _fetch_stock_universe():
    """Fetch list of stocks from Twelve Data free tier. Returns list of dicts."""
    if not TWELVE_DATA_API_KEY:
        return []
    try:
        url = f"https://api.twelvedata.com/stocks?exchange=NASDAQ,NYSE&apikey={TWELVE_DATA_API_KEY}"
        resp = requests.get(url, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and 'data' in data:
                return data['data'][:500]
        return []
    except Exception:
        return []

@cache.memoize(timeout=86400)
def _get_macro_snapshot(country_code):
    """Get latest macro indicators for a country (cached 24hr)."""
    snapshot = {}
    current_year = datetime.now().year
    for ind in ['gdp_growth', 'inflation', 'unemployment']:
        if ind not in codes:
            continue
        try:
            url = (f"https://api.worldbank.org/v2/country/{country_code}/indicator/{codes[ind]}"
                   f"?format=json&date={current_year-5}:{current_year}&per_page=10&mrv=1")
            resp = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=8)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and len(data) > 1:
                    for item in data[1]:
                        if item['value'] is not None:
                            snapshot[ind] = float(item['value'])
                            break
        except Exception:
            pass
    snapshot['health_score'] = _compute_health_score(
        snapshot.get('gdp_growth'), snapshot.get('inflation'),
        snapshot.get('unemployment'), None, None
    )
    return snapshot

@app.route('/stock-screener')
@optimize_memory
def stock_screener():
    """Macro-contextual stock screener."""
    log_activity('view_stock_screener', 'Viewed macro stock screener')
    return render_template(
        'stock_screener.html',
        exchange_country_map=json.dumps(EXCHANGE_COUNTRY_MAP),
        has_twelve_data=bool(TWELVE_DATA_API_KEY),
        meta_title='Macro Stock Screener - Filter Global Markets by Economic Health Score',
        meta_description='Screen 15 global stock markets by macroeconomic health score. GDP growth, inflation, unemployment trends mapped to ETF recommendations. Free tool.',
        structured_data=json.dumps({
            '@context': 'https://schema.org',
            '@type': 'WebApplication',
            'name': 'Macro Stock Market Screener',
            'description': 'Screen 15 global stock markets using macroeconomic health scores derived from GDP, inflation, and unemployment data.',
            'url': 'https://econscope.xyz/stock-screener',
            'applicationCategory': 'FinanceApplication',
            'operatingSystem': 'Web Browser',
            'offers': {'@type': 'Offer', 'price': '0', 'priceCurrency': 'USD'},
            'breadcrumb': {
                '@type': 'BreadcrumbList',
                'itemListElement': [
                    {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
                    {'@type': 'ListItem', 'position': 2, 'name': 'Stock Screener', 'item': 'https://econscope.xyz/stock-screener'}
                ]
            }
        })
    )

@app.route('/api/stock-screener-data')
@cache.cached(timeout=86400, query_string=True)
def api_stock_screener_data():
    """Return enriched stock universe with macro data."""
    try:
        stocks = _fetch_stock_universe()
        if not stocks:
            stocks = [
                {'symbol': 'AAPL', 'name': 'Apple Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'MSFT', 'name': 'Microsoft Corporation', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'GOOGL', 'name': 'Alphabet Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'AMZN', 'name': 'Amazon.com Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'META', 'name': 'Meta Platforms Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'TSLA', 'name': 'Tesla Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'NVDA', 'name': 'NVIDIA Corporation', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'JPM', 'name': 'JPMorgan Chase & Co.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'JNJ', 'name': 'Johnson & Johnson', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'V', 'name': 'Visa Inc.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'WMT', 'name': 'Walmart Inc.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'BAC', 'name': 'Bank of America Corp.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'XOM', 'name': 'Exxon Mobil Corporation', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'HD', 'name': 'Home Depot Inc.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'PG', 'name': 'Procter & Gamble Co.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'MA', 'name': 'Mastercard Inc.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'UNH', 'name': 'UnitedHealth Group', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'CVX', 'name': 'Chevron Corporation', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'LLY', 'name': 'Eli Lilly and Company', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'ABBV', 'name': 'AbbVie Inc.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'MRK', 'name': 'Merck & Co. Inc.', 'exchange': 'NYSE', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'AVGO', 'name': 'Broadcom Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'COST', 'name': 'Costco Wholesale', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'NFLX', 'name': 'Netflix Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
                {'symbol': 'ADBE', 'name': 'Adobe Inc.', 'exchange': 'NASDAQ', 'country': 'United States', 'currency': 'USD', 'type': 'Common Stock'},
            ]

        macro_cache = {}
        enriched = []
        for stock in stocks[:200]:
            exchange = stock.get('exchange', '')
            country_code = EXCHANGE_COUNTRY_MAP.get(exchange, 'USA')
            if country_code not in macro_cache:
                macro_cache[country_code] = _get_macro_snapshot(country_code)
            macro = macro_cache[country_code]
            enriched.append({
                'symbol':         stock.get('symbol', ''),
                'name':           stock.get('name', ''),
                'exchange':       exchange,
                'country':        stock.get('country', ''),
                'country_code':   country_code,
                'type':           stock.get('type', ''),
                'gdp_growth':     macro.get('gdp_growth'),
                'inflation':      macro.get('inflation'),
                'unemployment':   macro.get('unemployment'),
                'health_score':   macro.get('health_score'),
            })
        return jsonify({'stocks': enriched, 'total': len(enriched)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/fire-calculator')
@optimize_memory
def fire_calculator():
    """FIRE retirement calculator with economic scenario modeling."""
    countries = sorted(
        [(c.alpha_3, c.name) for c in pycountry.countries],
        key=lambda x: x[1]
    )
    imf_us_gdp = {}
    imf_us_inf = {}
    try:
        imf_us_gdp = get_imf_forecast_data('NGDP_RPCH', 'USA')
        imf_us_inf = get_imf_forecast_data('PCPIPCH', 'USA')
    except Exception:
        pass

    log_activity('view_fire_calculator', 'Viewed FIRE retirement calculator')
    return render_template(
        'fire_calculator.html',
        countries=countries,
        imf_us_gdp=json.dumps({str(k): v for k, v in imf_us_gdp.items()}),
        imf_us_inf=json.dumps({str(k): v for k, v in imf_us_inf.items()}),
        meta_title='FIRE Calculator - Retirement & Financial Independence Calculator',
        meta_description='Calculate your FIRE number, years to retirement, and portfolio growth with IMF economic scenarios. Geographic arbitrage analysis using PPP data.',
        structured_data=json.dumps({
            '@context': 'https://schema.org',
            '@type': 'WebApplication',
            'name': 'FIRE Calculator',
            'description': 'Financial Independence Retire Early calculator with Monte Carlo simulation and geographic arbitrage analysis.',
            'url': 'https://econscope.xyz/fire-calculator',
            'applicationCategory': 'FinanceApplication',
            'operatingSystem': 'Web Browser',
            'offers': {'@type': 'Offer', 'price': '0', 'priceCurrency': 'USD'},
            'breadcrumb': {
                '@type': 'BreadcrumbList',
                'itemListElement': [
                    {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
                    {'@type': 'ListItem', 'position': 2, 'name': 'FIRE Calculator', 'item': 'https://econscope.xyz/fire-calculator'}
                ]
            }
        })
    )

@app.route('/api/fire-country-data/<country_code>')
@cache.memoize(timeout=86400)
def api_fire_country_data(country_code):
    """Return IMF forecast inflation/growth + PPP data for FIRE calculator."""
    try:
        iso3 = convert_iso2_to_iso3(country_code)
        imf_gdp = get_imf_forecast_data('NGDP_RPCH', iso3)
        imf_inf = get_imf_forecast_data('PCPIPCH', iso3)

        ppp_factor = None
        try:
            url = (f"https://api.worldbank.org/v2/country/{country_code}/indicator/PA.NUS.PRVT.PP"
                   f"?format=json&date=2015:{datetime.now().year}&per_page=10&mrv=1")
            resp = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=8)
            if resp.status_code == 200:
                d = resp.json()
                if isinstance(d, list) and len(d) > 1:
                    for item in d[1]:
                        if item['value'] is not None:
                            ppp_factor = float(item['value'])
                            break
        except Exception:
            pass

        return jsonify({
            'imf_gdp': {str(k): v for k, v in imf_gdp.items()},
            'imf_inf': {str(k): v for k, v in imf_inf.items()},
            'ppp_factor': ppp_factor,
            'country_code': country_code
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


CHARTBOOK_CHARTS = [
    {
        'slug': 'global-gdp-growth',
        'title': 'GDP Growth – Major Economies',
        'description': 'Annual real GDP growth rate for the world\'s largest economies over the last 25 years.',
        'indicator': 'gdp_growth',
        'wb_code': 'NY.GDP.MKTP.KD.ZG',
        'chart_type': 'line',
        'countries': ['USA', 'CHN', 'DEU', 'JPN', 'GBR', 'IND', 'BRA', 'CAN'],
        'unit': '%',
        'category': 'GDP & Growth',
    },
    {
        'slug': 'us-inflation-history',
        'title': 'US Inflation – 50-Year History',
        'description': 'United States Consumer Price Index annual inflation rate from 1975 to present.',
        'indicator': 'inflation',
        'wb_code': 'FP.CPI.TOTL.ZG',
        'chart_type': 'line',
        'countries': ['USA'],
        'unit': '%',
        'category': 'Inflation',
        'start_year': 1975,
    },
    {
        'slug': 'global-inflation-comparison',
        'title': 'Global Inflation Comparison',
        'description': 'Inflation rates across major economies. Highlights divergence in monetary policy outcomes.',
        'indicator': 'inflation',
        'wb_code': 'FP.CPI.TOTL.ZG',
        'chart_type': 'bar',
        'countries': ['USA', 'GBR', 'DEU', 'JPN', 'CHN', 'BRA', 'IND', 'ZAF', 'TUR', 'ARG'],
        'unit': '%',
        'category': 'Inflation',
    },
    {
        'slug': 'unemployment-rankings',
        'title': 'Unemployment Rate Rankings – G20',
        'description': 'Current unemployment rates across G20 nations. Lower is better.',
        'indicator': 'unemployment',
        'wb_code': 'SL.UEM.TOTL.ZS',
        'chart_type': 'bar',
        'countries': ['USA', 'GBR', 'DEU', 'FRA', 'JPN', 'CAN', 'AUS', 'ITA', 'ESP', 'KOR', 'MEX', 'BRA', 'IND', 'CHN', 'ZAF', 'SAU', 'TUR', 'ARG', 'IDN', 'RUS'],
        'unit': '%',
        'category': 'Labor Markets',
    },
    {
        'slug': 'debt-to-gdp-top20',
        'title': 'Government Debt-to-GDP – Top 20 Highest',
        'description': 'Countries with the highest central government debt as a share of GDP.',
        'indicator': 'debt_to_gdp',
        'wb_code': 'GC.DOD.TOTL.GD.ZS',
        'chart_type': 'bar',
        'countries': ['JPN', 'GRC', 'ITA', 'USA', 'PRT', 'BEL', 'ESP', 'FRA', 'CAN', 'GBR', 'AUT', 'BRA', 'CYP', 'EGY', 'SIN', 'HUN', 'IND', 'ARG', 'ZMB', 'MYS'],
        'unit': '%',
        'category': 'Fiscal',
    },
    {
        'slug': 'gdp-per-capita-rankings',
        'title': 'GDP Per Capita Rankings',
        'description': 'Nominal GDP per capita in USD. A key measure of average living standards.',
        'indicator': 'gdp_per_capita',
        'wb_code': 'NY.GDP.PCAP.CD',
        'chart_type': 'bar',
        'countries': ['LUX', 'CHE', 'NOR', 'USA', 'AUS', 'SGP', 'DNK', 'ISL', 'SWE', 'NLD', 'FIN', 'AUT', 'DEU', 'CAN', 'BEL', 'IRL', 'ISR', 'NZL', 'GBR', 'JPN'],
        'unit': '$',
        'category': 'GDP & Growth',
    },
    {
        'slug': 'life-expectancy-vs-gdp',
        'title': 'Life Expectancy vs GDP Per Capita',
        'description': 'Scatter plot of life expectancy against GDP per capita. Shows the health–wealth relationship.',
        'indicator': 'life_expectancy',
        'wb_code': 'SP.DYN.LE00.IN',
        'chart_type': 'scatter',
        'countries': ['USA', 'CHN', 'DEU', 'JPN', 'GBR', 'IND', 'BRA', 'CAN', 'FRA', 'AUS', 'NGA', 'PAK', 'ZAF', 'KOR', 'IDN', 'TUR', 'MEX', 'ARG', 'EGY', 'ETH', 'COL', 'THA', 'VNM', 'NOR', 'CHE', 'SWE'],
        'unit': 'years',
        'category': 'Demographics & Health',
        'secondary_indicator': 'gdp_per_capita',
        'secondary_wb_code': 'NY.GDP.PCAP.CD',
    },
    {
        'slug': 'trade-balance-g20',
        'title': 'Trade Balance – G20 Countries',
        'description': 'Current account trade balance as % of GDP for G20 economies. Positive = surplus, negative = deficit.',
        'indicator': 'current_account_balance_gdp',
        'wb_code': 'BN.CAB.XOKA.GD.ZS',
        'chart_type': 'bar',
        'countries': ['CHN', 'DEU', 'JPN', 'KOR', 'NLD', 'RUS', 'SAU', 'USA', 'GBR', 'FRA', 'IND', 'AUS', 'CAN', 'BRA', 'ITA', 'TUR', 'MEX', 'ARG', 'IDN', 'ZAF'],
        'unit': '%',
        'category': 'Trade',
    },
    {
        'slug': 'unemployment-trends-g7',
        'title': 'Unemployment Trends – G7',
        'description': 'G7 unemployment rates over the last 20 years. Shows cyclical patterns and structural differences.',
        'indicator': 'unemployment',
        'wb_code': 'SL.UEM.TOTL.ZS',
        'chart_type': 'line',
        'countries': ['USA', 'GBR', 'DEU', 'FRA', 'JPN', 'CAN', 'ITA'],
        'unit': '%',
        'category': 'Labor Markets',
    },
    {
        'slug': 'co2-per-capita',
        'title': 'CO₂ Emissions Per Capita',
        'description': 'Carbon dioxide emissions per person in metric tons. Highlights climate responsibility across nations.',
        'indicator': 'co2_emissions',
        'wb_code': 'EN.ATM.CO2E.PC',
        'chart_type': 'bar',
        'countries': ['QAT', 'ARE', 'KWT', 'AUS', 'USA', 'CAN', 'SAU', 'KAZ', 'RUS', 'DEU', 'KOR', 'JPN', 'GBR', 'CHN', 'FRA', 'BRA', 'IND', 'IDN', 'ZAF', 'NGA'],
        'unit': 'tons',
        'category': 'Environment',
    },
    {
        'slug': 'renewable-energy-share',
        'title': 'Renewable Energy Share of Total Energy',
        'description': 'Share of renewable energy in total final energy consumption. Tracks the global clean energy transition.',
        'indicator': 'renewable_energy',
        'wb_code': 'EG.FEC.RNEW.ZS',
        'chart_type': 'bar',
        'countries': ['NOR', 'ISL', 'BRA', 'NZL', 'AUT', 'SWE', 'DNK', 'FIN', 'ETH', 'COL', 'CHL', 'CHN', 'DEU', 'GBR', 'USA', 'IND', 'JPN', 'KOR', 'AUS', 'RUS'],
        'unit': '%',
        'category': 'Environment',
    },
    {
        'slug': 'fdi-inflows-by-region',
        'title': 'FDI Inflows – Selected Economies',
        'description': 'Foreign Direct Investment net inflows as % of GDP. Measures openness to international capital.',
        'indicator': 'foreign_direct_investment',
        'wb_code': 'BX.KLT.DINV.WD.GD.ZS',
        'chart_type': 'bar',
        'countries': ['SGP', 'HKG', 'IRL', 'NLD', 'LUX', 'CHE', 'USA', 'GBR', 'DEU', 'CHN', 'IND', 'BRA', 'AUS', 'CAN', 'VNM', 'MEX', 'TUR', 'IDN', 'NGA', 'ZAF'],
        'unit': '%',
        'category': 'Trade',
    },
    {
        'slug': 'population-growth',
        'title': 'Population Growth Rate',
        'description': 'Annual population growth rate by country. Higher rates challenge infrastructure and social systems.',
        'indicator': 'population_growth',
        'wb_code': 'SP.POP.GROW',
        'chart_type': 'bar',
        'countries': ['NER', 'MLI', 'TCD', 'AGO', 'UGA', 'NGA', 'COD', 'ETH', 'TZA', 'KEN', 'IND', 'IDN', 'PAK', 'BRA', 'MEX', 'CHN', 'USA', 'GBR', 'DEU', 'JPN'],
        'unit': '%',
        'category': 'Demographics & Health',
    },
    {
        'slug': 'internet-usage-global',
        'title': 'Internet Usage Rate – Global',
        'description': 'Percentage of population using the internet. Tracks the digital divide across nations.',
        'indicator': 'internet_usage',
        'wb_code': 'IT.NET.USER.ZS',
        'chart_type': 'bar',
        'countries': ['DNK', 'NOR', 'ISL', 'NLD', 'SWE', 'GBR', 'FIN', 'DEU', 'USA', 'AUS', 'JPN', 'KOR', 'CHN', 'BRA', 'MEX', 'IND', 'IDN', 'NGA', 'PAK', 'ETH'],
        'unit': '%',
        'category': 'Technology',
    },
    {
        'slug': 'government-expenditure-gdp',
        'title': 'Government Expenditure as % of GDP',
        'description': 'General government final consumption expenditure as a share of GDP. Reflects the size of the public sector.',
        'indicator': 'government_expenditure_gdp',
        'wb_code': 'NE.CON.GOVT.ZS',
        'chart_type': 'bar',
        'countries': ['CUB', 'NOR', 'DNK', 'SWE', 'FIN', 'FRA', 'GRC', 'BEL', 'AUT', 'DEU', 'GBR', 'CAN', 'AUS', 'USA', 'JPN', 'KOR', 'CHN', 'IND', 'MEX', 'BRA'],
        'unit': '%',
        'category': 'Fiscal',
    },
    {
        'slug': 'poverty-reduction',
        'title': 'Extreme Poverty Rate',
        'description': 'Share of population living on less than $2.15 per day (2017 PPP). Tracks global poverty reduction.',
        'indicator': 'poverty_rate',
        'wb_code': 'SI.POV.DDAY',
        'chart_type': 'bar',
        'countries': ['COD', 'MDG', 'NER', 'BDI', 'MLI', 'MOZ', 'SLE', 'NGA', 'ETH', 'TZA', 'UGA', 'KEN', 'BGD', 'PAK', 'IND', 'IDN', 'VNM', 'CHN', 'BRA', 'MEX'],
        'unit': '%',
        'category': 'Poverty & Inequality',
    },
    {
        'slug': 'gini-inequality',
        'title': 'Income Inequality – Gini Index',
        'description': 'Gini coefficient measuring income inequality (0 = perfect equality, 100 = maximum inequality).',
        'indicator': 'gini_index',
        'wb_code': 'SI.POV.GINI',
        'chart_type': 'bar',
        'countries': ['ZAF', 'NAM', 'BWA', 'SUR', 'ZMB', 'COL', 'BRA', 'CHL', 'MEX', 'PAN', 'ARG', 'TUR', 'USA', 'CHN', 'RUS', 'IND', 'IDN', 'DEU', 'DNK', 'CZE'],
        'unit': '',
        'category': 'Poverty & Inequality',
    },
    {
        'slug': 'health-expenditure-gdp',
        'title': 'Health Expenditure as % of GDP',
        'description': 'Total health expenditure as a share of GDP. Reflects public and private investment in healthcare.',
        'indicator': 'health_expenditure_gdp',
        'wb_code': 'SH.XPD.CHEX.GD.ZS',
        'chart_type': 'bar',
        'countries': ['USA', 'CHE', 'DEU', 'FRA', 'AUT', 'BEL', 'NOR', 'SWE', 'GBR', 'CAN', 'AUS', 'JPN', 'KOR', 'CHN', 'BRA', 'MEX', 'IND', 'ZAF', 'NGA', 'IDN'],
        'unit': '%',
        'category': 'Demographics & Health',
    },
    {
        'slug': 'inflation-trends-brics',
        'title': 'Inflation Trends – BRICS Nations',
        'description': 'Consumer price inflation over 15 years for Brazil, Russia, India, China, and South Africa.',
        'indicator': 'inflation',
        'wb_code': 'FP.CPI.TOTL.ZG',
        'chart_type': 'line',
        'countries': ['BRA', 'RUS', 'IND', 'CHN', 'ZAF'],
        'unit': '%',
        'category': 'Inflation',
    },
    {
        'slug': 'gdp-growth-asia-pacific',
        'title': 'GDP Growth – Asia-Pacific',
        'description': 'Economic growth rates across major Asia-Pacific economies over the last 15 years.',
        'indicator': 'gdp_growth',
        'wb_code': 'NY.GDP.MKTP.KD.ZG',
        'chart_type': 'line',
        'countries': ['CHN', 'IND', 'JPN', 'KOR', 'AUS', 'IDN', 'VNM', 'THA', 'PHL', 'MYS'],
        'unit': '%',
        'category': 'GDP & Growth',
    },
    {
        'slug': 'energy-use-per-capita',
        'title': 'Energy Use Per Capita',
        'description': 'Energy use per capita in kg of oil equivalent. Higher values often correlate with industrialization.',
        'indicator': 'energy_consumption',
        'wb_code': 'EG.USE.PCAP.KG.OE',
        'chart_type': 'bar',
        'countries': ['ARE', 'KWT', 'QAT', 'BHR', 'CAN', 'USA', 'AUS', 'NOR', 'FIN', 'SWE', 'DEU', 'RUS', 'KOR', 'JPN', 'GBR', 'FRA', 'CHN', 'BRA', 'IND', 'IDN'],
        'unit': 'kg oil eq.',
        'category': 'Environment',
    },
    {
        'slug': 'current-account-balance',
        'title': 'Current Account Balance – OECD',
        'description': 'Current account balance as % of GDP for OECD members. Reveals global imbalances.',
        'indicator': 'current_account_balance_gdp',
        'wb_code': 'BN.CAB.XOKA.GD.ZS',
        'chart_type': 'bar',
        'countries': ['NOR', 'DEU', 'CHE', 'NLD', 'SWE', 'DNK', 'KOR', 'JPN', 'AUS', 'CAN', 'USA', 'GBR', 'FRA', 'ITA', 'ESP', 'GRC', 'PRT', 'TUR', 'MEX', 'CHL'],
        'unit': '%',
        'category': 'Trade',
    },
    {
        'slug': 'youth-unemployment',
        'title': 'Youth Unemployment Rate',
        'description': 'Unemployment rate for people aged 15-24. High youth unemployment signals structural labour market problems.',
        'indicator': 'youth_unemployment',
        'wb_code': 'SL.UEM.1524.ZS',
        'chart_type': 'bar',
        'countries': ['ZAF', 'GRC', 'ESP', 'ITA', 'TUN', 'MAR', 'TUR', 'FRA', 'SWE', 'PRT', 'POL', 'GBR', 'USA', 'DEU', 'AUS', 'JPN', 'CHN', 'IND', 'KOR', 'BRA'],
        'unit': '%',
        'category': 'Labor Markets',
    },
]

CHARTBOOK_BY_SLUG = {c['slug']: c for c in CHARTBOOK_CHARTS}
CHARTBOOK_CATEGORIES = sorted(set(c['category'] for c in CHARTBOOK_CHARTS))

_CB_COLORS = {
    'GDP & Growth': 'success', 'Inflation': 'danger', 'Labor Markets': 'primary',
    'Fiscal': 'warning', 'Trade': 'info', 'Environment': 'success',
    'Demographics & Health': 'secondary',
}
_CB_ICONS = {
    'GDP & Growth': 'chart-line', 'Inflation': 'fire', 'Labor Markets': 'briefcase',
    'Fiscal': 'landmark', 'Trade': 'ship', 'Environment': 'leaf',
    'Demographics & Health': 'heartbeat',
}
_cb_year = datetime.now().year
for _ch in CHARTBOOK_CHARTS:
    _ch['id'] = _ch['slug']
    _ch['color'] = _CB_COLORS.get(_ch['category'], 'secondary')
    _ch['icon'] = _CB_ICONS.get(_ch['category'], 'chart-bar')
    _start = _ch.get('start_year', _cb_year - 25)
    _ch['years'] = f"{_start}–{_cb_year}"

@cache.memoize(timeout=86400)
def _fetch_chartbook_data(slug):
    """Fetch World Bank data for a chartbook chart. Returns dict of country → series."""
    chart = CHARTBOOK_BY_SLUG.get(slug)
    if not chart:
        return {}
    current_year = datetime.now().year
    start_year = chart.get('start_year', current_year - 25)
    result = {}
    years = list(range(start_year, current_year + 1))
    countries = chart['countries']
    indicator = chart['indicator']

    if indicator not in codes:
        return {}

    def fetch_one(cc):
        d = get_data(indicator, cc, years)
        pts = []
        for yr in sorted(d.keys()):
            if d[yr].get('value') is not None:
                pts.append({'year': yr, 'value': d[yr]['value']})
        return cc, pts

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_one, cc): cc for cc in countries}
        for f in futs:
            cc, pts = f.result()
            result[cc] = pts

    if chart.get('secondary_indicator') and chart['secondary_indicator'] in codes:
        result['_secondary'] = {}
        def fetch_secondary(cc):
            d = get_data(chart['secondary_indicator'], cc, years)
            for yr in sorted(d.keys(), reverse=True):
                if d[yr].get('value') is not None:
                    return cc, float(d[yr]['value'])
            return cc, None
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(fetch_secondary, cc): cc for cc in countries}
            for f in futs:
                cc, val = f.result()
                result['_secondary'][cc] = val

    return result

@app.route('/chartbook')
@optimize_memory
def chartbook():
    """Chartbook index page — all pre-defined charts."""
    countries = sorted([(c.alpha_3, c.name) for c in pycountry.countries], key=lambda x: x[1])
    log_activity('view_chartbook', 'Viewed chartbook index')
    return render_template(
        'chartbook.html',
        charts=CHARTBOOK_CHARTS,
        categories=CHARTBOOK_CATEGORIES,
        countries=countries,
        meta_title='Economic Chartbook - 22 Interactive Global Charts | EconScope',
        meta_description='Browse 22 interactive economic charts covering GDP growth, inflation history, unemployment, trade, demographics and more. Live World Bank data, free to embed.',
        structured_data=json.dumps({
            '@context': 'https://schema.org',
            '@type': 'CollectionPage',
            'name': 'EconScope Global Economic Chartbook',
            'description': '22 interactive economic charts covering GDP, inflation, trade and demographics for 190+ countries.',
            'url': 'https://econscope.xyz/chartbook',
            'provider': {'@type': 'Organization', 'name': 'EconScope', 'url': 'https://econscope.xyz'},
            'breadcrumb': {'@type': 'BreadcrumbList', 'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Chartbook', 'item': 'https://econscope.xyz/chartbook'}
            ]}
        })
    )

@app.route('/chartbook/<slug>')
@optimize_memory
def chartbook_detail(slug):
    """Single chart detail page with data and embed code."""
    chart = CHARTBOOK_BY_SLUG.get(slug)
    if not chart:
        flash('Chart not found.', 'danger')
        return redirect(url_for('chartbook'))
    chart_data = _fetch_chartbook_data(slug)
    country_names = {cc: get_country_name(cc) for cc in chart['countries']}
    log_activity('view_chartbook_detail', f'Viewed chart: {slug}')
    embed_url = f"https://econscope.xyz/chartbook/embed/{slug}"
    return render_template(
        'chartbook_detail.html',
        chart=chart,
        chart_data=json.dumps(chart_data),
        country_names=json.dumps(country_names),
        embed_url=embed_url,
        charts=CHARTBOOK_CHARTS,
        meta_title=f"{chart['title']} – EconScope Chartbook",
        meta_description=chart['description']
    )

@app.route('/chartbook/embed/<slug>')
@optimize_memory
def chartbook_embed(slug):
    """Minimal embeddable iframe chart."""
    chart = CHARTBOOK_BY_SLUG.get(slug)
    if not chart:
        return "Chart not found", 404
    country = request.args.get('country', chart['countries'][0] if chart['countries'] else 'USA')
    years = request.args.get('years', '20')
    return render_template(
        'chartbook_embed.html',
        chart=chart,
        country=country,
        years=years,
        meta_title=chart['title'],
        meta_description=chart['description']
    )

@app.route('/api/chartbook-data/<slug>')
@cache.memoize(timeout=86400)
def api_chartbook_data(slug):
    """JSON endpoint for chartbook data."""
    chart = CHARTBOOK_BY_SLUG.get(slug)
    if not chart:
        return jsonify({'error': 'Chart not found'}), 404
    data = _fetch_chartbook_data(slug)
    country_names = {cc: get_country_name(cc) for cc in chart['countries']}
    return jsonify({'chart': chart, 'data': data, 'country_names': country_names})

@app.route('/api/chartbook/data/<slug>')
@cache.memoize(timeout=3600)
def api_chartbook_data_v2(slug):
    """Return chart series data for the chartbook modal/embed, filtered by country & years."""
    chart = CHARTBOOK_BY_SLUG.get(slug)
    if not chart:
        return jsonify({'error': 'Chart not found'}), 404
    country = request.args.get('country', chart['countries'][0] if chart['countries'] else 'USA')
    years = max(5, min(60, int(request.args.get('years', 20))))
    current_year = datetime.now().year
    start_year = current_year - years
    indicator = chart['indicator']
    if indicator not in codes:
        return jsonify({'error': 'Indicator data not available'}), 404
    fetch_list = chart['countries'] if chart['chart_type'] in ('bar', 'scatter') else (
        [country] if country in chart['countries'] else [chart['countries'][0]]
    )
    country_names = {cc: get_country_name(cc) for cc in fetch_list}
    series = []
    for cc in fetch_list:
        year_range = list(range(start_year, current_year + 1))
        d = get_data(indicator, cc, year_range)
        xs, ys = [], []
        for yr in sorted(d.keys()):
            if d[yr].get('value') is not None and yr >= start_year:
                xs.append(yr)
                ys.append(round(float(d[yr]['value']), 3))
        if xs:
            series.append({'x': xs, 'y': ys, 'name': country_names.get(cc, cc)})
    if not series:
        return jsonify({'error': 'No data available for this selection'}), 404
    return jsonify({
        'series': series,
        'chart_type': chart['chart_type'],
        'y_label': chart.get('unit', ''),
        'title': chart['title'],
    })

# CSRF-exempt on purpose: unauthenticated, read-only PPP calculation over
# public World Bank data. No session or database state is involved.
@csrf.exempt
@app.route('/api/cost-of-living', methods=['POST'])
def api_cost_of_living():
    """PPP salary equivalence calculator using World Bank GDP per capita PPP data."""
    try:
        data = request.get_json(force=True)
        home_country = data.get('home_country', 'USA')
        salary = float(data.get('salary', 0))
        target_countries = data.get('target_countries', [])[:6]
        if not salary or not target_countries:
            return jsonify({'error': 'Missing required fields'}), 400
        current_year = datetime.now().year

        def get_gdp_ppp(country_code):
            """Fetch GDP per capita PPP (constant 2017 int'l USD) for a country."""
            url = (f"https://api.worldbank.org/v2/country/{country_code}/indicator/NY.GDP.PCAP.PP.KD"
                   f"?format=json&date={current_year-5}:{current_year}&per_page=10&mrv=1")
            resp = requests.get(url, headers={"User-Agent": "EconScope"}, timeout=8)
            if resp.status_code == 200:
                d = resp.json()
                if isinstance(d, list) and len(d) > 1 and d[1]:
                    for item in d[1]:
                        if item.get('value') is not None:
                            return float(item['value'])
            return None

        home_ppp = get_gdp_ppp(home_country)
        results = []
        for code in target_countries:
            target_ppp = get_gdp_ppp(code)
            if home_ppp and target_ppp and home_ppp > 0:
                factor = target_ppp / home_ppp
                equivalent_salary = salary * factor
            else:
                factor = None
                equivalent_salary = salary
            results.append({
                'country_code': code,
                'country_name': get_country_name(code) or code,
                'ppp_factor': round(factor, 4) if factor else None,
                'equivalent_salary': round(equivalent_salary, 2),
            })
        return jsonify({'results': results})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


_CALENDAR_DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'data', 'economic_calendar.json')

def _get_calendar_events():
    try:
        with open(_CALENDAR_DATA_PATH) as f:
            events = json.load(f)
        today = datetime.now().date()
        for ev in events:
            ev_date = datetime.strptime(ev['date'], '%Y-%m-%d').date()
            ev['is_past'] = ev_date < today
            ev['is_today'] = ev_date == today
            ev['days_away'] = (ev_date - today).days
        return sorted(events, key=lambda x: x['date'])
    except Exception:
        return []

@app.route('/economic-calendar')
@optimize_memory
def economic_calendar():
    """Economic events calendar page."""
    events = _get_calendar_events()
    countries = sorted(set(ev['country'] for ev in events))
    event_types = sorted(set(ev['type'] for ev in events))
    today = datetime.now()
    log_activity('view_economic_calendar', 'Viewed economic calendar')
    return render_template(
        'economic_calendar.html',
        events=events,
        events_json=json.dumps(events),
        countries=countries,
        event_types=event_types,
        today=today,
        rate_history={},
        current_rates={},
        meta_title='Economic Calendar 2026 - FOMC, CPI, NFP, GDP & Central Bank Events',
        meta_description='Track 100+ high-impact economic events: US Federal Reserve FOMC, CPI, NFP, PCE; ECB; Bank of England; Bank of Japan. Countdown timers and importance ratings.',
        structured_data=json.dumps({
            '@context': 'https://schema.org',
            '@type': 'ItemList',
            'name': 'Economic Calendar 2026',
            'description': 'Calendar of major economic events, data releases and central bank decisions worldwide.',
            'url': 'https://econscope.xyz/economic-calendar',
            'provider': {'@type': 'Organization', 'name': 'EconScope', 'url': 'https://econscope.xyz'},
            'breadcrumb': {'@type': 'BreadcrumbList', 'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': 'https://econscope.xyz'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Economic Calendar', 'item': 'https://econscope.xyz/economic-calendar'}
            ]}
        })
    )


# Cache warming. Must come after CHARTBOOK_CHARTS and get_data are defined.
# The cache lives on the /data volume, so a warm cache survives the machine
# sleeping; this mostly pays off once rather than on every wake.
from econscope import warmer  # noqa: E402

warmer.start_background_warm(sys.modules[__name__])

if scheduler is not None and os.environ.get('WARM_ON_SCHEDULE', '1') == '1':
    try:
        scheduler.add_job(
            func=lambda: warmer.warm_all(sys.modules[__name__]),
            trigger=IntervalTrigger(hours=int(os.environ.get('WARM_INTERVAL_HOURS', '12'))),
            id='warm_cache',
            name='Refresh cached World Bank data',
            replace_existing=True,
            max_instances=1,
        )
    except Exception:
        logger.exception("could not schedule cache warming")


if __name__ == "__main__":
    debug_mode = os.environ.get('FLASK_DEBUG', '0') == '1'
    app.run(debug=debug_mode, port=int(os.environ.get('PORT', 5555)))
