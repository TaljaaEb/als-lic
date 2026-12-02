# Eben Taljaard - Corrected proc.py with Zero-Touch Licensing & ALS Area Logging
import asyncio
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.request

from als_logger import emit_als_log
from instance_worker import process_worker_task
from license_bootstrap import ensure_licensed
from stub import get_ip, get_username, hashing

AUTH_HOST = os.getenv("AUTH_HOST", "140.238.69.146")
AUTH_PORT = int(os.getenv("AUTH_PORT", "8443"))
FLASK_HOST = os.getenv("FLASK_HOST", "139.162.172.241")
FLASK_PORT = int(os.getenv("FLASK_PORT", "443"))
WEBHOOK_PORT = int(os.getenv("WEBHOOK_PORT", "5555"))
RECEIVER_HOST = os.getenv("RECEIVER_HOST", "139.162.172.241")
RECEIVER_PORT = int(os.getenv("RECEIVER_PORT", "8888"))

CERT = os.getenv("ALS_CLIENT_CERT", "/home/user/Desktop/host/certs/cert.pem")
KEY = os.getenv("ALS_CLIENT_KEY", "/home/user/Desktop/host/certs/key.pem")
CA_BUNDLE = os.getenv("ALS_CA_BUNDLE", "")
VERIFY_TLS = os.getenv("ALS_VERIFY_TLS", "false").lower() == "true"

INSTANCE_ROLE = os.getenv("ALS_INSTANCE_ROLE", "Instance-A")


def _build_http_ssl_context() -> ssl.SSLContext:
    if VERIFY_TLS:
        ctx = ssl.create_default_context(cafile=CA_BUNDLE or None)
    else:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    ctx.options |= ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1
    if CERT and KEY and os.path.exists(CERT) and os.path.exists(KEY):
        ctx.load_cert_chain(certfile=CERT, keyfile=KEY)
    return ctx


_http_ssl_context = _build_http_ssl_context()
_flask_opener = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=_http_ssl_context)
)


def _http_get_text(url: str, timeout: int = 10) -> str:
    with _flask_opener.open(url, timeout=timeout) as response:
        return response.read().decode("utf-8")


def background_worker_task(ip: str, itemlines: str) -> None:
    """Waits for webhook trigger on port 5555, streams itemlines to receiver on port 8888, and runs worker task."""
    print(f"[*] Stalling in memory, waiting for incoming webhook connection on port {WEBHOOK_PORT}...")

    webhook_ip = get_ip()
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind((webhook_ip, WEBHOOK_PORT))
    server_sock.listen(1)

    try:
        conn, addr = server_sock.accept()
        print(f"[✓] Webhook triggered from {addr}!")
        try:
            conn.settimeout(2.0)
            conn.recv(1024)
        except socket.timeout:
            pass

        http_response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"
        conn.sendall(http_response)
        conn.close()
        emit_als_log(
            INSTANCE_ROLE,
            "TRIGGER",
            "WEBHOOK_RECEIVED",
            "OK",
            {"peer": str(addr), "port": WEBHOOK_PORT},
        )
    except Exception as exc:
        print(f"[-] Error handling webhook: {exc}")
        emit_als_log(
            INSTANCE_ROLE,
            "TRIGGER",
            "WEBHOOK_ERROR",
            "WARN",
            {"error": str(exc)},
        )
    finally:
        server_sock.close()

    print(f"[*] Connecting to Receiver on {RECEIVER_HOST}:{RECEIVER_PORT}...")
    stream_ctx = ssl.create_default_context()
    if not VERIFY_TLS:
        stream_ctx.check_hostname = False
        stream_ctx.verify_mode = ssl.CERT_NONE
    elif CA_BUNDLE:
        stream_ctx.load_verify_locations(cafile=CA_BUNDLE)

    try:
        with socket.create_connection((RECEIVER_HOST, RECEIVER_PORT), timeout=5) as raw_sock:
            with stream_ctx.wrap_socket(raw_sock, server_hostname=RECEIVER_HOST) as stream_conn:
                sent_lines = 0
                if itemlines:
                    for line in itemlines.strip().splitlines():
                        clean_line = line.strip()
                        if not clean_line:
                            continue
                        payload = f"[{INSTANCE_ROLE}] -> {clean_line}\n".encode("utf-8")
                        stream_conn.sendall(payload)
                        sent_lines += 1
                        time.sleep(0.5)
        print("[✓] Stream completed successfully to receiver.")
        emit_als_log(
            INSTANCE_ROLE,
            "STREAM",
            "STREAM_DISPATCHED",
            "OK",
            {"receiver": f"{RECEIVER_HOST}:{RECEIVER_PORT}", "lines_sent": sent_lines},
        )
    except Exception as exc:
        print(f"[-] Error streaming to receiver: {exc}")
        emit_als_log(
            INSTANCE_ROLE,
            "STREAM",
            "STREAM_FAILED",
            "WARN",
            {"receiver": f"{RECEIVER_HOST}:{RECEIVER_PORT}", "error": str(exc)},
        )

    try:
        asyncio.run(process_worker_task(INSTANCE_ROLE, ip, itemlines))
    except Exception as exc:
        print(f"[-] Error in process_worker_task: {exc}")


def run_processing_flow(md4_hash: str) -> str:
    itemlines = fetch_itemlines(md4_hash)
    ip = get_ip()

    worker_thread = threading.Thread(
        target=background_worker_task,
        args=(ip, itemlines),
        daemon=True,
    )
    worker_thread.start()
    return itemlines


def wait_for_trigger() -> None:
    url = f"https://{FLASK_HOST}:{FLASK_PORT}/check-trigger"
    print("[*] Waiting for execution trigger from web interface...")

    while True:
        try:
            raw = _http_get_text(url, timeout=10)
            data = json.loads(raw)
            if data.get("triggered"):
                print("[✓] Trigger detected!")
                emit_als_log(INSTANCE_ROLE, "TRIGGER", "EXEC_TRIGGERED", "OK", {"url": url})
                return
        except Exception:
            pass
        time.sleep(3)


def get_md4_from_flask() -> str:
    url = f"https://{FLASK_HOST}:{FLASK_PORT}/get-hash"
    print(f"[*] Requesting MD4 hash from {url}...")
    md4_hash = _http_get_text(url, timeout=10).strip()
    print(f"[+] Received MD4 Hash: {md4_hash}")
    return md4_hash


def fetch_itemlines(md4_hash: str) -> str:
    url = f"https://{FLASK_HOST}:{FLASK_PORT}/itemlines/{md4_hash}"
    print(f"[*] Hitting dynamic endpoint: {url}")
    content = _http_get_text(url, timeout=10)
    print("\n[+] --- RECEIVED ITEMLINES ---")
    print(content)
    print("[+] ---------------------------\n")
    line_count = len([ln for ln in content.splitlines() if ln.strip()])
    emit_als_log(INSTANCE_ROLE, "STREAM", "ITEMLINES_FETCHED", "OK", {"lines": line_count})
    return content


def main() -> None:
    # 1. Zero-touch license check & automatic installation registration per app-id
    lic = ensure_licensed()
    print(f"[✓] Active license {lic['license_id']} for app_id={lic['app_id']} (area={lic['area_id']})")

    ip = get_ip()
    user = get_username()
    payload_hash = hashing(ip + user)

    auth_ctx = ssl.create_default_context()
    if not VERIFY_TLS:
        auth_ctx.check_hostname = False
        auth_ctx.verify_mode = ssl.CERT_NONE
    elif CA_BUNDLE:
        auth_ctx.load_verify_locations(cafile=CA_BUNDLE)
    auth_ctx.options |= ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1
    if CERT and KEY and os.path.exists(CERT) and os.path.exists(KEY):
        auth_ctx.load_cert_chain(certfile=CERT, keyfile=KEY)

    print(f"[*] Connecting to auth server at {AUTH_HOST}:{AUTH_PORT}...")
    try:
        with socket.create_connection((AUTH_HOST, AUTH_PORT), timeout=10) as raw_sock:
            with auth_ctx.wrap_socket(raw_sock, server_hostname=AUTH_HOST) as tls_sock:
                tls_sock.sendall(payload_hash.encode("utf-8"))
                print("[*] Registration hash sent. Waiting for CTRU...")

                response = tls_sock.recv(1024).decode("utf-8")
                print(f"[+] Auth Response: {response}")

                if "CTRU" in response:
                    print("[✓] CTRU confirmed by auth.py!")
                    emit_als_log(
                        INSTANCE_ROLE,
                        "AUTH",
                        "CTRU_CONFIRMED",
                        "OK",
                        {"auth_host": f"{AUTH_HOST}:{AUTH_PORT}", "user": user},
                    )

                    wait_for_trigger()
                    md4_hash = get_md4_from_flask()
                    run_processing_flow(md4_hash)

                    while True:
                        time.sleep(1)

    except Exception as exc:
        print(f"[-] Error: {exc}")
        emit_als_log(
            INSTANCE_ROLE,
            "AUTH",
            "PROC_ERROR",
            "WARN",
            {"error": str(exc)},
        )


if __name__ == "__main__":
    if "--bootstrap-only" in sys.argv[1:]:
        ensure_licensed()
        sys.exit(0)
    main()
#```[cite: 5, 6]
#
#If you want `auth.py`, `user.py`, or `instance_worker.py` updated to match this exact environment-variable and `als_logger` style next, just name the file.
