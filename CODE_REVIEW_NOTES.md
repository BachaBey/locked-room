# Code-review notes — for the jury's code questions

A one-page map so any group member can answer. Keep this open during the
"code review" part of the session.

## File map

| File | What it is | Jury will look here for |
|---|---|---|
| `server.py` | entry point; starts player server (:8000) + admin server (:8001) | routing, endpoints, sessions |
| `game.py` | game rules, state, sessions, user database | the 5 scenarios, status-code logic, password hashing |
| `web.py` | HTTP plumbing shared by both servers | how requests are routed and errors rendered |
| `monitor.py` | request log + the 503/500 fault switches | the request log behind the dashboard |
| `capture.py` | tshark wrapper (live packets, ARP watch) | the Wireshark integration |
| `admin.py` | admin dashboard endpoints | the QUERY method, dashboard API |
| `frontend/` | HTML/CSS/JS — player pages + `admin.js` dashboard | the UI, no frameworks |
| `database/users.json` | accounts: salt + PBKDF2 hash only | that passwords are not stored in plaintext |

## Where each requirement lives

- **1 server, 2 clients:** `server.py` is the one authority; two browsers are
  the clients. Seats enforced in `game.py:seat_holder` / `_api_login`.
- **5 HTTP scenarios:** `game.py` → `handle_solve_puzzle`, `handle_search`,
  `handle_open_door`, `handle_defuse`, `handle_fragment`, plus `handle_escape`.
- **Status codes:** decided in `game.py:run_action`; the HTTP layer is
  `web.py`. Table of all codes is in `README.md`.
- **Error handling / screens:** `web.py:_send_error_page` + `frontend/error.html`;
  per-code notices in `frontend/script.js:showNotice`.
- **Wireshark:** `capture.py` runs `tshark`; dashboard shows it. Analysis helper
  is `mitm_analysis.py`.
- **QUERY (bonus):** `admin.py` route `/api/requests` → `_api_query_requests`;
  method wired in `web.py` (`do_QUERY`).
- **MITM (bonus):** `SESSION3_MITM.md` + `mitm_analysis.py`; detection in
  `capture.py:_watch_arp`.

## Design decisions — the "why" questions to expect

**Why hash passwords instead of encrypting them?**
Encryption is reversible — whoever holds the key can read every password. A
salted one-way hash (PBKDF2-HMAC-SHA256, 100k iterations) can't be reversed,
so even we can't recover the password from `users.json`. The per-user salt
means two people with the same password get different hashes, which defeats
rainbow tables. This is the standard, correct way to store credentials.

**Why does a wrong guess return 200, not an error code?**
The status code describes the *HTTP request*, not the game outcome. A wrong
answer is a perfectly valid request the server handled correctly, so it's 200
with `"result": "FAILURE"` in the body. We reserve 4xx/5xx for real protocol
errors: 400 malformed input, 403 a step accessed out of order, 409 a conflict,
etc. Confusing "wrong guess" with "bad request" is a common mistake.

**Why a `threading.Lock`?**
The server is threaded, so both clients can hit it at the same instant. Without
the lock, two actions could read-modify-write the shared `GAME` dict at once
and corrupt the score or state. `game_lock` makes each action atomic.

**Why cross-team clues?**
It forces real cooperation — the heart of a two-client project. Each team's
`/api/state` is filtered server-side (`game.py:clue_for`/`state_for`); the
secrets (answers, door, sequence) never leave the server, so a client can't
cheat by reading the network response.

**Why a separate admin server on another port?**
So the dashboard is reachable only from the server machine (127.0.0.1:8001),
and so its own constant polling never pollutes the packet capture, which
watches the player port (8000) only.

**Why no framework / no pip install?**
The lab is about HTTP itself. Using only Python's standard library keeps the
request/response handling visible instead of hidden inside Flask/Django.

**Is this secure for real use?**
No — it's HTTP, so the MITM demo reads the password off the wire. The fix is
HTTPS, which encrypts the channel. That trade-off is the point of Session 3.

## 30-second architecture pitch (memorise one)

"One Python server is the sole authority over a single shared game. Two
browser clients talk to it over HTTP — sign-in, then `POST /api/action` for
every move, which the server validates and answers with a real status code.
State is protected by a lock so the two clients can't corrupt it. A second
server on localhost is an admin dashboard that logs every request and shows a
live tshark capture, which is how we do the Wireshark analysis."
