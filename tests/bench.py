#!/usr/bin/env python3
"""Reproducible benchmark: main vs optimized bridge/printer.py (ipp_decode + text)."""
import importlib.util
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent


def load_mod(name, src):
    spec = importlib.util.spec_from_loader(name, loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, f"<{name}>", "exec"), mod.__dict__)
    return mod


def main():
    old_m = load_mod("pr_old", subprocess.check_output(["git", "show", "6af6777e0a61:bridge/printer.py"], cwd=ROOT, text=True))
    new_m = load_mod("pr_new", (ROOT / "bridge" / "printer.py").read_text())

    # Build a realistic IPP response with 20 jobs + printer attributes
    parts = [struct.pack(">HHI", 0x0200, 0x0000, 1), b"\x04",
             new_m.ipp_attr(0x42, "printer-info", "Canon TR4700 Series Office Printer"),
             new_m.ipp_attr(0x41, "printer-make-and-model", "Canon TR4700 series"),
             new_m.ipp_attr(0x23, "printer-state", struct.pack(">i", 3))]
    for j in range(20):
        parts.append(b"\x02")
        parts.append(new_m.ipp_attr(0x21, "job-id", struct.pack(">i", j + 1)))
        parts.append(new_m.ipp_attr(0x42, "job-name", f"Quarterly Financial Report Document #{j + 1}.pdf"))
        parts.append(new_m.ipp_attr(0x23, "job-state", struct.pack(">i", 5)))
        parts.append(new_m.ipp_attr(0x42, "job-originating-user-name", "auxxed"))
    parts.append(b"\x03")
    pkt = b"".join(parts)

    assert old_m.ipp_decode(pkt) == new_m.ipp_decode(pkt)

    ITERS = 3000
    t0 = time.perf_counter()
    for _ in range(ITERS):
        old_m.ipp_decode(pkt)
    dt_old = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    for _ in range(ITERS):
        new_m.ipp_decode(pkt)
    dt_new = (time.perf_counter() - t1) * 1000

    print(f"ipp_decode(20-job reply) x{ITERS}: baseline={dt_old:.2f} ms, optimized={dt_new:.2f} ms -> {dt_old / dt_new:.1f}x faster")


if __name__ == "__main__":
    main()
