#!/usr/bin/env python3
"""
MITM capture + analysis helper (Session 3)
==========================================
A thin wrapper around tshark (Wireshark's command-line tool) for the
man-in-the-middle part of the lab. It does three things:

  record   - capture traffic to a .pcap file for a fixed number of seconds
  analyze  - read one .pcap and summarise it: ARP table, HTTP requests,
             and any cleartext credentials it can see
  compare  - put a "normal" capture next to an "attack" capture and point
             out exactly what changed (the server's MAC, new ARP replies,
             and whether the capture point could suddenly read the login)

This is an *analysis* tool. It does not perform any attack - the spoofing
itself is done with a standard tool (Ettercap) as described in
SESSION3_MITM.md. Everything here only reads packets.

ONLY run this on a network you control (your own phone hotspot with just the
three lab laptops on it), never on university or shared Wi-Fi.

Usage:
    python mitm_analysis.py interfaces
    python mitm_analysis.py record normal --iface 2 --seconds 30
    python mitm_analysis.py record attack --iface 2 --seconds 30
    python mitm_analysis.py analyze captures/attack.pcap
    python mitm_analysis.py compare captures/normal.pcap captures/attack.pcap

"--iface" takes the number or the \\Device\\... id shown by "interfaces".
Capture needs Npcap (installed with Wireshark) and, usually, to be run from
a terminal opened with "Run as administrator".
"""

import argparse
import os
import subprocess
import sys
from collections import Counter, defaultdict

from capture import find_tshark  # reuse the same tshark lookup as the dashboard

PLAYER_PORT = 8000
CAPTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures")
CAPTURE_FILTER = f"tcp port {PLAYER_PORT} or arp"

# fields pulled from each packet, in order
FIELDS = [
    "frame.number", "frame.time_epoch",
    "eth.src", "eth.dst",
    "ip.src", "ip.dst",
    "arp.opcode", "arp.src.proto_ipv4", "arp.src.hw_mac", "arp.dst.proto_ipv4",
    "tcp.srcport", "tcp.dstport",
    "http.request.method", "http.request.uri", "http.response.code",
    "json.member_with_value", "_ws.col.protocol", "_ws.col.info",
]
AGG = "|"


def tshark_or_exit():
    path = find_tshark()
    if not path:
        sys.exit("tshark was not found. Install Wireshark, or set TSHARK_PATH to tshark.exe.")
    return path


def resolve_iface(tshark, iface):
    """Accept either a tshark number (from -D) or a full device id."""
    listing = subprocess.run(
        [tshark, "-D"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    ).stdout.splitlines()
    numbered = {}
    for line in listing:
        num, _, rest = line.strip().partition(". ")
        device = rest.split(" (")[0] if " (" in rest else rest
        if num.isdigit():
            numbered[num] = device
    return numbered.get(str(iface), iface)


def cmd_interfaces(args):
    tshark = tshark_or_exit()
    print(subprocess.run([tshark, "-D"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout.rstrip())
    print("\nPick the adapter your laptops use (Wi-Fi), by its number.")


def cmd_record(args):
    tshark = tshark_or_exit()
    if args.iface is None:
        sys.exit("Give --iface (see 'python mitm_analysis.py interfaces').")
    os.makedirs(CAPTURE_DIR, exist_ok=True)
    out = os.path.join(CAPTURE_DIR, f"{args.label}.pcap")
    device = resolve_iface(tshark, args.iface)

    print(f"Capturing '{CAPTURE_FILTER}' on {device} for {args.seconds}s -> {out}")
    print("Generate traffic now (sign in and play a round).")
    result = subprocess.run(
        [tshark, "-i", device, "-f", CAPTURE_FILTER, "-a", f"duration:{args.seconds}", "-w", out]
    )
    if result.returncode != 0:
        sys.exit("tshark failed. On Windows, run this from an administrator terminal.")
    print(f"Saved {out}. Open it in Wireshark, or run:  python mitm_analysis.py analyze {out}")


def read_packets(tshark, pcap):
    if not os.path.isfile(pcap):
        sys.exit(f"No such file: {pcap}")
    cmd = [tshark, "-r", pcap, "-n", "-T", "fields",
           "-E", "separator=/t", "-E", "occurrence=a", "-E", f"aggregator={AGG}",
           "-d", f"tcp.port=={PLAYER_PORT},http"]
    for field in FIELDS:
        cmd += ["-e", field]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    packets = []
    for line in out.stdout.splitlines():
        values = line.split("\t")
        if len(values) != len(FIELDS):
            continue
        raw = dict(zip(FIELDS, values))
        packets.append({k: (v.split(AGG)[0] if k != "json.member_with_value" else v) for k, v in raw.items()})
    return packets


def analyze(packets):
    """Return (arp_table, conflicts, http_requests, credentials, protocols)."""
    arp_table = defaultdict(set)   # ip -> {mac, ...}
    for p in packets:
        if p["arp.src.proto_ipv4"] and p["arp.src.hw_mac"]:
            arp_table[p["arp.src.proto_ipv4"]].add(p["arp.src.hw_mac"])
    conflicts = {ip: macs for ip, macs in arp_table.items() if len(macs) > 1}

    http_requests, credentials = [], []
    for p in packets:
        if p["http.request.method"]:
            http_requests.append({
                "src": p["ip.src"], "dst": p["ip.dst"],
                "method": p["http.request.method"], "uri": p["http.request.uri"],
            })
        members = [m for m in p["json.member_with_value"].split(AGG) if m]
        user = next((m.split(":", 1)[1] for m in members if m.lower().startswith("username:")), None)
        pwd = next((m.split(":", 1)[1] for m in members if m.lower().startswith("password:")), None)
        if pwd:
            credentials.append({"src": p["ip.src"], "dst": p["ip.dst"], "username": user, "password": pwd})

    protocols = Counter(p["_ws.col.protocol"] for p in packets if p["_ws.col.protocol"])
    return arp_table, conflicts, http_requests, credentials, protocols


def print_analysis(pcap, data):
    arp_table, conflicts, http_requests, credentials, protocols = data
    print(f"\n=== {os.path.basename(pcap)} ===")
    print("Protocols:", ", ".join(f"{k} {v}" for k, v in protocols.most_common()) or "none")

    print("\nARP table (who claims to be each IP):")
    for ip, macs in sorted(arp_table.items()):
        flag = "  <-- CONFLICT: two MACs claim this IP" if len(macs) > 1 else ""
        print(f"  {ip:<16} {', '.join(sorted(macs))}{flag}")
    if not arp_table:
        print("  (no ARP seen)")

    print(f"\nHTTP requests seen: {len(http_requests)}")
    for r in http_requests[:12]:
        print(f"  {r['src']} -> {r['dst']}  {r['method']} {r['uri']}")
    if len(http_requests) > 12:
        print(f"  ... and {len(http_requests) - 12} more")

    print(f"\nCleartext credentials readable from this capture: {len(credentials)}")
    for c in credentials:
        print(f"  {c['src']} -> {c['dst']}   username={c['username']}  password={c['password']}")
    if conflicts:
        print("\n**  ARP conflict present - this is the signature of ARP spoofing.  **")
    return conflicts, credentials


def cmd_analyze(args):
    tshark = tshark_or_exit()
    print_analysis(args.pcap, analyze(read_packets(tshark, args.pcap)))


def cmd_compare(args):
    tshark = tshark_or_exit()
    normal = analyze(read_packets(tshark, args.normal))
    attack = analyze(read_packets(tshark, args.attack))
    n_conflicts, n_creds = print_analysis(args.normal, normal)
    a_conflicts, a_creds = print_analysis(args.attack, attack)

    print("\n=== What changed ===")
    n_arp, a_arp = normal[0], attack[0]
    changed = False
    for ip in sorted(set(n_arp) | set(a_arp)):
        before, after = n_arp.get(ip, set()), a_arp.get(ip, set())
        if before != after and before and after:
            print(f"  {ip}: MAC {', '.join(before)} -> {', '.join(after)}")
            changed = True
    new_macs = {m for ms in a_arp.values() for m in ms} - {m for ms in n_arp.values() for m in ms}
    if new_macs:
        print(f"  New MAC address(es) on the wire during the attack: {', '.join(sorted(new_macs))}")
        changed = True
    if not changed:
        print("  No ARP change detected. If the attack ran, check you captured on the right adapter.")

    print(f"\n  Credentials visible - normal: {len(n_creds)}, attack: {len(a_creds)}")
    if len(a_creds) > len(n_creds):
        print("  The attack capture could read the login that the normal capture could not.")
    print("\nDrop the ARP-conflict screenshot and the credential line into SESSION3_MITM.md.")


def main():
    parser = argparse.ArgumentParser(description="MITM capture + analysis helper (Session 3).")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("interfaces", help="list capture adapters").set_defaults(func=cmd_interfaces)

    rec = sub.add_parser("record", help="capture to captures/<label>.pcap")
    rec.add_argument("label", help="name for this capture, e.g. normal or attack")
    rec.add_argument("--iface", help="adapter number or device id (see 'interfaces')")
    rec.add_argument("--seconds", type=int, default=30)
    rec.set_defaults(func=cmd_record)

    an = sub.add_parser("analyze", help="summarise one capture")
    an.add_argument("pcap")
    an.set_defaults(func=cmd_analyze)

    cmp = sub.add_parser("compare", help="diff a normal capture against an attack capture")
    cmp.add_argument("normal")
    cmp.add_argument("attack")
    cmp.set_defaults(func=cmd_compare)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
