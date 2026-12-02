# Eben Taljaard - user.py with environment config & ALS Area Logging
import hashlib
import os
from flask import Flask, flash, jsonify, make_response, redirect, render_template_string, request, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user

from als_logger import emit_als_log

CERT = os.getenv("PORTAL_CERT", "/home/user/Desktop/host/certs/cert.pem")
KEY = os.getenv("PORTAL_KEY", "/home/user/Desktop/host/certs/key.pem")
PORTAL_HOST = os.getenv("PORTAL_HOST", "0.0.0.0")
PORTAL_PORT = int(os.getenv("PORTAL_PORT", "443"))
ADMIN_USER = os.getenv("PORTAL_USER", "User")
ADMIN_PASS = os.getenv("PORTAL_PASSWORD", "Password")
APP_ID = os.getenv("ALS_APP_ID", "als-worker-prod-01")
AREA_ID = os.getenv("ALS_AREA_ID", "ZA-GP-PTA-01")

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "change-this-secret-key-in-env")

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

PROC_TRIGGERED = False
ACTIVE_SESSION_HASH = None

itemlines = [
    "101 18V Cordless Drill 2 89.99",
    "102 Painter Brick Wall 2 HRS",
    "103 6-inch Wood Clamp 4 12.50",
    "104 Hedge Triming Summer 3 HRS",
    "105 Carpenter's Hammer 1 19.99",
]


class User(UserMixin):
    def __init__(self, user_id: str):
        self.id = user_id


@login_manager.user_loader
def load_user(user_id: str):
    if user_id == ADMIN_USER:
        return User(ADMIN_USER)
    return None


LOGIN_TEMPLATE = """
<!doctype html>
<html>
  <head><title>Login</title></head>
  <body>
    <h2>Login Page</h2>
    {% with messages = get_flashed_messages() %}
      {% if messages %}
        <p style="color: red;">{{ messages[0] }}</p>
      {% endif %}
    {% endwith %}
    <form method="POST">
      Username: <input type="text" name="username"><br><br>
      Password: <input type="password" name="password"><br><br>
      <input type="submit" value="Log In">
    </form>
  </body>
</html>
"""

SUCCESS_TEMPLATE = """
<!doctype html>
<html>
  <head><title>Success</title></head>
  <body>
    <h2>Logged in successfully as {{ current_user.id }}!</h2>
    <p>App ID: <code>{{ app_id }}</code> | Area ID: <code>{{ area_id }}</code></p>
    <p><a href="{{ itemlines_url }}">View Dynamic Itemlines Endpoint</a></p>

    <hr>
    <h3>Trigger Background Processing</h3>
    {% if triggered %}
      <p style="color: green; font-weight: bold;">[✓] Processing trigger signal sent to workers!</p>
    {% else %}
      <form action="{{ url_for('trigger_proc') }}" method="POST">
        <button type="submit" style="padding: 10px 20px; font-size: 16px; background-color: #007bff; color: white; border: none; border-radius: 4px; cursor: pointer;">
          Trigger proc.py Execution
        </button>
      </form>
    {% endif %}

    <hr>
    <p><a href="{{ url_for('logout') }}">Log Out</a></p>
  </body>
</html>
"""


def get_session_hash() -> str | None:
    session_cookie = request.cookies.get("session")
    if not session_cookie:
        return None
    return hashlib.sha256(session_cookie.encode("utf-8")).hexdigest()


@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        if username == ADMIN_USER and password == ADMIN_PASS:
            user = User(ADMIN_USER)
            login_user(user)
            session_cookie = request.cookies.get("session")
            print("\n--- SUCCESSFUL LOGIN ---")
            print(f"Session Cookie Value: {session_cookie}\n")
            emit_als_log("portal-user", "AUTH", "PORTAL_LOGIN", "OK", {"user": username}, area_id=AREA_ID, app_id=APP_ID)
            return redirect(url_for("success"))

        emit_als_log("portal-user", "AUTH", "PORTAL_LOGIN_FAILED", "WARN", {"user": username}, area_id=AREA_ID, app_id=APP_ID)
        flash("Invalid username or password")

    return render_template_string(LOGIN_TEMPLATE)


@app.route("/success")
@login_required
def success():
    sess_hash = get_session_hash()
    itemlines_url = f"/itemlines/{sess_hash}" if sess_hash else "#"
    return make_response(
        render_template_string(
            SUCCESS_TEMPLATE,
            itemlines_url=itemlines_url,
            triggered=PROC_TRIGGERED,
            app_id=APP_ID,
            area_id=AREA_ID,
        )
    )


@app.route("/trigger-proc", methods=["POST"])
@login_required
def trigger_proc():
    global PROC_TRIGGERED, ACTIVE_SESSION_HASH
    PROC_TRIGGERED = True
    ACTIVE_SESSION_HASH = get_session_hash()
    print(f"\n[!] Webmaster triggered execution. Active Session Hash: {ACTIVE_SESSION_HASH}\n")
    emit_als_log(
        "portal-user",
        "TRIGGER",
        "PROC_TRIGGERED",
        "OK",
        {"session_hash_preview": (ACTIVE_SESSION_HASH or "")[:12]},
        area_id=AREA_ID,
        app_id=APP_ID,
    )
    return redirect(url_for("success"))


@app.route("/check-trigger", methods=["GET"])
def check_trigger():
    return jsonify({"triggered": PROC_TRIGGERED})


@app.route("/get-hash", methods=["GET"])
def get_hash():
    global ACTIVE_SESSION_HASH
    if not ACTIVE_SESSION_HASH:
        return "NO_ACTIVE_SESSION", 401, {"Content-Type": "text/plain"}
    return ACTIVE_SESSION_HASH, 200, {"Content-Type": "text/plain"}


@app.route("/itemlines/<session_hash>", methods=["GET"])
def get_itemlines(session_hash: str):
    global ACTIVE_SESSION_HASH
    current_hash = get_session_hash() or ACTIVE_SESSION_HASH

    if not current_hash or session_hash != current_hash:
        emit_als_log("portal-user", "STREAM", "ITEMLINES_UNAUTHORIZED", "DENIED", {}, area_id=AREA_ID, app_id=APP_ID)
        return "Unauthorized hash endpoint", 403

    emit_als_log("portal-user", "STREAM", "ITEMLINES_SERVED", "OK", {"count": len(itemlines)}, area_id=AREA_ID, app_id=APP_ID)
    response_body = "\n".join([f"<custom>{line}</custom>" for line in itemlines])
    return response_body, 200, {"Content-Type": "text/plain"}


@app.route("/logout")
@login_required
def logout():
    global PROC_TRIGGERED, ACTIVE_SESSION_HASH
    PROC_TRIGGERED = False
    ACTIVE_SESSION_HASH = None
    logout_user()
    return redirect(url_for("login"))


if __name__ == "__main__":
    ssl_arg = (CERT, KEY) if os.path.exists(CERT) and os.path.exists(KEY) else None
    app.run(host=PORTAL_HOST, port=PORTAL_PORT, debug=False, ssl_context=ssl_arg)
