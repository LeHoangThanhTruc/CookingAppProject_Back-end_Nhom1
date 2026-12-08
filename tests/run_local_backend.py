"""Local end-to-end harness; never import from the production application.

Runs the real API with a temporary database and an in-memory mail transport.
Fixture controls listen only on loopback and exist only for this process.
"""
import json
import asyncio
import os
import secrets
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
workspace = tempfile.TemporaryDirectory(prefix="cooking-live-auth-")
os.environ["DATABASE_PATH"] = str(Path(workspace.name) / "database.db")
os.environ["UPLOAD_DIR"] = str(Path(workspace.name) / "uploads")
os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(48)
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

import jwt
import uvicorn
from database import get_db
from features import auth
from main import app
from starlette.responses import JSONResponse

mailbox = {}
mail_lock = threading.Lock()
delay_next_schedule = threading.Event()
fault_lock = threading.Lock()
faults = []
fired_faults = set()


@app.middleware("http")
async def simulate_lost_schedule_response(request, call_next):
    fault = None
    with fault_lock:
        for candidate in faults:
            if candidate["path"] == request.url.path and candidate["method"] == request.method:
                fault = candidate
                faults.remove(candidate)
                fired_faults.add(candidate["id"])
                break
    if fault and fault.get("status"):
        response = JSONResponse({"detail": "Test-only temporary service failure"}, status_code=fault["status"])
    else:
        response = await call_next(request)
    if fault and fault.get("delay"):
        await asyncio.sleep(fault["delay"])
    if request.method == "POST" and request.url.path == "/api/schedules" and response.status_code == 201 and delay_next_schedule.is_set():
        delay_next_schedule.clear()
        # Test-only fault: the real handler has committed; the client times out.
        await asyncio.sleep(15)
    return response


def deliver_to_test_mailbox(email, otp, purpose="password_reset"):
    with mail_lock:
        previous = mailbox.get(email, {})
        mailbox[email] = {"otp": otp, "sent_count": previous.get("sent_count", 0) + 1}


auth._deliver_otp = deliver_to_test_mailbox


class FixtureControl(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200):
        encoded = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        parsed = urlparse(self.path)
        email = parse_qs(parsed.query).get("email", [""])[0]
        if parsed.path == "/fault-state":
            with fault_lock:
                return self.reply({"fired": sorted(fired_faults)})
        if parsed.path == "/mailbox":
            with mail_lock:
                self.reply(mailbox.get(email, {"sent_count": 0}))
        elif parsed.path == "/expired-access":
            connection = get_db()
            try:
                user = connection.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            finally:
                connection.close()
            if user is None:
                return self.reply({}, 404)
            expired = datetime.now(timezone.utc) - timedelta(minutes=1)
            token = jwt.encode({"sub": str(user["id"]), "exp": expired}, os.environ["JWT_SECRET_KEY"], algorithm="HS256")
            self.reply({"access_token": token})
        else:
            self.reply({}, 404)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/fault-next":
            with fault_lock:
                faults.append({"id": data["id"], "path": data["path"], "method": data.get("method", "GET"),
                               "delay": min(float(data.get("delay", 0)), 15), "status": data.get("status")})
            return self.reply({"ok": True})
        if self.path == "/delay-next-schedule-response":
            delay_next_schedule.set()
            return self.reply({"ok": True})
        if self.path == "/expire-reset":
            claims = jwt.decode(data["reset_token"], auth._reset_secret(), algorithms=["HS256"])
            claims["exp"] = datetime.now(timezone.utc) - timedelta(minutes=1)
            return self.reply({"reset_token": jwt.encode(claims, auth._reset_secret(), algorithm="HS256")})
        if self.path not in ("/expire-otp", "/allow-resend"):
            return self.reply({}, 404)
        connection = get_db()
        try:
            field = "expires_at" if self.path == "/expire-otp" else "created_at"
            past = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            connection.execute(f"UPDATE password_resets SET {field}=? WHERE user_id=(SELECT id FROM users WHERE email=?)",
                               (past, data["email"]))
            connection.commit()
        finally:
            connection.close()
        self.reply({"ok": True})


if __name__ == "__main__":
    control = ThreadingHTTPServer(("127.0.0.1", 18082), FixtureControl)
    threading.Thread(target=control.serve_forever, daemon=True).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=18081, access_log=False, log_level="warning")
    finally:
        control.shutdown()
        control.server_close()
        workspace.cleanup()
