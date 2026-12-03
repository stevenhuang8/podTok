"""Check that REDIS_URL reaches the docker Redis, not another server on the same port.

Usage: check_redis_target.py "<run_id line from the docker Redis's INFO server>"
A Homebrew redis-server bound to 127.0.0.1:6379 silently wins over the docker port mapping.
"""

import sys

import redis

from podtok_core import get_settings

docker_run_id = sys.argv[1].split(":", 1)[-1].strip()
url = get_settings().redis_url
app_run_id = redis.Redis.from_url(url).info("server")["run_id"]
if app_run_id != docker_run_id:
    sys.exit(
        f"REDIS_URL ({url}) reaches a different Redis than the docker one. Another "
        "redis-server (e.g. Homebrew) is probably on that port: stop it "
        "(`brew services stop redis`) or set REDIS_PORT and REDIS_URL to another port."
    )
print("REDIS_URL reaches the docker Redis")
