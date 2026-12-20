#!/usr/bin/python3 -I
"""Static checks that keep the plugin inside the security rules: plain-text
QML sinks, absolute argv-only processes, no shell strings, no invisible
characters, a bridge that only reads (except the two things it is asked to
do: cancel a job, print a file), validated IPC, a manifest that matches the
code.

    python3 -I tests/test_hardening.py
"""

import sys

sys.dont_write_bytecode = True

import json  # noqa: E402
import os  # noqa: E402
import pathlib  # noqa: E402
import re  # noqa: E402
import unittest  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "bridge" / "printer.py"
SCAN = ROOT / "bin" / "scan-to-photos"
SKIP = {".git", "__pycache__", "node_modules"}


def sources(*suffixes, tests=True):
    for path in sorted(ROOT.rglob("*")):
        parts = set(path.relative_to(ROOT).parts)
        if not path.is_file() or path.suffix not in suffixes or SKIP & parts:
            continue
        if tests or "tests" not in parts:
            yield path


def blocks(text, type_name):
    """The body of every `TypeName {` block, braces matched."""
    for match in re.finditer(r"(?<![\w.])" + type_name + r"\s*\{", text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        yield text.count("\n", 0, match.start()) + 1, text[match.end():i - 1]


def own_properties(body):
    """The block's text with nested child blocks removed."""
    out, depth = [], 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def function_body(text, name):
    match = re.search(r"function " + re.escape(name) + r"\([^)]*\)[^{]*\{", text)
    if not match:
        return None
    depth, i = 1, match.end()
    while depth and i < len(text):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return text[match.end():i - 1]


# Built from code points so this file holds none of them itself.
INVISIBLE = re.compile("[%s]" % "".join(
    "%s-%s" % (chr(a), chr(b)) for a, b in (
        (0x061C, 0x061C), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x2069), (0xFEFF, 0xFEFF),
        (0xE000, 0xF8FF), (0xF0000, 0x10FFFF),
    )
))


class Qml(unittest.TestCase):
    def test_every_text_is_plain(self):
        missing = []
        for path in sources(".qml"):
            text = path.read_text()
            for line, body in blocks(text, "Text"):
                if "textFormat: Text.PlainText" not in own_properties(body):
                    missing.append(f"{path.relative_to(ROOT)}:{line}")
        self.assertEqual(missing, [], "Text without textFormat: Text.PlainText")

    def test_no_whole_output_collectors_or_shell_strings(self):
        for path in sources(".qml"):
            text = path.read_text()
            self.assertNotIn("StdioCollector", text, path.name)
            self.assertIsNone(re.search(r'"(?:ba)?sh"\s*,\s*"-l?c"', text), path.name)
            self.assertIsNone(re.search(r'"-l?c"\s*,', text), path.name)
            self.assertNotIn("bar.run(", text, path.name)
            self.assertNotIn("eval(", text, path.name)
            self.assertNotIn("Qt.openUrlExternally", text, path.name)
            self.assertNotIn("XMLHttpRequest", text, path.name)

    def test_processes_start_absolute_programs(self):
        seen = 0
        for path in sources(".qml"):
            text = path.read_text()
            for match in re.finditer(r"(?:command\s*[:=]|execDetached\()\s*\[\s*([^\],\s]+)", text):
                first = match.group(1)
                line = text.count("\n", 0, match.start()) + 1
                self.assertTrue(first.startswith('"/usr/bin/'), f"{path.name}:{line} starts with {first}")
                seen += 1
        self.assertGreaterEqual(seen, 6)
        service = (ROOT / "Service.qml").read_text()
        # The only built argv is the bridge's, and it starts absolute and isolated.
        self.assertIn('var base = ["/usr/bin/python3", "-I", "-S", root.bridgePath].concat(args)', service)
        commands = re.findall(r"\.command\s*=\s*(.+)", service)
        self.assertEqual(sorted(c.split("(")[0].split('"')[0] for c in commands if not c.startswith("[")), ["bridge"] * 3)

    def test_every_process_reads_into_a_bounded_buffer(self):
        service = (ROOT / "Service.qml").read_text()
        processes = list(blocks(service, "Process"))
        self.assertEqual(len(processes), 5)
        for line, body in processes:
            self.assertIn("SplitParser", body, f"Service.qml:{line}")
            self.assertRegex(body, r"\.length \+ chunk\.length <= ", f"Service.qml:{line}")

    def test_every_process_but_the_file_chooser_has_a_deadline(self):
        service = (ROOT / "Service.qml").read_text()
        for name in ("statusProc", "printProc", "cancelProc"):
            self.assertRegex(service, r"running: %s\.running\s+onTriggered: %s\.signal\(15\)" % (name, name), name)
        # scanProc runs in a timeout-managed process group and escalates SIGTERM to SIGKILL.
        self.assertRegex(
            service,
            r"id: scanDeadline\s+interval: \d+\s+running: scanProc\.running\s+onTriggered:\s*\{\s*scanProc\.signal\(15\)\s+scanKillDeadline\.restart\(\)\s*\}",
        )
        self.assertRegex(
            service,
            r"id: scanKillDeadline\s+interval: \d+\s+onTriggered: if \(scanProc\.running\) scanProc\.signal\(9\)",
        )

    def test_notifications_only_carry_cleaned_text(self):
        service = (ROOT / "Service.qml").read_text()
        calls = re.findall(r'"/usr/bin/omarchy-notification-send",(.*?)\]\)', service, re.S)
        self.assertEqual(len(calls), 2)
        for call in calls:
            lines = [line.strip().rstrip(",") for line in call.strip().splitlines()]
            for line in lines:
                if line.startswith('"-g"') or line.startswith('"-u"'):
                    continue
                dynamic = re.sub(r'"[^"]*"', "", line)
                if re.search(r"[A-Za-z_]", dynamic.replace("ok", "").replace("?", "").replace(":", "")):
                    self.assertTrue(line.startswith("P.noticeText("), line)
            # Nothing the printer says can become --exec.
            self.assertNotIn("--exec", call)

    def test_glyphs_and_colours_come_from_the_shell(self):
        for path in sources(".qml"):
            text = path.read_text()
            self.assertIsNone(re.search(r"(?<![\w.])Color\.[a-z]", text), f"{path.name}: bare Color.x is undefined on Qt 6.12")
            self.assertIsNone(re.search(r"\bduration\s*:\s*\d+\b", text), f"{path.name}: wrap animation durations in Style.duration(...)")
            self.assertNotIn("Text.RichText", text)
            self.assertNotIn("Text.StyledText", text)
            self.assertNotIn("Text.MarkdownText", text)
            self.assertNotIn("Text.AutoText", text)

    def test_the_thumbnail_only_shows_a_local_file(self):
        panel = (ROOT / "Panel.qml").read_text()
        images = list(blocks(panel, "Image"))
        self.assertEqual(len(images), 1)
        own = own_properties(images[0][1])
        self.assertRegex(own, r"source:\s*[^\n]*P\.fileUrl\(")
        self.assertIn("sourceSize", own)
        self.assertIn("asynchronous: true", own)


class Ipc(unittest.TestCase):
    def setUp(self):
        panel = (ROOT / "Panel.qml").read_text()
        handlers = list(blocks(panel, "IpcHandler"))
        self.assertEqual(len(handlers), 1)
        self.body = handlers[0][1]
        self.service = (ROOT / "Service.qml").read_text()

    def test_the_commands(self):
        names = re.findall(r"function (\w+)\(", self.body)
        self.assertEqual(names, ["open", "close", "toggle", "refresh", "status", "scan", "copy", "printFile"])
        self.assertIn('target: "printer"', self.body)
        # "print" is not a legal IPC function name: the whole widget fails to load.
        self.assertNotIn("print", names)

    def test_every_argument_and_return_is_typed(self):
        for signature in re.findall(r"function \w+\(([^)]*)\)([^{]*)\{", self.body):
            args, returns = signature
            self.assertRegex(returns.strip(), r"^: (void|string)$")
            for arg in filter(None, (a.strip() for a in args.split(","))):
                self.assertRegex(arg, r"^\w+: string$")

    def test_scan_only_takes_a_known_source(self):
        self.assertIn("P.validSource(", function_body(self.body, "scan"))
        scan = function_body(self.service, "scan")
        self.assertIn("var s = P.validSource(source)", scan)
        self.assertIn(
            'scanProc.command = ["/usr/bin/timeout", "--kill-after=5", "600", "/usr/bin/bash", root.scanPath, s]',
            scan,
        )

    def test_print_only_takes_a_clean_absolute_path(self):
        body = function_body(self.service, "printFile")
        self.assertIn("var p = P.cleanPath(path)", body)
        self.assertIn('if (p === "")', body)
        self.assertIn("path: p", body)
        nxt = function_body(self.service, "printNext")
        self.assertIn('var args = ["print", job.path]', nxt)

    def test_cancel_only_takes_a_job_number(self):
        body = function_body(self.service, "cancelJob")
        self.assertIn("P.whole(id, 1, 2147483647, 0)", body)
        self.assertIn('bridge(["cancel", String(job)])', body)

    def test_the_queue_setting_is_checked_before_it_is_an_argument(self):
        body = function_body(self.service, "bridge")
        self.assertRegex(body, r"if \(/\^\[A-Za-z0-9_\.\\-\]\{1,127\}\$/\.test\(queue\)\) base = base\.concat\(\[\"--queue\", queue\]\)")

    def test_opening_a_scan_stays_inside_the_scan_folder(self):
        body = function_body(self.service, "openScan")
        self.assertIn("P.cleanPath(path)", body)
        self.assertIn('p.indexOf(dir + "/") !== 0', body)
        self.assertIn('["/usr/bin/xdg-open", p]', body)


class Bridge(unittest.TestCase):
    def setUp(self):
        self.text = BRIDGE.read_text()

    def test_python_never_uses_a_shell(self):
        for path in sources(".py", tests=False):
            text = path.read_text()
            for bad in ("shell=True", "os.system(", "os.popen(", "Popen(", "eval(", "exec(", "pickle", "__import__"):
                self.assertNotIn(bad, text, path.name)

    def test_starts_isolated_and_writes_no_bytecode(self):
        self.assertTrue(self.text.startswith("#!/usr/bin/python3 -I\n"))
        self.assertLess(self.text.index("sys.dont_write_bytecode = True"), self.text.index("import http.client"))
        self.assertTrue(os.access(BRIDGE, os.X_OK))

    def test_standard_library_only(self):
        allowed = {"sys", "http.client", "json", "os", "re", "socket", "stat", "struct", "subprocess", "urllib.parse", "pwd"}
        imports = set(re.findall(r"^\s*import ([\w.]+)", self.text, re.M)) | set(re.findall(r"^\s*from ([\w.]+) import", self.text, re.M))
        self.assertLessEqual(imports, allowed)

    def test_the_programs_it_starts(self):
        programs = dict(re.findall(r'^([A-Z]+) = "(/[^"]+)"$', self.text, re.M))
        self.assertEqual(programs, {
            "LPSTAT": "/usr/bin/lpstat", "IPPFIND": "/usr/bin/ippfind", "CANCEL": "/usr/bin/cancel",
            "LP": "/usr/bin/lp",
        })
        self.assertIn('CUPS_SOCKET = "/run/cups/cups.sock"', self.text)
        # Every argv starts with one of them.
        starts = re.findall(r"(?:run\(|subprocess\.run\(|argv = )\[([A-Za-z_]+)", self.text)
        self.assertEqual(sorted(starts), ["CANCEL", "IPPFIND", "LP", "LPSTAT", "LPSTAT", "LPSTAT"])
        self.assertEqual(self.text.count("subprocess.run("), 3)

    def test_every_subprocess_has_a_deadline_and_a_bare_environment(self):
        calls = re.findall(r"subprocess\.run\((.*?)check=False\)", self.text, re.S)
        self.assertEqual(len(calls), 3)
        for call in calls:
            self.assertIn("timeout=", call)
            self.assertIn("stdin=subprocess.DEVNULL", call)
            self.assertIn("env=env", call)
        self.assertEqual(self.text.count('env = {"LC_ALL": "C", "PATH": "/usr/bin", "HOME": os.environ.get("HOME", "/")}'), 3)

    def test_the_file_to_print_comes_after_a_double_dash(self):
        self.assertIn('argv += ["--", path]', self.text)
        self.assertLess(self.text.index('argv += ["-H", "hold"]'), self.text.index('argv += ["--", path]'))

    def test_writes_nothing_to_disk(self):
        opens = re.findall(r"(?<![\w.])open\(([^\n]*)", self.text)
        self.assertEqual(len(opens), 1)
        self.assertIn("user-dirs.dirs", opens[0])
        self.assertNotRegex(opens[0], r"""["'][wax+]""")
        for bad in ("os.remove", "os.unlink", "os.rename", "os.replace", "os.mkdir", "os.makedirs", "os.chmod",
                    "os.symlink", "shutil", "tempfile", ".write_text", ".write_bytes"):
            self.assertNotIn(bad, self.text, bad)

    def test_talks_plain_http_to_the_printer_and_nothing_else(self):
        for bad in ("HTTPSConnection", "urlopen", "import ssl", "requests", "ftplib", "smtplib"):
            self.assertNotIn(bad, self.text, bad)
        # No address is built in: the printer is the one the queue points at.
        code = re.sub(r'""".*?"""', "", self.text, flags=re.S)
        self.assertIsNone(re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", code))
        self.assertEqual(re.findall(r"[\w.-]+\.(?:com|net|org|io)\b", code), [])
        self.assertEqual(self.text.count("http.client.HTTPConnection("), 2)
        for line in re.findall(r"http\.client\.HTTPConnection\([^\n]*", self.text):
            self.assertIn("timeout=", line)

    def test_replies_are_bounded(self):
        self.assertIn("reply.read(MAX_BODY + 1)", self.text)
        self.assertIn("done.stdout[:65536]", self.text)
        self.assertIn("fh.read(8192)", self.text)
        self.assertIn("if n >= 5000:", self.text)


class ScanScript(unittest.TestCase):
    def setUp(self):
        self.text = SCAN.read_text()

    def test_shape(self):
        self.assertTrue(self.text.startswith("#!/usr/bin/bash\n"))
        self.assertIn("\nset -u\n", self.text)
        self.assertIn("\numask 077\n", self.text)
        self.assertTrue(os.access(SCAN, os.X_OK))
        for bad in ("eval ", "sudo", "pkexec", "curl -k", "--insecure", "| sh", "| bash", "wget"):
            self.assertNotIn(bad, self.text, bad)

    def test_the_file_name_is_cleaned_and_allocated_atomically(self):
        self.assertIn("tr -c 'A-Za-z0-9._-' '-'", self.text)
        self.assertIn("s/^[.-]*//", self.text)
        # Destination selection uses atomic O_CREAT|O_EXCL|O_NOFOLLOW with 0600, never an existence check.
        self.assertNotIn('[ -e "$OUT/', self.text)
        self.assertIn("os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW", self.text)
        self.assertIn("0o600", self.text)
        self.assertIn("os.fchmod(dir_fd, 0o700)", self.text)

    def test_resource_limits_and_child_cleanup(self):
        self.assertIn("--batch-count=", self.text)
        self.assertIn("ulimit -f", self.text)
        self.assertIn("timeout --kill-after=5", self.text)
        for flag in ("-limit memory", "-limit map", "-limit disk", "-limit area", "-limit width", "-limit height", "-limit list-length", "-limit time"):
            self.assertIn(flag, self.text, flag)
        self.assertIn("trap 'on_signal TERM' TERM", self.text)
        self.assertIn('kill -TERM -- "-$pid"', self.text)
        self.assertIn('kill -KILL -- "-$pid"', self.text)

    def test_the_only_network_call_is_the_scanner_status(self):
        calls = re.findall(r"curl [^\n]*(?:\n\s+[^\n]*)*\"http://\$HOST/eSCL/ScannerStatus\"", self.text)
        self.assertEqual(len(calls), 1)
        self.assertIn("--proto =http", calls[0])
        self.assertIn("--max-redirs 0", calls[0])
        self.assertIn("--max-filesize", calls[0])
        self.assertEqual(len(re.findall(r"\bcurl\b", self.text)), 1)

    def test_temporary_files_are_removed(self):
        self.assertIn("tmp=$(mktemp -d) || exit 1", self.text)
        self.assertIn("trap cleanup EXIT", self.text)
        self.assertIn('rm -rf "$tmp"', self.text)


class Files(unittest.TestCase):
    def test_no_invisible_or_private_use_characters(self):
        checked = 0
        paths = list(sources(".qml", ".js", ".py", ".json", ".md", ".yml")) + [SCAN, ROOT / "LICENSE", ROOT / ".gitignore"]
        for path in paths:
            if not path.exists():
                continue
            text = path.read_text()
            found = INVISIBLE.search(text)
            line = text.count("\n", 0, found.start()) + 1 if found else 0
            self.assertIsNone(found, f"{path.relative_to(ROOT)}:{line}")
            checked += 1
        self.assertGreaterEqual(checked, 8)

    def test_no_secrets_or_personal_paths(self):
        for path in list(sources(".qml", ".js", ".py", ".json", ".md", ".yml")) + [SCAN]:
            text = path.read_text()
            self.assertIsNone(re.search(r"/home/(?!someone\b)\w+", text), path.name)
            self.assertIsNone(re.search(r"(?i)(password|token|secret|api[_-]?key)\s*[:=]\s*[\"'][^\"']", text), path.name)

    def test_manifest_matches_the_code(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        self.assertEqual(manifest["id"], "auxxed.printer")
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(sorted(manifest["kinds"]), ["bar-widget", "service"])
        for entry in manifest["entryPoints"].values():
            self.assertTrue((ROOT / entry).is_file(), entry)
        panel = (ROOT / "Panel.qml").read_text()
        self.assertIn('moduleName: "auxxed.printer"', panel)
        widget = manifest["barWidget"]
        used = sorted(set(re.findall(r'setting\("(\w+)"', panel)))
        self.assertEqual(used, sorted(widget["defaults"]))
        self.assertEqual(sorted(item["key"] for item in widget["schema"]), sorted(widget["defaults"]))
        # The panel's fallbacks are the manifest's defaults.
        for key, value in widget["defaults"].items():
            fallback = re.search(r'setting\("%s", ([^)]+)\)' % key, panel).group(1)
            self.assertEqual(json.loads(fallback), value, key)
        self.assertFalse(widget["allowMultiple"])

    def test_the_readme_lists_every_ipc_command_and_setting(self):
        readme = (ROOT / "README.md").read_text()
        for command in ("open", "close", "toggle", "refresh", "status", "scan", "copy", "printFile"):
            self.assertIn("omarchy-shell printer " + command, readme, command)
        manifest = json.loads((ROOT / "manifest.json").read_text())
        for key in manifest["barWidget"]["defaults"]:
            self.assertIn("`%s`" % key, readme, key)

    def test_ci_runs_every_test_file(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text()
        for path in sorted((ROOT / "tests").glob("test_*")):
            self.assertIn("tests/" + path.name, workflow, path.name)
        self.assertIn("contents: read", workflow)
        self.assertIn("persist-credentials: false", workflow)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$", uses)


if __name__ == "__main__":
    unittest.main()
