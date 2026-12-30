/* ==========================================================================
   The Locked Room — frontend logic (vanilla JS, fetch-based, no build step)
   ========================================================================== */

const POLL_MS = 2000;

const STATUS_TEXT = {
  400: "Bad Request",
  401: "Unauthorized",
  403: "Forbidden",
  404: "Not Found",
  405: "Method Not Allowed",
  409: "Conflict",
  410: "Gone",
  423: "Locked",
  429: "Too Many Requests",
  500: "Internal Server Error",
  503: "Service Unavailable",
};

function $(id) {
  return document.getElementById(id);
}

/** fetch wrapper: always resolves to {status, ok, data}; throws only when
 *  the server can't be reached at all. */
async function api(path, { method = "GET", body } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  let data = {};
  try {
    data = await res.json();
  } catch (_) {
    // empty or non-JSON body
  }
  return { status: res.status, ok: res.ok, data };
}

function formatTime(totalSeconds) {
  const s = Math.max(0, Math.ceil(totalSeconds));
  const m = Math.floor(s / 60);
  return `${String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/* ---------------------------------------------------------------------
   Sign in / sign up
   --------------------------------------------------------------------- */

function showFormMsg(kind, text, status) {
  const el = $("msg");
  el.hidden = false;
  el.className = `form-msg ${kind}`;
  el.textContent = "";
  if (status) {
    const code = document.createElement("span");
    code.className = "code";
    code.textContent = status;
    el.append(code);
  }
  el.append(text);
}

function initLoginPage() {
  const form = $("loginForm");
  refreshSeats();
  setInterval(refreshSeats, 3000);

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const res = await api("/api/login", {
        method: "POST",
        body: {
          username: $("username").value.trim(),
          password: $("password").value,
          team: form.elements.team.value,
        },
      });
      if (!res.ok) {
        showFormMsg("error", res.data.error || "Sign-in failed.", res.status);
        refreshSeats();
        return;
      }
      showFormMsg("ok", "Signed in. Opening the room…");
      window.location.href = "/game.html";
    } catch (_) {
      showFormMsg("error", "Can't reach the server. Is it running?");
    } finally {
      button.disabled = false;
    }
  });
}

async function refreshSeats() {
  try {
    const { data } = await api("/api/seats");
    document.querySelectorAll(".seat").forEach((seat) => {
      const info = data[seat.dataset.team];
      if (!info) return;
      seat.classList.toggle("is-taken", info.taken);
      seat.querySelector("[data-seat-status]").textContent = info.taken ? `Taken by ${info.username}` : "Free";
    });
  } catch (_) {
    // the submit handler reports connection problems
  }
}

function initSignupPage() {
  const form = $("signupForm");

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = $("password").value;
    if (password !== $("confirmPassword").value) {
      showFormMsg("error", "The two passwords don't match.");
      return;
    }

    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const res = await api("/api/signup", {
        method: "POST",
        body: { username: $("username").value.trim(), password },
      });
      if (!res.ok) {
        showFormMsg("error", res.data.error || "Sign-up failed.", res.status);
        return;
      }
      showFormMsg("ok", "Account created. Taking you to sign in…");
      setTimeout(() => {
        window.location.href = "/login.html";
      }, 900);
    } catch (_) {
      showFormMsg("error", "Can't reach the server. Is it running?");
    } finally {
      button.disabled = false;
    }
  });
}

/* ---------------------------------------------------------------------
   Game page
   --------------------------------------------------------------------- */

const STEPS = ["puzzle", "search", "door", "defuse", "fragment"];
const STEP_LABEL = { locked: "Locked", open: "Open", solved: "Solved" };
const COLOURS = {
  RED: "#c0392b",
  BLUE: "#2f5fa7",
  GREEN: "#3f7d4e",
  YELLOW: "#d9a826",
  WHITE: "#f4f2ec",
};

const game = {
  state: null,
  deadline: null, // ms timestamp the clock counts down to, while running
  busy: false,
  sequence: [],
  noticeTimer: null,
};

function initGamePage() {
  bindControls();
  $("lobbyAddr").textContent = window.location.origin;
  refreshState();
  setInterval(refreshState, POLL_MS);
  setInterval(tickClock, 250);
}

function bindControls() {
  $("puzzleForm").addEventListener("submit", (e) => {
    e.preventDefault();
    act("SOLVE_PUZZLE", [$("puzzleAnswer").value]);
  });

  document.querySelectorAll("[data-search]").forEach((btn) => {
    btn.addEventListener("click", () => act("SEARCH", [btn.dataset.search]));
  });

  document.querySelectorAll("[data-door]").forEach((btn) => {
    btn.addEventListener("click", () => act("OPEN_DOOR", [btn.dataset.door]));
  });

  const swatches = $("swatches");
  Object.entries(COLOURS).forEach(([name, hex]) => {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    chip.innerHTML = `<span class="dot" style="--c:${hex}"></span>`;
    chip.append(name);
    chip.addEventListener("click", () => {
      if (game.sequence.length < 4) {
        game.sequence.push(name);
        renderSlots();
      }
    });
    swatches.append(chip);
  });
  renderSlots();

  $("clearSeq").addEventListener("click", () => {
    game.sequence = [];
    renderSlots();
  });

  $("defuseForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await act("DEFUSE", game.sequence);
    if (res && res.status !== 429) {
      game.sequence = [];
      renderSlots();
    }
  });

  $("fragmentForm").addEventListener("submit", (e) => {
    e.preventDefault();
    act("FRAGMENT", [$("fragmentValue").value]);
  });

  $("escapeBtn").addEventListener("click", () => act("ESCAPE", []));
  $("resetBtn").addEventListener("click", resetGame);
  $("leaveBtn").addEventListener("click", leave);
}

function renderSlots() {
  const slots = $("slots");
  slots.textContent = "";
  for (let i = 0; i < 4; i++) {
    const name = game.sequence[i];
    const slot = document.createElement("span");
    slot.className = name ? "slot filled" : "slot";
    if (name) {
      slot.innerHTML = `<span class="dot" style="--c:${COLOURS[name]}"></span>`;
      slot.append(name);
    } else {
      slot.textContent = String(i + 1);
    }
    slots.append(slot);
  }
}

/* -- talking to the server ------------------------------------------- */

async function refreshState() {
  let res;
  try {
    res = await api("/api/state");
  } catch (_) {
    setOffline(true);
    return;
  }
  setOffline(false);
  if (res.status === 401) {
    window.location.href = "/login.html";
    return;
  }
  if (!res.ok) {
    showNotice("error", res.data.error || "Couldn't load the game.", res.status);
    return;
  }
  render(res.data);
}

async function act(command, args) {
  if (game.busy) return null;
  game.busy = true;
  try {
    const res = await api("/api/action", { method: "POST", body: { command, args } });
    setOffline(false);
    if (res.status === 401) {
      window.location.href = "/login.html";
      return res;
    }
    if (res.data.state) render(res.data.state);

    const message = res.data.message || res.data.error || "Something went wrong.";
    if (res.status === 200) {
      showNotice(res.data.result === "SUCCESS" ? "ok" : "miss", message);
      if (res.data.result === "SUCCESS") clearInputs();
    } else {
      showNotice("error", message, res.status);
    }
    return res;
  } catch (_) {
    setOffline(true);
    return null;
  } finally {
    game.busy = false;
  }
}

async function resetGame() {
  try {
    const res = await api("/api/reset", { method: "POST" });
    if (res.ok) {
      game.sequence = [];
      renderSlots();
      clearInputs();
      render(res.data.state);
      showNotice("ok", "New game. Fresh puzzles, full clock.");
    } else {
      showNotice("error", res.data.error || "Couldn't start a new game.", res.status);
    }
  } catch (_) {
    setOffline(true);
  }
}

async function leave() {
  try {
    await api("/api/logout", { method: "POST" });
  } finally {
    window.location.href = "/login.html";
  }
}

function clearInputs() {
  document.querySelectorAll(".step input").forEach((input) => {
    input.value = "";
  });
}

/* -- feedback ----------------------------------------------------------- */

/** kind: "ok" | "miss" (wrong guess) | "error" (non-200 status) */
function showNotice(kind, text, status) {
  const el = $("notice");
  el.className = `notice ${kind}`;
  el.textContent = "";
  if (status) {
    const code = document.createElement("span");
    code.className = "code";
    code.textContent = status;
    const title = document.createElement("span");
    title.className = "title";
    title.textContent = STATUS_TEXT[status] || "Error";
    el.append(code, title);
  }
  const body = document.createElement("span");
  body.textContent = text;
  el.append(body);
  el.hidden = false;

  clearTimeout(game.noticeTimer);
  game.noticeTimer = setTimeout(() => {
    el.hidden = true;
  }, 7000);
}

function setOffline(offline) {
  $("offline").hidden = !offline;
}

/* -- rendering ---------------------------------------------------------- */

function render(s) {
  game.state = s;

  $("whoName").textContent = s.username;
  $("whoTeam").textContent = `Team ${s.team}`;
  $("partnerTeam").textContent = `Partner · Team ${s.partner.team}`;
  $("partnerName").textContent = s.partner.username || "Empty seat";
  const presence = $("partnerPresence");
  presence.classList.toggle("on", s.partner.online);
  presence.textContent = s.partner.online ? "Online" : "Offline";

  $("score").textContent = s.score;
  $("mistakes").textContent = s.failures;
  document.querySelectorAll("#alarm i").forEach((dot, i) => {
    dot.classList.toggle("on", i < s.alarm_level);
  });

  renderClock(s);
  $("puzzleText").textContent = s.puzzle;

  STEPS.forEach((key) => {
    const step = s.steps[key];
    const el = $(`step-${key}`);
    el.dataset.status = step.status;
    el.querySelector(".step-status").textContent = STEP_LABEL[step.status];
    renderClue(el, step.clue, s.partner.team);
  });

  const lock = $("panelLock");
  lock.hidden = !s.panel_locked_for;
  lock.textContent = `The panel is locked for ${s.panel_locked_for}s.`;

  const fragmentLine = (team) => `Team ${team}: ${s.fragments_in[team] ? "entered" : "not yet"}`;
  $("fragmentStatus").textContent = `${fragmentLine("A")} · ${fragmentLine("B")}`;

  $("lobby").hidden = s.started;
  $("exit").hidden = Boolean(s.over);
  renderEnding(s);
  renderLog(s.log);
}

function renderClock(s) {
  const running = s.started && !s.over;
  if (running) {
    const next = Date.now() + s.time_remaining * 1000;
    // only resync on real drift, so the seconds don't jitter on every poll
    if (!game.deadline || Math.abs(next - game.deadline) > 1500) game.deadline = next;
  } else {
    game.deadline = null;
    setClock(s.time_remaining);
  }

  let sub = "Wrong guesses cost time.";
  if (!s.started) sub = "Starts when both seats are filled.";
  else if (s.over) sub = "Clock stopped.";
  $("clockSub").textContent = sub;
}

function tickClock() {
  if (game.deadline) setClock((game.deadline - Date.now()) / 1000);
}

function setClock(seconds) {
  const clock = $("clock");
  clock.textContent = formatTime(seconds);
  clock.classList.toggle("low", Boolean(game.state && game.state.started) && seconds <= 60);
}

function renderClue(stepEl, clue, partnerTeam) {
  const box = stepEl.querySelector(".clue");
  if (!box) return;
  box.textContent = "";
  box.className = "clue";
  if (!clue) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  if (clue.note) {
    box.classList.add("note");
    const label = document.createElement("span");
    label.className = "eyebrow";
    label.textContent = "Your note";
    const text = document.createElement("p");
    text.textContent = clue.note;
    box.append(label, text);
  } else {
    box.classList.add("partner-note");
    box.textContent = `Team ${partnerTeam} has the note for this one. Ask them.`;
  }
}

function renderEnding(s) {
  const ending = $("ending");
  ending.hidden = !s.over;
  if (!s.over) return;
  if (s.over === "escaped") {
    $("endingEyebrow").textContent = "Escaped";
    $("endingTitle").textContent = "You got out.";
    $("endingText").textContent = `Final score ${s.score}, with ${formatTime(s.time_remaining)} left on the clock and ${s.failures} mistakes.`;
  } else {
    $("endingEyebrow").textContent = "Out of time";
    $("endingTitle").textContent = "The room locked for good.";
    $("endingText").textContent = `Final score ${s.score}. Every action now answers 410 Gone until someone starts a new game.`;
  }
}

function renderLog(entries) {
  const list = $("log");
  list.textContent = "";
  if (!entries.length) {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = "Nothing yet.";
    list.append(li);
    return;
  }

  entries
    .slice()
    .reverse()
    .forEach((entry) => {
      const li = document.createElement("li");
      li.className = entry.result;

      const meta = document.createElement("div");
      meta.className = "meta";
      const time = document.createElement("span");
      time.textContent = new Date(entry.time * 1000).toLocaleTimeString([], { hour12: false });
      const who = document.createElement("span");
      who.textContent = entry.team ? `${entry.team} · ${entry.username}` : "Room";
      meta.append(time, who);
      if (entry.status && entry.status !== 200) {
        const status = document.createElement("span");
        status.className = "status";
        status.textContent = entry.status;
        meta.append(status);
      }
      li.append(meta);

      if (entry.command) {
        const cmd = document.createElement("div");
        cmd.className = "cmd";
        cmd.textContent = [entry.command, ...entry.args].join(" ");
        li.append(cmd);
      }

      const msg = document.createElement("div");
      msg.className = "msg";
      msg.textContent = entry.message;
      li.append(msg);

      list.append(li);
    });
}
