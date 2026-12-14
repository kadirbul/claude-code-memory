"""Tests for WI-bugfix-3adda1: each session-start part fits Claude Code's 10,000-char hook cap.

Run:  uv run --directory <project> python scripts/test_session_start_cap.py

Claude Code caps a hook's additionalContext at 10,000 characters; anything longer is saved
to a file and Claude sees a 2,000-char preview only (code.claude.com/docs/en/hooks, JSON
output). No LLM calls: INDEX_FILE and DAILY_DIR are redirected into a temp dir per case.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "session-start.py"
_spec = importlib.util.spec_from_file_location("session_start", HOOK)
ss = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ss)

CLAUDE_CODE_CAP = 10_000
FAILURES: list[str] = []


def check(label: str, condition: bool) -> None:
    print(f"  {'PASS' if condition else 'FAIL'}  {label}")
    if not condition:
        FAILURES.append(label)


def _fixture(tmp: Path, index_rows: int, log_lines: int, line_len: int) -> None:
    """Point the hook at a temp index of `index_rows` rows and a log for today."""
    rows = "\n".join(
        f"| [[concepts/article-{i:04d}]] | {'summary text ' * 12} | daily/2026-10-01.md | 2026-10-15 |"
        for i in range(index_rows)
    )
    index = tmp / "index.md"
    index.write_text("| Article | Summary | Compiled From | Updated |\n|---|---|---|---|\n" + rows,
                     encoding="utf-8")
    daily = tmp / "daily"
    daily.mkdir()
    lines = [f"line-{i:03d} " + "x" * line_len for i in range(log_lines)]
    (daily / f"{datetime.now().astimezone().strftime('%Y-%m-%d')}.md").write_text(
        "\n".join(lines), encoding="utf-8")
    ss.INDEX_FILE = index
    ss.DAILY_DIR = daily


def _k1639_fixture(tmp: Path) -> int:
    """An index of known shape for K1639 (WI-cr-872002); returns its distinct article count.

    Newest first: 8 distinct 'newN' articles (new0 has 3 rows and the gotcha tag, so it is
    a repeated trap that must show only once, in the newest part), then trap candidates.
    """
    today = datetime.now().astimezone().date()

    def day(n: int) -> str:
        return (today - timedelta(days=n)).isoformat()

    rows: list[tuple[str, str]] = []  # (article, date) newest first
    rows += [("new0", day(0))] * 3
    rows += [(f"new{i}", day(1)) for i in range(1, 8)]
    rows += [("trap-x", day(2))] * 4          # gotcha, 4 rows in window -> trap 1
    rows += [("trap-y", day(3))] * 3          # gotcha, 3 rows -> trap 2
    rows += [("trap-z", day(4))] * 2          # gotcha, 2 rows, newer -> trap 3 (wins the tie)
    rows += [("trap-w", day(9))] * 2          # gotcha, 2 rows, older -> loses the tie
    rows += [("notrap", day(5))] * 5          # no gotcha tag -> never a trap
    rows += [("missing", day(5))] * 5         # gotcha in name only: no article file
    rows += [("single", day(6))]              # gotcha, 1 row -> not a repeat
    rows += [("old-trap", day(40))] * 5       # gotcha, all rows older than 30 days
    lines = [f"| [[concepts/{a}]] | summary of {a} {'s' * 400} | daily/x.md | {d} |" for a, d in rows]
    index = tmp / "index.md"
    index.write_text("| Article | Summary | Compiled From | Updated |\n|---|---|---|---|\n"
                     + "\n".join(lines), encoding="utf-8")
    concepts = tmp / "concepts"
    concepts.mkdir()
    for a in {a for a, _ in rows} - {"missing"}:
        tags = "[brain-os, methodology]" if a == "notrap" or a.startswith("new") and a != "new0" \
            else "[git, gotcha, parallel-sessions]"
        (concepts / f"{a}.md").write_text(f"---\ntitle: \"{a}\"\ntags: {tags}\n---\n\nbody\n",
                                          encoding="utf-8")
    ss.INDEX_FILE = index
    ss.KNOWLEDGE_DIR = tmp
    return len({a for a, _ in rows})


def k1639_cases(real_index: Path) -> None:
    """K1639 (WI-cr-872002): 8 newest distinct articles + up to 3 most repeated traps + search line."""
    real_kdir = ss.KNOWLEDGE_DIR
    try:
        _k1639_fixture_cases()
        _k1639_review_cases()
    finally:  # a raise must not leave the module pointed at a deleted temp folder
        ss.KNOWLEDGE_DIR = real_kdir
        ss.INDEX_FILE = real_index
    print("K1639 (e): real data: the index part stays within the bound the hook guarantees")
    # Per shown line: name (~100) + cut summary + date and text (~80); plus head and footer.
    bound = 500 + (ss.NEWEST_ARTICLES + ss.TRAP_COUNT) * (ss.SUMMARY_CHARS + 180)
    n = len(ss.build_context("index"))
    check(f"real index part is {n} chars <= {bound}", n <= bound)


def _k1639_review_cases() -> None:
    """Code review round 1: a "|" inside a summary; tags only from the front matter; quoted tags."""
    today = datetime.now().astimezone().date().isoformat()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        rows = [f"| [[concepts/fill{i}]] | filler | daily/x.md | {today} |" for i in range(8)]
        rows += [r"| [[concepts/pipe]] | uses a\|b syntax here | daily/x.md | " + today + " |"]
        rows += [f"| [[concepts/quoted]] | quoted tags | daily/x.md | {today} |"] * 2
        rows += [f"| [[concepts/bodytag]] | tag line in body | daily/x.md | {today} |"] * 3
        (tmp / "index.md").write_text("| Article | Summary | Compiled From | Updated |\n|---|---|---|---|\n"
                                      + "\n".join(rows[:1] + rows[8:9] + rows[1:8] + rows[9:]),
                                      encoding="utf-8")
        (tmp / "concepts").mkdir()
        (tmp / "concepts" / "quoted.md").write_text('---\ntags: ["gotcha", "git"]\n---\n', encoding="utf-8")
        (tmp / "concepts" / "bodytag.md").write_text("no front matter\ntags: [gotcha]\n", encoding="utf-8")
        ss.INDEX_FILE, ss.KNOWLEDGE_DIR = tmp / "index.md", tmp
        index = ss.build_context("index")
        print("K1639 review: a pipe inside a summary keeps the whole summary")
        check("summary after the pipe is kept", r"a\|b syntax here" in index)
        print("K1639 review: tags count only in the front matter; quoted tags count")
        check("quoted gotcha tag is a trap", "[[concepts/quoted]]" in index)
        check("a body line 'tags: [gotcha]' is no trap", "[[concepts/bodytag]]" not in index)


def _k1639_fixture_cases() -> None:
    with tempfile.TemporaryDirectory() as t:
        total = _k1639_fixture(Path(t))
        index = ss.build_context("index")
        newest = [f"new{i}" for i in range(8)]
        print("K1639 (a): repeat rows collapse; exactly the 8 newest distinct articles")
        check("all 8 newest articles shown", all(f"[[concepts/{a}]]" in index for a in newest))
        check("new0 shown once although it has 3 rows", index.count("[[concepts/new0]]") == 1)
        print("K1639 (b): the 3 most repeated gotcha traps of the last 30 days, newest 8 left out")
        pos = {a: index.find(f"[[concepts/{a}]]") for a in ("trap-x", "trap-y", "trap-z")}
        check("trap-x, trap-y, trap-z shown", all(p >= 0 for p in pos.values()))
        check("traps ordered by count (x before y before z)",
              0 <= pos["trap-x"] < pos["trap-y"] < pos["trap-z"])
        check("trap line carries its case count", "4 new cases in 30 days" in index)
        check("a tie goes to the newest (trap-w left out)", "trap-w" not in index)
        check("an article without the gotcha tag is no trap", "notrap" not in index)
        check("a single row is not a repeat", "[[concepts/single]]" not in index)
        check("rows older than 30 days do not count", "old-trap" not in index)
        print("K1639 (c): a trap candidate with no article file is skipped, never raised")
        check("missing article not shown", "[[concepts/missing]]" not in index)
        print("K1639 (d): the footer gives the total and the search route")
        check(f"footer says 'of {total} articles'", f"of {total} articles" in index)
        check("footer names the knowledge_search tool", "knowledge_search" in index)
        check("summaries are cut (no 400-char summary)", "s" * 300 not in index)


def main() -> int:
    real_index, real_daily, real_compact = ss.INDEX_FILE, ss.DAILY_DIR, ss.compact_index

    print("real data: both parts fit the cap")
    for part in ("log", "index"):
        n = len(ss.build_context(part))
        check(f"{part} part is {n} chars <= {CLAUDE_CODE_CAP}", n <= CLAUDE_CODE_CAP)

    with tempfile.TemporaryDirectory() as t:
        print("oversized index (600 rows) and oversized log (30 lines x 800 chars)")
        _fixture(Path(t), index_rows=600, log_lines=30, line_len=800)
        log = ss.build_context("log")
        check(f"log part {len(log)} chars <= cap", len(log) <= CLAUDE_CODE_CAP)
        check("log part keeps today's date", log.startswith("## Today"))
        check("log part keeps the NEWEST line (line-029)", "line-029" in log)
        after_cut = log.split("...(earlier lines cut)\n", 1)[-1]
        check("log cut lands on a line boundary", after_cut.startswith("line-"))
        index = ss.build_context("index")
        check(f"index part {len(index)} chars <= cap", len(index) <= CLAUDE_CODE_CAP)
        check("index part carries the 'of M articles' footer (K1639)", "of 600 articles" in index)
        check("index part leaves the log out", "line-0" not in index)

        print("backstop: compact_index overshooting still cannot break the cap")
        ss.compact_index = lambda text, budget: "y" * 50_000
        index = ss.build_context("index")
        check(f"index part {len(index)} chars <= cap", len(index) <= CLAUDE_CODE_CAP)
        ss.compact_index = real_compact

    ss.INDEX_FILE, ss.DAILY_DIR = real_index, real_daily

    k1639_cases(real_index)

    print("a missing or wrong --part fails loudly instead of silently picking a part")
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for argv in ([], ["--part"], ["--part", "indx"]):
        rc = subprocess.run([sys.executable, str(HOOK), *argv], capture_output=True,
                            creationflags=no_window).returncode
        check(f"{argv or 'no args'} exits non-zero (rc={rc})", rc != 0)

    print(f"\n{'ALL PASS' if not FAILURES else f'{len(FAILURES)} FAIL'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
