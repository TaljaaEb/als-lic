# als_logger.py
import json
import os
import ssl
import urllib.request
from datetime import datetime, timezone

ALS_ENDPOINT = os.getenv("ALS_LOG_URL", "https://139.162.172.241:8443/api/v1/als/logs")
APP_ID = os.getenv("ALS_APP_ID", "als-worker-prod-01")
AREA_ID = os.getenv("ALS_AREA_ID", "ZA-GP-PTA-01")
LICENSE_TOKEN = os.getenv("ALS_LICENSE_TOKEN", "")

_ctx = ssl._create_unverified_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE


def emit_als_log(
    instance_id: str,
    category: str,
    event_code: str,
    status: str = "OK",
    details: dict | None = None,
    area_id: str | None = None,
    app_id: str | None = None,
) -> dict:
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "area_id": area_id or AREA_ID,
        "app_id": app_id or APP_ID,
        "instance_id": instance_id,
        "category": category,      # LICENSE | INSTALL | PAYMENT | AUTH | TRIGGER | STREAM
        "event_code": event_code,
        "status": status,        # OK | WARN | DENIED
        "details": details or {},
    }

    if not ALS_ENDPOINT:
        return record

    try:
        req = urllib.request.Request(
            ALS_ENDPOINT,
            data=json.dumps(record).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {LICENSE_TOKEN}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2, context=_ctx):
            pass
    except Exception:
        # Keep worker/receiver execution non-blocking if ALS endpoint is unreachable
        pass

    return record
