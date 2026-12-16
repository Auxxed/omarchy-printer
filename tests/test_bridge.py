#!/usr/bin/python3 -I
"""Tests for bridge/printer.py. No printer needed: a throwaway local server
plays the printer, a unix socket in a temp folder plays CUPS, and lpstat,
ippfind, cancel and lp are replaced by fakes.

    python3 -I tests/test_bridge.py
"""

import sys

sys.dont_write_bytecode = True

import contextlib  # noqa: E402
import http.server  # noqa: E402
import importlib.util  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import pathlib  # noqa: E402
import socket  # noqa: E402
import socketserver  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import unittest  # noqa: E402
from unittest import mock  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("printer_bridge", ROOT / "bridge" / "printer.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)

QUEUE = "Test_Printer"

INT, BOOL, ENUM, TEXT, NAME, KEYWORD, URI = 0x21, 0x22, 0x23, 0x41, 0x42, 0x44, 0x45


# ------------------------------------------------------------- IPP replies

def raw_attr(tag, name, value):
    name = name.encode()
    return struct.pack(">BH", tag, len(name)) + name + struct.pack(">H", len(value)) + value


def pack(tag, value):
    if tag in (INT, ENUM):
        return struct.pack(">i", value)
    if tag == BOOL:
        return b"\x01" if value else b"\x00"
    return value if isinstance(value, bytes) else str(value).encode()


def ipp_reply(groups, status=0):
    """groups: [(delimiter tag, [(name, value tag, [values])])]."""
    out = struct.pack(">HHI", 0x0200, status, 1)
    for delimiter, attrs in groups:
        out += bytes([delimiter])
        for name, tag, values in attrs:
            for i, value in enumerate(values):
                out += raw_attr(tag, name if i == 0 else "", pack(tag, value))
    return out + b"\x03"


OPERATION = [("attributes-charset", 0x47, ["utf-8"]), ("attributes-natural-language", 0x48, ["en"])]


def printer_reply(**over):
    attrs = {
        "printer-state": (ENUM, [3]),
        "printer-state-reasons": (KEYWORD, ["none"]),
        "printer-make-and-model": (TEXT, ["Test Jet 9000 series"]),
        "printer-info": (TEXT, ["Test Jet 9000"]),
        "printer-is-accepting-jobs": (BOOL, [True]),
        "marker-names": (NAME, ["Color", "Black"]),
        "marker-levels": (INT, [100, 90]),
        "marker-colors": (NAME, ["#00FFFF#FF00FF#FFFF00", "#000000"]),
        "marker-low-levels": (INT, [15, 15]),
        "media-ready": (KEYWORD, ["na_letter_8.5x11in"]),
    }
    attrs.update(over)
    listed = [(name, tag, values) for name, (tag, values) in attrs.items() if values is not None]
    return ipp_reply([(0x01, OPERATION), (0x04, listed)])


def jobs_reply(jobs):
    groups = [(0x01, OPERATION)]
    for job in jobs:
        groups.append((0x02, [
            ("job-id", INT, [job["id"]]),
            ("job-name", NAME, [job.get("name", "")]),
            ("job-state", ENUM, [job.get("state", 3)]),
            ("job-state-reasons", KEYWORD, [job.get("reason", "none")]),
            ("job-originating-user-name", NAME, [job.get("user", "someone")]),
            ("job-media-sheets-completed", INT, [job.get("sheets", 0)]),
            ("time-at-creation", INT, [job.get("created", 1794600000)]),
        ]))
    return ipp_reply(groups)


# ---------------------------------------------------------- fake machines

class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, body):
        self.server.seen.append((self.command, self.path, self.headers.get("Content-Type"), body))
        status, reply = self.server.answer(self.command, self.path, body)
        self.send_response(status)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def do_POST(self):
        self.answer(self.rfile.read(int(self.headers.get("Content-Length", 0))))

    def do_GET(self):
        self.answer(b"")

    def log_message(self, *args):
        pass


class UnixServer(socketserver.UnixStreamServer):
    def get_request(self):
        request, _ = super().get_request()
        return request, ("local", 0)


@contextlib.contextmanager
def serving(server, answer):
    server.seen = []
    server.answer = answer if callable(answer) else (lambda *_: answer)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def fake_printer(answer):
    """A printer on 127.0.0.1; .uri is its IPP address."""
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.uri = "ipp://127.0.0.1:%d/ipp/print" % server.server_address[1]
    return serving(server, answer)


@contextlib.contextmanager
def fake_cups(answer):
    """CUPS on a unix socket in a temp folder; the bridge is pointed at it."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "cups.sock")
        with serving(UnixServer(path, Handler), answer) as server, mock.patch.object(B, "CUPS_SOCKET", path):
            yield server


def cups_answer(printer=None, jobs=None):
    def answer(method, path, body):
        operation = struct.unpack(">H", body[2:4])[0]
        if operation == B.OP_GET_JOBS:
            return 200, jobs_reply(jobs or [])
        return 200, printer if printer is not None else printer_reply()
    return answer


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def lpstat(devices, default=""):
    """A stand-in for run() that answers like lpstat and ippfind."""
    calls = []

    def run(argv, timeout=6):
        calls.append(list(argv))
        if argv[:2] == [B.LPSTAT, "-v"]:
            return "".join("device for %s: %s\n" % item for item in devices.items())
        if argv[:2] == [B.LPSTAT, "-d"]:
            return "system default destination: %s\n" % default if default else "no system default destination\n"
        if argv[:2] == [B.LPSTAT, "-r"]:
            return "scheduler is running\n"
        return ""
    run.calls = calls
    return run


class Done:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def recorder(result):
    calls = []

    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        if isinstance(result, Exception):
            raise result
        return result
    run.calls = calls
    return run


# -------------------------------------------------------------------- text

class Text(unittest.TestCase):
    def test_drops_control_characters_and_bounds(self):
        self.assertEqual(B.text("a\x00b\nc\x1b[31md"), "abc[31md")
        self.assertEqual(B.text(b"caf\xc3\xa9"), "café")
        self.assertEqual(B.text(b"\xff\xfeok"), "��ok")
        self.assertEqual(B.text(None), "")
        self.assertEqual(B.text(12), "12")
        self.assertEqual(len(B.text("x" * 1000)), B.MAX_TEXT)
        self.assertEqual(B.text("abcdef", 3), "abc")


# --------------------------------------------------------------------- IPP

class Ipp(unittest.TestCase):
    def test_request_round_trips(self):
        request = B.ipp_encode(B.OP_GET_PRINTER_ATTRIBUTES, "ipp://host/ipp/print", ["printer-state", "marker-levels"],
                               [(NAME, "requesting-user-name", "someone")])
        self.assertEqual(request[:2], b"\x02\x00")
        self.assertEqual(request[-1:], b"\x03")
        operation, groups = B.ipp_decode(request)
        self.assertEqual(operation, B.OP_GET_PRINTER_ATTRIBUTES)
        self.assertEqual(len(groups), 1)
        tag, attrs = groups[0]
        self.assertEqual(tag, 0x01)
        # Charset and language lead, as the standard demands.
        self.assertEqual(list(attrs)[:3], ["attributes-charset", "attributes-natural-language", "printer-uri"])
        self.assertEqual(attrs["printer-uri"], ["ipp://host/ipp/print"])
        self.assertEqual(attrs["requesting-user-name"], ["someone"])
        self.assertEqual(attrs["requested-attributes"], ["printer-state", "marker-levels"])

    def test_decodes_the_value_types(self):
        status, groups = B.ipp_decode(ipp_reply([(0x01, OPERATION), (0x04, [
            ("printer-state", ENUM, [4]),
            ("marker-levels", INT, [100, -2, 0]),
            ("printer-is-accepting-jobs", BOOL, [False]),
            ("printer-state-reasons", KEYWORD, ["media-empty-error", "marker-supply-low-warning"]),
            ("printer-info", TEXT, ["Café printer".encode()]),
            ("printer-uri-supported", URI, ["ipp://host/ipp/print"]),
        ])]))
        self.assertEqual(status, 0)
        attrs = B.group(groups, 0x04)
        self.assertEqual(attrs["printer-state"], [4])
        self.assertEqual(attrs["marker-levels"], [100, -2, 0])
        self.assertEqual(attrs["printer-is-accepting-jobs"], [False])
        self.assertEqual(attrs["printer-state-reasons"], ["media-empty-error", "marker-supply-low-warning"])
        self.assertEqual(attrs["printer-info"], ["Café printer"])
        self.assertEqual(B.first(attrs, "printer-state"), 4)
        self.assertEqual(B.first(attrs, "missing", "x"), "x")
        self.assertEqual(B.group(groups, 0x02), {})

    def test_text_with_language_and_unknown_types(self):
        with_language = struct.pack(">H", 2) + b"en" + struct.pack(">H", 5) + b"Hello"
        data = ipp_reply([(0x04, [])])[:-1]
        data += raw_attr(0x35, "printer-info", with_language)
        data += raw_attr(0x36, "short", b"\x00")
        data += raw_attr(0x31, "printer-current-time", b"\x00" * 11)
        data += raw_attr(INT, "odd-integer", b"\x00\x01")
        data += b"\x03"
        attrs = B.group(B.ipp_decode(data)[1], 0x04)
        self.assertEqual(attrs["printer-info"], ["Hello"])
        self.assertEqual(attrs["short"], [""])
        self.assertEqual(attrs["printer-current-time"], [None])
        self.assertEqual(attrs["odd-integer"], [None])
        self.assertEqual(B.first(attrs, "odd-integer", 7), 7)

    def test_collections_are_stepped_over(self):
        data = ipp_reply([(0x04, [("before", INT, [1])])])[:-1]
        data += raw_attr(0x34, "media-col-ready", b"")
        data += raw_attr(0x4A, "", b"media-size")
        data += raw_attr(0x34, "", b"")
        data += raw_attr(0x4A, "", b"x-dimension")
        data += raw_attr(INT, "", struct.pack(">i", 21590))
        data += raw_attr(0x37, "", b"")
        data += raw_attr(0x37, "", b"")
        data += raw_attr(INT, "after", struct.pack(">i", 2))
        data += b"\x03"
        attrs = B.group(B.ipp_decode(data)[1], 0x04)
        self.assertEqual(attrs, {"before": [1], "after": [2]})

    def test_broken_replies_raise(self):
        good = printer_reply()
        for bad in (b"", b"\x02\x00\x00\x00", good[:20], good[:-10], good[:9] + b"\x44\xff\xff"):
            with self.assertRaises(ValueError, msg=repr(bad[:24])):
                B.ipp_decode(bad)
        # A value before any group.
        with self.assertRaises(ValueError):
            B.ipp_decode(struct.pack(">HHI", 0x0200, 0, 1) + raw_attr(INT, "x", struct.pack(">i", 1)) + b"\x03")

    def test_values_and_names_are_bounded(self):
        many = ipp_reply([(0x04, [("marker-levels", INT, list(range(500)))])])
        self.assertEqual(len(B.group(B.ipp_decode(many)[1], 0x04)["marker-levels"]), 64)
        long_name = ipp_reply([(0x04, [("n" * 300, INT, [1])])])
        self.assertEqual(list(B.group(B.ipp_decode(long_name)[1], 0x04)), ["n" * 64])
        huge = ipp_reply([(0x04, [("printer-info", TEXT, ["x" * 5000])])])
        self.assertEqual(len(B.group(B.ipp_decode(huge)[1], 0x04)["printer-info"][0]), B.MAX_TEXT)

    def test_trailing_bytes_after_the_end_tag_are_ignored(self):
        attrs = B.group(B.ipp_decode(printer_reply() + b"%PDF junk")[1], 0x04)
        self.assertEqual(attrs["printer-state"], [3])


class Http(unittest.TestCase):
    def test_printer_attributes_over_plain_http(self):
        with fake_printer((200, printer_reply())) as printer:
            attrs = B.printer_attrs(printer.uri)
            self.assertEqual(attrs["marker-levels"], [100, 90])
            method, path, content_type, body = printer.seen[0]
            self.assertEqual((method, path, content_type), ("POST", "/ipp/print", "application/ipp"))
            operation, groups = B.ipp_decode(body)
            self.assertEqual(operation, B.OP_GET_PRINTER_ATTRIBUTES)
            self.assertEqual(groups[0][1]["printer-uri"], [printer.uri])
            self.assertEqual(groups[0][1]["requested-attributes"], B.PRINTER_ATTRS)

    def test_http_errors_and_ipp_errors_raise(self):
        with fake_printer((404, b"nope")) as printer:
            with self.assertRaises(OSError):
                B.printer_attrs(printer.uri)
        with fake_printer((200, ipp_reply([(0x01, OPERATION)], status=0x0406))) as printer:
            with self.assertRaises(OSError):
                B.printer_attrs(printer.uri)
        with fake_printer((200, b"<html>not ipp</html>"[:6])) as printer:
            with self.assertRaises(ValueError):
                B.printer_attrs(printer.uri)

    def test_a_huge_reply_is_refused(self):
        with mock.patch.object(B, "MAX_BODY", 2048), fake_printer((200, printer_reply() + b"\x00" * 4096)) as printer:
            with self.assertRaises(OSError):
                B.printer_attrs(printer.uri)

    def test_nothing_listening_raises(self):
        with self.assertRaises(OSError):
            B.printer_attrs("ipp://127.0.0.1:%d/ipp/print" % closed_port())


# ----------------------------------------------------------- finding it

class Address(unittest.TestCase):
    def test_parse_uri(self):
        self.assertEqual(B.parse_uri("ipp://printer.local:631/ipp/print"), ("printer.local", 631, "/ipp/print"))
        self.assertEqual(B.parse_uri("ipp://printer.local/ipp/print"), ("printer.local", 631, "/ipp/print"))
        self.assertEqual(B.parse_uri("ipps://10.0.0.9:8443/ipp/print"), ("10.0.0.9", 8443, "/ipp/print"))
        self.assertEqual(B.parse_uri("http://printer:631"), ("printer", 631, "/ipp/print"))
        for bad in ("", None, 5, "dnssd://Canon._ipp._tcp.local/", "usb://Canon/TR4700", "file:///etc/passwd",
                    "ipp://", "ipp://host:0/x", "ipp://host:99999/x", "ipp://host:port/x", "ipp://-host/x",
                    "ipp://ho st/x", "ipp://host/pa th",
                    "ipp://host/ipp/<script>", "ipp://user@/x", "ipp://[::1/x", "ipp://" + "a" * 300 + "/x"):
            self.assertIsNone(B.parse_uri(bad), repr(bad))

    def test_resolve_passes_a_direct_address_through_as_plain_ipp(self):
        self.assertEqual(B.resolve("ipp://printer.local/ipp/print"), "ipp://printer.local:631/ipp/print")
        # The TLS address is never used: the widget only reads, over plain IPP.
        self.assertEqual(B.resolve("ipps://printer.local:631/ipp/print"), "ipp://printer.local:631/ipp/print")

    def test_resolve_looks_a_dnssd_queue_up_with_ippfind(self):
        seen = []

        def run(argv, timeout=6):
            seen.append((list(argv), timeout))
            return "ipp://cABCDEF000000.local:631/ipp/print\n"
        with mock.patch.object(B, "run", run):
            found = B.resolve("dnssd://Test%20Jet%209000%20(series)._ipp._tcp.local/?uuid=0000")
        # Host names compare without case, so the lower-cased one is the same printer.
        self.assertEqual(found, "ipp://cabcdef000000.local:631/ipp/print")
        argv, timeout = seen[0]
        self.assertEqual(argv[0], "/usr/bin/ippfind")
        self.assertEqual(argv[1:3], ["-T", "3"])
        # The name is matched whole and literally: its brackets are escaped.
        self.assertEqual(argv[argv.index("--name") + 1], r"^Test\ Jet\ 9000\ \(series\)$")
        self.assertIn("_ipp._tcp", argv)
        self.assertLessEqual(timeout, 10)

    def test_resolve_takes_the_first_usable_line(self):
        with mock.patch.object(B, "run", lambda argv, timeout=6: "garbage\nfile:///etc/passwd\nipp://ok.local:631/ipp/print\nipp://second.local/x\n"):
            self.assertEqual(B.resolve("dnssd://Thing._ipps._tcp.local/"), "ipp://ok.local:631/ipp/print")

    def test_resolve_gives_up_quietly(self):
        called = []
        with mock.patch.object(B, "run", lambda argv, timeout=6: called.append(argv) or ""):
            self.assertEqual(B.resolve("dnssd://Thing._ipp._tcp.local/"), "")
            self.assertEqual(len(called), 1)
            for other in ("usb://Canon/TR4700?serial=1", "file:///dev/null", "", "dnssd://no-service-type/",
                          "dnssd://" + "x" * 80 + "._ipp._tcp.local/", "hp:/net/thing", "ipp://[bad"):
                self.assertEqual(B.resolve(other), "", other)
            self.assertEqual(len(called), 1)

    def test_queues_reads_lpstat(self):
        run = lpstat({"Canon_TR4700_series": "dnssd://Canon._ipp._tcp.local/", "Office": "ipp://office.local/ipp/print"}, "Office")
        with mock.patch.object(B, "run", run):
            found, default = B.queues()
        self.assertEqual(found, {"Canon_TR4700_series": "dnssd://Canon._ipp._tcp.local/", "Office": "ipp://office.local/ipp/print"})
        self.assertEqual(default, "Office")
        self.assertTrue(all(call[0] == "/usr/bin/lpstat" for call in run.calls))

    def test_queues_ignores_odd_lines_and_unknown_defaults(self):
        text = "device for bad name: ipp://x/\ndevice for ok: ipp://ok/ipp/print\nlpstat: something went wrong\ndevice for semi;colon: ipp://y/\n"

        def run(argv, timeout=6):
            return text if argv[1] == "-v" else "system default destination: gone\n"
        with mock.patch.object(B, "run", run):
            self.assertEqual(B.queues(), ({"ok": "ipp://ok/ipp/print"}, ""))
        with mock.patch.object(B, "run", lambda argv, timeout=6: ""):
            self.assertEqual(B.queues(), ({}, ""))

    def test_run_survives_a_missing_program(self):
        self.assertEqual(B.run(["/nonexistent/program"]), "")


# ------------------------------------------------------------- the report

class Supplies(unittest.TestCase):
    def test_inks(self):
        attrs = B.group(B.ipp_decode(printer_reply())[1], 0x04)
        self.assertEqual(B.inks(attrs), [
            {"name": "Color", "level": 100, "colors": ["#00FFFF", "#FF00FF", "#FFFF00"], "low": 15},
            {"name": "Black", "level": 90, "colors": ["#000000"], "low": 15},
        ])

    def test_inks_with_unknown_levels_and_missing_lists(self):
        attrs = {"marker-names": ["A", "B", "C", "D", "E"], "marker-levels": [-1, -2, 101, None],
                 "marker-colors": ["none", None, "#12345G #abcdef"]}
        self.assertEqual(B.inks(attrs), [
            {"name": "A", "level": -1, "colors": [], "low": -1},
            {"name": "B", "level": -1, "colors": [], "low": -1},
            {"name": "C", "level": -1, "colors": ["#abcdef"], "low": -1},
            {"name": "D", "level": -1, "colors": [], "low": -1},
            {"name": "E", "level": -1, "colors": [], "low": -1},
        ])
        self.assertEqual(B.inks({}), [])
        self.assertEqual(len(B.inks({"marker-names": ["x"] * 50})), B.MAX_INKS)

    def test_reasons_drop_none(self):
        self.assertEqual(B.reasons({"printer-state-reasons": ["none"]}), [])
        self.assertEqual(B.reasons({"printer-state-reasons": ["media-empty-error", None, "", "cover-open"]}), ["media-empty-error", "cover-open"])
        self.assertEqual(len(B.reasons({"printer-state-reasons": ["r%d" % i for i in range(30)]})), 8)
        self.assertEqual(B.reasons({}), [])


class Scanner(unittest.TestCase):
    XML = """<?xml version="1.0" encoding="UTF-8"?>
<scan:ScannerStatus xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03" xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm">
<pwg:Version>2.63</pwg:Version><pwg:State>%s</pwg:State>%s</scan:ScannerStatus>"""

    def status(self, state, adf=""):
        body = (self.XML % (state, "<scan:AdfState>%s</scan:AdfState>" % adf if adf else "")).encode()
        with mock.patch.object(B, "http_exchange", lambda conn, method, path, *rest: body) as _:
            return B.scanner_status("printer.local")

    def test_reads_the_state_and_the_feeder(self):
        self.assertEqual(self.status("Idle", "ScannerAdfEmpty"), {"state": "idle", "adf": "empty"})
        self.assertEqual(self.status("Processing", "ScannerAdfLoaded"), {"state": "processing", "adf": "loaded"})
        self.assertEqual(self.status("Stopped", "ScannerAdfJam"), {"state": "stopped", "adf": "jam"})
        self.assertEqual(self.status("Idle"), {"state": "idle", "adf": ""})

    def test_odd_answers_mean_no_scanner(self):
        self.assertIsNone(self.status("<b>bold</b>"))
        self.assertIsNone(self.status(""))
        with mock.patch.object(B, "http_exchange", mock.Mock(side_effect=OSError("down"))):
            self.assertIsNone(B.scanner_status("printer.local"))
        with mock.patch.object(B, "http_exchange", lambda *a: b"\xff\xfe not xml"):
            self.assertIsNone(B.scanner_status("printer.local"))

    def test_asks_the_escl_status_page_only(self):
        seen = []

        def exchange(conn, method, path, *rest):
            seen.append((conn.host, conn.port, method, path))
            return b""
        with mock.patch.object(B, "http_exchange", exchange):
            B.scanner_status("printer.local")
        self.assertEqual(seen, [("printer.local", 80, "GET", "/eSCL/ScannerStatus")])


class ScanFolder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, mtime, folder=None):
        folder = folder or os.path.join(self.home, "Pictures", "Scanned")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "wb") as fh:
            fh.write(b"x")
        os.utime(path, (mtime, mtime))
        return path

    def test_scan_dir_follows_the_pictures_folder(self):
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            self.assertEqual(B.scan_dir(), os.path.join(self.home, "Pictures", "Scanned"))
            os.makedirs(os.path.join(self.home, ".config"))
            config = os.path.join(self.home, ".config", "user-dirs.dirs")
            with open(config, "w") as fh:
                fh.write('# comment\nXDG_DESKTOP_DIR="$HOME/Desktop"\nXDG_PICTURES_DIR="$HOME/Photos"\n')
            self.assertEqual(B.scan_dir(), os.path.join(self.home, "Photos", "Scanned"))
            with open(config, "w") as fh:
                fh.write('XDG_PICTURES_DIR="/mnt/big/pics"\n')
            self.assertEqual(B.scan_dir(), "/mnt/big/pics/Scanned")
            with open(config, "w") as fh:
                fh.write('XDG_PICTURES_DIR="relative/pics"\n')
            self.assertEqual(B.scan_dir(), os.path.join(self.home, "Pictures", "Scanned"))

    def test_last_scan_is_the_newest_picture(self):
        folder = os.path.join(self.home, "Pictures", "Scanned")
        self.write("old.jpg", 1000)
        newest = self.write("newest.PNG", 3000)
        self.write("middle.pdf", 2000)
        self.write("notes.txt", 9000)
        self.write(".hidden.jpg", 9000)
        os.mkdir(os.path.join(folder, "folder.jpg"))
        os.symlink("/etc/passwd", os.path.join(folder, "link.jpg"))
        self.assertEqual(B.last_scan(folder), {"path": newest, "name": "newest.PNG", "at": 3000})

    def test_last_scan_of_nothing(self):
        self.assertIsNone(B.last_scan(os.path.join(self.home, "missing")))
        os.makedirs(os.path.join(self.home, "empty"))
        self.assertIsNone(B.last_scan(os.path.join(self.home, "empty")))

    def test_a_file_name_with_control_characters_is_not_reported(self):
        folder = os.path.join(self.home, "Pictures", "Scanned")
        self.write("fine.jpg", 1000)
        self.write("bad\x1b[31m.jpg", 2000)
        self.assertIsNone(B.last_scan(folder))


class Status(unittest.TestCase):
    """The whole report, with a fake CUPS and a fake printer."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        scanner = mock.patch.object(B, "scanner_status", lambda host: {"state": "idle", "adf": "loaded"})
        scanner.start()
        self.addCleanup(scanner.stop)

    def report(self, devices, default="", queue="", uri=""):
        with mock.patch.object(B, "run", lpstat(devices, default)):
            return B.status(queue, uri)

    def test_a_printer_that_is_on(self):
        jobs = [{"id": 41, "name": "taxes.pdf", "state": 5, "sheets": 2}, {"id": 42, "name": "photo.jpg", "state": 4}]
        with fake_cups(cups_answer(jobs=jobs)) as cups, fake_printer((200, printer_reply())) as printer:
            report = self.report({QUEUE: printer.uri}, QUEUE)
            self.assertEqual(report["ok"], True)
            self.assertEqual(report["queue"], QUEUE)
            self.assertEqual(report["name"], "Test Jet 9000")
            self.assertEqual(report["model"], "Test Jet 9000 series")
            self.assertEqual(report["uri"], printer.uri)
            self.assertEqual((report["online"], report["state"], report["reasons"]), (True, "idle", []))
            self.assertEqual((report["paused"], report["accepting"], report["cupsRunning"]), (False, True, True))
            self.assertEqual([(i["name"], i["level"]) for i in report["inks"]], [("Color", 100), ("Black", 90)])
            self.assertEqual(report["media"], ["na_letter_8.5x11in"])
            self.assertEqual(report["scanner"], {"state": "idle", "adf": "loaded"})
            self.assertEqual([(j["id"], j["name"], j["state"], j["sheets"]) for j in report["jobs"]],
                             [(41, "taxes.pdf", "processing", 2), (42, "photo.jpg", "held", 0)])
            self.assertIsNone(report["lastScan"])
            self.assertTrue(report["scanDir"].endswith("/Pictures/Scanned"))
            json.dumps(report)
            # CUPS was asked for the queue, and for the jobs by name.
            paths = {path for _, path, _, _ in cups.seen}
            self.assertEqual(paths, {"/printers/" + QUEUE})
            asked = [B.ipp_decode(body) for _, _, _, body in cups.seen]
            jobs_request = [groups for operation, groups in asked if operation == B.OP_GET_JOBS][0][0][1]
            self.assertEqual(jobs_request["requesting-user-name"], [B.user_name()])
            self.assertEqual(jobs_request["which-jobs"], ["not-completed"])
            self.assertEqual(jobs_request["limit"], [B.MAX_JOBS])
            self.assertEqual(jobs_request["printer-uri"], ["ipp://localhost/printers/" + QUEUE])

    def test_problems_come_from_the_printer(self):
        reply = printer_reply(**{"printer-state": (ENUM, [5]),
                                 "printer-state-reasons": (KEYWORD, ["media-empty-error", "marker-supply-low-warning"])})
        with fake_cups(cups_answer()), fake_printer((200, reply)) as printer:
            report = self.report({QUEUE: printer.uri}, QUEUE)
        self.assertEqual(report["state"], "stopped")
        self.assertEqual(report["reasons"], ["media-empty-error", "marker-supply-low-warning"])
        # "paused" is about the queue on this computer, not the printer.
        self.assertFalse(report["paused"])

    def test_a_paused_queue(self):
        local = printer_reply(**{"printer-state": (ENUM, [5]), "printer-is-accepting-jobs": (BOOL, [False]),
                                 "printer-state-message": (TEXT, ["Paused"])})
        with fake_cups(cups_answer(printer=local)), fake_printer((200, printer_reply())) as printer:
            report = self.report({QUEUE: printer.uri}, QUEUE)
        self.assertEqual((report["paused"], report["accepting"], report["message"]), (True, False, "Paused"))
        self.assertEqual(report["state"], "idle")

    def test_a_printer_that_is_off_keeps_the_ink_cups_remembers(self):
        local = printer_reply(**{"marker-levels": (INT, [40, 30])})
        with fake_cups(cups_answer(printer=local)):
            report = self.report({QUEUE: "ipp://127.0.0.1:%d/ipp/print" % closed_port()}, QUEUE)
        self.assertEqual((report["online"], report["state"], report["uri"], report["scanner"]), (False, "", "", None))
        self.assertEqual([i["level"] for i in report["inks"]], [40, 30])
        self.assertEqual(report["name"], "Test Jet 9000")

    def test_a_stale_remembered_address_is_looked_up_again(self):
        with fake_cups(cups_answer()), fake_printer((200, printer_reply())) as printer:
            stale = "ipp://127.0.0.1:%d/ipp/print" % closed_port()
            report = self.report({QUEUE: printer.uri}, QUEUE, uri=stale)
            self.assertEqual((report["online"], report["uri"]), (True, printer.uri))

    def test_a_remembered_address_skips_the_lookup(self):
        with fake_cups(cups_answer()), fake_printer((200, printer_reply())) as printer:
            run = lpstat({QUEUE: "dnssd://Test%20Jet._ipp._tcp.local/"}, QUEUE)
            with mock.patch.object(B, "run", run):
                report = B.status("", printer.uri)
            self.assertTrue(report["online"])
            self.assertFalse([call for call in run.calls if call[0] == B.IPPFIND])
            # An address that is not one is ignored and the queue is looked up.
            with mock.patch.object(B, "run", run):
                report = B.status("", "file:///etc/passwd")
            self.assertFalse(report["online"])
            self.assertTrue([call for call in run.calls if call[0] == B.IPPFIND])

    def test_cups_not_running(self):
        with mock.patch.object(B, "CUPS_SOCKET", "/nonexistent/cups.sock"), fake_printer((200, printer_reply())) as printer:
            report = self.report({QUEUE: printer.uri}, QUEUE)
        self.assertFalse(report["cupsRunning"])
        self.assertTrue(report["online"])
        self.assertEqual(report["name"], "Test Printer")
        self.assertEqual(report["jobs"], [])

    def test_no_printer_set_up(self):
        report = self.report({})
        self.assertEqual((report["ok"], report["queue"], report["online"], report["cupsRunning"]), (True, "", False, True))
        with mock.patch.object(B, "run", lambda argv, timeout=6: ""):
            self.assertFalse(B.status("", "")["cupsRunning"])

    def test_which_queue(self):
        with fake_cups(cups_answer()):
            off = "ipp://127.0.0.1:%d/ipp/print" % closed_port()
            devices = {"Zed": off, "Alpha": off, "Office": off}
            self.assertEqual(self.report(devices, "Office")["queue"], "Office")
            self.assertEqual(self.report(devices, "Office", queue="Zed")["queue"], "Zed")
            self.assertEqual(self.report(devices, "Office", queue="Gone")["queue"], "Office")
            self.assertEqual(self.report(devices)["queue"], "Alpha")

    def test_jobs_are_bounded_and_cleaned(self):
        jobs = [{"id": n, "name": "job\x1b[2J<%d>" % n} for n in range(1, 60)] + [{"id": 0}, {"id": -4}]
        with fake_cups(cups_answer(jobs=jobs)):
            report = self.report({QUEUE: "ipp://127.0.0.1:%d/ipp/print" % closed_port()}, QUEUE)
        self.assertEqual(len(report["jobs"]), B.MAX_JOBS)
        self.assertEqual(report["jobs"][0]["name"], "job[2J<1>")
        self.assertTrue(all(job["id"] > 0 for job in report["jobs"]))

    def test_the_last_scan_is_in_the_report(self):
        folder = os.path.join(os.environ["HOME"], "Pictures", "Scanned")
        os.makedirs(folder)
        with open(os.path.join(folder, "card.jpg"), "wb") as fh:
            fh.write(b"x")
        report = self.report({})
        self.assertEqual(report["lastScan"]["name"], "card.jpg")
        self.assertEqual(report["lastScan"]["path"], os.path.join(folder, "card.jpg"))

    def test_status_leaves_the_home_folder_alone(self):
        home = os.environ["HOME"]
        with fake_cups(cups_answer()), fake_printer((200, printer_reply())) as printer:
            self.report({QUEUE: printer.uri}, QUEUE)
        self.assertEqual(os.listdir(home), [])


# ------------------------------------------------------------------ cancel

class Cancel(unittest.TestCase):
    def cancel(self, job, result, devices=None, default=QUEUE, queue=""):
        run = recorder(result)
        devices = {QUEUE: "ipp://x/ipp/print"} if devices is None else devices
        with mock.patch.object(B, "run", lpstat(devices, default)), mock.patch.object(B.subprocess, "run", run):
            return B.cancel(queue, job), run.calls

    def test_cancels_one_job_of_the_queue(self):
        result, calls = self.cancel(41, Done(0))
        self.assertEqual(result, {"ok": True, "message": "Job 41 cancelled"})
        argv, kwargs = calls[0]
        self.assertEqual(argv, ["/usr/bin/cancel", QUEUE + "-41"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertLessEqual(kwargs["timeout"], 10)
        self.assertEqual(set(kwargs["env"]), {"LC_ALL", "PATH", "HOME"})
        self.assertEqual(kwargs["env"]["PATH"], "/usr/bin")
        self.assertNotIn("shell", kwargs)

    def test_says_why_it_failed(self):
        result, _ = self.cancel(41, Done(1, stderr=b"cancel: cancel-job failed: Job #41 is\x1b[0m already completed\n"))
        self.assertEqual(result, {"ok": False, "error": "cancel: cancel-job failed: Job #41 is[0m already completed"})
        self.assertEqual(self.cancel(41, Done(1))[0], {"ok": False, "error": "Could not cancel the job"})
        self.assertEqual(self.cancel(41, OSError("gone"))[0], {"ok": False, "error": "Could not reach the print service"})
        self.assertEqual(self.cancel(41, subprocess.TimeoutExpired("cancel", 8))[0]["ok"], False)

    def test_refuses_without_a_queue_or_a_sane_job(self):
        for job in (0, -1, 2 ** 31, 2 ** 40):
            result, calls = self.cancel(job, Done(0))
            self.assertEqual(result, {"ok": False, "error": "No such job"})
            self.assertEqual(calls, [])
        result, calls = self.cancel(41, Done(0), devices={}, default="")
        self.assertEqual((result["ok"], calls), (False, []))
        # An unknown queue name falls back to the default one, never to the name given.
        result, calls = self.cancel(41, Done(0), queue="Elsewhere")
        self.assertEqual(calls[0][0], ["/usr/bin/cancel", QUEUE + "-41"])


# ------------------------------------------------------------------- print

class Print(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name

    def file(self, name, data=b"%PDF-1.4 test"):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def send(self, path, result=None, gray=False, copy=False, hold=False, duplex=False, devices=None, default=QUEUE, queue=""):
        run = recorder(Done(0, b"request id is %s-77 (1 file(s))\n" % QUEUE.encode()) if result is None else result)
        devices = {QUEUE: "ipp://x/ipp/print"} if devices is None else devices
        with mock.patch.object(B, "run", lpstat(devices, default)), mock.patch.object(B.subprocess, "run", run):
            return B.print_file(queue, path, gray, copy, hold, duplex), run.calls

    def test_hands_the_file_to_lp(self):
        path = self.file("tax form.pdf")
        result, calls = self.send(path)
        self.assertEqual(result, {"ok": True, "job": 77, "name": "tax form.pdf", "message": "Sent to the printer: tax form.pdf"})
        argv, kwargs = calls[0]
        self.assertEqual(argv, ["/usr/bin/lp", "-d", QUEUE, "-t", "tax form.pdf", "--", path])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertLessEqual(kwargs["timeout"], 30)
        self.assertEqual(set(kwargs["env"]), {"LC_ALL", "PATH", "HOME"})
        self.assertNotIn("shell", kwargs)

    def test_the_options(self):
        path = self.file("scan.jpg")
        argv = self.send(path, gray=True)[1][0][0]
        self.assertEqual(argv[5:-2], ["-o", "print-color-mode=monochrome"])
        argv = self.send(path, duplex=True)[1][0][0]
        self.assertEqual(argv[5:-2], ["-o", "sides=two-sided-long-edge"])
        argv = self.send(path, copy=True)[1][0][0]
        self.assertEqual(argv[5:-2], ["-o", "print-scaling=none"])
        argv = self.send(path, gray=True, duplex=True, copy=True, hold=True)[1][0][0]
        self.assertEqual(argv[5:-2], ["-o", "print-color-mode=monochrome", "-o", "sides=two-sided-long-edge", "-o", "print-scaling=none", "-H", "hold"])
        # The file is always last, after "--", so its name is never read as an option.
        self.assertEqual(argv[-2:], ["--", path])

    def test_every_kind_it_takes(self):
        for name in ("a.pdf", "b.JPG", "c.jpeg", "d.png", "e.gif", "f.txt", "G.PDF"):
            self.assertTrue(self.send(self.file(name))[0]["ok"], name)

    def test_refuses_other_kinds_of_file(self):
        for name in ("run.sh", "page.html", "doc.docx", "noextension", "archive.pdf.zip", ".pdf.exe", "config.ps", "x.svg"):
            result, calls = self.send(self.file(name))
            self.assertEqual(result, {"ok": False, "error": "Only PDF, picture and text files can be printed from here"}, name)
            self.assertEqual(calls, [])

    def test_refuses_what_is_not_a_readable_file(self):
        missing = os.path.join(self.folder, "missing.pdf")
        self.assertEqual(self.send(missing)[0], {"ok": False, "error": "That file is not there any more"})
        folder = os.path.join(self.folder, "folder.pdf")
        os.mkdir(folder)
        self.assertEqual(self.send(folder)[0], {"ok": False, "error": "That file cannot be read"})
        self.assertEqual(self.send(self.file("empty.pdf", b""))[0], {"ok": False, "error": "That file is empty"})
        for bad in ("relative.pdf", "", "~/a.pdf", "-o raw.pdf", "/tmp/a\x00.pdf", "/" + "a" * 1100 + ".pdf"):
            result, calls = self.send(bad)
            self.assertEqual(result, {"ok": False, "error": "That is not a file path"}, repr(bad[:20]))
            self.assertEqual(calls, [])

    @unittest.skipIf(os.geteuid() == 0, "root can read anything")
    def test_refuses_a_file_it_may_not_read(self):
        path = self.file("secret.pdf")
        os.chmod(path, 0)
        self.assertEqual(self.send(path)[0], {"ok": False, "error": "That file cannot be read"})

    def test_refuses_a_fifo_or_a_device(self):
        fifo = os.path.join(self.folder, "pipe.pdf")
        os.mkfifo(fifo)
        result, calls = self.send(fifo)
        self.assertEqual((result["ok"], calls), (False, []))
        link = os.path.join(self.folder, "null.txt")
        os.symlink("/dev/null", link)
        result, calls = self.send(link)
        self.assertEqual((result["ok"], calls), (False, []))

    def test_refuses_a_huge_file(self):
        path = self.file("big.pdf", b"x" * 2048)
        with mock.patch.object(B, "MAX_PRINT_BYTES", 1024):
            result, calls = self.send(path)
        self.assertEqual(result, {"ok": False, "error": "That file is too large to print from here"})
        self.assertEqual(calls, [])

    def test_no_printer(self):
        result, calls = self.send(self.file("a.pdf"), devices={}, default="")
        self.assertEqual(result, {"ok": False, "error": "No printer is set up"})
        self.assertEqual(calls, [])

    def test_which_queue(self):
        path = self.file("a.pdf")
        devices = {QUEUE: "ipp://x/", "Office": "ipp://y/"}
        self.assertEqual(self.send(path, devices=devices, queue="Office")[1][0][0][2], "Office")
        self.assertEqual(self.send(path, devices=devices, queue="Gone")[1][0][0][2], QUEUE)
        self.assertEqual(self.send(path, devices=devices, default="")[1][0][0][2], "Office")

    def test_lp_saying_no(self):
        path = self.file("a.pdf")
        result, _ = self.send(path, Done(1, stderr=b"lp: The printer or class does not exist.\n"))
        self.assertEqual(result, {"ok": False, "error": "lp: The printer or class does not exist."})
        self.assertEqual(self.send(path, Done(0, b"something unexpected\n"))[0], {"ok": False, "error": "The printer did not take the file"})
        self.assertEqual(self.send(path, OSError("no lp"))[0], {"ok": False, "error": "Could not reach the print service"})
        self.assertEqual(self.send(path, subprocess.TimeoutExpired("lp", 30))[0]["ok"], False)

    def test_an_odd_file_name_is_cleaned_for_the_title(self):
        path = self.file("in\x1b[31mvoice\n.pdf")
        result, calls = self.send(path)
        self.assertEqual(result["name"], "in[31mvoice.pdf")
        argv = calls[0][0]
        self.assertEqual(argv[argv.index("-t") + 1], "in[31mvoice.pdf")
        self.assertEqual(argv[-1], path)


# --------------------------------------------------------------------- main

class Main(unittest.TestCase):
    def run_main(self, *args, **patches):
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(B, name, value))
            stack.enter_context(contextlib.redirect_stdout(out))
            code = B.main(["printer.py"] + list(args))
        text = out.getvalue()
        self.assertEqual(text.count("\n"), 1)
        self.assertTrue(text.endswith("\n"))
        return code, json.loads(text)

    def test_status(self):
        seen = []
        status = lambda queue, uri: seen.append((queue, uri)) or {"ok": True}  # noqa: E731
        self.assertEqual(self.run_main("status", status=status), (0, {"ok": True}))
        self.run_main("status", "--queue", "Office", "--uri", "ipp://p.local:631/ipp/print", status=status)
        self.run_main("status", "--queue", "bad queue;", status=status)
        self.run_main("status", "--queue", status=status)
        self.assertEqual(seen, [("", ""), ("Office", "ipp://p.local:631/ipp/print"), ("", "")])

    def test_cancel(self):
        seen = []
        cancel = lambda queue, job: seen.append((queue, job)) or {"ok": False, "error": "no"}  # noqa: E731
        self.assertEqual(self.run_main("cancel", "41", cancel=cancel), (1, {"ok": False, "error": "no"}))
        self.run_main("cancel", "42", "--queue", "Office", cancel=cancel)
        for bad in (["cancel"], ["cancel", "-1"], ["cancel", "4x"], ["cancel", "1", "2"], ["cancel", "9" * 11], ["cancel", "--all"]):
            code, result = self.run_main(*bad, cancel=cancel)
            self.assertEqual(code, 1)
            self.assertTrue(result["error"].startswith("usage:"), bad)
        self.assertEqual(seen, [("", 41), ("Office", 42)])

    def test_print(self):
        seen = []
        print_file = lambda *args: seen.append(args) or {"ok": True, "job": 1}  # noqa: E731
        self.assertEqual(self.run_main("print", "/a/b.pdf", print_file=print_file)[0], 0)
        self.run_main("print", "--gray", "--duplex", "/a/b.pdf", "--copy", "--queue", "Office", print_file=print_file)
        self.run_main("print", "/a/b.pdf", "--hold", print_file=print_file)
        self.assertEqual(seen, [("", "/a/b.pdf", False, False, False, False), ("Office", "/a/b.pdf", True, True, False, True),
                                ("", "/a/b.pdf", False, False, True, False)])
        for bad in (["print"], ["print", "/a.pdf", "/b.pdf"], ["print", "--gray"], ["print", "--duplex"]):
            self.assertEqual(self.run_main(*bad, print_file=print_file)[0], 1)
        self.assertEqual(len(seen), 3)

    def test_the_print_flags_belong_to_print_only(self):
        self.assertEqual(self.run_main("status", "--hold", status=lambda q, u: {"ok": True})[0], 1)
        self.assertEqual(self.run_main("status", "--duplex", status=lambda q, u: {"ok": True})[0], 1)
        self.assertEqual(self.run_main("cancel", "4", "--gray", cancel=lambda q, j: {"ok": True})[0], 1)
        self.assertEqual(self.run_main("cancel", "4", "--duplex", cancel=lambda q, j: {"ok": True})[0], 1)

    def test_anything_else_is_a_usage_error(self):
        for args in ([], ["help"], ["status", "extra"], ["delete", "1"], ["--queue", "x"]):
            code, result = self.run_main(*args)
            self.assertEqual(code, 1)
            self.assertEqual(result["ok"], False)


class EndToEnd(unittest.TestCase):
    """The file as the widget starts it: python -I -S, one line of JSON out."""

    def test_usage_error_as_a_process(self):
        done = subprocess.run([sys.executable, "-I", "-S", str(ROOT / "bridge" / "printer.py"), "nonsense"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stderr, b"")
        self.assertEqual(json.loads(done.stdout)["ok"], False)

    def test_no_bytecode_is_left_behind(self):
        self.assertFalse((ROOT / "bridge" / "__pycache__").exists())


if __name__ == "__main__":
    unittest.main()
