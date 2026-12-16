#!/usr/bin/python3 -I
"""What the printer is doing, as one line of JSON. Standard library only."""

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
DEV_RE = re.compile(r"^device for ([^:\s]+):\s*(\S+)")
DEF_RE = re.compile(r"^system default destination:\s*(\S+)", re.M)
DNSSD_RE = re.compile(r"^(.+)\._(ipps?)\._tcp\.[A-Za-z0-9.\-]+$")
ESCL_STATE_RE = re.compile(r"<pwg:State>\s*([A-Za-z]{1,24})\s*<")
ESCL_ADF_RE = re.compile(r"<scan:AdfState>\s*ScannerAdf([A-Za-z]{1,32})\s*<")
HEX_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")
XDG_PIC_RE = re.compile(r'^XDG_PICTURES_DIR="(.+)"\s*$')
LP_JOB_RE = re.compile(r"request id is \S+-(\d+)")

MAX_BODY, MAX_TEXT, MAX_JOBS, MAX_INKS = 512 * 1024, 256, 20, 12
SCAN_SUFFIXES = (".jpg", ".jpeg", ".png", ".pdf")
PRINT_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".txt")
MAX_PRINT_BYTES = 256 * 1024 * 1024
OP_GET_JOBS, OP_GET_PRINTER_ATTRIBUTES = 0x000A, 0x000B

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
_U16 = struct.Struct(">H").unpack_from
_I32 = struct.Struct(">i").unpack_from
_PACK_ATTR = struct.Struct(">BH").pack
_PACK_U16 = struct.Struct(">H").pack


def text(value, limit=MAX_TEXT):
    if isinstance(value, (bytes, bytearray, memoryview)):
        value = bytes(value).decode("utf-8", "replace")
    elif value is None:
        return ""
    elif not isinstance(value, str):
        value = str(value)
    if value.isprintable():
        return value[:limit]
    return "".join(ch for ch in value if ch.isprintable())[:limit]


def run(argv, timeout=6):
    env = {"LC_ALL": "C", "PATH": "/usr/bin", "HOME": os.environ.get("HOME", "/")}
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout[:65536].decode("utf-8", "replace")


def ipp_attr(tag, name, value):
    nb = name.encode()
    vb = value if isinstance(value, bytes) else str(value).encode()
    return _PACK_ATTR(tag, len(nb)) + nb + _PACK_U16(len(vb)) + vb


def ipp_encode(operation, uri, requested, extra=()):
    parts = [struct.pack(">HHI", 0x0200, operation, 1), b"\x01",
             ipp_attr(0x47, "attributes-charset", "utf-8"),
             ipp_attr(0x48, "attributes-natural-language", "en"),
             ipp_attr(0x45, "printer-uri", uri)]
    parts.extend(ipp_attr(t, n, v) for t, n, v in extra)
    parts.extend(ipp_attr(0x44, "requested-attributes" if i == 0 else "", kw) for i, kw in enumerate(requested))
    parts.append(b"\x03")
    return b"".join(parts)


def ipp_value(tag, raw):
    if tag in (0x21, 0x23):
        return _I32(raw)[0] if len(raw) == 4 else None
    if tag == 0x22:
        return raw == b"\x01"
    if tag in (0x35, 0x36):
        if len(raw) < 4:
            return ""
        lang = _U16(raw, 0)[0]
        if 4 + lang > len(raw):
            return ""
        tlen = _U16(raw, 2 + lang)[0]
        return text(raw[4 + lang:4 + lang + tlen])
    if 0x40 <= tag <= 0x49:
        return text(raw)
    return None


def ipp_decode(data):
    n = len(data)
    if n < 9:
        raise ValueError("short IPP reply")
    status = _U16(data, 2)[0]
    groups, attrs, last, depth, pos = [], None, None, 0, 8
    while pos < n:
        tag = data[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            attrs, last, depth = {}, None, 0
            groups.append((tag, attrs))
            continue
        if pos + 2 > n:
            raise ValueError("truncated IPP reply")
        nlen = _U16(data, pos)[0]
        pos += 2
        if pos + nlen + 2 > n or attrs is None:
            raise ValueError("truncated IPP reply")
        name_start = pos
        pos += nlen
        vlen = _U16(data, pos)[0]
        pos += 2
        if pos + vlen > n:
            raise ValueError("truncated IPP reply")
        vstart = pos
        pos += vlen
        if tag == 0x34:
            depth += 1
            continue
        if tag == 0x37:
            depth = max(0, depth - 1)
            continue
        if depth:
            continue
        if nlen:
            name = data[name_start:name_start + min(nlen, 64)].decode("ascii", "replace")
            last = attrs.setdefault(name, [])
        if last is not None and len(last) < 64:
            last.append(ipp_value(tag, data[vstart:vstart + vlen]))
    return status, groups


class UnixConnection(http.client.HTTPConnection):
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
            raise OSError(f"HTTP {reply.status}")
        data = reply.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise OSError("reply too large")
        return data
    finally:
        conn.close()


def ipp_call(conn, path, request):
    status, groups = ipp_decode(http_exchange(conn, "POST", path, request, "application/ipp"))
    if status >= 0x0400:
        raise OSError(f"IPP status 0x{status:04x}")
    return groups


def first(attrs, name, default=None):
    values = attrs.get(name)
    return values[0] if values and values[0] is not None else default


def group(groups, tag):
    for found, attrs in groups:
        if found == tag:
            return attrs
    return {}


def queues():
    found = {}
    for line in run([LPSTAT, "-v"]).splitlines():
        m = DEV_RE.match(line)
        if m and QUEUE_RE.match(m.group(1)) and len(found) < 32:
            found[m.group(1)] = m.group(2)[:512]
    m = DEF_RE.search(run([LPSTAT, "-d"]))
    return found, (m.group(1) if m and m.group(1) in found else "")


def user_name():
    try:
        import pwd
        return text(pwd.getpwuid(os.getuid()).pw_name, 64)
    except (ImportError, KeyError):
        return text(os.environ.get("USER", ""), 64)


def cups_printer(queue):
    req = ipp_encode(OP_GET_PRINTER_ATTRIBUTES, "ipp://localhost/printers/" + queue, PRINTER_ATTRS)
    return group(ipp_call(UnixConnection(CUPS_SOCKET, 3), "/printers/" + queue, req), 0x04)


def cups_jobs(queue):
    extra = ((0x42, "requesting-user-name", user_name()),
             (0x44, "which-jobs", "not-completed"), (0x21, "limit", struct.pack(">i", MAX_JOBS)))
    req = ipp_encode(OP_GET_JOBS, "ipp://localhost/printers/" + queue, JOB_ATTRS, extra)
    jobs = []
    for tag, attrs in ipp_call(UnixConnection(CUPS_SOCKET, 3), "/printers/" + queue, req):
        job_id = first(attrs, "job-id")
        if tag != 0x02 or not isinstance(job_id, int) or job_id <= 0:
            continue
        jobs.append({
            "id": job_id, "name": text(first(attrs, "job-name", ""), 120),
            "state": JOB_STATES.get(first(attrs, "job-state"), "pending"),
            "reasons": [text(r, 64) for r in (attrs.get("job-state-reasons") or [])[:4] if r],
            "user": text(first(attrs, "job-originating-user-name", ""), 64),
            "sheets": max(0, int(first(attrs, "job-media-sheets-completed", 0) or 0)),
            "created": max(0, int(first(attrs, "time-at-creation", 0) or 0)),
        })
    return jobs[:MAX_JOBS]


def parse_uri(uri):
    try:
        parts = urllib.parse.urlsplit(str(uri))
        host, port = parts.hostname or "", 631 if parts.port is None else parts.port
    except ValueError:
        return None
    if parts.scheme not in ("ipp", "ipps", "http", "https"):
        return None
    path = parts.path or "/ipp/print"
    return (host, port, path) if HOST_RE.match(host) and PATH_RE.match(path) and 0 < port < 65536 else None


def resolve(device_uri):
    if direct := parse_uri(device_uri):
        return "ipp://%s:%d%s" % direct
    try:
        parts = urllib.parse.urlsplit(device_uri)
    except ValueError:
        return ""
    if parts.scheme != "dnssd":
        return ""
    m = DNSSD_RE.match(urllib.parse.unquote(parts.netloc))
    if not m or len(m.group(1)) > 63:
        return ""
    found = run([IPPFIND, "-T", "3", "--name", "^" + re.escape(m.group(1)) + "$", "_ipp._tcp", "--print"], 8)
    for line in found.splitlines():
        if target := parse_uri(line.strip()):
            return "ipp://%s:%d%s" % target
    return ""


def printer_attrs(uri):
    host, port, path = parse_uri(uri)
    req = ipp_encode(OP_GET_PRINTER_ATTRIBUTES, f"ipp://{host}:{port}{path}", PRINTER_ATTRS)
    return group(ipp_call(http.client.HTTPConnection(host, port, timeout=3), path, req), 0x04)


def scanner_status(host):
    try:
        body = http_exchange(http.client.HTTPConnection(host, 80, timeout=2), "GET", "/eSCL/ScannerStatus").decode("utf-8", "replace")
    except (OSError, http.client.HTTPException, ValueError):
        return None
    st = ESCL_STATE_RE.search(body)
    if not st:
        return None
    adf = ESCL_ADF_RE.search(body)
    return {"state": st.group(1).lower(), "adf": adf.group(1).lower() if adf else ""}


def inks(attrs):
    names = attrs.get("marker-names") or ()
    levels = attrs.get("marker-levels") or ()
    colors = attrs.get("marker-colors") or ()
    lows = attrs.get("marker-low-levels") or ()
    out = []
    for i, name in enumerate(names[:MAX_INKS]):
        lv = levels[i] if i < len(levels) and isinstance(levels[i], int) else -1
        col = colors[i] if i < len(colors) and isinstance(colors[i], str) else ""
        lo = lows[i] if i < len(lows) and isinstance(lows[i], int) else -1
        out.append({"name": text(name, 40), "level": lv if 0 <= lv <= 100 else -1,
                    "colors": HEX_COLOR_RE.findall(col)[:6], "low": lo if 0 <= lo <= 100 else -1})
    return out


def reasons(attrs):
    return [text(r, 64) for r in (attrs.get("printer-state-reasons") or [])[:8] if r and r != "none"]


def scan_dir():
    home = os.environ.get("HOME", "")
    pictures = os.path.join(home, "Pictures")
    try:
        with open(os.path.join(home, ".config", "user-dirs.dirs"), encoding="utf-8", errors="replace") as fh:
            for line in fh.read(8192).splitlines():
                if m := XDG_PIC_RE.match(line):
                    val = m.group(1).replace("$HOME", home)
                    if val.startswith("/"):
                        pictures = val
    except OSError:
        pass
    return os.path.join(pictures, "Scanned")


def last_scan(folder):
    newest = None
    try:
        with os.scandir(folder) as entries:
            for n, entry in enumerate(entries):
                if n >= 5000:
                    break
                if entry.name.startswith(".") or not entry.name.lower().endswith(SCAN_SUFFIXES):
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
    return {"path": os.path.join(folder, name), "name": name, "at": int(newest[0])} if name == newest[1] else None


def _pick_queue(queue, found, default):
    return queue if queue in found else (default or (sorted(found)[0] if found else ""))


def status(queue, uri):
    found, default = queues()
    queue = _pick_queue(queue, found, default)
    sdir = scan_dir()
    report = {
        "ok": True, "queue": queue, "name": "", "model": "", "uri": "", "online": False,
        "state": "", "reasons": [], "message": "", "accepting": True, "paused": False,
        "inks": [], "media": [], "scanner": None, "jobs": [], "cupsRunning": True,
        "scanDir": sdir, "lastScan": last_scan(sdir),
    }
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
        report.update({
            "online": True, "state": STATES.get(first(remote, "printer-state"), ""),
            "reasons": reasons(remote),
            "model": text(first(remote, "printer-make-and-model", ""), 80) or report["model"],
            "inks": inks(remote),
            "media": [text(m, 64) for m in (remote.get("media-ready") or [])[:6] if m],
            "scanner": scanner_status(parse_uri(report["uri"])[0]),
        })
    else:
        report["inks"] = inks(local)
    return report


def cancel(queue, job):
    found, default = queues()
    queue = _pick_queue(queue, found, default)
    if not queue or not 0 < job < 2 ** 31:
        return {"ok": False, "error": "No such job"}
    env = {"LC_ALL": "C", "PATH": "/usr/bin", "HOME": os.environ.get("HOME", "/")}
    try:
        done = subprocess.run([CANCEL, f"{queue}-{job}"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=8, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "error": "Could not reach the print service"}
    if done.returncode == 0:
        return {"ok": True, "message": f"Job {job} cancelled"}
    return {"ok": False, "error": text(done.stderr.decode("utf-8", "replace").strip(), 160) or "Could not cancel the job"}


def print_file(queue, path, gray, copy, hold, duplex=False):
    found, default = queues()
    queue = _pick_queue(queue, found, default)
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
    if duplex:
        argv += ["-o", "sides=two-sided-long-edge"]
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
    m = LP_JOB_RE.search(done.stdout.decode("utf-8", "replace"))
    if done.returncode != 0 or not m:
        return {"ok": False, "error": text(done.stderr.decode("utf-8", "replace").strip(), 160) or "The printer did not take the file"}
    clean_name = text(name, 120)
    return {"ok": True, "job": int(m.group(1)), "name": clean_name, "message": f"Sent to the printer: {clean_name}"}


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
        elif command == "print" and word in ("--gray", "--duplex", "--copy", "--hold"):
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
        result = print_file(queue, rest[0], "--gray" in flags, "--copy" in flags, "--hold" in flags, "--duplex" in flags)
    else:
        result = {"ok": False, "error": "usage: printer.py status | cancel JOB_ID | print FILE [--gray] [--duplex] [--copy]"}
    sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
