"""
Client for the local FirstPass integration service (federation/integration_service.py).
The app never creates connections itself: the service runs as a separate, privileged DB user. The app knows only
the service URL and a shared token from the environment (exported by dashboards/start_dash_server.sh).
"""
import json
import os
import urllib.error
import urllib.request

URL = os.getenv("FIRSTPASS_INTEGRATION_URL", "http://127.0.0.1:4910")
IMPORT_URL = os.getenv("FIRSTPASS_IMPORT_URL", "http://127.0.0.1:4911")      # ingest/ingest_service.py


class IntegrationError(Exception):
    pass


def available():
    try:
        with urllib.request.urlopen(URL + "/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def call(path, body, timeout=180, base=None):
    token = os.getenv("FIRSTPASS_INTEGRATION_TOKEN", "")
    if not token:
        raise IntegrationError("Integration service token not configured (restart Dash Server via "
                               "dashboards/start_dash_server.sh)")
    req = urllib.request.Request((base or URL) + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-FirstPass-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", str(e))
        except Exception:
            msg = str(e)
        raise IntegrationError(msg)
    except urllib.error.URLError:
        raise IntegrationError("Service not running (federation/start_integration_service.sh or "
                               "ingest/start_ingest_service.sh)")


def call_import(path, body, timeout=300):
    return call(path, body, timeout=timeout, base=IMPORT_URL)
