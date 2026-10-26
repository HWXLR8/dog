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


def find_row(h, text):
    rows = h.screen_rows()
    for i, l in enumerate(rows):
        if text in l:
            return i
    return None


def find_col(row, ch):
    for i, c in enumerate(row):
        if c == ch:
            return i
    return None


def cell_fg(h, row, col):
    return h.screen.buffer[row][col].fg


# Leading spaces between the diff marker and the text. A line with N-space
# source indent renders with (1 + N) leading spaces here; comparing two lines
# yields the indent difference directly.
def lead_after_plus(h, row_idx):
    row = h.screen_rows()[row_idx]
    c = find_col(row, "+")
    if c is None:
        return None
    after = row[c + 1:]
    return len(after) - len(after.lstrip())


def test_diff_write_file():
    content = (
        'import socket\n'
        '\n'
        'def handle(c):\n'
        '    buf = b""\n'
        '        nested = 1\n'
        's.bind(("127.0.0.1", 1))\n'
    )
    resp = {"content": "wrote it", "delay": 0.02,
            "tool_calls": [{"id": "c1", "function": {"name": "write_file",
                             "arguments": {"path": "/tmp/x.py", "content": content}}}]}
    with DogHarness(cols=100, model_responses=[resp]) as h:
        h.send("go")
        h.wait_for(r"/tmp/x\.py", timeout=8)
        h.wait_for_idle()
        h.assert_in_screen("/tmp/x.py")
        rows = h.screen_rows()
        ri = find_row(h, "import socket")
        r4 = find_row(h, "buf = b")
        r5 = find_row(h, "nested = 1")
        assert ri is not None and r4 is not None and r5 is not None
        # Indentation preserved: 4-space and 8-space indents keep their relative
        # depth vs the unindented line (1 space is the marker separator).
        li, l4, l5 = lead_after_plus(h, ri), lead_after_plus(h, r4), lead_after_plus(h, r5)
        assert li is not None
        assert l4 - li == 4, (li, l4)
        assert l5 - li == 8, (li, l5)
        # line 1: marker green, text follows marker on same row
        c = find_col(rows[ri], "+")
        assert c is not None
        assert cell_fg(h, ri, c) == "00ff00", cell_fg(h, ri, c)
        assert "import socket" in rows[ri][c:], rows[ri]


def test_diff_write_file_truncation():
    content = "".join(f"line {i} xxxx\n" for i in range(40))
    resp = {"content": "wrote", "delay": 0.02,
            "tool_calls": [{"id": "c1", "function": {"name": "write_file",
                             "arguments": {"path": "/tmp/big.py", "content": content}}}]}
    with DogHarness(cols=100, model_responses=[resp]) as h:
        h.send("go")
        h.wait_for(r"\.\.\. \+\d+ more lines", timeout=8)
        h.wait_for_idle()
        h.assert_in_screen("... +10 more lines")
        assert "line 31" not in h.screen_text(), h.screen_text()


def test_diff_edit_file():
    old = "a = 1\nb = 2\n"
    new = "a = 99\nc = 3\n"
    resp = {"content": "edited", "delay": 0.02,
            "tool_calls": [{"id": "c1", "function": {"name": "edit_file",
                             "arguments": {"path": "/tmp/e.py", "old_string": old,
                                            "new_string": new}}}]}
    with DogHarness(cols=100, model_responses=[resp]) as h:
        h.send("go")
        h.wait_for(r"/tmp/e\.py", timeout=8)
        h.wait_for_idle()
        text = h.screen_text()
        # Old (red) lines appear before new (green) lines.
        assert "a = 1" in text and "a = 99" in text, text
        i_old = find_row(h, "a = 1")
        i_new = find_row(h, "a = 99")
        assert i_old is not None and i_new is not None
        assert i_old < i_new, (i_old, i_new)
        # Marker colors: old red, new green.
        co = find_col(h.screen_rows()[i_old], "-")
        assert co is not None
        assert cell_fg(h, i_old, co) == "ff0000", cell_fg(h, i_old, co)
        cn = find_col(h.screen_rows()[i_new], "+")
        assert cn is not None
        assert cell_fg(h, i_new, cn) == "00ff00", cell_fg(h, i_new, cn)


def test_diff_indentation_regression():
    # wrap_plain dropped leading indentation; the 4- and 8-space indents must
    # keep their relative depth vs the unindented line.
    content = "def f():\n    x = 1\n    if x:\n        y = 2\n"
    resp = {"content": "wrote", "delay": 0.02,
            "tool_calls": [{"id": "c1", "function": {"name": "write_file",
                             "arguments": {"path": "/tmp/i.py", "content": content}}}]}
    with DogHarness(cols=100, model_responses=[resp]) as h:
        h.send("go")
        h.wait_for(r"/tmp/i\.py", timeout=8)
        h.wait_for_idle()
        r1 = find_row(h, "x = 1")
        r2 = find_row(h, "y = 2")
        r0 = find_row(h, "def f")
        assert r0 is not None and r1 is not None and r2 is not None
        l0, l1, l2 = lead_after_plus(h, r0), lead_after_plus(h, r1), lead_after_plus(h, r2)
        assert l1 - l0 == 4, (l0, l1)
        assert l2 - l0 == 8, (l0, l2)


def test_diff_wrap_continuation_alignment():
    content = "x = 1\n" + "y = " + "z" * 90 + "\n"
    resp = {"content": "wrote", "delay": 0.02,
            "tool_calls": [{"id": "c1", "function": {"name": "write_file",
                             "arguments": {"path": "/tmp/w.py", "content": content}}}]}
    with DogHarness(cols=60, model_responses=[resp]) as h:
        h.send("go")
        h.wait_for(r"/tmp/w\.py", timeout=8)
        h.wait_for_idle()
        rows = h.screen_rows()
        # The long 'z' token wraps onto its own continuation row, which carries
        # no marker and is indented by the 8-col prefix so text stays aligned.
        cont = next((r for r in rows if "zzzz" in r and "+" not in r and "-" not in r), None)
        assert cont is not None, rows
        assert cont.startswith("        "), repr(cont)


def main():
    print("dog UI tests")
    print("-" * 50)
    run("bottom bar: model/host/ctx", test_bottom_bar_shows_model_host_and_tokens)
    run("response + session tokens", test_response_and_session_tokens)
    run("spinner animates correctly", test_spinner_animates_correctly)
    run("summary form/position/roundtrip", test_summary_form_position_and_roundtrip)
    run("input echo", test_input_echo)
    run("diff write_file: indent+marker", test_diff_write_file)
    run("diff write_file: truncation", test_diff_write_file_truncation)
    run("diff edit_file: order+color", test_diff_edit_file)
    run("diff indentation regression", test_diff_indentation_regression)
    run("diff wrap continuation align", test_diff_wrap_continuation_alignment)
    print("-" * 50)
    print(f"{PASS} passed, {FAIL} failed")
    if FAILED:
        print("failed:", ", ".join(FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
