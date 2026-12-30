"""
Live packet capture for the admin dashboard.

Wireshark itself has no API, but it ships with tshark, its command-line
version. We run tshark as a subprocess, ask it to print selected fields of
every packet as one tab-separated line, and parse those lines here. That way
the dashboard shows exactly what Wireshark's own dissectors decode.

Also keeps an ARP table (IP -> MAC) and raises an alert when an IP's MAC
changes or one MAC claims several IPs - the usual footprints of ARP spoofing.
"""

import os
import shutil
import subprocess
import threading
import time
from collections import deque

# (our name, tshark field)
FIELDS = [
    ("number", "frame.number"),
    ("time", "frame.time_epoch"),
    ("src", "ip.src"),
    ("sport", "tcp.srcport"),
    ("dst", "ip.dst"),
    ("dport", "tcp.dstport"),
    ("proto", "_ws.col.protocol"),
    ("length", "frame.len"),
    ("stream", "tcp.stream"),
    ("method", "http.request.method"),
    ("uri", "http.request.uri"),
    ("status", "http.response.code"),
    ("eth_src", "eth.src"),
    ("arp_op", "arp.opcode"),
    ("arp_ip", "arp.src.proto_ipv4"),
    ("arp_mac", "arp.src.hw_mac"),
    ("json", "json.member_with_value"),
    ("info", "_ws.col.info"),
]
AGGREGATOR = "|"  # joins repeated fields, e.g. several JSON members in one body

# tshark -D also lists extcap pseudo-interfaces we can't usefully capture on
EXTCAP_NAMES = {"etwdump", "ciscodump", "sshdump", "udpdump", "wifidump", "randpkt", "sdjournal", "dpauxmon"}

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # don't flash a console on Windows


def find_tshark():
    candidates = [
        os.environ.get("TSHARK_PATH"),
        shutil.which("tshark"),
        r"C:\Program Files\Wireshark\tshark.exe",
        r"C:\Program Files (x86)\Wireshark\tshark.exe",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class Capture:
    def __init__(self, port, max_packets=3000):
        self.port = port
        self.tshark = find_tshark()
        self.capture_filter = f"tcp port {port} or arp or icmp"
        self._lock = threading.Lock()
        self._proc = None
        self._packets = deque(maxlen=max_packets)
        self._next_id = 1
        self._interfaces = None
        self.interface = None
        self.error = None
        self.arp_table = {}  # ip -> {"mac", "seen"}
        self.alerts = deque(maxlen=50)

    # -- control ----------------------------------------------------------
    def interfaces(self):
        if not self.tshark:
            return []
        if self._interfaces is None:
            out = subprocess.run(
                [self.tshark, "-D"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, creationflags=NO_WINDOW,
            ).stdout
            found = []
            for line in out.splitlines():
                _, _, rest = line.strip().partition(". ")
                if not rest:
                    continue
                device, label = rest, rest
                if rest.endswith(")") and " (" in rest:
                    device, _, label = rest[:-1].partition(" (")
                if device not in EXTCAP_NAMES:
                    found.append({"id": device, "label": label})
            self._interfaces = found
        return self._interfaces

    def start(self, interface):
        if not self.tshark:
            raise RuntimeError("tshark was not found. Install Wireshark or set TSHARK_PATH.")
        self.stop()
        cmd = [
            self.tshark, "-i", interface, "-l", "-n",
            "-f", self.capture_filter,
            "-d", f"tcp.port=={self.port},http",  # 8000 isn't a default HTTP port in Wireshark
            "-T", "fields", "-E", "separator=/t", "-E", "occurrence=a", "-E", f"aggregator={AGGREGATOR}",
        ]
        for _, field in FIELDS:
            cmd += ["-e", field]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=NO_WINDOW,
        )
        with self._lock:
            self._proc = proc
            self.interface = interface
            self.error = None
        threading.Thread(target=self._read_packets, args=(proc,), daemon=True).start()
        threading.Thread(target=self._read_errors, args=(proc,), daemon=True).start()

    def stop(self):
        with self._lock:
            proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    @property
    def running(self):
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    # -- reading tshark output -------------------------------------------
    def _read_packets(self, proc):
        for line in proc.stdout:
            packet = self._parse(line.rstrip("\r\n"))
            if packet:
                with self._lock:
                    packet["id"] = self._next_id
                    self._next_id += 1
                    self._packets.append(packet)

    def _read_errors(self, proc):
        lines = []
        for line in proc.stderr:
            line = line.strip()
            if not line or line.startswith("Capturing on") or "captured" in line:
                continue
            lines.append(line)
            with self._lock:
                if self._proc is proc or self._proc is None:
                    self.error = " ".join(lines[-3:])

    def _parse(self, line):
        values = line.split("\t")
        if len(values) != len(FIELDS):
            return None
        raw = dict(zip((name for name, _ in FIELDS), values))
        first = {k: v.split(AGGREGATOR)[0] for k, v in raw.items()}

        when = float(first["time"] or 0)
        packet = {
            "number": _int(first["number"]),
            "time": when,
            "src": first["src"] or first["arp_ip"] or first["eth_src"],
            "sport": _int(first["sport"]),
            "dst": first["dst"],
            "dport": _int(first["dport"]),
            "proto": first["proto"],
            "length": _int(first["length"]),
            "stream": _int(first["stream"]),
            "method": first["method"],
            "uri": first["uri"],
            "status": _int(first["status"]),
            "json": [m for m in raw["json"].split(AGGREGATOR) if m],
            "arp": bool(first["arp_op"]),
            "info": raw["info"],
        }
        if packet["arp"] and first["arp_ip"] and first["arp_mac"]:
            self._watch_arp(first["arp_ip"], first["arp_mac"], when)
        return packet

    def _watch_arp(self, ip, mac, when):
        with self._lock:
            known = self.arp_table.get(ip)
            if known and known["mac"] != mac:
                self.alerts.append({
                    "time": when,
                    "kind": "mac-changed",
                    "message": f"{ip} moved from {known['mac']} to {mac}",
                })
            others = [other for other, entry in self.arp_table.items() if entry["mac"] == mac and other != ip]
            if others and (not known or known["mac"] != mac):
                self.alerts.append({
                    "time": when,
                    "kind": "shared-mac",
                    "message": f"{mac} now claims {ip} as well as {', '.join(others)}",
                })
            self.arp_table[ip] = {"mac": mac, "seen": when}

    # -- queries ------------------------------------------------------------
    def packets_since(self, since_id, limit=300):
        with self._lock:
            fresh = [p for p in self._packets if p["id"] > since_id]
        return fresh[-limit:]

    def status(self):
        running = self.running
        with self._lock:
            return {
                "available": self.tshark is not None,
                "tshark": self.tshark,
                "running": running,
                "interface": self.interface,
                "filter": self.capture_filter,
                "error": self.error,
                "packets": self._next_id - 1,
                "arp": [{"ip": ip, **entry} for ip, entry in sorted(self.arp_table.items())],
                "alerts": list(self.alerts),
            }
