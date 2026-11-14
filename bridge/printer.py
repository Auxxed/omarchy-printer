#!/usr/bin/python3 -I
"""What the printer is doing, as one line of JSON.

    printer.py status [--queue NAME] [--uri ipp://host:631/path]
    printer.py cancel JOB_ID [--queue NAME]
    printer.py print /absolute/file [--gray] [--copy] [--hold] [--queue NAME]

`status` asks three places and never changes anything:

  * CUPS on this computer (over its local socket) for the queue, whether it
    is paused, and the jobs that are waiting;
  * the printer itself, over IPP, for its state, ink and loaded paper;
  * the printer's scanner, over eSCL, for the glass and the feeder.

The printer is found once through the queue's device address (ippfind for a
dnssd:// one). The answer is printed as "uri" so the caller can hand it back
with --uri and skip the lookup next time.

Everything is plain HTTP on the local network, on purpose: this is the same
unencrypted IPP the print queue itself uses, and it only reads.

`cancel` removes one of the user's own jobs through /usr/bin/cancel.

`print` hands one file to /usr/bin/lp: a PDF, picture or text file that is a
regular file of a sane size. --gray prints without colour ink, --copy prints
a scan at its real size instead of fitting it to the page, --hold queues the
job without printing it (used by the tests).

Standard library only. Nothing is written to disk.
"""

import sys

sys.dont_write_bytecode = True

import http.client
import json
import os
import re
import socket
import stat
import struct
import subprocess
import urllib.parse

LPSTAT = "/usr/bin/lpstat"
IPPFIND = "/usr/bin/ippfind"
CANCEL = "/usr/bin/cancel"
LP = "/usr/bin/lp"
CUPS_SOCKET = "/run/cups/cups.sock"

QUEUE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,127}$")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")
PATH_RE = re.compile(r"^/[A-Za-z0-9_./\-]{0,200}$")

MAX_BODY = 512 * 1024
MAX_TEXT = 256
MAX_JOBS = 20
MAX_INKS = 12
SCAN_SUFFIXES = (".jpg", ".jpeg", ".png", ".pdf")
PRINT_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".txt")
MAX_PRINT_BYTES = 256 * 1024 * 1024

OP_GET_JOBS = 0x000A
OP_GET_PRINTER_ATTRIBUTES = 0x000B

PRINTER_ATTRS = [
    "printer-state", "printer-state-reasons", "printer-state-message",
    "printer-is-accepting-jobs", "printer-make-and-model", "printer-info",
    "marker-names", "marker-levels", "marker-colors", "marker-types", "marker-low-levels",
    "media-ready", "queued-job-count",
]
JOB_ATTRS = [
    "job-id", "job-name", "job-state", "job-state-reasons", "job-originating-user-name",
    "job-media-sheets-completed", "time-at-creation",
]
STATES = {3: "idle", 4: "processing", 5: "stopped"}
JOB_STATES = {3: "pending", 4: "held", 5: "processing", 6: "stopped", 7: "canceled", 8: "aborted", 9: "completed"}


# ------------------------------------------------------------------ helpers

def text(value, limit=MAX_TEXT):
    """A bounded, single-line string with control characters dropped."""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    value = "" if value is None else str(value)
    return "".join(ch for ch in value if ch.isprintable())[:limit]


def run(argv, timeout=6):
    """stdout of a fixed, absolute program; "" on any failure."""
    env = {"LC_ALL": "C", "PATH": "/usr/bin", "HOME": os.environ.get("HOME", "/")}
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout[:65536].decode("utf-8", "replace")


# ---------------------------------------------------------------------- IPP

def ipp_attr(tag, name, value):
    name = name.encode()
    value = value if isinstance(value, bytes) else str(value).encode()
    return struct.pack(">BH", tag, len(name)) + name + struct.pack(">H", len(value)) + value


def ipp_encode(operation, uri, requested, extra=()):
    """A minimal IPP 2.0 request: charset, language, target, what to return."""
    out = struct.pack(">HHI", 0x0200, operation, 1) + b"\x01"
    out += ipp_attr(0x47, "attributes-charset", "utf-8")
    out += ipp_attr(0x48, "attributes-natural-language", "en")
    out += ipp_attr(0x45, "printer-uri", uri)
    for tag, name, value in extra:
        out += ipp_attr(tag, name, value)
    for i, keyword in enumerate(requested):
        out += ipp_attr(0x44, "requested-attributes" if i == 0 else "", keyword)
    return out + b"\x03"


def ipp_value(tag, raw):
    if tag in (0x21, 0x23):
        return struct.unpack(">i", raw)[0] if len(raw) == 4 else None
    if tag == 0x22:
        return raw == b"\x01"
    if tag in (0x35, 0x36):
        # textWithLanguage / nameWithLanguage: language, then the text.
        if len(raw) < 4:
            return ""
        lang = struct.unpack(">H", raw[:2])[0]
        return text(raw[4 + lang:])
    if 0x40 <= tag <= 0x49:
        return text(raw)
    return None


def ipp_decode(data):
    """(status, groups). Each group is (delimiter tag, {name: [values]}).

    Collections are stepped over: nothing asked for here is one.
    """
    if len(data) < 9:
        raise ValueError("short IPP reply")
    status = struct.unpack(">H", data[2:4])[0]
    groups, attrs, last, depth, pos = [], None, None, 0, 8
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            attrs, last, depth = {}, None, 0
            groups.append((tag, attrs))
            continue
        if pos + 2 > len(data):
            raise ValueError("truncated IPP reply")
        nlen = struct.unpack(">H", data[pos:pos + 2])[0]
        name = data[pos + 2:pos + 2 + nlen].decode("ascii", "replace")
        pos += 2 + nlen
        if pos + 2 > len(data):
            raise ValueError("truncated IPP reply")
        vlen = struct.unpack(">H", data[pos:pos + 2])[0]
        raw = data[pos + 2:pos + 2 + vlen]
        pos += 2 + vlen
        if len(raw) != vlen or attrs is None:
            raise ValueError("truncated IPP reply")
        if tag == 0x34:
            depth += 1
            continue
        if tag == 0x37:
            depth = max(0, depth - 1)
            continue
        if depth:
            continue
        if nlen:
            last = attrs.setdefault(name[:64], [])
        if last is not None and len(last) < 64:
            last.append(ipp_value(tag, raw))
    return status, groups


class UnixConnection(http.client.HTTPConnection):
    """HTTP over a unix socket, for CUPS on this computer."""

    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def http_exchange(conn, method, path, body=None, content_type=None):
    headers = {"Connection": "close"}
    if content_type:
        headers["Content-Type"] = content_type
    try:
        conn.request(method, path, body=body, headers=headers)
        reply = conn.getresponse()
        if reply.status != 200:
            raise OSError("HTTP %d" % reply.status)
        data = reply.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise OSError("reply too large")
        return data
    finally:
        conn.close()


def ipp_call(conn, path, request):
    status, groups = ipp_decode(http_exchange(conn, "POST", path, request, "application/ipp"))
    if status >= 0x0400:
        raise OSError("IPP status 0x%04x" % status)
    return groups


def first(attrs, name, default=None):
    values = attrs.get(name) or []
    return values[0] if values and values[0] is not None else default


def group(groups, tag):
    for found, attrs in groups:
        if found == tag:
            return attrs
    return {}


# --------------------------------------------------------------------- CUPS

def queues():
    """({queue: device uri}, default queue) from lpstat."""
    found = {}
    for line in run([LPSTAT, "-v"]).splitlines():
        match = re.match(r"^device for ([^:\s]+):\s*(\S+)", line)
        if match and QUEUE_RE.match(match.group(1)) and len(found) < 32:
            found[match.group(1)] = match.group(2)[:512]
    default = ""
    match = re.search(r"^system default destination:\s*(\S+)", run([LPSTAT, "-d"]), re.M)
    if match and match.group(1) in found:
        default = match.group(1)
    return found, default


def user_name():
    try:
        import pwd
        return text(pwd.getpwuid(os.getuid()).pw_name, 64)
    except (ImportError, KeyError):
        return text(os.environ.get("USER", ""), 64)


def cups_printer(queue):
    uri = "ipp://localhost/printers/" + queue
    request = ipp_encode(OP_GET_PRINTER_ATTRIBUTES, uri, PRINTER_ATTRS)
    return group(ipp_call(UnixConnection(CUPS_SOCKET, 3), "/printers/" + queue, request), 0x04)


def cups_jobs(queue):
    uri = "ipp://localhost/printers/" + queue
    # CUPS only shows a job's name to its owner, so say who is asking.
    extra = [(0x42, "requesting-user-name", user_name()),
             (0x44, "which-jobs", "not-completed"), (0x21, "limit", struct.pack(">i", MAX_JOBS))]
    request = ipp_encode(OP_GET_JOBS, uri, JOB_ATTRS, extra)
    jobs = []
    for tag, attrs in ipp_call(UnixConnection(CUPS_SOCKET, 3), "/printers/" + queue, request):
        job_id = first(attrs, "job-id")
        if tag != 0x02 or not isinstance(job_id, int) or job_id <= 0:
            continue
        jobs.append({
            "id": job_id,
            "name": text(first(attrs, "job-name", ""), 120),
            "state": JOB_STATES.get(first(attrs, "job-state"), "pending"),
            "reasons": [text(r, 64) for r in (attrs.get("job-state-reasons") or [])[:4] if r],
            "user": text(first(attrs, "job-originating-user-name", ""), 64),
            "sheets": max(0, int(first(attrs, "job-media-sheets-completed", 0) or 0)),
            "created": max(0, int(first(attrs, "time-at-creation", 0) or 0)),
        })
    return jobs[:MAX_JOBS]


# ------------------------------------------------------------- the printer

def parse_uri(uri):
    """(host, port, path) of an ipp/ipps/http address, or None."""
    try:
        parts = urllib.parse.urlsplit(str(uri))
        host, port = parts.hostname or "", 631 if parts.port is None else parts.port
    except ValueError:
        return None
    if parts.scheme not in ("ipp", "ipps", "http", "https"):
        return None
    path = parts.path or "/ipp/print"
    if not HOST_RE.match(host) or not PATH_RE.match(path) or not 0 < port < 65536:
        return None
    return host, port, path


def resolve(device_uri):
    """The printer's own IPP address for a queue's device address, or ""."""
    direct = parse_uri(device_uri)
    if direct:
        return "ipp://%s:%d%s" % direct
    try:
        parts = urllib.parse.urlsplit(device_uri)
    except ValueError:
        return ""
    if parts.scheme != "dnssd":
        return ""
    # dnssd://Instance%20Name._ipp._tcp.local/
    match = re.match(r"^(.+)\._(ipps?)\._tcp\.[A-Za-z0-9.\-]+$", urllib.parse.unquote(parts.netloc))
    if not match or len(match.group(1)) > 63:
        return ""
    instance = match.group(1)
    found = run([IPPFIND, "-T", "3", "--name", "^" + re.escape(instance) + "$", "_ipp._tcp", "--print"], 8)
    for line in found.splitlines():
        target = parse_uri(line.strip())
        if target:
            return "ipp://%s:%d%s" % target
    return ""


def printer_attrs(uri):
    host, port, path = parse_uri(uri)
    request = ipp_encode(OP_GET_PRINTER_ATTRIBUTES, "ipp://%s:%d%s" % (host, port, path), PRINTER_ATTRS)
    conn = http.client.HTTPConnection(host, port, timeout=3)
    return group(ipp_call(conn, path, request), 0x04)


def scanner_status(host):
    """{"state", "adf"} from eSCL, or None when there is no scanner."""
    try:
        body = http_exchange(http.client.HTTPConnection(host, 80, timeout=2), "GET", "/eSCL/ScannerStatus")
    except (OSError, http.client.HTTPException, ValueError):
        return None
    body = body.decode("utf-8", "replace")
    state = re.search(r"<pwg:State>\s*([A-Za-z]{1,24})\s*<", body)
    if not state:
        return None
    adf = re.search(r"<scan:AdfState>\s*ScannerAdf([A-Za-z]{1,32})\s*<", body)
    return {"state": state.group(1).lower(), "adf": adf.group(1).lower() if adf else ""}


def inks(attrs):
    names = attrs.get("marker-names") or []
    levels = attrs.get("marker-levels") or []
    colors = attrs.get("marker-colors") or []
    lows = attrs.get("marker-low-levels") or []
    out = []
    for i, name in enumerate(names[:MAX_INKS]):
        level = levels[i] if i < len(levels) and isinstance(levels[i], int) else -1
        color = colors[i] if i < len(colors) and isinstance(colors[i], str) else ""
        low = lows[i] if i < len(lows) and isinstance(lows[i], int) else -1
        out.append({
            "name": text(name, 40),
            # -1 unknown, -2 "some left", -3 "unknown" in IPP; only 0-100 is a level.
            "level": level if 0 <= level <= 100 else -1,
            "colors": re.findall(r"#[0-9A-Fa-f]{6}", color)[:6],
            "low": low if 0 <= low <= 100 else -1,
        })
    return out


def reasons(attrs):
    return [text(r, 64) for r in (attrs.get("printer-state-reasons") or [])[:8] if r and r != "none"]


# -------------------------------------------------------------- scan folder

def scan_dir():
    """Pictures/Scanned, where bin/scan-to-photos saves."""
    home = os.environ.get("HOME", "")
    pictures = os.path.join(home, "Pictures")
    try:
        with open(os.path.join(home, ".config", "user-dirs.dirs"), encoding="utf-8", errors="replace") as fh:
            for line in fh.read(8192).splitlines():
                match = re.match(r'^XDG_PICTURES_DIR="(.+)"\s*$', line)
                if match:
                    value = match.group(1).replace("$HOME", home)
                    if value.startswith("/"):
                        pictures = value
    except OSError:
        pass
    return os.path.join(pictures, "Scanned")


def last_scan(folder):
    """The newest scan in the folder: {"path", "name", "at"} or None."""
    newest = None
    try:
        with os.scandir(folder) as entries:
            for n, entry in enumerate(entries):
                if n >= 5000:
                    break
                if not entry.name.lower().endswith(SCAN_SUFFIXES) or entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    when = entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if newest is None or when > newest[0]:
                    newest = (when, entry.name)
    except OSError:
        return None
    if newest is None:
        return None
    name = text(newest[1], 200)
    if name != newest[1]:
        return None
    return {"path": os.path.join(folder, name), "name": name, "at": int(newest[0])}


# ----------------------------------------------------------------- commands

def status(queue, uri):
    found, default = queues()
    if queue not in found:
        queue = default or (sorted(found)[0] if found else "")
    report = {
        "ok": True, "queue": queue, "name": "", "model": "", "uri": "", "online": False,
        "state": "", "reasons": [], "message": "", "accepting": True, "paused": False,
        "inks": [], "media": [], "scanner": None, "jobs": [], "cupsRunning": True,
        "scanDir": scan_dir(), "lastScan": None,
    }
    report["lastScan"] = last_scan(report["scanDir"])
    if not queue:
        report["cupsRunning"] = bool(run([LPSTAT, "-r"]).startswith("scheduler is running"))
        return report

    local = {}
    try:
        local = cups_printer(queue)
        report["jobs"] = cups_jobs(queue)
    except (OSError, http.client.HTTPException, ValueError):
        report["cupsRunning"] = False
    report["name"] = text(first(local, "printer-info", ""), 80) or queue.replace("_", " ")
    report["model"] = text(first(local, "printer-make-and-model", ""), 80)
    report["paused"] = first(local, "printer-state") == 5
    report["accepting"] = first(local, "printer-is-accepting-jobs", True) is not False
    report["message"] = text(first(local, "printer-state-message", ""), 160)

    remote = {}
    for attempt in (uri, ""):
        target = attempt if attempt and parse_uri(attempt) else resolve(found[queue])
        if not target:
            break
        try:
            remote = printer_attrs(target)
            report["uri"] = target
            break
        except (OSError, http.client.HTTPException, ValueError):
            if not attempt:
                break
    if remote:
        report["online"] = True
        report["state"] = STATES.get(first(remote, "printer-state"), "")
        report["reasons"] = reasons(remote)
        report["model"] = text(first(remote, "printer-make-and-model", ""), 80) or report["model"]
        report["inks"] = inks(remote)
        report["media"] = [text(m, 64) for m in (remote.get("media-ready") or [])[:6] if m]
        report["scanner"] = scanner_status(parse_uri(report["uri"])[0])
    else:
        # The queue remembers the ink from the last job it sent.
        report["inks"] = inks(local)
    return report


def cancel(queue, job):
    found, default = queues()
    if queue not in found:
        queue = default
    if not queue or not 0 < job < 2 ** 31:
        return {"ok": False, "error": "No such job"}
    env = {"LC_ALL": "C", "PATH": "/usr/bin", "HOME": os.environ.get("HOME", "/")}
    try:
        done = subprocess.run([CANCEL, "%s-%d" % (queue, job)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=8, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "error": "Could not reach the print service"}
    if done.returncode == 0:
        return {"ok": True, "message": "Job %d cancelled" % job}
    return {"ok": False, "error": text(done.stderr.decode("utf-8", "replace").strip(), 160) or "Could not cancel the job"}


def print_file(queue, path, gray, copy, hold):
    found, default = queues()
    if queue not in found:
        queue = default or (sorted(found)[0] if found else "")
    if not queue:
        return {"ok": False, "error": "No printer is set up"}
    if not path.startswith("/") or "\x00" in path or len(path) > 1024:
        return {"ok": False, "error": "That is not a file path"}
    name = os.path.basename(path)
    if not name.lower().endswith(PRINT_SUFFIXES):
        return {"ok": False, "error": "Only PDF, picture and text files can be printed from here"}
    try:
        info = os.stat(path)
    except OSError:
        return {"ok": False, "error": "That file is not there any more"}
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
        return {"ok": False, "error": "That file cannot be read"}
    if info.st_size == 0:
        return {"ok": False, "error": "That file is empty"}
    if info.st_size > MAX_PRINT_BYTES:
        return {"ok": False, "error": "That file is too large to print from here"}
    argv = [LP, "-d", queue, "-t", text(name, 120) or "Untitled"]
    if gray:
        argv += ["-o", "print-color-mode=monochrome"]
    if copy:
        argv += ["-o", "print-scaling=none"]
    if hold:
        argv += ["-H", "hold"]
    argv += ["--", path]
    env = {"LC_ALL": "C", "PATH": "/usr/bin", "HOME": os.environ.get("HOME", "/")}
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "error": "Could not reach the print service"}
    match = re.search(r"request id is \S+-(\d+)", done.stdout.decode("utf-8", "replace"))
    if done.returncode != 0 or not match:
        return {"ok": False, "error": text(done.stderr.decode("utf-8", "replace").strip(), 160) or "The printer did not take the file"}
    return {"ok": True, "job": int(match.group(1)), "name": text(name, 120),
            "message": "Sent to the printer: %s" % text(name, 120)}


def main(argv):
    args = list(argv[1:])
    command = args.pop(0) if args else ""
    queue, uri, rest, flags = "", "", [], set()
    while args:
        word = args.pop(0)
        if word == "--queue" and args:
            queue = args.pop(0)
        elif word == "--uri" and args:
            uri = args.pop(0)
        elif command == "print" and word in ("--gray", "--copy", "--hold"):
            flags.add(word)
        else:
            rest.append(word)
    if queue and not QUEUE_RE.match(queue):
        queue = ""
    if command == "status" and not rest:
        result = status(queue, uri)
    elif command == "cancel" and len(rest) == 1 and rest[0].isdigit() and len(rest[0]) < 11:
        result = cancel(queue, int(rest[0]))
    elif command == "print" and len(rest) == 1:
        result = print_file(queue, rest[0], "--gray" in flags, "--copy" in flags, "--hold" in flags)
    else:
        result = {"ok": False, "error": "usage: printer.py status | cancel JOB_ID | print FILE [--gray] [--copy]"}
    sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
