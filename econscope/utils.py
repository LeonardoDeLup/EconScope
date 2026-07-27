import logging
import os
import time
from datetime import datetime
from functools import lru_cache

import requests

logger = logging.getLogger('econscope')

COINGECKO_KEY = os.environ.get('COINGECKO_KEY')

coingecko_headers = {'x-cg-pro-api-key': COINGECKO_KEY} if COINGECKO_KEY else {}

@lru_cache(maxsize=128)
def get_coingecko_price(coin_id):
    """Get current price of a cryptocurrency from CoinGecko API"""
    try:
        url = f'https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=usd'
        response = requests.get(url, headers=coingecko_headers, timeout=10)
        if response.status_code == 200:
            data = response.json()
            if coin_id in data and 'usd' in data[coin_id]:
                return data[coin_id]['usd']
        return None
    except Exception as e:
        logger.error(f"Error fetching CoinGecko price for {coin_id}: {e}")
        return None

@lru_cache(maxsize=64)
def get_coingecko_history(coin_id, start_date, end_date):
    """Get historical price data for a cryptocurrency from CoinGecko API"""
    try:
        if isinstance(start_date, datetime):
            start_timestamp = int(start_date.timestamp())
        else:
            start_timestamp = int(datetime.strptime(start_date, '%Y-%m-%d').timestamp())

        if isinstance(end_date, datetime):
            end_timestamp = int(end_date.timestamp())
        else:
            end_timestamp = int(datetime.strptime(end_date, '%Y-%m-%d').timestamp())

        days = (end_timestamp - start_timestamp) // 86400 + 1
        days = min(days, 90)

        # CoinGecko automatically determines interval based on days, don't specify it
        url = f'https://api.coingecko.com/api/v3/coins/{coin_id}/market_chart?vs_currency=usd&days={days}'
        response = requests.get(url, headers=coingecko_headers, timeout=10)

        if response.status_code == 200:
            data = response.json()
            prices = data.get('prices', [])

            result = []
            for timestamp_ms, price in prices:
                timestamp_s = timestamp_ms / 1000
                date = datetime.fromtimestamp(timestamp_s).strftime('%Y-%m-%d')
                result.append({'date': date, 'close': price})

            return result
        elif response.status_code == 429:
            logger.info("CoinGecko rate limit hit, waiting 60 seconds...")
            time.sleep(60)
            return get_coingecko_history(coin_id, start_date, end_date)
        else:
            if response.status_code == 400 and COINGECKO_KEY:
                response_retry = requests.get(url, timeout=10)
                if response_retry.status_code == 200:
                    data = response_retry.json()
                    prices = data.get('prices', [])
                    result = []
                    for timestamp_ms, price in prices:
                        timestamp_s = timestamp_ms / 1000
                        date = datetime.fromtimestamp(timestamp_s).strftime('%Y-%m-%d')
                        result.append({'date': date, 'close': price})
                    return result

            logger.error(f"CoinGecko API error: {response.status_code} for {coin_id}")
            return [{'error': 'Failed to fetch cryptocurrency data'}]

    except Exception as e:
        logger.error(f"Error fetching CoinGecko history for {coin_id}: {e}")
        return [{'error': f'Error: {str(e)}'}]

@lru_cache(maxsize=32)
def search_coingecko_coins(query):
    """Search for cryptocurrencies on CoinGecko"""
    try:
        url = f'https://api.coingecko.com/api/v3/search?query={query}'
        response = requests.get(url, headers=coingecko_headers, timeout=10)
        if response.status_code == 200:
            data = response.json()
            coins = data.get('coins', [])

            results = []
            for coin in coins[:20]:
                results.append({
                    'id': coin['id'],
                    'symbol': coin['symbol'].upper(),
                    'name': coin['name'],
                    'image': coin['large']
                })
            return results
        elif response.status_code == 429:
            logger.info("CoinGecko rate limit hit, waiting 60 seconds...")
            time.sleep(60)
            return search_coingecko_coins(query)
        else:
            logger.error(f"CoinGecko API error: {response.status_code}")
            return []
    except Exception as e:
        logger.error(f"Error searching CoinGecko: {e}")
        return []

@lru_cache(maxsize=1)
def get_trending_coins():
    """Get trending coins from CoinGecko"""
    try:
        url = 'https://api.coingecko.com/api/v3/search/trending'
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            coins = data.get('coins', [])

            results = []
            for item in coins:
                coin = item['item']
                results.append({
                    'id': coin['id'],
                    'symbol': coin['symbol'].upper(),
                    'name': coin['name'],
                    'image': coin.get('large', '')
                })
            return results
        elif response.status_code == 429:
            logger.info("CoinGecko rate limit hit, waiting 60 seconds...")
            time.sleep(60)
            return get_trending_coins()
        else:
            logger.error(f"CoinGecko API error: {response.status_code}")
            return []
    except Exception as e:
        logger.error(f"Error fetching trending coins: {e}")
        return []
