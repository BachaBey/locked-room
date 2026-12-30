"""
What the admin dashboard sees from the application side: a log of every
HTTP request the player server answered, and switches the admin can flip
to simulate failures (503 maintenance, 500 on the next action).
"""

import itertools
import threading
from collections import Counter, deque

REQUEST_LOG_SIZE = 2000

_lock = threading.Lock()
_requests = deque(maxlen=REQUEST_LOG_SIZE)
_ids = itertools.count(1)
_status_counts = Counter()

FAULTS = {
    "maintenance": False,       # every player request answers 503
    "fail_next_action": False,  # the next /api/action raises -> 500
}


def record_request(**fields):
    with _lock:
        _requests.append({"id": next(_ids), **fields})
        _status_counts[fields.get("status")] += 1


def status_counts():
    with _lock:
        return {str(code): n for code, n in sorted(_status_counts.items(), key=lambda kv: kv[0] or 0)}


def query_requests(filters):
    """Newest-first requests matching every filter given.

    filters: method ("POST"), status (404 or "4xx"), ip, path (substring),
             user, exclude_paths (list), limit (default 200)."""
    method = str(filters.get("method") or "").upper()
    status = str(filters.get("status") or "").lower()
    ip = str(filters.get("ip") or "").strip()
    path = str(filters.get("path") or "").strip()
    user = str(filters.get("user") or "").strip().lower()
    exclude = set(filters.get("exclude_paths") or [])
    try:
        limit = max(1, min(int(filters.get("limit") or 200), 1000))
    except (TypeError, ValueError):
        limit = 200

    def matches(r):
        code = str(r["status"])
        if method and r["method"] != method:
            return False
        if status and not (code == status or (status.endswith("xx") and code[:1] == status[:1])):
            return False
        if ip and ip not in r["ip"]:
            return False
        if path and path not in r["path"]:
            return False
        if user and user not in (r["user"] or "").lower():
            return False
        if r["path"].split("?")[0] in exclude:
            return False
        return True

    with _lock:
        snapshot = list(_requests)
    found = [r for r in reversed(snapshot) if matches(r)]
    return {"requests": found[:limit], "matched": len(found), "total": len(snapshot)}


def take_fault(name):
    """Consume a one-shot fault switch. True if it was armed."""
    with _lock:
        armed = FAULTS[name]
        FAULTS[name] = False
        return armed


def set_fault(name, on):
    with _lock:
        FAULTS[name] = bool(on)
