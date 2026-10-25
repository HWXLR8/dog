#!/usr/bin/env python3
import re
import sys
import time
import traceback

from harness import DogHarness

PASS = 0
FAIL = 0
FAILED = []

# Mirrors kSpinner[] in src/ui/ui.cpp.
SPINNER_FRAMES = [
    "▰▱▱▱▱", "▰▰▱▱▱", "▱▰▰▱▱", "▱▱▰▰▱", "▱▱▱▰▰", "▱▱▱▱▰", "▱▱▱▱▱",
]


def parse_elapsed(tok):
    m = re.fullmatch(r"(\d+)h (\d+)m", tok)
    if m:
        return int(m[1]) * 3600 + int(m[2]) * 60
    m = re.fullmatch(r"(\d+)m (\d+)s", tok)
    if m:
        return int(m[1]) * 60 + int(m[2])
    m = re.fullmatch(r"(\d+)s", tok)
    if m:
        return int(m[1])
    return None


def read_spinner(h):
    h._drain(0.01)
    for i, line in enumerate(h.screen.display):
        m = re.match(r"\s*([▰▱]{5})\s", line)
        if not m:
            continue
        timer_str = line[m.end():].split("·")[0].strip()
        return m.group(1), parse_elapsed(timer_str), i
    return None


def assert_correct_position(h, row):
    rows = h.screen.display
    assert row + 2 < len(rows), f"spinner at row {row} too close to the bottom"
    assert rows[row + 1].strip() == "", f"row below spinner not blank: {rows[row + 1]!r}"
    assert rows[row + 2] and set(rows[row + 2].strip()) == {"─"}, (
        f"row below the gap not the top rule: {rows[row + 2]!r}"
    )


SUMMARY_LINE_RE = re.compile(r"^(\d+(?:s|m \d+s|h \d+m)) · (⬆ \S+ ⬇ \S+)$")


def read_summary(h):
    rows = h.screen.display
    for i, line in enumerate(rows):
        if i == len(rows) - 1:
            continue
        m = SUMMARY_LINE_RE.match(line.strip())
        if m:
            tail = m.group(2)
            in_tok = tail.split("⬆ ")[1].split(" ")[0]
            out_tok = tail.rsplit("⬇ ", 1)[1]
            return m.group(1), in_tok, out_tok, i
    return None


def assert_summary_position(h, row, answer_row):
    rows = h.screen.display
    assert row == answer_row + 2, f"summary row {row} not answer+2 (answer at {answer_row})"
    assert rows[row + 1].strip() == "", f"row below summary not blank: {rows[row + 1]!r}"
    assert rows[row + 2] and set(rows[row + 2].strip()) == {"─"}, (
        f"row below the gap not the top rule: {rows[row + 2]!r}"
    )


def run(name, fn):
    global PASS, FAIL
    start = time.time()
    try:
        fn()
        PASS += 1
        print(f"  PASS  {name}  ({time.time()-start:.1f}s)")
    except Exception:
        FAIL += 1
        FAILED.append(name)
        print(f"  FAIL  {name}")
        traceback.print_exc()


def test_bottom_bar_shows_model_host_and_tokens():
    with DogHarness() as h:
        h.assert_in_bottom("test-model")
        h.assert_in_bottom("/v1")
        h.assert_in_bottom("⬆ 0 ⬇ 0")
        assert "ctx" not in h.bottom_bar(), "ctx should not show until a turn runs"


def test_response_and_session_tokens():
    with DogHarness(model_responses=[{"content": "Hello there", "delay": 0.02}]) as h:
        h.send("hi")
        h.wait_for(r"Hello there", timeout=8)
        h.wait_for_idle()
        h.assert_in_screen("Hello there")
        h.assert_in_bottom("⬆ 42")
        h.assert_in_bottom("⬇ 10")


def test_spinner_animates_correctly():
    with DogHarness(model_responses=[{"content": ["a"] * 8, "delay": 0.4}]) as h:
        h.send("think")
        h.wait_for(r"[▰▱]{5}\s+\d+s", timeout=8)
        frames_seen = set()
        times_seen = []
        deadline = time.time() + 2.5
        while time.time() < deadline:
            r = read_spinner(h)
            if r is None:
                continue
            bar, secs, row = r
            assert bar in SPINNER_FRAMES, f"bad spinner frame {bar!r}"
            assert_correct_position(h, row)
            frames_seen.add(bar)
            if secs is not None:
                times_seen.append(secs)
            time.sleep(0.03)
        assert len(frames_seen) >= 3, f"spinner not animating: only {frames_seen} seen"
        assert times_seen, "no timer parsed"
        assert times_seen == sorted(times_seen), f"timer went backwards: {times_seen}"


def test_summary_form_position_and_roundtrip():
    with DogHarness(model_responses=[{"content": "Hello!", "delay": 0.02}]) as h:
        h.send("hi")
        h.wait_for(r"Hello!", timeout=8)
        h.wait_for_idle()
        assert read_summary(h) is None, "summary should be hidden by default"
        before = h.screen_rows()
        h.ctrl_o()
        h.wait_for(r"\d+s · ⬆", timeout=5)
        s = read_summary(h)
        assert s is not None, "summary not visible after Ctrl-O"
        time_tok, in_tok, out_tok, row = s
        assert re.fullmatch(r"\d+s|\d+m \d+s|\d+h \d+m", time_tok), f"bad time token {time_tok!r}"
        assert (in_tok, out_tok) == ("42", "10"), f"wrong summary tokens {in_tok!r}/{out_tok!r}"
        # Transcript is bottom-anchored; the answer row shifts after insertion.
        answer_row = next(i for i, l in enumerate(h.screen_rows()) if l.strip() == "Hello!")
        assert_summary_position(h, row, answer_row)
        h.ctrl_o()
        h.wait_for_idle()
        assert read_summary(h) is None, "summary still visible after second Ctrl-O"
        assert h.screen_rows() == before, (
            "screen not restored after toggling summary off:\n"
            f"before={before!r}\nafter ={h.screen_rows()!r}"
        )


def test_input_echo():
    with DogHarness() as h:
        h.send("hello world", enter=False)
        h.wait_for(r"hello world", timeout=4)
        h.assert_in_screen("hello world")


def main():
    print("dog UI tests")
    print("-" * 50)
    run("bottom bar: model/host/ctx", test_bottom_bar_shows_model_host_and_tokens)
    run("response + session tokens", test_response_and_session_tokens)
    run("spinner animates correctly", test_spinner_animates_correctly)
    run("summary form/position/roundtrip", test_summary_form_position_and_roundtrip)
    run("input echo", test_input_echo)
    print("-" * 50)
    print(f"{PASS} passed, {FAIL} failed")
    if FAILED:
        print("failed:", ", ".join(FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
