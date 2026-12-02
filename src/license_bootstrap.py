# license_bootstrap.py
import hashlib
import json
import os
import platform
import socket
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from als_logger import emit_als_log

LICENSE_SERVER_URL = os.getenv("LICENSE_SERVER_URL", "http://127.0.0.1:8000")
APP_ID = os.getenv("ALS_APP_ID", "als-worker-prod-01")
AREA_ID = os.getenv("ALS_AREA_ID", "ZA-GP-PTA-01")
INSTANCE_ROLE = os.getenv("ALS_INSTANCE_ROLE", "Instance-A")
BOOTSTRAP_TOKEN = os.getenv("ALS_BOOTSTRAP_TOKEN", "")
CACHE_PATH = Path(os.getenv("ALS_LICENSE_CACHE", "./.als_license_cache.json"))

_ctx = ssl._create_unverified_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE


def get_machine_fingerprint() -> str:
    """Build a cross-platform host fingerprint without user input."""
    hostname = socket.gethostname()
    os_info = f"{platform.system()}-{platform.release()}-{platform.machine()}"
    mac_int = os.getpid()  # fallback anchor; combine with stable host attributes below
    try:
        import uuid
        mac_int = uuid.getnode()
    except Exception:
        pass

    machine_id = ""
    for candidate in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        if os.path.exists(candidate):
            try:
                machine_id = Path(candidate).read_text(encoding="utf-8", errors="ignore").strip()
                break
            except OSError:
                pass

    raw = f"{hostname}|{mac_int}|{machine_id}|{os_info}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_cache() -> dict | None:
    if not CACHE_PATH.exists():
        return None
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_cache(data: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _is_within_grace_or_active(record: dict) -> bool:
    now = datetime.now(timezone.utc)
    expires_at = _parse_iso(record.get("expires_at"))
    if expires_at is None:
        return True
    if now <= expires_at:
        return True
    grace_hours = int(record.get("grace_period_hours", 72))
    grace_until = expires_at.timestamp() + (grace_hours * 3600)
    return now.timestamp() <= grace_until


def request_install_license(fingerprint: str) -> dict:
    """Call /api/v1/licenses/install automatically during install or first run."""
    url = f"{LICENSE_SERVER_URL.rstrip('/')}/api/v1/licenses/install"
    payload = {
        "app_id": APP_ID,
        "area_id": AREA_ID,
        "instance_role": INSTANCE_ROLE,
        "platform": f"{platform.system().lower()}-{platform.machine().lower()}",
        "machine_fingerprint": fingerprint,
    }
    headers = {"Content-Type": "application/json"}
    if BOOTSTRAP_TOKEN:
        headers["Authorization"] = f"Bearer {BOOTSTRAP_TOKEN}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5, context=_ctx) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    record = {
        "license_id": body["license_id"],
        "app_id": body["app_id"],
        "area_id": body.get("area_id", AREA_ID),
        "signed_license_token": body["signed_license_token"],
        "expires_at": body.get("expires_at"),
        "grace_period_hours": body.get("grace_period_hours", 72),
        "machine_fingerprint": fingerprint,
        "cached_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_cache(record)
    return record


def ensure_licensed() -> dict:
    """Zero-touch install + startup check for backend binaries."""
    fingerprint = get_machine_fingerprint()
    cached = _load_cache()

    try:
        record = request_install_license(fingerprint)
        os.environ["ALS_LICENSE_TOKEN"] = record["signed_license_token"]
        emit_als_log(
            INSTANCE_ROLE,
            "LICENSE",
            "LICENSE_READY",
            "OK",
            {"license_id": record["license_id"], "fingerprint": fingerprint[:12]},
            area_id=record["area_id"],
            app_id=record["app_id"],
        )
        return record
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        emit_als_log(
            INSTANCE_ROLE,
            "LICENSE",
            "LICENSE_REJECTED",
            "DENIED",
            {"code": exc.code, "detail": detail},
            area_id=AREA_ID,
            app_id=APP_ID,
        )
        raise RuntimeError(f"License server rejected install/check ({exc.code}): {detail}") from exc
    except Exception as exc:
        # Offline / transient network fallback using cached license within grace period
        if cached and cached.get("app_id") == APP_ID and _is_within_grace_or_active(cached):
            os.environ["ALS_LICENSE_TOKEN"] = cached.get("signed_license_token", "")
            emit_als_log(
                INSTANCE_ROLE,
                "LICENSE",
                "LICENSE_GRACE_ACTIVE",
                "WARN",
                {"license_id": cached.get("license_id"), "reason": str(exc)},
                area_id=cached.get("area_id", AREA_ID),
                app_id=APP_ID,
            )
            return cached

        emit_als_log(
            INSTANCE_ROLE,
            "LICENSE",
            "LICENSE_UNAVAILABLE",
            "DENIED",
            {"reason": str(exc)},
            area_id=AREA_ID,
            app_id=APP_ID,
        )
        raise RuntimeError(f"Unable to verify license for {APP_ID}: {exc}") from exc


if __name__ == "__main__":
    lic = ensure_licensed()
    print(f"[✓] Licensed {lic['app_id']} ({lic['license_id']}) in area {lic['area_id']}")
