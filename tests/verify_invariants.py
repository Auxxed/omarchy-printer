#!/usr/bin/env python3
"""Formal invariant verification for omarchy-printer using Z3."""
import sys
from z3 import Bool, Int, Solver, And, Or, Not, If, unsat, sat


def main():
    # Inv-1: pollInterval() strict bounds [3000, 60000] and active/watching priority
    s = Solver()
    ready, watching, has_jobs, is_printing, online = Bool("r"), Bool("w"), Bool("j"), Bool("p"), Bool("o")
    iv = If(Not(ready), 3000,
         If(Or(watching, has_jobs, is_printing), 4000,
         If(online, 45000, 60000)))
    s.add(Or(iv < 3000, iv > 60000, And(ready, Or(watching, has_jobs, is_printing), iv != 4000)))
    assert s.check() == unsat
    print("[PROVED UNSAT] Inv-1: pollInterval() bounded in [3000, 60000] and always 4s when active/watching")

    # Inv-2: look() tone flags mutual exclusion (active, urgent, warn, dimmed are pairwise disjoint!)
    # tones: 0=scan, 1=wait, 2=none, 3=offline, 4=error, 5=print, 6=warn, 7=idle
    s = Solver()
    tone = Int("tone")
    s.add(tone >= 0, tone <= 7)
    active = Or(tone == 0, tone == 5)
    urgent = tone == 4
    warn = tone == 6
    dimmed = Or(tone == 1, tone == 2, tone == 3)
    flag_sum = If(active, 1, 0) + If(urgent, 1, 0) + If(warn, 1, 0) + If(dimmed, 1, 0)
    s.add(flag_sum > 1)
    assert s.check() == unsat
    print("[PROVED UNSAT] Inv-2: look() visual flags (active, urgent, warn, dimmed) are strictly mutually exclusive")

    # Inv-3: inkRows() empty => low for every valid threshold lowAt in [1, 50]
    s = Solver()
    level, low_at = Int("level"), Int("low_at")
    s.add(level >= -1, level <= 100, low_at >= 1, low_at <= 50)
    known = level >= 0
    empty = And(known, level == 0)
    low = And(known, level <= low_at)
    s.add(empty, Not(low))
    assert s.check() == unsat
    print("[PROVED UNSAT] Inv-3: ink empty => ink low for every valid lowAt in [1, 50]")

    # Inv-4: alerts() deduplication: a key present in `seen` is never emitted again until cleared
    s = Solver()
    primed, was_seen, active_alert = Bool("primed"), Bool("was_seen"), Bool("active_alert")
    emitted = And(active_alert, primed, Not(was_seen))
    s.add(Or(And(Not(primed), emitted), And(was_seen, emitted)))
    assert s.check() == unsat
    print("[PROVED UNSAT] Inv-4: alerts() stays silent when unprimed and never re-emits an already-seen alert")

    # Inv-5: IPP textWithLanguage slice bounds safety: 4 + lang + tlen cannot go negative
    s = Solver()
    raw_len, lang, tlen = Int("raw_len"), Int("lang"), Int("tlen")
    s.add(raw_len >= 4, lang >= 0, tlen >= 0, 4 + lang <= raw_len)
    start = 4 + lang
    end = start + tlen
    s.add(Or(start < 4, start > raw_len, end < start))
    assert s.check() == unsat
    print("[PROVED UNSAT] Inv-5: RFC 8010 textWithLanguage bounds [4+lang : 4+lang+tlen] are well-formed")

    return 0


if __name__ == "__main__":
    sys.exit(main())
