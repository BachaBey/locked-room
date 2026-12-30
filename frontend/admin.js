/* ==========================================================================
   The Locked Room — admin dashboard (control room)
   ========================================================================== */

const OVERVIEW_MS = 2000;
const REQUESTS_MS = 2000;
const PACKETS_MS = 1000;
const MAX_PACKET_ROWS = 400;
const POLLING_PATHS = ["/api/state", "/api/seats"];
const STATUS_LABEL = { waiting: "Waiting for players", running: "Running", escaped: "Escaped", timeout: "Out of time" };

const MAX_RESPONSE_MEMBERS = 4;

const admin = {
  lastPacketId: 0,
  ifaceChosen: false,
  pollStreams: new Set(), // TCP streams that carried a polling request
};

function $(id) {
  return document.getElementById(id);
}

async function call(path, { method = "GET", body } = {}) {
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
    // empty body
  }
  return { status: res.status, ok: res.ok, data };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function clock(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

function timeOfDay(epoch, withMs) {
  const d = new Date(epoch * 1000);
  const base = d.toLocaleTimeString([], { hour12: false });
  return withMs ? `${base}.${String(d.getMilliseconds()).padStart(3, "0")}` : base;
}

function statusClass(code) {
  const c = Number(code);
  if (c >= 500) return "s5";
  if (c >= 400) return "s4";
  if (c >= 300) return "s3";
  return "s2";
}

function flash(text) {
  const msg = $("controlMsg");
  msg.textContent = text;
  clearTimeout(flash.timer);
  flash.timer = setTimeout(() => (msg.textContent = ""), 4000);
}

/* -- game overview --------------------------------------------------------- */

async function refreshOverview() {
  let res;
  try {
    res = await call("/api/overview");
  } catch (_) {
    $("gameStatus").textContent = "Server unreachable";
    return;
  }
  const o = res.data;

  $("playerUrl").textContent = o.player_url;
  const statusEl = $("gameStatus");
  statusEl.textContent = STATUS_LABEL[o.status] || o.status;
  statusEl.dataset.status = o.status;

  $("aClock").textContent = clock(o.time_remaining);
  $("aScore").textContent = o.score;
  $("aMistakes").textContent = o.failures;
  $("aPenalty").textContent = `${o.penalty_seconds}s`;

  renderSeats(o.seats);
  renderProgress(o.steps);
  renderAnswers(o.answers, o);
  renderTallies(o.status_counts);

  $("maintenance").checked = o.faults.maintenance;
  $("failNext").classList.toggle("armed", o.faults.fail_next_action);
}

function renderSeats(seats) {
  const list = $("seatList");
  list.textContent = "";
  Object.entries(seats).forEach(([team, seat]) => {
    const li = el("li");
    li.append(el("span", "seat-team", `Team ${team}`));
    li.append(el("span", "seat-user", seat.username || "Empty"));
    const presence = el("span", seat.online ? "presence on" : "presence", seat.online ? "Online" : "Offline");
    li.append(presence);
    const kick = el("button", "link-btn", "Free seat");
    kick.type = "button";
    kick.disabled = !seat.online;
    kick.addEventListener("click", async () => {
      await call("/api/game/kick", { method: "POST", body: { team } });
      flash(`Team ${team} seat freed.`);
      refreshOverview();
    });
    li.append(kick);
    list.append(li);
  });
}

function renderProgress(steps) {
  const list = $("progress");
  list.textContent = "";
  steps.forEach((step, i) => {
    const li = el("li", `progress-step ${step.status}`);
    li.append(el("span", "progress-num", String(i + 1).padStart(2, "0")));
    li.append(el("span", null, step.title));
    li.title = step.status;
    list.append(li);
  });
}

function renderAnswers(a, o) {
  const dl = $("answers");
  dl.textContent = "";
  const submitted = (team) => (a.submitted_fragments[team] ? " ✓" : "");
  const rows = [
    ["Puzzle", `${a.puzzle}  →  ${a.puzzle_answer}`],
    ["Key", a.key_location.toLowerCase()],
    ["Door", String(a.correct_door)],
    ["Colours", a.security_sequence.join(" ")],
    ["Alarm", o.panel_locked_for ? `${o.alarm_level}/3, locked ${o.panel_locked_for}s` : `${o.alarm_level}/3`],
    ["Code", `A ${a.fragments.A}${submitted("A")}  ·  B ${a.fragments.B}${submitted("B")}`],
  ];
  rows.forEach(([label, value]) => {
    const row = el("div");
    row.append(el("dt", null, label), el("dd", "mono", value));
    dl.append(row);
  });
}

function bindControls() {
  $("resetBtn").addEventListener("click", async () => {
    if (!confirm("Start a new game? Progress in the current one is lost.")) return;
    await call("/api/game/reset", { method: "POST" });
    flash("New game started.");
    refreshOverview();
  });

  $("maintenance").addEventListener("change", async (e) => {
    await call("/api/faults", { method: "POST", body: { maintenance: e.target.checked } });
    flash(e.target.checked ? "Maintenance on: players now get 503." : "Maintenance off.");
  });

  $("failNext").addEventListener("click", async () => {
    await call("/api/faults", { method: "POST", body: { fail_next_action: true } });
    $("failNext").classList.add("armed");
    flash("Armed: the next player action will answer 500.");
  });
}

/* -- HTTP requests (QUERY) ------------------------------------------------- */

function currentFilters() {
  const form = $("reqFilters");
  return {
    method: form.elements.method.value,
    status: form.elements.status.value,
    ip: form.elements.ip.value.trim(),
    path: form.elements.path.value.trim(),
    exclude_paths: form.elements.hidePolling.checked ? POLLING_PATHS : [],
    limit: 200,
  };
}

async function refreshRequests() {
  let res;
  try {
    res = await call("/api/requests", { method: "QUERY", body: currentFilters() });
  } catch (_) {
    return;
  }
  const { requests, matched, total } = res.data;
  const body = $("reqRows");
  body.textContent = "";
  requests.forEach((r) => {
    const tr = el("tr");
    tr.append(
      el("td", "mono dim", timeOfDay(r.time)),
      el("td", "mono", `${r.ip}:${r.port}`),
      el("td", null, r.user || "—"),
      el("td", "mono", r.method),
      el("td", "mono path", r.path)
    );
    const status = el("td");
    status.append(el("span", `status-pill ${statusClass(r.status)}`, r.status));
    tr.append(status, el("td", "mono num", r.ms), el("td", "mono num", r.bytes));
    body.append(tr);
  });
  if (!requests.length) {
    const tr = el("tr");
    const td = el("td", "empty", "No requests match.");
    td.colSpan = 8;
    tr.append(td);
    body.append(tr);
  }
  $("reqCount").textContent = `Showing ${requests.length} of ${matched} matching (${total} logged).`;
}

function renderTallies(counts) {
  const box = $("tallies");
  box.textContent = "";
  Object.entries(counts).forEach(([code, n]) => {
    const chip = el("span", `tally ${statusClass(code)}`);
    chip.append(el("strong", "mono", code), document.createTextNode(` × ${n}`));
    box.append(chip);
  });
}

/* -- packets (tshark) -------------------------------------------------------- */

async function refreshCapture() {
  let res;
  try {
    res = await call("/api/capture");
  } catch (_) {
    return;
  }
  const c = res.data;
  const select = $("ifaceSelect");
  if (!admin.ifaceChosen) {
    select.textContent = "";
    c.interfaces.forEach((iface) => {
      const opt = el("option", null, iface.label);
      opt.value = iface.id;
      select.append(opt);
    });
    let saved = null;
    try {
      saved = localStorage.getItem("lockedroom.iface");
    } catch (_) {
      // storage unavailable
    }
    const preferred =
      c.interface ||
      (c.interfaces.some((i) => i.id === saved) && saved) ||
      (c.interfaces.find((i) => /wi-?fi|wlan|ethernet|eth0|en0/i.test(i.label)) || {}).id;
    if (preferred) select.value = preferred;
    admin.ifaceChosen = c.interfaces.length > 0;
  }
  renderCaptureStatus(c);
}

function renderCaptureStatus(c) {
  $("capFilter").textContent = c.filter;
  let state = "tshark not found";
  if (c.available) state = c.running ? `Capturing · ${c.packets} packets` : `Stopped · ${c.packets} packets`;
  $("capState").textContent = state;
  $("capStart").disabled = !c.available || c.running;
  $("capStop").disabled = !c.running;

  const err = $("capError");
  const message = !c.available
    ? "tshark was not found. Install Wireshark (it includes tshark), or set the TSHARK_PATH environment variable."
    : c.error;
  err.hidden = !message;
  err.textContent = message || "";

  renderArp(c.arp, c.alerts);
}

function renderArp(table, alerts) {
  const box = $("arpAlerts");
  box.textContent = "";
  alerts
    .slice(-5)
    .reverse()
    .forEach((a) => {
      const div = el("div", "notice error compact");
      div.append(el("span", "title", "Possible ARP spoofing."), el("span", null, `${timeOfDay(a.time)} · ${a.message}`));
      box.append(div);
    });

  const body = $("arpRows");
  body.textContent = "";
  table.forEach((row) => {
    const tr = el("tr");
    tr.append(el("td", "mono", row.ip), el("td", "mono", row.mac), el("td", "mono dim", timeOfDay(row.seen)));
    body.append(tr);
  });
  if (!table.length) {
    const tr = el("tr");
    const td = el("td", "empty", "No ARP traffic seen yet.");
    td.colSpan = 3;
    tr.append(td);
    body.append(tr);
  }
}

async function refreshPackets() {
  let res;
  try {
    res = await call(`/api/packets?since=${admin.lastPacketId}`);
  } catch (_) {
    return;
  }
  const { packets, capture } = res.data;
  renderCaptureStatus(capture);
  if (!packets.length) return;

  const body = $("pktRows");
  const placeholder = body.querySelector(".empty");
  if (placeholder) placeholder.parentElement.remove();

  packets.forEach((p) => {
    admin.lastPacketId = Math.max(admin.lastPacketId, p.id);
    // The server speaks HTTP/1.0, so one TCP stream carries one request. Once we
    // see a polling request, the whole stream (handshake to FIN) is polling noise.
    if (p.method && POLLING_PATHS.includes((p.uri || "").split("?")[0]) && p.stream !== null) {
      admin.pollStreams.add(p.stream);
      body.querySelectorAll(`tr[data-stream="${p.stream}"]`).forEach((row) => row.classList.add("poll"));
    }
    body.prepend(packetRow(p));
  });
  while (body.children.length > MAX_PACKET_ROWS) body.lastElementChild.remove();
}

function packetRow(p) {
  const tr = el("tr", p.method || p.status ? "http-row" : p.arp ? "arp-row" : "");
  if (p.stream !== null) {
    tr.dataset.stream = p.stream;
    if (admin.pollStreams.has(p.stream)) tr.classList.add("poll");
  }
  const src = p.sport ? `${p.src}:${p.sport}` : p.src;
  const dst = p.dport ? `${p.dst}:${p.dport}` : p.dst || "broadcast";
  tr.append(
    el("td", "mono num dim", p.number),
    el("td", "mono dim", timeOfDay(p.time, true)),
    el("td", "mono", src),
    el("td", "mono", dst),
    el("td", "mono", p.proto),
    el("td", "mono num", p.length)
  );

  const info = el("td", "info");
  info.append(el("div", "mono", p.info));
  if (p.json.length) {
    // request bodies in full (that's where credentials travel); responses shortened
    const members = p.method ? p.json : p.json.slice(0, MAX_RESPONSE_MEMBERS);
    const more = p.json.length - members.length;
    const exposed = p.json.some((m) => /^password:/i.test(m));
    const line = el("div", exposed ? "body-line exposed" : "body-line");
    if (exposed) line.append(el("span", "code-tag warn", "cleartext password"));
    line.append(document.createTextNode(members.join("  ·  ") + (more > 0 ? `  · … ${more} more` : "")));
    info.append(line);
  }
  tr.append(info);
  return tr;
}

function bindCapture() {
  $("ifaceSelect").addEventListener("change", (e) => {
    try {
      localStorage.setItem("lockedroom.iface", e.target.value);
    } catch (_) {
      // storage unavailable
    }
  });

  $("capStart").addEventListener("click", async () => {
    const res = await call("/api/capture/start", { method: "POST", body: { interface: $("ifaceSelect").value } });
    if (!res.ok) flash(res.data.error || "Couldn't start the capture.");
    else renderCaptureStatus(res.data);
  });

  $("hidePollPackets").addEventListener("change", (e) => {
    $("pktWrap").classList.toggle("hide-polling", e.target.checked);
  });

  $("capStop").addEventListener("click", async () => {
    const res = await call("/api/capture/stop", { method: "POST" });
    renderCaptureStatus(res.data);
  });
}

/* -- start ----------------------------------------------------------------- */

function init() {
  bindControls();
  bindCapture();
  $("reqFilters").addEventListener("input", refreshRequests);
  $("reqFilters").addEventListener("submit", (e) => e.preventDefault());

  const empty = el("tr");
  const td = el("td", "empty", "Start a capture to see packets.");
  td.colSpan = 7;
  empty.append(td);
  $("pktRows").append(empty);

  refreshOverview();
  refreshRequests();
  refreshCapture();
  setInterval(refreshOverview, OVERVIEW_MS);
  setInterval(refreshRequests, REQUESTS_MS);
  setInterval(refreshPackets, PACKETS_MS);
}

init();
