# The Locked Room

A two-player cooperative escape room played over plain HTTP, built on nothing but Python's standard library.

Two players on two machines share one room and one 10-minute clock. Each sees notes that only the *other* one needs, so they have to talk to get out. A Python server owns the game and answers every move with a real HTTP status code, while a local admin dashboard shows the requests and the packets behind them.

Built as the lab project for CS411 Computer Networks.

## Features

- **Cooperative play:** five puzzles solved in order, re-rolled every game, with clues split between the two seats on the server.
- **Meaningful HTTP:** 15 status codes, each tied to a situation you can trigger.
- **Admin dashboard:** request log, game controls, answer sheet and fault injection (500 / 503).
- **Live packet view:** `tshark` output decoded by Wireshark's own dissectors, in the browser.
- **ARP-spoofing detection:** an alert when an IP address changes MAC, or one MAC claims several IPs.
- **HTTP `QUERY` method:** used to filter the request log.
- **No dependencies:** no `pip install`, no frontend framework.

## Quick start

You need Python 3. [Wireshark](https://www.wireshark.org/) is optional and only used for packet capture.

```bash
git clone https://github.com/BachaBey/locked-room.git
cd locked-room
python server.py
```

The server prints two addresses:

```
Players:  http://<server-ip>:8000/
Admin:    http://localhost:8001/  (this machine only)
```

Create two accounts on the sign-up page, then sign in as Team A and Team B. The clock starts once both seats are filled.

To play on **one computer**, use a normal browser window for one player and a private window for the other. Tabs in the same window share a login.

### Playing on several machines

1. Run the server on one PC and connect the players to the same network.
2. If Windows Firewall blocks port 8000, allow it once from an administrator PowerShell:

   ```powershell
   New-NetFirewallRule -DisplayName "Locked Room" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow
   ```

3. Open the **Players** address on each player's machine.

### Capturing packets

In the dashboard's **Packets** panel, pick the adapter the players connect through (loopback when testing on one PC) and press **Start capture**. If `tshark` is not found, set the `TSHARK_PATH` environment variable to its full path.

## How the game works

| # | Step | Command | Who holds the note |
|---|---|---|---|
| 1 | Number lock: finish the sequence | `SOLVE_PUZZLE <answer>` | Both see the puzzle |
| 2 | Hidden key: search the office | `SEARCH <TABLE\|BOOKSHELF\|DRAWER\|PAINTING>` | Team B |
| 3 | Three doors | `OPEN_DOOR <1-3>` | Team A |
| 4 | Security panel: a 4-colour sequence | `DEFUSE <c1> <c2> <c3> <c4>` | A has colours 1–2, B has 3–4 |
| 5 | Final code: 3 digits per team | `FRAGMENT <ddd>` | Each sees the *other* team's digits |
| – | Leave the room | `ESCAPE` | Needs all five solved |

Wrong guesses can cost points, time or both. Three wrong colour sequences lock the panel for 30 seconds. A seat frees up when its player signs out or stops polling for 15 seconds.

## Architecture

```mermaid
flowchart LR
    A[Team A browser] -->|HTTP :8000| P[Player server]
    B[Team B browser] -->|HTTP :8000| P
    D[Admin browser] -->|localhost :8001| S[Admin server]
    P --> G[Game state and sessions]
    P --> M[Request log and faults]
    S --> G
    S --> M
    S --> C[tshark capture]
```

- **The server is the only authority.** Browsers send commands and poll `GET /api/state` every 2 seconds. Each response contains only the notes for that player's seat.
- **A lock protects shared state.** The server is threaded, so both players' requests can arrive at once.
- **The dashboard has its own port.** It listens on 127.0.0.1 only, and its polling stays out of the capture on port 8000.

```
├── server.py            # entry point: player server and its API
├── admin.py             # admin dashboard API
├── game.py              # rules, state, sessions, accounts
├── web.py               # HTTP routing and responses, shared by both servers
├── monitor.py           # request log and simulated faults
├── capture.py           # tshark wrapper and ARP watch
├── mitm_analysis.py     # command-line tool to record and compare captures
└── frontend/            # HTML, CSS and JavaScript
```

Accounts are stored in `database/users.json`, which is created on the first sign-up and ignored by Git.

## Player API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/seats` | Which seats are free |
| POST | `/api/signup` | Create an account: `{username, password}` |
| POST | `/api/login` | Take a seat: `{username, password, team}`; sets the `session_id` cookie |
| POST | `/api/logout` | Free the seat |
| GET | `/api/me` | The signed-in player's username and team |
| GET | `/api/state` | Game state as seen by this player |
| POST | `/api/action` | Make a move: `{command, args}` |
| POST | `/api/reset` | Start a new game once the current one is over |

### Status codes

A wrong guess is still a valid request, so it returns `200` with `"result": "FAILURE"`. The other codes describe what happened at the HTTP level:

| Code | When |
|---|---|
| 200 OK | Request processed, including wrong guesses |
| 201 Created | Account created |
| 204 No Content | `/favicon.ico` |
| 302 Found | `/`, or `/game.html` without a session |
| 400 Bad Request | Malformed input, such as an empty answer |
| 401 Unauthorized | Wrong password or no session |
| 403 Forbidden | Step still locked, or exit still sealed |
| 404 Not Found | Unknown page or API path |
| 405 Method Not Allowed | Wrong method on a known path |
| 409 Conflict | Seat or username taken, step already solved, partner missing, game still running |
| 410 Gone | The clock ran out |
| 423 Locked | Security panel locked after 3 wrong sequences |
| 429 Too Many Requests | More than 6 actions in 10 seconds |
| 500 Internal Server Error | Unexpected error, or **Fail next action** in the dashboard |
| 503 Service Unavailable | **Maintenance mode** in the dashboard |

### The QUERY method

`QUERY` is safe and idempotent like `GET`, but carries its parameters in a body like `POST`. The dashboard uses it to filter the request log:

```bash
curl -X QUERY http://localhost:8001/api/requests -H "Content-Type: application/json" -d "{\"status\":\"4xx\"}"
```

## Security

Passwords are stored as salted PBKDF2-HMAC-SHA256 hashes, but **the game uses plain HTTP on purpose**: anyone on the network path can read a login. Seeing that in the packet view, and why HTTPS fixes it, is part of the lab. Use throwaway passwords and do not expose the server to the internet.

[SESSION3_MITM.md](SESSION3_MITM.md) walks through the man-in-the-middle exercise. Only run it on a network and machines you control.

## More documentation

- [DEMO_RUNSHEET.md](DEMO_RUNSHEET.md): a 20-minute demo script
- [CODE_REVIEW_NOTES.md](CODE_REVIEW_NOTES.md): file map and design decisions
- [SESSION3_MITM.md](SESSION3_MITM.md): the man-in-the-middle session
