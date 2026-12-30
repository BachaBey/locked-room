# Session 3 — Man-in-the-Middle on The Locked Room

This session adds an attacker machine to the setup and shows how, on plain
HTTP, that machine can place itself between a player and the server, read the
login password, and watch the game traffic — then how the project's own
dashboard detects it.

> **Scope and ethics.** Run this **only** on a network you fully control: a
> phone hotspot with just the three lab laptops (server, player, attacker) on
> it. ARP spoofing disrupts other users and is not yours to run on the
> university network or any shared Wi-Fi. Everything below targets your own
> machines on your own hotspot, for this assignment.

## 1. Topology

Three Windows laptops on one hotspot:

```
   Player laptop  ──┐
                    │        (same Wi-Fi / hotspot)
   Server laptop  ──┼──  python server.py  ->  http://<server-ip>:8000/
                    │
   Attacker laptop ─┘        Ettercap + Wireshark
```

Find each laptop's IP with `ipconfig` (look at the hotspot adapter). Write
them down — you'll need them in the commands and the report:

| Role | IP | MAC (`getmac /v`) |
|---|---|---|
| Server | `__________` | `__________` |
| Player | `__________` | `__________` |
| Attacker | `__________` | `__________` |
| Hotspot gateway | `__________` | `__________` |

Check reachability before anything else: from the attacker laptop,
`ping <server-ip>` and `ping <player-ip>`.

## 2. Why the attack works here

- The game runs over **HTTP**, not HTTPS, so nothing on the path is encrypted.
- Login sends the password in the request body: the dashboard already labels
  it **cleartext password**. On the wire it is literally `password:<value>`.
- Devices find each other's MAC with **ARP**, which has no authentication. A
  laptop can send unsolicited ARP replies claiming "the server's IP is at *my*
  MAC", and the others believe it. That is **ARP spoofing**, and it is how the
  attacker gets into the middle.

## 3. Capture the NORMAL case first (evidence "before")

On the **server laptop**, run the game and, on the **player laptop**, sign in
and play a few moves so there is real traffic.

On whichever laptop you capture from (the attacker laptop is a good choice, so
the "before/after" is from one viewpoint), record for 30 seconds:

```
python mitm_analysis.py interfaces
python mitm_analysis.py record normal --iface <wifi-number> --seconds 30
```

(Run the terminal **as administrator** so Npcap can capture.) While it runs,
sign in on the player laptop. Then:

```
python mitm_analysis.py analyze captures/normal.pcap
```

Before the attack, the attacker's capture should show **no** login
credentials (the switch/AP only sends it the player↔server traffic that is
actually addressed through it), and each IP maps to a single MAC.

## 4. Run the attack (ARP spoofing with Ettercap)

Ettercap is the standard, well-documented MITM tool; install the Windows
build from the Ettercap project. Do this on the **attacker laptop**, on your
hotspot only.

1. Open **Ettercap** (GUI). Choose the hotspot network interface and start
   unified sniffing.
2. **Scan for hosts**, then open the host list. Add the **server IP** to
   *Target 1* and the **player IP** to *Target 2*.
3. Start **ARP poisoning** with "sniff remote connections" enabled.

Ettercap now tells the player "I'm the server" and the server "I'm the
player", so their packets flow through the attacker laptop. Because it forwards
them on, both sides keep working and notice nothing — that is the point of a
MITM.

Leave the player playing while the poisoning runs.

## 5. Capture the ATTACK case (evidence "after")

With the poisoning active, record again from the **same laptop and adapter**:

```
python mitm_analysis.py record attack --iface <wifi-number> --seconds 30
```

Have the player **log out and back in** during this window, so a fresh login
(with the password) crosses the attacker. Then compare the two captures:

```
python mitm_analysis.py compare captures/normal.pcap captures/attack.pcap
```

You should see:

- the **server IP now mapping to two MACs** (the real one and the attacker's)
  — the ARP-spoofing signature;
- the attacker's MAC listed as a **new MAC on the wire**;
- **credentials readable in the attack capture but not the normal one.**

Also open both files in **Wireshark** for your screenshots:

- Filter `arp` — show the forged ARP replies binding the server IP to the
  attacker MAC. Wireshark itself flags "duplicate use of <ip> detected".
- Filter `http.request.method == "POST" && http contains "password"` — show
  the login, then **Follow → HTTP Stream** to show the password in clear text.

Stop the ARP poisoning in Ettercap when you're done so the network settles.

## 6. Detection — your own dashboard catches it

This is the strong presentation point: the project detects the very attack you
just ran. On the **server laptop**, open the control room at
`http://localhost:8001/`, go to **Packets**, select the hotspot adapter and
**Start capture**. During the poisoning, the **ARP watch** panel raises:

> **Possible ARP spoofing.** `<server-ip>` moved from `<real-mac>` to
> `<attacker-mac>`

because it sees the server IP's MAC change. Screenshot that too.

## 7. The four deliverables, answered

Fill the blanks from your own run; the screenshots are your evidence.

**1. Extended architecture.** Added an attacker laptop on the hotspot
alongside the server and the two players (topology in §1).

**2. MITM demonstrated.** ARP spoofing with Ettercap, redirecting traffic
between the player (`<player-ip>`) and the server (`<server-ip>`) through the
attacker (`<attacker-ip>`). Screenshots: Ettercap targets + poisoning,
`mitm_analysis.py compare` output, Wireshark ARP and HTTP-stream views.

**3. Wireshark analysis.** `normal.pcap` (no credentials visible, one MAC per
IP) vs `attack.pcap` (server IP bound to two MACs, login password in clear
text). The `compare` command prints the exact differences.

**4. Explanation.**
- *How did the attacker get in the middle?* By ARP spoofing: it sent forged
  ARP replies so the player cached the attacker's MAC for the server's IP (and
  vice-versa), so both sides sent their frames to the attacker, which forwarded
  them on.
- *What could the attacker observe?* Everything, because it is HTTP: the login
  **username and password in clear text**, the `session_id` cookie (which it
  could replay to impersonate the player), every game action and the server's
  replies.
- *What changed vs normal communication?* Nothing visible to the players — the
  game kept working. On the wire: the server IP suddenly answered from two
  different MAC addresses, extra ARP replies appeared, and the login the
  attacker could not read before was now in its capture.

## 8. Mitigation (worth a sentence in the presentation)

The attack succeeds because the traffic is unencrypted. **HTTPS** (slide 3:
"HTTP protected using encryption") would leave the attacker still able to
redirect the packets, but unable to read the password or the cookie — they'd
see only ciphertext. Static ARP entries or switch port security reduce the
spoofing itself. This is exactly why real login pages are never plain HTTP.
