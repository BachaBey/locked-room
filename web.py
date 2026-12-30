"""
HTTP plumbing shared by the player server (server.py) and the admin
dashboard (admin.py): routing, JSON/file/error-page responses, cookies.
"""

import html
import json
import os
import time
import traceback
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

FRONTEND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend")
ERROR_TEMPLATE_PATH = os.path.join(FRONTEND_DIR, "error.html")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}

# status -> (title, message) for the HTML error page
ERROR_PAGES = {
    400: ("That request didn't make sense", "The server couldn't read what your browser sent."),
    401: ("You're not signed in", "Sign in first, then try again."),
    403: ("This door stays shut", "You don't have access to this page."),
    404: ("Nothing behind this door", "The page you asked for doesn't exist. Check the address, or head back to the room."),
    405: ("That's not how this door opens", "This address only answers {allow} requests."),
    500: ("Something broke on our side", "The server hit an unexpected error. Try again in a moment."),
    503: ("The room is closed for a moment", "The game master has paused the server. Try again in about {retry} seconds."),
}


class HttpError(Exception):
    """Raised by request handlers to answer with an error status."""

    def __init__(self, status, message, headers=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}


class BaseHandler(BaseHTTPRequestHandler):
    # Subclasses fill these in.
    API_ROUTES = {}  # path -> {method: handler method name}
    PAGES = {}       # path -> file name in frontend/

    def _handle(self):
        self._dispatch(self.command)

    # QUERY is the new safe, body-carrying HTTP method (used by the admin dashboard)
    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_QUERY = _handle

    # -- routing ----------------------------------------------------------
    def _dispatch(self, method):
        self.started = time.perf_counter()
        self.status = None
        self.response_bytes = 0
        self.log_user = None
        path = urlparse(self.path).path
        is_api = path.startswith("/api/")
        try:
            self.before_route(path)
            if path in self.API_ROUTES:
                allowed = self.API_ROUTES[path]
                if method not in allowed:
                    raise HttpError(
                        405, f"{method} is not allowed on {path}.", {"Allow": ", ".join(allowed)}
                    )
                getattr(self, allowed[method])()
            elif is_api:
                raise HttpError(404, f"There is no endpoint at {path}.")
            else:
                self.serve_page(method, path)
        except HttpError as err:
            if is_api:
                self._send_json(err.status, {"error": err.message}, err.headers)
            else:
                self._send_error_page(err.status, err.headers)
        except Exception:
            traceback.print_exc()
            if is_api:
                self._send_json(500, {"error": "The server hit an unexpected error."})
            else:
                self._send_error_page(500)
        finally:
            self.after_request(method)

    def before_route(self, path):
        """Hook: runs before routing; may raise HttpError."""

    def after_request(self, method):
        """Hook: runs after the response is sent."""

    def serve_page(self, method, path):
        if path == "/favicon.ico":
            self._send_empty(204)
            return
        if path not in self.PAGES:
            raise HttpError(404, "Not found")
        if method != "GET":
            raise HttpError(405, f"{method} not allowed", {"Allow": "GET"})
        self._send_file(os.path.join(FRONTEND_DIR, self.PAGES[path]))

    # -- response helpers ---------------------------------------------------
    def send_response(self, code, message=None):
        self.status = code
        super().send_response(code, message)

    def send_header(self, keyword, value):
        if keyword.lower() == "content-length":
            self.response_bytes = int(value)
        super().send_header(keyword, value)

    def _send_json(self, status, payload, headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path):
        with open(path, "rb") as f:
            body = f.read()
        content_type = CONTENT_TYPES.get(os.path.splitext(path)[1], "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_page(self, status, headers=None):
        headers = headers or {}
        title, message = ERROR_PAGES.get(status, ERROR_PAGES[500])
        message = message.format(allow=headers.get("Allow", "GET"), retry=headers.get("Retry-After", "30"))
        reason = self.responses.get(status, ("Error",))[0]
        with open(ERROR_TEMPLATE_PATH, "r", encoding="utf-8") as f:
            page = f.read()
        for key, value in (("code", str(status)), ("reason", reason), ("title", title), ("message", message)):
            page = page.replace("{{" + key + "}}", html.escape(value))
        body = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_empty(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- request helpers ----------------------------------------------------
    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise HttpError(400, "Invalid Content-Length header.")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HttpError(400, "Request body is not valid JSON.")
        if not isinstance(data, dict):
            raise HttpError(400, "Request body must be a JSON object.")
        return data

    def _get_cookie(self, name):
        cookie_header = self.headers.get("Cookie")
        if not cookie_header:
            return None
        for part in cookie_header.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == name:
                    return v
        return None
