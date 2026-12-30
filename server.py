#!/usr/bin/env python3
"""
The Locked Room - two-player escape room over HTTP
==================================================
Starts two servers:
  - the player server on 0.0.0.0:8000 - the game itself, reachable from the
    client machines (pages, signup/login, game actions)
  - the admin dashboard on 127.0.0.1:8001 - only reachable from this machine
    (request log, live tshark packet capture, game controls)

Run:
    python server.py
Then open:
    http://localhost:8000/   (players)
    http://localhost:8001/   (admin)

No third-party packages required (standard library only). The packet view
of the dashboard needs Wireshark installed (it uses tshark).

Modules:
    game.py     game rules, state, sessions, user database
    web.py      HTTP plumbing shared by both servers
    monitor.py  request log + simulated faults
    capture.py  tshark wrapper (live packets, ARP watch)
    admin.py    admin dashboard endpoints
"""

import os
import re
import secrets
import socket
import threading
import time
from collections import deque
from http.server import ThreadingHTTPServer

import admin
import capture
import game
import monitor
from web import BaseHandler, HttpError

HOST = "0.0.0.0"
PORT = 8000
ADMIN_HOST = "127.0.0.1"  # admin dashboard is only reachable from the server machine
ADMIN_PORT = 8001

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,24}$")

# still served during maintenance, so the 503 page has its stylesheet
ALWAYS_AVAILABLE = {"/style.css", "/favicon.ico"}


class EscapeRoomHandler(BaseHandler):
    server_version = "LockedRoom/1.2"

    PAGES = {
        "/login.html": "login.html",
        "/signup.html": "signup.html",
        "/game.html": "game.html",
        "/style.css": "style.css",
        "/script.js": "script.js",
    }

    API_ROUTES = {
        "/api/seats": {"GET": "_api_seats"},
        "/api/state": {"GET": "_api_state"},
        "/api/me": {"GET": "_api_me"},
        "/api/signup": {"POST": "_api_signup"},
        "/api/login": {"POST": "_api_login"},
        "/api/logout": {"POST": "_api_logout"},
        "/api/action": {"POST": "_api_action"},
        "/api/reset": {"POST": "_api_reset"},
    }

    def before_route(self, path):
        if monitor.FAULTS["maintenance"] and path not in ALWAYS_AVAILABLE:
            raise HttpError(503, "The game master has paused the server.", {"Retry-After": "30"})

    def after_request(self, method):
        monitor.record_request(
            time=time.time(),
            ip=self.client_address[0],
            port=self.client_address[1],
            method=method,
            path=self.path,
            status=self.status,
            ms=round((time.perf_counter() - self.started) * 1000, 1),
            bytes=self.response_bytes,
            user=self.log_user,
        )

    def serve_page(self, method, path):
        if method == "GET" and path == "/":
            self._redirect("/game.html" if self._session() else "/login.html")
            return
        if method == "GET" and path == "/game.html" and not self._session():
            self._redirect("/login.html")
            return
        super().serve_page(method, path)

    def log_message(self, fmt, *args):
        # quieter console output
        print("[server]", fmt % args)

    # -- sessions -----------------------------------------------------------
    def _session(self):
        """The caller's session (marking them as still present), or None."""
        token = self._get_cookie("session_id")
        with game.game_lock:
            session = game.SESSIONS.get(token) if token else None
            if session:
                session["last_seen"] = time.time()
                self.log_user = session["username"]
        return session

    def _require_session(self):
        session = self._session()
        if not session:
            raise HttpError(401, "You're not signed in.")
        return session

    # -- API endpoints ----------------------------------------------------
    def _api_seats(self):
        with game.game_lock:
            holders = {t: game.seat_holder(t) for t in game.TEAMS}
        self._send_json(200, {t: {"taken": u is not None, "username": u} for t, u in holders.items()})

    def _api_state(self):
        session = self._require_session()
        with game.game_lock:
            game.maybe_start_game()
            state = game.state_for(session)
        self._send_json(200, state)

    def _api_me(self):
        session = self._require_session()
        self._send_json(200, {"username": session["username"], "team": session["team"]})

    def _api_signup(self):
        data = self._read_json_body()
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        self.log_user = username or None

        if not username or not password:
            raise HttpError(400, "Username and password are required.")
        if not USERNAME_RE.match(username):
            raise HttpError(400, "Usernames are 2 to 24 letters, digits, dots, dashes or underscores.")
        if len(password) < 4:
            raise HttpError(400, "Password must be at least 4 characters.")

        with game.users_lock:
            users = game.load_users()
            if username in users:
                raise HttpError(409, "That username is taken.")
            salt_hex, hash_hex = game.hash_password(password)
            users[username] = {"salt": salt_hex, "hash": hash_hex}
            game.save_users(users)

        self._send_json(201, {"message": "Account created. You can sign in now."})

    def _api_login(self):
        data = self._read_json_body()
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        team = str(data.get("team") or "").strip().upper()
        self.log_user = username or None

        if not username or not password:
            raise HttpError(400, "Username and password are required.")
        if team not in game.TEAMS:
            raise HttpError(400, "Pick a seat: Team A or Team B.")

        with game.users_lock:
            users = game.load_users()
        record = users.get(username)
        if not record or not game.verify_password(password, record["salt"], record["hash"]):
            raise HttpError(401, "Wrong username or password.")

        now = time.time()
        with game.game_lock:
            holder = game.seat_holder(team)
            if holder and holder != username:
                raise HttpError(409, f"Team {team} is already taken by {holder}.")
            # one session per user; also drop sessions nobody has used in hours
            for tok in [
                t for t, s in game.SESSIONS.items()
                if s["username"] == username or now - s["last_seen"] > game.SESSION_MAX_IDLE_SECONDS
            ]:
                del game.SESSIONS[tok]
            token = secrets.token_hex(16)
            game.SESSIONS[token] = {
                "username": username,
                "team": team,
                "last_seen": now,
                "recent_actions": deque(),
            }

        cookie = f"session_id={token}; Path=/; HttpOnly; SameSite=Lax"
        self._send_json(200, {"message": "Signed in.", "team": team}, {"Set-Cookie": cookie})

    def _api_logout(self):
        token = self._get_cookie("session_id")
        with game.game_lock:
            session = game.SESSIONS.pop(token, None)
        if session:
            self.log_user = session["username"]
        self._send_json(200, {"message": "Signed out."}, {"Set-Cookie": "session_id=; Path=/; Max-Age=0"})

    def _api_action(self):
        session = self._require_session()
        data = self._read_json_body()
        command = str(data.get("command") or "").strip().upper()
        args = data.get("args") or []
        if not isinstance(args, list):
            raise HttpError(400, "args must be a list.")
        args = [str(a) for a in args]
        if command not in game.ACTION_HANDLERS:
            raise HttpError(400, f"Unknown command '{command}'.")
        if monitor.take_fault("fail_next_action"):
            raise RuntimeError("Fault injected from the admin dashboard.")

        with game.game_lock:
            status, result, message, headers = game.run_action(session, command, args)
            game.add_log(message, session, command, args, status, result)
            state = game.state_for(session)

        self._send_json(status, {"result": result, "message": message, "state": state}, headers)

    def _api_reset(self):
        session = self._require_session()
        with game.game_lock:
            if not game.game_over():
                raise HttpError(409, "The game is still running.")
            game.new_game(session["username"])
            state = game.state_for(session)
        self._send_json(200, {"message": "New game started.", "state": state})


def lan_address():
    """Best guess at this machine's LAN IP, for the startup message."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is actually sent
            return s.getsockname()[0]
    except OSError:
        return None


def main():
    os.makedirs(os.path.dirname(game.DB_PATH), exist_ok=True)
    if not os.path.exists(game.DB_PATH):
        game.save_users({})

    ip = lan_address()
    player_url = f"http://{ip or 'localhost'}:{PORT}/"
    admin.configure(capture.Capture(PORT), player_url)

    player_server = ThreadingHTTPServer((HOST, PORT), EscapeRoomHandler)
    admin_server = ThreadingHTTPServer((ADMIN_HOST, ADMIN_PORT), admin.AdminHandler)
    threading.Thread(target=admin_server.serve_forever, daemon=True).start()

    print(f"Players:  {player_url}")
    print(f"Admin:    http://localhost:{ADMIN_PORT}/  (this machine only)")
    try:
        player_server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        admin.shutdown()
        admin_server.shutdown()


if __name__ == "__main__":
    main()
