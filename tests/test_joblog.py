"""The beacon job's log line (firmware/fieldtest/joblog.py)."""

import importlib.util
import pathlib

_path = pathlib.Path(__file__).parents[1] / "firmware" / "fieldtest" / "joblog.py"
_spec = importlib.util.spec_from_file_location("joblog", _path)
joblog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(joblog)

C0, C2 = 10_124_997, 18_095_232  # the clean counts on the bench reference


def test_clean_minute():
    m = joblog.Minute("2026-12-06 09:15")
    for s in range(60):
        m.add(s, C0 - (s % 2), C2)
    m.burst, m.status = 1, 0x01
    assert m.line() == ("2026-12-06 09:15 n=60 c0=10124997 -1/+0 c2=18095232 +0/+0 off=0 ratio=0 "
                        "burst=1 rst=0 st=01/00 miss=0 gap=0")


def test_off_seconds_are_listed():
    m = joblog.Minute("2026-12-06 09:16")
    for s in range(60):
        m.add(s, C0, C2)
    m.c0[17], m.c2[17] = C0 + 3, C2 + 6  # both carriers gained, in step
    m.c0[42] = C0 + 9  # one carrier alone: the ratio fails too
    m.secs[42] = None
    m.sticky, m.status, m.miss, m.gap = 0x60, 0x01, 1, 2
    line = m.line()
    assert " c0=10124997 +0/+9 c2=18095232 +0/+6 off=2 ratio=1 " in line
    assert line.endswith("burst=0 rst=0 st=01/60 miss=1 gap=2 | 17:+3,+6 ??:+9,+0")


def test_many_off_seconds_are_cut_short():
    m = joblog.Minute("up     100 s")
    for s in range(60):
        m.add(s, C0 + (5 if s % 3 == 0 else 0), C2)
    line = m.line()
    assert "off=20" in line and line.endswith("+%d more" % (20 - joblog.MAX_LISTED))
    assert line.count(":+5,+0") == joblog.MAX_LISTED


def test_a_minute_without_counts():
    m = joblog.Minute("up      75 s")
    m.gap = 21
    assert m.line() == "up      75 s n=0 burst=0 rst=0 st=--/00 miss=0 gap=21"


def test_the_ratio_is_the_plans():
    # CLK0 : CLK2 = (81 / 80) : (76 / 42)
    assert joblog.RATIO[0] * 80 * 76 == joblog.RATIO[1] * 81 * 42


def test_stable():
    clean0 = [C0 - (s % 2) for s in range(10)]
    clean2 = [C2] * 10
    assert joblog.stable(clean0, clean2, (C0, C2))
    assert joblog.stable(clean0, clean2)  # without the expected counts
    # one count either side of the median is the PPS edge's jitter, not an error
    assert joblog.stable(clean0, [C2 - 1, C2, C2 + 1, C2, C2, C2 - 1, C2, C2 + 1, C2, C2], (C0, C2))
    assert not joblog.stable(clean0[:9] + [C0 + 3], clean2[:9] + [C2 + 5], (C0, C2))  # one second off
    assert not joblog.stable([c + 100 for c in clean0], [c + 179 for c in clean2], (C0, C2))  # steady, 10 ppm high
    assert not joblog.stable(clean0, [C2 + 1] * 5 + [C2 + 3] * 5, (C0, C2))  # CLK2 uneven
    assert not joblog.stable(clean0, [C2 + 9] * 10)  # the two not in their ratio
    assert not joblog.stable([], [], (C0, C2))
    # a tolerance for each carrier
    assert joblog.stable([c + 9 for c in clean0], [c + 16 for c in clean2], (C0, C2), (11, 19))
    assert not joblog.stable([c + 9 for c in clean0], [c + 16 for c in clean2], (C0, C2), (11, 15))


def test_off_count():
    m = joblog.Minute("x")
    assert m.off() == []
    for s in range(60):
        m.add(s, C0 + (4 if s in (3, 30) else 0), C2)
    assert m.off() == [3, 30]
