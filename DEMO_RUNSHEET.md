# Demo runsheet — The Locked Room (20 minutes)

A click-by-click plan so the live demo hits every HTTP scenario in order and
nothing is improvised. Rehearse it once end to end before the jury session.

## Roles (3 people)

- **Driver A** — server laptop. Runs `server.py`, drives the **admin
  dashboard** (localhost:8001) and narrates the Wireshark side.
- **Player 1** — Team A browser window. Does the Team A actions.
- **Player 2** — Team B browser window. Does the Team B actions.

On one laptop it still works: open Team A in a normal Chrome window and Team B
in a **private window** (two tabs in the same window share one login).

## Before the jury walks in (checklist)

- [ ] `cd Website\escape_room` then `python server.py` — note the two URLs it prints.
- [ ] Physical-machine setup: port 8000 allowed through the firewall (one-off,
      see README). Players can `ping <server-ip>`.
- [ ] Team A window open at `http://<server-ip>:8000/`, Team B window open.
- [ ] Admin dashboard open at `http://localhost:8001/`.
- [ ] Dashboard → **Packets** → adapter selected → **Start capture** (Wi-Fi for
      physical laptops, loopback if demoing on one machine).
- [ ] **Answer sheet** on the dashboard visible to the drivers, so you solve
      instantly and don't waste demo time guessing.
- [ ] MITM: `captures/normal.pcap` and `captures/attack.pcap` already recorded
      and open in Wireshark tabs (see "MITM: show it safely" below).
- [ ] Zoom the browser to ~125% so the jury can read it.

## Timed script (~20 min)

**0:00 – 2:00 · Overview (slide 1–2).** One sentence on the idea: a two-player
escape room where the server is the sole authority and each team only gets
half the clues, so they must cooperate over HTTP. Show the architecture slide.

**2:00 – 4:00 · Sign-in + seats.** Player 1 signs in to Team A, Player 2 to
Team B. Point out: the clock starts only when both seats fill; passwords are
stored as salted PBKDF2 hashes, not encrypted (open `database/users.json` to
show no plaintext).

**4:00 – 10:00 · The five HTTP scenarios + status codes.** Play in order and
*call out the status code* each time (watch the dashboard's request log):

| Step | Action | Say |
|---|---|---|
| 1 Number lock | Player A submits the answer | "POST /api/action → **200**, SUCCESS" |
| — wrong guess | submit a wrong number first | "still **200** — the request was valid, the guess wasn't" |
| — empty box | submit empty | "**400 Bad Request**" |
| 2 Hidden key | Player B reads their note, searches | cross-team clue: B's note, A can't see it |
| — locked step | A clicks door before the key | "**403 Forbidden** — steps are ordered" |
| 3 Doors | A reads numeral note, opens door | "**200**" |
| 4 Security panel | A+B combine their colour halves | cooperation again |
| — alarm 3× | enter wrong colours 3 times | "**423 Locked**, panel disabled 30s" |
| 5 Final code | each enters the other's digits | "+300, exit unlocks" |
| Escape | click **Try the exit** | "**200**, escaped" |

Then show the two **injected** codes from the dashboard:
- Tick **Maintenance mode** → any player action returns **503**, styled page.
- Untick it, click **Fail next action** → next move returns **500**.
- Mention **404** (open `/anything`), **405** (`GET /api/action`), **429** (spam
  clicks), **302** (open `/game.html` logged out), **401** (wrong password),
  **409** (take a seat that's held), **201** (sign up).

**10:00 – 14:00 · Wireshark analysis.** On the dashboard's **Packets** panel,
show live capture: the TCP handshake, the HTTP POST, the JSON body. Point at the
login packet tagged **cleartext password** — "over HTTP, the password is right
there on the wire." Then switch to Wireshark itself and `Follow HTTP Stream`
on a login to show the full request/response.

**14:00 – 17:00 · Bonus: QUERY + MITM.** 
- QUERY: in the request log, change the status filter — explain the filter is
  sent with the `QUERY` method (body like POST, safe like GET). Optionally run
  the `curl -X QUERY ...` line from the README.
- MITM: show `mitm_analysis.py compare` output and the Wireshark ARP view
  (server IP → two MACs), then the dashboard's **ARP watch** alert firing.

**17:00 – 20:00 · Code review + questions.** Open the files; use
`CODE_REVIEW_NOTES.md` to answer. Likely questions are listed there.

## MITM: show it safely

**Recommendation: demo it from saved captures, not live.** Record
`normal.pcap` and `attack.pcap` on your hotspot the night before (steps in
`SESSION3_MITM.md`), and in the session just run `compare` and show the
Wireshark views. Live ARP spoofing in a 20-minute slot is a needless risk: it
depends on the hotspot, Ettercap, and timing all working on the day. Only go
live if you've rehearsed it twice and have the saved captures as a fallback.

## If something breaks

- **A client can't reach the server:** firewall or Wi-Fi isolation. Fall back
  to two browser windows on the server laptop (`localhost:8000`) — the demo is
  identical.
- **Clock ran out mid-demo:** dashboard → **Reset game** (works any time).
- **Capture shows nothing:** wrong adapter — pick Wi-Fi for laptops, loopback
  for one machine; restart the capture.
- **Someone's seat is "taken" after a crash:** dashboard → **Free seat**.
