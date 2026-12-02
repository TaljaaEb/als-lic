# Eben Taljaard - utility_receiver.py with ALS Area Logging & safe HTML rendering
import asyncio
import html
import io
import os
import socket
import ssl
import threading

from als_logger import emit_als_log

RECEIVER_HOST = os.getenv("RECEIVER_HOST", "0.0.0.0")
RECEIVER_PORT = int(os.getenv("RECEIVER_PORT", "8888"))
CERT = os.getenv("RECEIVER_CERT", "/home/user/Desktop/host/certs/cert.pem")
KEY = os.getenv("RECEIVER_KEY", "/home/user/Desktop/host/certs/key.pem")
CERT_PASSWORD = os.getenv("RECEIVER_CERT_PASSWORD") or None
APP_ID = os.getenv("ALS_APP_ID", "als-worker-prod-01")
AREA_ID = os.getenv("ALS_AREA_ID", "ZA-GP-PTA-01")

left_buffer = io.StringIO()
right_buffer = io.StringIO()

client_counter = 0
buffer_lock = threading.Lock()

SEARCH_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Dual-Sided Search List</title>
  <style>
    body { font-family: Arial, sans-serif; background: white; color: black; padding: 20px; }
    .container { display: flex; gap: 20px; }
    .left, .right { border: 1px solid #ccc; padding: 15px; width: 50%; min-height: 200px; border-radius: 6px; background: #f9f9f9; }
    h2 { margin-top: 0; }
    input[type="text"] { width: 100%; padding: 8px; margin-bottom: 15px; box-sizing: border-box; font-size: 14px; }
    .item { padding: 6px 0; border-bottom: 1px solid #eee; font-family: Consolas, monospace; }
  </style>
</head>
<body>
  <h1>Dual-Sided Dynamic Search</h1>
  <p><small>Area: <strong>__AREA_ID__</strong> | App: <strong>__APP_ID__</strong></small></p>
  <input type="text" id="search" placeholder="Search items..." onkeyup="filterList()">
  <div class="container">
    <div class="left" id="leftList">
      <h2>Instance A Ingress</h2>
      <!--LEFT_ITEMS_PLACEHOLDER-->
    </div>
    <div class="right" id="rightList">
      <h2>Instance B Ingress</h2>
      <!--RIGHT_ITEMS_PLACEHOLDER-->
    </div>
  </div>
  <script>
    function filterList() {
      const input = document.getElementById('search').value.toLowerCase();
      const leftItems = document.querySelectorAll('#leftList .item');
      const rightItems = document.querySelectorAll('#rightList .item');
      [...leftItems, ...rightItems].forEach(item => {
        const text = item.textContent.toLowerCase();
        item.style.display = text.includes(input) ? '' : 'none';
      });
    }
  </script>
</body>
</html>
"""


def get_rendered_html() -> str:
    """Generates the final HTML page in memory using io.StringIO buffers."""
    with buffer_lock:
        left_lines = [line.strip() for line in left_buffer.getvalue().splitlines() if line.strip()]
        right_lines = [line.strip() for line in right_buffer.getvalue().splitlines() if line.strip()]

    left_html = "".join(
        f'<div class="item">{html.escape(line)}</div>' for line in left_lines
    )
    right_html = "".join(
        f'<div class="item">{html.escape(line)}</div>' for line in right_lines
    )

    if not left_html:
        left_html = '<div class="item" style="color: #888;">Waiting for Instance A stream...</div>'
    if not right_html:
        right_html = '<div class="item" style="color: #888;">Waiting for Instance B stream...</div>'

    return (
        SEARCH_HTML_TEMPLATE
        .replace("__AREA_ID__", html.escape(AREA_ID))
        .replace("__APP_ID__", html.escape(APP_ID))
        .replace("<!--LEFT_ITEMS_PLACEHOLDER-->", left_html)
        .replace("<!--RIGHT_ITEMS_PLACEHOLDER-->", right_html)
    )


def _record_line(target_buffer: io.StringIO, pane_label: str, line: str) -> None:
    with buffer_lock:
        target_buffer.write(line + "\n")
    emit_als_log(
        pane_label,
        "STREAM",
        "INGRESS_LINE",
        "OK",
        {"line": line},
        area_id=AREA_ID,
        app_id=APP_ID,
    )


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    global client_counter
    peer = writer.get_extra_info("peername")
    try:
        data = await asyncio.wait_for(reader.read(4096), timeout=3.0)
        if not data:
            writer.close()
            await writer.wait_closed()
            return

        # Handle HTTP GET requests to serve the web interface
        if data.startswith(b"GET "):
            first_line = data.split(b"\n")[0].decode("utf-8", errors="ignore")
            parts = first_line.split(" ")
            path = parts[1] if len(parts) > 1 else "/"

            if "/favicon.ico" in path:
                response = b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            else:
                html_content = get_rendered_html()
                body = html_content.encode("utf-8")
                response = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: text/html; charset=utf-8\r\n"
                    b"Connection: close\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("utf-8")
                    + body
                )

            writer.write(response)
            await writer.drain()
            writer.close()
            await writer.wait_closed()
            return

        # Handle incoming worker stream line-by-line across Instance A and Instance B panes
        with buffer_lock:
            client_counter += 1
            client_id = 1 if client_counter % 2 != 0 else 2
            target_buffer = left_buffer if client_id == 1 else right_buffer
        pane_label = "Instance-A" if client_id == 1 else "Instance-B"

        for line_bytes in data.split(b"\n"):
            line = line_bytes.decode("utf-8", errors="ignore").strip()
            if line:
                _record_line(target_buffer, pane_label, line)

        while True:
            chunk = await reader.readline()
            if not chunk:
                break
            line = chunk.decode("utf-8", errors="ignore").strip()
            if line:
                _record_line(target_buffer, pane_label, line)

    except asyncio.TimeoutError:
        pass
    except Exception as exc:
        print(f"[Utility Receiver] Connection Error from {peer}: {exc}")
        emit_als_log(
            "utility-receiver",
            "STREAM",
            "INGRESS_ERROR",
            "WARN",
            {"peer": str(peer), "error": str(exc)},
            area_id=AREA_ID,
            app_id=APP_ID,
        )
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except (ConnectionResetError, OSError):
            pass


def _build_ssl_context() -> ssl.SSLContext | None:
    if not (CERT and KEY and os.path.exists(CERT) and os.path.exists(KEY)):
        return None
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=CERT, keyfile=KEY, password=CERT_PASSWORD)
    return ctx


async def main_server() -> None:
    ssl_context = _build_ssl_context()
    server = await asyncio.start_server(
        handle_client, RECEIVER_HOST, RECEIVER_PORT, ssl=ssl_context
    )
    scheme = "https" if ssl_context else "http"
    print(f"Embedded Async Ingress Server running. Access UI at: {scheme}://127.0.0.1:{RECEIVER_PORT}")
    emit_als_log(
        "utility-receiver",
        "STREAM",
        "INGRESS_SERVER_STARTED",
        "OK",
        {"host": RECEIVER_HOST, "port": RECEIVER_PORT, "tls": bool(ssl_context)},
        area_id=AREA_ID,
        app_id=APP_ID,
    )

    async with server:
        await server.serve_forever()


def run_server_thread() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(main_server())


if __name__ == "__main__":
    run_server_thread()
