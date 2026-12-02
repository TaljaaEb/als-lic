# Eben Taljaard - instance_worker.py with env config & ALS Area Logging
import asyncio
import os
import ssl

from als_logger import emit_als_log

CERT = os.getenv("WORKER_CERT", "/home/user/Desktop/host/certs/cert.pem")
KEY = os.getenv("WORKER_KEY", "/home/user/Desktop/host/certs/key.pem")
CA_BUNDLE = os.getenv("ALS_CA_BUNDLE", "")
VERIFY_TLS = os.getenv("ALS_VERIFY_TLS", "false").lower() == "true"

RECEIVER_HOST = os.getenv("RECEIVER_HOST", "127.0.0.1")
RECEIVER_PORT = int(os.getenv("RECEIVER_PORT", "8888"))
WEBHOOK_PORT = int(os.getenv("WEBHOOK_PORT", "5555"))

try:
    import servicemanager
except ModuleNotFoundError:
    class MockServiceManager:
        def LogMsg(self, *args, **kwargs):
            pass

        def LogInfoMsg(self, *args, **kwargs):
            pass

        def LogErrorMsg(self, *args, **kwargs):
            pass

        def LogWarningMsg(self, *args, **kwargs):
            pass

    servicemanager = MockServiceManager()


def _build_server_ssl_context() -> ssl.SSLContext | None:
    if not (CERT and KEY and os.path.exists(CERT) and os.path.exists(KEY)):
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=CERT, keyfile=KEY)
    return ctx


def _build_client_ssl_context() -> ssl.SSLContext:
    if VERIFY_TLS:
        ctx = ssl.create_default_context(cafile=CA_BUNDLE or None)
    else:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def run_worker(itemlines=None):
    pass


async def stream_to_receiver(instance_name: str, itemlines: str | None) -> None:
    print(f"[{instance_name}] Webhook triggered! Connecting to receiver on {RECEIVER_HOST}:{RECEIVER_PORT}...")
    client_ctx = _build_client_ssl_context()
    sent_count = 0
    try:
        reader, writer = await asyncio.open_connection(
            RECEIVER_HOST, RECEIVER_PORT, ssl=client_ctx, server_hostname=RECEIVER_HOST
        )
        if itemlines:
            for item in itemlines.strip().splitlines():
                clean_item = item.strip()
                if not clean_item:
                    continue
                payload = f"[{instance_name}] -> {clean_item}\n"
                writer.write(payload.encode("utf-8"))
                await writer.drain()
                sent_count += 1
                await asyncio.sleep(0.5)
        writer.close()
        await writer.wait_closed()
        print(f"[{instance_name}] Secure stream completed ({sent_count} lines).")
        emit_als_log(
            instance_name,
            "STREAM",
            "WORKER_STREAM_COMPLETE",
            "OK",
            {"receiver": f"{RECEIVER_HOST}:{RECEIVER_PORT}", "lines_sent": sent_count},
        )
    except Exception as exc:
        print(f"[{instance_name}] Connection error: {exc}")
        emit_als_log(
            instance_name,
            "STREAM",
            "WORKER_STREAM_ERROR",
            "WARN",
            {"receiver": f"{RECEIVER_HOST}:{RECEIVER_PORT}", "error": str(exc)},
        )


async def handle_webhook(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    instance_name: str,
    itemlines: str | None,
) -> None:
    peer = writer.get_extra_info("peername")
    try:
        await asyncio.wait_for(reader.readline(), timeout=3.0)
    except Exception:
        pass

    response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"
    writer.write(response)
    await writer.drain()
    writer.close()
    await writer.wait_closed()

    emit_als_log(
        instance_name,
        "TRIGGER",
        "WORKER_WEBHOOK_OK",
        "OK",
        {"peer": str(peer), "port": WEBHOOK_PORT},
    )
    asyncio.create_task(stream_to_receiver(instance_name, itemlines))


async def process_worker_task(nm: str, ip: str, itemlines: str | None) -> None:
    server_ctx = _build_server_ssl_context()
    server = await asyncio.start_server(
        lambda r, w: handle_webhook(r, w, nm, itemlines),
        ip,
        WEBHOOK_PORT,
        ssl=server_ctx,
    )
    msg = f"[{nm}] Webhook server listening on {ip}:{WEBHOOK_PORT}"
    if nm == "Instance-A":
        print(f"[✓] {msg}")
    elif nm == "Instance-B":
        servicemanager.LogInfoMsg(msg)
    emit_als_log(nm, "STREAM", "WORKER_LISTENING", "OK", {"ip": ip, "port": WEBHOOK_PORT})

    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    run_worker()
