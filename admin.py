"""
Admin dashboard ("control room"), served on 127.0.0.1:8001.

It runs on its own port so that (a) it can only be opened from the server
machine, and (b) its own polling traffic never shows up in the packet
capture, which only watches the player port.

Endpoints:
    GET   /api/overview        game state incl. answers, seats, status tallies, faults
    GET   /api/requests        latest player-server requests
    QUERY /api/requests        same, filtered by a JSON body (HTTP QUERY method)
    POST  /api/game/reset      start a new game at any time
    POST  /api/game/kick       {"team": "A"} frees a seat
    POST  /api/faults          {"maintenance": bool, "fail_next_action": bool}
    GET   /api/capture         tshark status, interfaces, ARP table, alerts
    POST  /api/capture/start   {"interface": "..."}
    POST  /api/capture/stop
    GET   /api/packets?since=N packets captured after id N
"""

import time
from urllib.parse import parse_qs, urlparse

import game
import monitor
from web import BaseHandler, HttpError

CAPTURE = None     # capture.Capture, set by configure()
PLAYER_URL = None


def configure(capture_instance, player_url):
    global CAPTURE, PLAYER_URL
    CAPTURE = capture_instance
    PLAYER_URL = player_url


def shutdown():
    if CAPTURE:
        CAPTURE.stop()


def overview():
    now = time.time()
    with game.game_lock:
        g = game.GAME
        game.refresh_panel()
        status = game.game_over() or ("running" if g["started_at"] else "waiting")
        seats = {}
        for team in game.TEAMS:
            holder = game.seat_holder(team)
            seats[team] = {"username": holder, "online": holder is not None}
        sessions = [
            {"username": s["username"], "team": s["team"], "idle": int(now - s["last_seen"])}
            for s in game.SESSIONS.values()
        ]
        data = {
            "status": status,
            "time_remaining": game.time_remaining(),
            "duration": g["duration"],
            "score": g["score"],
            "failures": g["failures"],
            "penalty_seconds": g["penalty_seconds"],
            "alarm_level": g["security_alarm_level"],
            "panel_locked_for": game.panel_locked_for(),
            "seats": seats,
            "sessions": sessions,
            "steps": [
                {"key": s, "title": game.STEP_TITLE[s], "status": game.step_status(s)}
                for s in game.STEP_ORDER
            ],
            "answers": {
                "puzzle": g["puzzle_text"],
                "puzzle_answer": g["puzzle_answer"],
                "key_location": g["key_location"],
                "correct_door": g["correct_door"],
                "security_sequence": g["security_sequence"],
                "fragments": g["fragments"],
                "submitted_fragments": g["submitted_fragments"],
            },
            "log": g["log"][-30:],
        }
    data["faults"] = dict(monitor.FAULTS)
    data["status_counts"] = monitor.status_counts()
    data["player_url"] = PLAYER_URL
    return data


class AdminHandler(BaseHandler):
    server_version = "LockedRoomAdmin/1.0"

    PAGES = {
        "/": "admin.html",
        "/style.css": "style.css",
        "/admin.js": "admin.js",
    }

    API_ROUTES = {
        "/api/overview": {"GET": "_api_overview"},
        "/api/requests": {"GET": "_api_requests", "QUERY": "_api_query_requests"},
        "/api/game/reset": {"POST": "_api_reset"},
        "/api/game/kick": {"POST": "_api_kick"},
        "/api/faults": {"POST": "_api_faults"},
        "/api/capture": {"GET": "_api_capture"},
        "/api/capture/start": {"POST": "_api_capture_start"},
        "/api/capture/stop": {"POST": "_api_capture_stop"},
        "/api/packets": {"GET": "_api_packets"},
    }

    def log_message(self, fmt, *args):
        pass  # the dashboard polls constantly; keep the console for player traffic

    def _query_params(self):
        return {k: v[-1] for k, v in parse_qs(urlparse(self.path).query).items()}

    # -- game -------------------------------------------------------------
    def _api_overview(self):
        self._send_json(200, overview())

    def _api_reset(self):
        with game.game_lock:
            game.new_game("The game master")
        self._send_json(200, {"message": "New game started."})

    def _api_kick(self):
        team = str(self._read_json_body().get("team") or "").upper()
        if team not in game.TEAMS:
            raise HttpError(400, "team must be A or B.")
        with game.game_lock:
            game.free_seat(team)
            game.add_log(f"The game master freed the Team {team} seat.")
        self._send_json(200, {"message": f"Team {team} seat is free."})

    def _api_faults(self):
        data = self._read_json_body()
        for name in monitor.FAULTS:
            if name in data:
                monitor.set_fault(name, data[name])
        self._send_json(200, {"faults": dict(monitor.FAULTS)})

    # -- request log --------------------------------------------------------
    def _api_requests(self):
        self._send_json(200, monitor.query_requests(self._query_params()))

    def _api_query_requests(self):
        # QUERY: like GET (safe, no side effects) but the filter goes in the body
        self._send_json(200, monitor.query_requests(self._read_json_body()))

    # -- packet capture -----------------------------------------------------
    def _api_capture(self):
        status = CAPTURE.status()
        status["interfaces"] = CAPTURE.interfaces()
        self._send_json(200, status)

    def _api_capture_start(self):
        interface = str(self._read_json_body().get("interface") or "")
        if not CAPTURE.tshark:
            raise HttpError(503, "tshark was not found. Install Wireshark, or set TSHARK_PATH.")
        if interface not in {i["id"] for i in CAPTURE.interfaces()}:
            raise HttpError(400, "Pick one of the listed interfaces.")
        CAPTURE.start(interface)
        self._send_json(200, CAPTURE.status())

    def _api_capture_stop(self):
        CAPTURE.stop()
        self._send_json(200, CAPTURE.status())

    def _api_packets(self):
        try:
            since = int(self._query_params().get("since", 0))
        except ValueError:
            raise HttpError(400, "since must be a number.")
        self._send_json(200, {"packets": CAPTURE.packets_since(since), "capture": CAPTURE.status()})
