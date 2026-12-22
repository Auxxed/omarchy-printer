#!/usr/bin/python3 -I
"""Behavioural tests for bin/scan-to-photos: resource ceilings (response bytes,
page count, page/total bytes, ImageMagick decoded-resource limits), timeout and
SIGTERM process-group cleanup, private 0700/0600 permissions, symlink safety,
and race-free concurrent destination allocation.

    python3 -I tests/test_scan.py
"""

import sys

sys.dont_write_bytecode = True

import concurrent.futures  # noqa: E402
import http.server  # noqa: E402
import os  # noqa: E402
import pathlib  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCAN = ROOT / "bin" / "scan-to-photos"


def write_exe(path: pathlib.Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def make_env(tmp: pathlib.Path, fake_bin: pathlib.Path, extra: dict | None = None) -> dict:
    home = tmp / "home"
    home.mkdir(exist_ok=True)
    env = {
        "HOME": str(home),
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "LC_ALL": "C",
    }
    if extra:
        env.update(extra)
    return env


def install_default_fakes(fake_bin: pathlib.Path, *, magick_log: pathlib.Path | None = None,
                          scan_log: pathlib.Path | None = None, payload: str = "JPEGDATA") -> None:
    write_exe(
        fake_bin / "xdg-user-dir",
        '#!/usr/bin/bash\nprintf "%s/Pictures\\n" "$HOME"\n',
    )
    write_exe(
        fake_bin / "notify-send",
        "#!/usr/bin/bash\nexit 0\n",
    )
    write_exe(
        fake_bin / "curl",
        '#!/usr/bin/bash\nprintf "<ScannerStatus><AdfState>ScannerAdfEmpty</AdfState></ScannerStatus>"\n',
    )
    scan_log_line = f'printf "%s\\n" "$@" >> "{scan_log}"\n' if scan_log else ""
    write_exe(
        fake_bin / "scanimage",
        f"""#!/usr/bin/bash
{scan_log_line}out=""
batch=""
count=1
for arg in "$@"; do
  case "$arg" in
    --batch=*) batch="${{arg#--batch=}}" ;;
    --batch-count=*) count="${{arg#--batch-count=}}" ;;
  esac
done
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi
  shift
done
if [ -n "$batch" ]; then
  n="${{FAKE_SCAN_PAGES:-2}}"
  if [ -z "${{FAKE_IGNORE_BATCH_COUNT:-}}" ] && [ "$n" -gt "$count" ]; then n="$count"; fi
  for i in $(seq 1 "$n"); do
    target=$(printf "$batch" "$i")
    printf 'PNG-PAGE-%d-%s' "$i" "${{FAKE_PAYLOAD:-{payload}}}" > "$target"
  done
  exit 7
fi
printf 'PNG-GLASS-%s' "${{FAKE_PAYLOAD:-{payload}}}" > "$out"
exit 0
""",
    )
    magick_log_line = f'printf "%s\\n" "$*" >> "{magick_log}"\n' if magick_log else ""
    write_exe(
        fake_bin / "magick",
        f"""#!/usr/bin/bash
{magick_log_line}last="${{@: -1}}"
if [ "$last" = "info:" ]; then
  printf '100x200+10+10 400 500\\n'
  exit 0
fi
printf 'JPG-%s' "${{FAKE_PAYLOAD:-{payload}}}" > "$last"
exit 0
""",
    )


class ScanResourceLimits(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._td.name)
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def test_status_response_byte_ceiling_falls_back_safely(self):
        scan_log = self.tmp / "scan.args"
        install_default_fakes(self.fake_bin, scan_log=scan_log)

        class BigStreamHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.end_headers()
                # Stream far more than SCAN_MAX_STATUS_BYTES without Content-Length.
                chunk = b"X" * 4096
                try:
                    for _ in range(32):
                        self.wfile.write(chunk)
                    self.wfile.write(b"<AdfState>ScannerAdfLoaded</AdfState>")
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        # Remove fake curl so real curl hits our local HTTP server.
        (self.fake_bin / "curl").unlink()
        server = http.server.HTTPServer(("127.0.0.1", 0), BigStreamHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.handle_request, daemon=True)
        t.start()
        try:
            env = make_env(
                self.tmp,
                self.fake_bin,
                {
                    "SCAN_HOST": f"127.0.0.1:{port}",
                    "SCAN_MAX_STATUS_BYTES": "1024",
                    "SCAN_STATUS_TIMEOUT": "5",
                },
            )
            res = subprocess.run([str(SCAN), "auto", "status-cap"], env=env, capture_output=True, text=True, timeout=15)
        finally:
            server.server_close()
            t.join(timeout=2)

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        # Because the oversized status reply was rejected, auto fell back to Flatbed (not ADF).
        args_text = scan_log.read_text()
        self.assertIn("Flatbed", args_text)
        self.assertNotIn("ADF", args_text)

    def test_feeder_passes_batch_count_and_clamps_ceiling(self):
        scan_log = self.tmp / "scan.args"
        install_default_fakes(self.fake_bin, scan_log=scan_log)
        env = make_env(
            self.tmp,
            self.fake_bin,
            {"SCAN_MAX_PAGES": "9999", "FAKE_SCAN_PAGES": "2"},
        )
        res = subprocess.run([str(SCAN), "feeder", "clamped"], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("--batch-count=100", scan_log.read_text())

    def test_feeder_rejects_pages_exceeding_max_pages(self):
        install_default_fakes(self.fake_bin)
        env = make_env(
            self.tmp,
            self.fake_bin,
            {
                "SCAN_MAX_PAGES": "3",
                "FAKE_SCAN_PAGES": "5",
                "FAKE_IGNORE_BATCH_COUNT": "1",
            },
        )
        res = subprocess.run([str(SCAN), "feeder", "too-many"], env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Too many pages", res.stdout)
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        self.assertEqual(list(scan_dir.glob("*")), [])

    def test_single_page_byte_ceiling_enforced_by_rlimit_and_check(self):
        install_default_fakes(self.fake_bin)
        # Replace scanimage with one that attempts to write 64 KiB when cap is 2 KiB.
        write_exe(
            self.fake_bin / "scanimage",
            """#!/usr/bin/bash
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then out="$2"; shift 2; continue; fi
  shift
done
dd if=/dev/zero of="$out" bs=1024 count=64 2>/dev/null
""",
        )
        env = make_env(self.tmp, self.fake_bin, {"SCAN_MAX_PAGE_BYTES": "2048"})
        res = subprocess.run([str(SCAN), "glass", "too-big"], env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("size limit", res.stdout.lower())
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        self.assertEqual(list(scan_dir.glob("*")), [])

    def test_batch_total_byte_ceiling_enforced(self):
        install_default_fakes(self.fake_bin)
        write_exe(
            self.fake_bin / "scanimage",
            """#!/usr/bin/bash
batch=""
for arg in "$@"; do
  case "$arg" in --batch=*) batch="${arg#--batch=}" ;; esac
done
for i in 1 2 3; do
  target=$(printf "$batch" "$i")
  dd if=/dev/zero of="$target" bs=1024 count=2 2>/dev/null
done
exit 7
""",
        )
        env = make_env(
            self.tmp,
            self.fake_bin,
            {"SCAN_MAX_PAGE_BYTES": "4096", "SCAN_MAX_TOTAL_BYTES": "4096"},
        )
        res = subprocess.run([str(SCAN), "feeder", "batch-big"], env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("total size limit", res.stdout.lower())
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        self.assertEqual(list(scan_dir.glob("*")), [])

    def test_magick_receives_decoded_resource_limits_and_bounds_output(self):
        magick_log = self.tmp / "magick.args"
        install_default_fakes(self.fake_bin, magick_log=magick_log)
        env = make_env(
            self.tmp,
            self.fake_bin,
            {
                "SCAN_IM_MEMORY_MIB": "128",
                "SCAN_IM_MAP_MIB": "256",
                "SCAN_IM_DISK_MIB": "256",
                "SCAN_IM_AREA_MP": "64",
                "SCAN_IM_MAX_DIM": "8192",
                "SCAN_CROP_TIMEOUT": "30",
            },
        )
        res = subprocess.run([str(SCAN), "glass", "limits"], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        args = magick_log.read_text()
        for expected in (
            "-limit memory 128MiB",
            "-limit map 256MiB",
            "-limit disk 256MiB",
            "-limit area 64MP",
            "-limit width 8192",
            "-limit height 8192",
            "-limit list-length 8",
            "-limit time 30",
        ):
            self.assertIn(expected, args)

        # Oversized magick output is also rejected.
        write_exe(
            self.fake_bin / "magick",
            """#!/usr/bin/bash
last="${@: -1}"
if [ "$last" = "info:" ]; then printf '100x200+10+10 400 500\\n'; exit 0; fi
dd if=/dev/zero of="$last" bs=1024 count=8 2>/dev/null
""",
        )
        env["SCAN_MAX_PAGE_BYTES"] = "2048"
        res2 = subprocess.run([str(SCAN), "glass", "big-jpg"], env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res2.returncode, 0)
        self.assertFalse((self.tmp / "home" / "Pictures" / "Scanned" / "big-jpg.jpg").exists())

    @unittest.skipUnless(shutil.which("magick"), "ImageMagick not installed")
    def test_real_magick_enforces_dimension_limit_and_private_mode(self):
        src_img = self.tmp / "wide.png"
        out_ok = self.tmp / "ok.jpg"
        out_bad = self.tmp / "bad.jpg"
        subprocess.run(
            ["magick", "-size", "120x120", "xc:white", "-fill", "navy", "-draw", "rectangle 20,20 100,100", str(src_img)],
            check=True,
        )
        env_ok = {"HOME": str(self.tmp), "PATH": "/usr/bin:/bin", "SCAN_IM_MAX_DIM": "256"}
        res_ok = subprocess.run([str(SCAN), "--crop-file", str(src_img), str(out_ok), "glass"], env=env_ok, capture_output=True, text=True, timeout=15)
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        self.assertEqual(stat.S_IMODE(out_ok.stat().st_mode), 0o600)

        env_bad = {"HOME": str(self.tmp), "PATH": "/usr/bin:/bin", "SCAN_IM_MAX_DIM": "64"}
        res_bad = subprocess.run([str(SCAN), "--crop-file", str(src_img), str(out_bad), "glass"], env=env_bad, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res_bad.returncode, 0)
        self.assertFalse(out_bad.exists())


class ScanChildCleanup(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._td.name)
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()
        install_default_fakes(self.fake_bin)

    def tearDown(self):
        self._td.cleanup()

    def _wait_for_pids(self, pidfile: pathlib.Path, count: int = 2, timeout: float = 5.0) -> list[int]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pidfile.exists():
                lines = [l.strip() for l in pidfile.read_text().splitlines() if l.strip().isdigit()]
                if len(lines) >= count:
                    return [int(x) for x in lines[:count]]
            time.sleep(0.05)
        self.fail(f"Timed out waiting for {count} pids in {pidfile}")

    def test_scanimage_timeout_stops_hanging_scanner_and_grandchild(self):
        pidfile = self.tmp / "scan.pids"
        write_exe(
            self.fake_bin / "scanimage",
            f"""#!/usr/bin/bash
trap '' TERM
sleep 60 &
printf '%d\\n%d\\n' "$$" "$!" > "{pidfile}"
wait
""",
        )
        env = make_env(self.tmp, self.fake_bin, {"SCAN_TIMEOUT": "1"})
        t0 = time.monotonic()
        res = subprocess.run([str(SCAN), "glass", "timeout-test"], env=env, capture_output=True, text=True, timeout=15)
        elapsed = time.monotonic() - t0
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("timed out", res.stdout.lower())
        self.assertLess(elapsed, 12.0)
        pids = self._wait_for_pids(pidfile, 2, timeout=1.0)
        time.sleep(0.2)
        for pid in pids:
            self.assertFalse(pid_alive(pid), f"Process {pid} survived scan timeout")

    def test_sigterm_to_script_kills_ignoring_scanimage_and_grandchild(self):
        pidfile = self.tmp / "term.pids"
        write_exe(
            self.fake_bin / "scanimage",
            f"""#!/usr/bin/bash
trap '' TERM
sleep 60 &
printf '%d\\n%d\\n' "$$" "$!" > "{pidfile}"
wait
""",
        )
        env = make_env(self.tmp, self.fake_bin)
        with subprocess.Popen([str(SCAN), "glass", "term-test"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                pids = self._wait_for_pids(pidfile, 2)
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=8)
                time.sleep(0.2)
                for pid in pids:
                    self.assertFalse(pid_alive(pid), f"Child/grandchild {pid} survived SIGTERM")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_sigterm_to_script_kills_ignoring_magick_and_grandchild(self):
        pidfile = self.tmp / "magick.pids"
        write_exe(
            self.fake_bin / "magick",
            f"""#!/usr/bin/bash
trap '' TERM
sleep 60 &
printf '%d\\n%d\\n' "$$" "$!" > "{pidfile}"
wait
""",
        )
        env = make_env(self.tmp, self.fake_bin)
        with subprocess.Popen([str(SCAN), "glass", "magick-term"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                pids = self._wait_for_pids(pidfile, 2)
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=8)
                time.sleep(0.2)
                for pid in pids:
                    self.assertFalse(pid_alive(pid), f"Magick/grandchild {pid} survived SIGTERM")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_service_timeout_wrapper_stops_entire_tree_on_sigterm(self):
        pidfile = self.tmp / "wrapper.pids"
        write_exe(
            self.fake_bin / "scanimage",
            f"""#!/usr/bin/bash
trap '' TERM
sleep 60 &
printf '%d\\n%d\\n' "$$" "$!" > "{pidfile}"
wait
""",
        )
        env = make_env(self.tmp, self.fake_bin)
        # Mirrors Service.qml: ["/usr/bin/timeout", "--kill-after=5", "600", "/usr/bin/bash", root.scanPath, s]
        with subprocess.Popen(
            ["/usr/bin/timeout", "--kill-after=5", "600", "/usr/bin/bash", str(SCAN), "glass"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                pids = self._wait_for_pids(pidfile, 2)
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=8)
                time.sleep(0.2)
                for pid in pids:
                    self.assertFalse(pid_alive(pid), f"Process {pid} survived Service.qml watchdog SIGTERM")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()


class ScanPermissionsAndAtomicity(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._td.name)
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()
        install_default_fakes(self.fake_bin)

    def tearDown(self):
        self._td.cleanup()

    def test_private_0600_files_and_0700_directory_even_under_permissive_umask(self):
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        scan_dir.mkdir(parents=True)
        # Simulate a shared/pre-existing world-readable Pictures/Scanned directory.
        scan_dir.chmod(0o755)
        old_umask = os.umask(0o022)
        try:
            env = make_env(self.tmp, self.fake_bin)
            res = subprocess.run([str(SCAN), "glass", "private-doc"], env=env, capture_output=True, text=True, timeout=15)
        finally:
            os.umask(old_umask)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        out = scan_dir / "private-doc.jpg"
        self.assertTrue(out.is_file())
        self.assertEqual(stat.S_IMODE(scan_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

    def test_dangling_symlink_at_destination_is_not_followed(self):
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        scan_dir.mkdir(parents=True)
        victim = self.tmp / "victim.txt"
        (scan_dir / "trap.jpg").symlink_to(victim)

        env = make_env(self.tmp, self.fake_bin)
        res = subprocess.run([str(SCAN), "glass", "trap"], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(victim.exists(), "Dangling symlink target was created!")
        alt = scan_dir / "trap-2.jpg"
        self.assertTrue(alt.is_file())
        self.assertEqual(stat.S_IMODE(alt.stat().st_mode), 0o600)

    def test_symlink_scan_directory_is_refused(self):
        pics = self.tmp / "home" / "Pictures"
        pics.mkdir(parents=True)
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (pics / "Scanned").symlink_to(elsewhere)

        env = make_env(self.tmp, self.fake_bin)
        res = subprocess.run([str(SCAN), "glass", "escape"], env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(list(elsewhere.glob("*")), [])

    def test_concurrent_scans_never_overwrite_each_other(self):
        workers = 8
        barrier = threading.Barrier(workers)

        def run_one(idx: int) -> tuple[int, str, str]:
            env = make_env(self.tmp, self.fake_bin, {"FAKE_PAYLOAD": f"WORKER-{idx}"})
            barrier.wait()
            res = subprocess.run([str(SCAN), "glass", "shared-name"], env=env, capture_output=True, text=True, timeout=20)
            return res.returncode, res.stdout, res.stderr

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(run_one, range(workers)))

        saved_paths = []
        for rc, out, err in results:
            self.assertEqual(rc, 0, out + err)
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            self.assertEqual(len(lines), 2, out)
            saved_paths.append(pathlib.Path(lines[1]))

        # Every concurrent scan got its own unique path, 0600 mode, and intact payload.
        self.assertEqual(len(set(saved_paths)), workers)
        contents = set()
        for p in saved_paths:
            self.assertTrue(p.is_file())
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            contents.add(p.read_text())
        self.assertEqual(contents, {f"JPG-WORKER-{i}" for i in range(workers)})

    def test_multipage_batch_avoids_partial_collision_without_leaking_files(self):
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        scan_dir.mkdir(parents=True)
        existing = scan_dir / "doc-p2.jpg"
        existing.write_text("KEEP-ME")

        env = make_env(self.tmp, self.fake_bin, {"FAKE_SCAN_PAGES": "2"})
        res = subprocess.run([str(SCAN), "feeder", "doc"], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(existing.read_text(), "KEEP-ME")
        self.assertFalse((scan_dir / "doc-p1.jpg").exists(), "Partial collision leaked doc-p1.jpg")
        for name in ("doc-2-p1.jpg", "doc-2-p2.jpg"):
            p = scan_dir / name
            self.assertTrue(p.is_file(), name)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_dot_and_traversal_names_are_sanitized(self):
        scan_dir = self.tmp / "home" / "Pictures" / "Scanned"
        env = make_env(self.tmp, self.fake_bin)
        for bad in ("..", ".hidden", "../../etc/passwd"):
            res = subprocess.run([str(SCAN), "glass", bad], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            saved = pathlib.Path(res.stdout.strip().splitlines()[-1])
            self.assertEqual(saved.parent, scan_dir)
            self.assertFalse(saved.name.startswith("."), saved.name)
            self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)


FEEDER_STOPS = """#!/usr/bin/bash
for arg in "$@"; do case "$arg" in --batch=*) batch="${arg#--batch=}" ;; esac; done
echo "Scanning infinity pages, incrementing by 1, numbering from 1" >&2
for i in $(seq 1 "$FAKE_SCAN_PAGES"); do
  printf 'PNG-PAGE-%d' "$i" > "$(printf "$batch" "$i")"
done
echo "scanimage: sane_start: $FAKE_REASON" >&2
echo "Batch terminated, $FAKE_SCAN_PAGES pages scanned" >&2
exit "$FAKE_RC"
"""


class IncompleteScans(unittest.TestCase):
    """A scan that lost pages must not read like a whole one."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._td.name)
        self.fake_bin = self.tmp / "bin"
        self.fake_bin.mkdir()
        install_default_fakes(self.fake_bin)

    def tearDown(self):
        self._td.cleanup()

    def feeder(self, pages, reason, rc):
        write_exe(self.fake_bin / "scanimage", FEEDER_STOPS)
        env = make_env(self.tmp, self.fake_bin,
                       {"FAKE_SCAN_PAGES": str(pages), "FAKE_REASON": reason, "FAKE_RC": str(rc)})
        return subprocess.run([str(SCAN), "feeder", "batch"], env=env, capture_output=True, text=True, timeout=15)

    def test_empty_feeder_says_so(self):
        res = self.feeder(0, "Document feeder out of documents", 7)
        self.assertEqual(res.returncode, 1)
        self.assertIn("Scan failed: The feeder is empty.", res.stdout.splitlines()[0])

    def test_reason_is_reported_not_the_batch_summary(self):
        res = self.feeder(0, "Error during device I/O", 9)
        self.assertEqual(res.stdout.splitlines()[0], "Scan failed: sane_start: Error during device I/O")

    def test_jam_after_some_pages(self):
        res = self.feeder(2, "Document feeder jammed", 6)
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        lines = res.stdout.splitlines()
        self.assertTrue(lines[0].startswith("Scanner jammed: 2 pages saved before the jam."), lines[0])
        self.assertEqual(len([l for l in lines[1:] if l.endswith(".jpg")]), 2)

    def test_scanner_error_after_a_page(self):
        res = self.feeder(1, "Error during device I/O", 9)
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("Scan incomplete: 1 page saved, then the scanner stopped", res.stdout)

    def test_whole_batch_still_succeeds(self):
        res = self.feeder(2, "Document feeder out of documents", 7)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("2 pages scanned", res.stdout.splitlines()[0])

    def test_a_page_that_cannot_be_processed_is_reported(self):
        write_exe(self.fake_bin / "magick", """#!/usr/bin/bash
for a in "$@"; do case "$a" in */p002.png) exit 1 ;; esac; done
last="${@: -1}"
if [ "$last" = "info:" ]; then printf '100x200+10+10 400 500\\n'; exit 0; fi
printf 'JPG' > "$last"
""")
        res = self.feeder(3, "Document feeder out of documents", 7)
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("2 pages saved, 1 could not be processed", res.stdout)


if __name__ == "__main__":
    unittest.main()
