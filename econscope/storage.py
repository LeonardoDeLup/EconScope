"""Where cached data lives.

On Fly.io the container filesystem is ephemeral: anything written next to the
code is lost when the machine stops, and with `min_machines_running = 0` it
stops whenever the site is idle. Only the volume mounted at /data survives.

Caches therefore go to /data when a volume is present, and to a local
directory otherwise. Set DATA_CACHE_DIR to override.
"""

import logging
import os

logger = logging.getLogger('econscope')

_FALLBACK = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cache')


def _writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, '.write-probe')
        with open(probe, 'w') as handle:
            handle.write('ok')
        os.remove(probe)
        return True
    except OSError:
        return False


def cache_root():
    """Return a writable directory for cached data, preferring the volume."""
    configured = os.environ.get('DATA_CACHE_DIR')
    candidates = [configured] if configured else []
    if os.path.isdir('/data'):
        candidates.append('/data/cache')
    candidates.append(_FALLBACK)

    for candidate in candidates:
        if candidate and _writable(candidate):
            return candidate

    raise RuntimeError('No writable cache directory found')


def subdir(name):
    path = os.path.join(cache_root(), name)
    os.makedirs(path, exist_ok=True)
    return path


def is_persistent():
    """True when the cache survives a machine restart."""
    return cache_root() != _FALLBACK
