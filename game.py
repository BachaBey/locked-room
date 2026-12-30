"""
Game rules and state for The Locked Room.

The server is the sole authority: every action goes through run_action(),
which validates it against GAME and answers with an HTTP status code, a
SUCCESS/FAILURE result and a message. Nothing in here knows about sockets;
server.py and admin.py do the HTTP side.
"""

import hashlib
import json
import os
import random
import secrets
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "database", "users.json")

PBKDF2_ITERATIONS = 100_000
GAME_DURATION_SECONDS = 600      # 10 minute countdown
SEAT_TIMEOUT_SECONDS = 15        # a seat frees up if its player stops polling this long
SESSION_MAX_IDLE_SECONDS = 6 * 3600
PANEL_LOCKOUT_SECONDS = 30       # security panel lockout after 3 wrong sequences
RATE_LIMIT_ACTIONS = 6           # at most this many actions per player...
RATE_LIMIT_WINDOW_SECONDS = 10   # ...within this many seconds

TEAMS = ("A", "B")

# ---------------------------------------------------------------------------
# Thread-safety locks (the server may be talking to both clients at once)
# ---------------------------------------------------------------------------
users_lock = threading.Lock()
game_lock = threading.Lock()  # guards GAME and SESSIONS

# ---------------------------------------------------------------------------
# In-memory session store:
#   token -> {"username", "team", "last_seen", "recent_actions": deque}
# ---------------------------------------------------------------------------
SESSIONS = {}

# ---------------------------------------------------------------------------
# Game content. Secrets are re-rolled for every new game.
# ---------------------------------------------------------------------------
PUZZLES = [
    ("1, 1, 2, 3, 5, 8, ?", "13"),
    ("1, 4, 9, 16, 25, ?", "36"),
    ("3, 6, 11, 18, 27, ?", "38"),
    ("2, 6, 12, 20, 30, ?", "42"),
]

# location -> the note Team B gets about it
KEY_LOCATIONS = {
    "TABLE": "Something is taped underneath the place where the guard eats lunch.",
    "BOOKSHELF": "The guard keeps secrets between pages nobody ever reads.",
    "DRAWER": "Whatever matters is kept with the pens and the spare batteries.",
    "PAINTING": "The portrait on the wall hangs slightly crooked.",
}

COLORS = ("RED", "BLUE", "GREEN", "YELLOW", "WHITE")
ROMAN = {1: "I", 2: "II", 3: "III"}

STEP_ORDER = ["puzzle", "search", "door", "defuse", "fragment"]
STEP_FLAG = {
    "puzzle": "puzzle1_solved",
    "search": "key_found",
    "door": "door_open",
    "defuse": "security_disabled",
    "fragment": "final_puzzle_solved",
}
STEP_TITLE = {
    "puzzle": "The number lock",
    "search": "The hidden key",
    "door": "Three doors",
    "defuse": "The security panel",
    "fragment": "The final code",
}
COMMAND_STEP = {
    "SOLVE_PUZZLE": "puzzle",
    "SEARCH": "search",
    "OPEN_DOOR": "door",
    "DEFUSE": "defuse",
    "FRAGMENT": "fragment",
}


# ---------------------------------------------------------------------------
# Central, shared game state (the server is the sole authority over this)
# ---------------------------------------------------------------------------
def fresh_game_state():
    puzzle_text, puzzle_answer = random.choice(PUZZLES)
    return {
        "puzzle_text": puzzle_text,
        "puzzle_answer": puzzle_answer,
        "puzzle1_solved": False,
        "key_location": random.choice(list(KEY_LOCATIONS)),
        "key_found": False,
        "correct_door": random.randint(1, 3),
        "door_open": False,
        "security_sequence": random.sample(COLORS, 4),
        "security_alarm_level": 0,
        "security_locked_until": 0,
        "security_disabled": False,
        "fragments": {t: str(random.randint(100, 999)) for t in TEAMS},
        "submitted_fragments": {t: None for t in TEAMS},
        "final_puzzle_solved": False,
        "score": 0,
        "failures": 0,
        "penalty_seconds": 0,
        "escaped": False,
        "started_at": None,  # set once both seats are taken
        "ended_at": None,    # set on escape, freezes the clock
        "duration": GAME_DURATION_SECONDS,
        "log": [],
    }


GAME = fresh_game_state()


def other_team(team):
    return "B" if team == "A" else "A"


def time_remaining():
    if GAME["started_at"] is None:
        return GAME["duration"]
    end = GAME["ended_at"] or time.time()
    remaining = GAME["duration"] - (end - GAME["started_at"]) - GAME["penalty_seconds"]
    return max(0, int(remaining))


def game_over():
    """'escaped', 'timeout', or None while the game is still on."""
    if GAME["escaped"]:
        return "escaped"
    if GAME["started_at"] is not None and time_remaining() <= 0:
        return "timeout"
    return None


def add_log(message, session=None, command=None, args=None, status=None, result="INFO"):
    GAME["log"].append(
        {
            "time": int(time.time()),
            "team": session["team"] if session else None,
            "username": session["username"] if session else None,
            "command": command,
            "args": args or [],
            "status": status,
            "result": result,
            "message": message,
        }
    )
    # keep the log from growing forever
    if len(GAME["log"]) > 100:
        GAME["log"] = GAME["log"][-100:]


def new_game(started_by):
    """Replace the game with a fresh one. Caller holds game_lock."""
    GAME.clear()
    GAME.update(fresh_game_state())
    add_log(f"{started_by} started a new game.")
    maybe_start_game()


def seat_holder(team):
    """Username currently sitting at a team's seat, or None if it's free."""
    now = time.time()
    for session in SESSIONS.values():
        if session["team"] == team and now - session["last_seen"] < SEAT_TIMEOUT_SECONDS:
            return session["username"]
    return None


def free_seat(team):
    """Sign out whoever holds a team's seat. Caller holds game_lock."""
    for token in [t for t, s in SESSIONS.items() if s["team"] == team]:
        del SESSIONS[token]


def maybe_start_game():
    if GAME["started_at"] is None and all(seat_holder(t) for t in TEAMS):
        GAME["started_at"] = time.time()
        add_log("Both seats are taken. The clock is running.")


def refresh_panel():
    """Clear the alarm once a security-panel lockout has run its course."""
    if GAME["security_locked_until"] and time.time() >= GAME["security_locked_until"]:
        GAME["security_locked_until"] = 0
        GAME["security_alarm_level"] = 0


def panel_locked_for():
    if not GAME["security_locked_until"]:
        return 0
    return max(0, int(GAME["security_locked_until"] - time.time()) + 1)


def step_status(step):
    if GAME[STEP_FLAG[step]]:
        return "solved"
    index = STEP_ORDER.index(step)
    if index == 0 or GAME[STEP_FLAG[STEP_ORDER[index - 1]]]:
        return "open"
    return "locked"


def clue_for(team, step):
    """The note a team holds for a step: {"note": text} for the seat that has
    it, {"partner": True} for the seat that has to ask, None if no note."""
    seq = GAME["security_sequence"]
    if step == "search":
        if team == "B":
            return {"note": KEY_LOCATIONS[GAME["key_location"]]}
        return {"partner": True}
    if step == "door":
        if team == "A":
            numeral = ROMAN[GAME["correct_door"]]
            return {"note": f"The key you found has a numeral stamped into it: {numeral}."}
        return {"partner": True}
    if step == "defuse":
        if team == "A":
            return {"note": f"Colours 1 and 2 of the sequence: {seq[0]}, {seq[1]}."}
        return {"note": f"Colours 3 and 4 of the sequence: {seq[2]}, {seq[3]}."}
    if step == "fragment":
        partner = other_team(team)
        return {"note": f"Team {partner}'s three digits are {GAME['fragments'][partner]}."}
    return None


def state_for(session):
    """Game state as sent to one player. Notes are filtered per team, and
    secrets (answers, door, sequence) never leave the server."""
    team = session["team"]
    partner = other_team(team)
    refresh_panel()

    steps = {}
    for step in STEP_ORDER:
        status = step_status(step)
        steps[step] = {
            "status": status,
            "clue": clue_for(team, step) if status == "open" else None,
        }

    partner_name = seat_holder(partner)
    return {
        "username": session["username"],
        "team": team,
        "partner": {"team": partner, "username": partner_name, "online": partner_name is not None},
        "started": GAME["started_at"] is not None,
        "over": game_over(),
        "time_remaining": time_remaining(),
        "duration": GAME["duration"],
        "score": GAME["score"],
        "failures": GAME["failures"],
        "puzzle": GAME["puzzle_text"],
        "steps": steps,
        "alarm_level": GAME["security_alarm_level"],
        "panel_locked_for": panel_locked_for(),
        "fragments_in": {t: GAME["submitted_fragments"][t] is not None for t in TEAMS},
        "log": GAME["log"][-25:],
    }


# ---------------------------------------------------------------------------
# JSON "database" helpers  (users.json)
# ---------------------------------------------------------------------------
def load_users():
    if not os.path.exists(DB_PATH):
        return {}
    with open(DB_PATH, "r") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return {}


def save_users(users):
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with open(DB_PATH, "w") as f:
        json.dump(users, f, indent=2)


def hash_password(password: str, salt: bytes = None):
    """PBKDF2-HMAC-SHA256 salted hash. Returns (salt_hex, hash_hex).
    This is one-way (secure) hashing, NOT reversible encryption -
    the correct way to store passwords."""
    if salt is None:
        salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return salt.hex(), dk.hex()


def verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    salt = bytes.fromhex(salt_hex)
    _, computed = hash_password(password, salt)
    return secrets.compare_digest(computed, hash_hex)


# ---------------------------------------------------------------------------
# Game action handlers. Each returns (http_status, result, message).
# A wrong guess is a normal game outcome: 200 with result FAILURE.
# Malformed input is 400; the other error codes are decided in run_action.
# ---------------------------------------------------------------------------
def handle_solve_puzzle(team, args):
    answer = args[0].strip() if args else ""
    if not answer:
        return 400, "FAILURE", "Type an answer first."
    if answer == GAME["puzzle_answer"]:
        GAME["puzzle1_solved"] = True
        GAME["score"] += 100
        return 200, "SUCCESS", "The number lock clicks open. +100"
    GAME["score"] -= 20
    GAME["failures"] += 1
    return 200, "FAILURE", f"{answer} is not it. -20"


def handle_search(team, args):
    location = args[0].strip().upper() if args else ""
    if location not in KEY_LOCATIONS:
        options = ", ".join(name.lower() for name in KEY_LOCATIONS)
        return 400, "FAILURE", f"You can search the {options}."
    if location == GAME["key_location"]:
        GAME["key_found"] = True
        return 200, "SUCCESS", f"Found it in the {location.lower()}. You have the key."
    GAME["penalty_seconds"] += 30
    GAME["failures"] += 1
    return 200, "FAILURE", f"Nothing in the {location.lower()}. 30 seconds lost."


def handle_open_door(team, args):
    try:
        door = int(args[0])
    except (IndexError, ValueError):
        door = None
    if door not in ROMAN:
        return 400, "FAILURE", "Pick door 1, 2 or 3."
    if door == GAME["correct_door"]:
        GAME["door_open"] = True
        GAME["score"] += 150
        return 200, "SUCCESS", f"Door {door} swings open. +150"
    GAME["score"] -= 50
    GAME["failures"] += 1
    GAME["penalty_seconds"] += 20
    return 200, "FAILURE", f"Door {door} trips the alarm. -50 and 20 seconds lost."


def handle_defuse(team, args):
    submitted = [a.strip().upper() for a in args if a.strip()]
    if len(submitted) != 4:
        return 400, "FAILURE", "The panel takes exactly four colours."
    unknown = [c for c in submitted if c not in COLORS]
    if unknown:
        return 400, "FAILURE", f"The panel has no {unknown[0].lower()} button."
    if submitted == GAME["security_sequence"]:
        GAME["security_disabled"] = True
        GAME["score"] += 200
        return 200, "SUCCESS", "The panel goes dark. Security is off. +200"

    GAME["failures"] += 1
    GAME["security_alarm_level"] += 1
    if GAME["security_alarm_level"] >= 3:
        GAME["penalty_seconds"] += 60
        GAME["security_locked_until"] = time.time() + PANEL_LOCKOUT_SECONDS
        return (
            200,
            "FAILURE",
            f"Wrong sequence. Alarm 3/3: the panel locks for {PANEL_LOCKOUT_SECONDS}s and 60 seconds are lost.",
        )
    return 200, "FAILURE", f"Wrong sequence. Alarm {GAME['security_alarm_level']}/3."


def handle_fragment(team, args):
    value = args[0].strip() if args else ""
    if not (value.isdigit() and len(value) == 3):
        return 400, "FAILURE", "A fragment is exactly three digits."
    partner = other_team(team)
    if GAME["submitted_fragments"][team] is not None:
        return 409, "FAILURE", f"Your digits are already in. Waiting on Team {partner}."

    if value != GAME["fragments"][team]:
        GAME["submitted_fragments"] = {t: None for t in TEAMS}
        GAME["score"] -= 100
        GAME["failures"] += 1
        return 200, "FAILURE", "Wrong digits. The keypad cleared both halves. -100"

    GAME["submitted_fragments"][team] = value
    if all(GAME["submitted_fragments"].values()):
        code = GAME["submitted_fragments"]["A"] + GAME["submitted_fragments"]["B"]
        GAME["final_puzzle_solved"] = True
        GAME["score"] += 300
        return 200, "SUCCESS", f"Both halves fit: {code}. The exit unlocks. +300"
    return 200, "SUCCESS", f"Your digits are in. Waiting on Team {partner}."


def handle_escape(team, args):
    missing = [STEP_TITLE[s] for s in STEP_ORDER if not GAME[STEP_FLAG[s]]]
    if missing:
        return 403, "FAILURE", "The exit is still sealed. Unsolved: " + ", ".join(missing) + "."
    GAME["escaped"] = True
    GAME["ended_at"] = time.time()
    minutes, seconds = divmod(time_remaining(), 60)
    return (
        200,
        "SUCCESS",
        f"You're out. Final score {GAME['score']} with {minutes}:{seconds:02d} left on the clock.",
    )


ACTION_HANDLERS = {
    "SOLVE_PUZZLE": handle_solve_puzzle,
    "SEARCH": handle_search,
    "OPEN_DOOR": handle_open_door,
    "DEFUSE": handle_defuse,
    "FRAGMENT": handle_fragment,
    "ESCAPE": handle_escape,
}


def run_action(session, command, args):
    """Validate an action against the game rules, then run it.
    Returns (http_status, result, message, extra_headers). Caller holds game_lock."""
    now = time.time()

    recent = session["recent_actions"]
    while recent and now - recent[0] > RATE_LIMIT_WINDOW_SECONDS:
        recent.popleft()
    if len(recent) >= RATE_LIMIT_ACTIONS:
        wait = int(RATE_LIMIT_WINDOW_SECONDS - (now - recent[0])) + 1
        return 429, "FAILURE", f"Too many attempts. Wait {wait}s.", {"Retry-After": str(wait)}
    recent.append(now)

    if GAME["started_at"] is None:
        return 409, "FAILURE", "The clock hasn't started. Waiting for your partner to join.", {}
    if GAME["escaped"]:
        return 409, "FAILURE", "You already escaped. Start a new game to play again.", {}
    if time_remaining() <= 0:
        return 410, "FAILURE", "Time is up. The room has locked for good.", {}

    step = COMMAND_STEP.get(command)
    if step:
        status = step_status(step)
        if status == "solved":
            return 409, "FAILURE", f"{STEP_TITLE[step]} is already solved.", {}
        if status == "locked":
            previous = STEP_ORDER[STEP_ORDER.index(step) - 1]
            return 403, "FAILURE", f"Locked. Solve {STEP_TITLE[previous].lower()} first.", {}

    refresh_panel()
    if command == "DEFUSE" and GAME["security_locked_until"]:
        wait = int(GAME["security_locked_until"] - now) + 1
        return 423, "FAILURE", f"The panel is locked. Try again in {wait}s.", {"Retry-After": str(wait)}

    status, result, message = ACTION_HANDLERS[command](session["team"], args)
    return status, result, message, {}
