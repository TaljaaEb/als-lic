# license_server.py
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI(title="ALS License & Webhook Server")

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "change-me-in-prod").encode("utf-8")

# In-memory stores for rapid prototyping (swap with PostgreSQL/SQLite tables above)
PROCESSED_EVENTS: set[str] = set()
LICENSES_BY_APP: dict[str, dict] = {}
ACTIVATIONS_BY_APP: dict[str, dict[str, dict]] = {}
ALS_LOGS: list[dict] = []


def write_als_log(area_id: str, app_id: str, instance_id: str, category: str, event_code: str, status: str, details: dict):
    ALS_LOGS.append({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "area_id": area_id,
        "app_id": app_id,
        "instance_id": instance_id,
        "category": category,
        "event_code": event_code,
        "status": status,
        "details": details,
    })


def verify_signature(raw_body: bytes, signature_header: str | None):
    if not signature_header:
        raise HTTPException(status_code=401, detail="Missing X-Webhook-Signature")
    expected = hmac.new(WEBHOOK_SECRET, raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")


@app.post("/api/v1/webhooks/payment")
async def payment_webhook(request: Request, x_webhook_signature: str | None = Header(default=None)):
    raw_body = await request.body()
    verify_signature(raw_body, x_webhook_signature)
    payload = json.loads(raw_body.decode("utf-8"))

    event_id = payload["event_id"]
    if event_id in PROCESSED_EVENTS:
        return {"status": "duplicate_ignored", "event_id": event_id}

    event_type = payload["event_type"]
    app_id = payload["app_id"]
    area_id = payload.get("area_id", "AREA-DEFAULT")
    customer_id = payload["customer_id"]

    if event_type in ("payment.success", "subscription.renewed"):
        now = datetime.now(timezone.utc)
        days = payload.get("duration_days", 30)
        expires_at = None if payload.get("plan_type") == "perpetual" else (now + timedelta(days=days)).isoformat()

        existing = LICENSES_BY_APP.get(app_id)
        license_id = existing["license_id"] if existing else f"lic_{secrets.token_hex(8)}"

        LICENSES_BY_APP[app_id] = {
            "license_id": license_id,
            "app_id": app_id,
            "customer_id": customer_id,
            "area_id": area_id,
            "status": "active",
            "plan_type": payload.get("plan_type", "subscription"),
            "max_instances": payload.get("max_instances", 2),
            "expires_at": expires_at,
        }
        write_als_log(area_id, app_id, "payment-webhook", "PAYMENT", "PAYMENT_SUCCESS", "OK", {"event_id": event_id})

    elif event_type in ("subscription.canceled", "payment.refunded"):
        if app_id in LICENSES_BY_APP:
            LICENSES_BY_APP[app_id]["status"] = "revoked"
        write_als_log(area_id, app_id, "payment-webhook", "PAYMENT", event_type.upper(), "WARN", {"event_id": event_id})

    PROCESSED_EVENTS.add(event_id)
    return {"status": "processed", "event_id": event_id, "license": LICENSES_BY_APP.get(app_id)}


@app.post("/api/v1/licenses/install")
async def zero_touch_install(payload: dict):
    app_id = payload["app_id"]
    fingerprint = payload["machine_fingerprint"]
    area_id = payload.get("area_id", "AREA-DEFAULT")
    instance_role = payload.get("instance_role", "Instance-A")

    lic = LICENSES_BY_APP.get(app_id)
    if not lic or lic["status"] != "active":
        write_als_log(area_id, app_id, instance_role, "INSTALL", "INSTALL_DENIED", "DENIED", {"reason": "no_active_license"})
        raise HTTPException(status_code=402, detail="No active license entitlement for app_id")

    app_activations = ACTIVATIONS_BY_APP.setdefault(app_id, {})
    if fingerprint not in app_activations and len(app_activations) >= lic["max_instances"]:
        write_als_log(area_id, app_id, instance_role, "INSTALL", "SEAT_LIMIT_REACHED", "DENIED", {"max": lic["max_instances"]})
        raise HTTPException(status_code=409, detail="Maximum licensed instances reached")

    app_activations[fingerprint] = {
        "instance_role": instance_role,
        "platform": payload.get("platform", "unknown"),
        "activated_at": datetime.now(timezone.utc).isoformat(),
    }

    # Replace HMAC token with Ed25519 asymmetric JWT so binaries verify offline with embedded public key
    token_body = json.dumps({"license_id": lic["license_id"], "app_id": app_id, "fp": fingerprint, "exp": lic["expires_at"]})
    sig = hmac.new(WEBHOOK_SECRET, token_body.encode("utf-8"), hashlib.sha256).hexdigest()
    signed_token = f"{token_body}.{sig}"

    write_als_log(area_id, app_id, instance_role, "INSTALL", "AUTO_ISSUED", "OK", {"fingerprint": fingerprint})
    return {
        "license_id": lic["license_id"],
        "app_id": app_id,
        "area_id": area_id,
        "signed_license_token": signed_token,
        "expires_at": lic["expires_at"],
    }


@app.get("/api/v1/als/logs")
async def get_als_logs(area_id: str | None = None, app_id: str | None = None):
    results = ALS_LOGS
    if area_id:
        results = [r for r in results if r["area_id"] == area_id]
    if app_id:
        results = [r for r in results if r["app_id"] == app_id]
    return {"count": len(results), "logs": results}
