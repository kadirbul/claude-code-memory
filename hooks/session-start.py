"""
SessionStart hook - injects knowledge base context into every conversation.

This is the "context injection" layer. When Claude Code starts a session,
this hook reads the knowledge base index and recent daily log, then injects
them as additional context so Claude always "remembers" what it has learned.
The index part is a short list (K1639, WI-cr-872002): the newest articles, the
most repeated traps and where to search the rest - see compact_index().

It runs as TWO hooks, one per part, because Claude Code caps each hook's
additionalContext at 10,000 characters and replaces anything longer with a
2,000-char preview (WI-bugfix-3adda1). Configure in .claude/settings.json:
{
    "hooks": {
        "SessionStart": [{
            "matcher": "",
            "hooks": [
                {"type": "command", "command": "uv run python hooks/session-start.py --part log"},
                {"type": "command", "command": "uv run python hooks/session-start.py --part index"}
            ]
        }]
    }
}
"""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Paths relative to project root
ROOT = Path(__file__).resolve().parent.parent
KNOWLEDGE_DIR = ROOT / "knowledge"
DAILY_DIR = ROOT / "daily"
INDEX_FILE = KNOWLEDGE_DIR / "index.md"

# Per PART, not per session: Claude Code measures each hook's additionalContext
# on its own and caps it at 10,000 chars (code.claude.com/docs/en/hooks, "JSON
# output"; no setting raises it). 20_000 here meant every session got only a
# 2K preview - date and log top, no index at all (WI-bugfix-3adda1).
MAX_CONTEXT_CHARS = 9_800
MAX_LOG_LINES = 30

# K1639 (WI-cr-872002, owner 2026-12-14): the index part is re-read on every call of
# every session, so it is kept short: the NEWEST_ARTICLES newest distinct articles, then
# up to TRAP_COUNT "repeated traps" (articles tagged gotcha with the most index rows in
# the last TRAP_WINDOW_DAYS: each row is a new case), then where to search the rest.
# Before: 25 full rows + ~38 bare titles, ~9,900 chars. The pick is computed from the
# index and the article tags at each start, so nobody keeps it by hand.
# History: WI-bugfix-1e55f0 replaced a blind tail-cut of the whole context with this
# explicit compaction and an honest "of M" footer.
NEWEST_ARTICLES = 8
TRAP_COUNT = 3
TRAP_WINDOW_DAYS = 30
TRAP_MIN_ROWS = 2  # one row is a single case, not a repeat
SUMMARY_CHARS = 160
TAG_READ_BYTES = 1500  # the front matter sits at the top of each article
_TAGS_RE = re.compile(r"^tags:\s*\[(.*?)\]", re.MULTILINE)
# The block-list form: 'tags:' alone, then '- item' lines (WI-bugfix-692f06).
_TAGS_BLOCK_RE = re.compile(r"^tags:[ \t]*\n((?:[ \t]*-[^\n]*\n?)+)", re.MULTILINE)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def get_recent_log() -> str:
    """Read the most recent daily log (today or yesterday)."""
    today = datetime.now(timezone.utc).astimezone()

    for offset in range(2):
        date = today - timedelta(days=offset)
        log_path = DAILY_DIR / f"{date.strftime('%Y-%m-%d')}.md"
        if log_path.exists():
            lines = log_path.read_text(encoding="utf-8").splitlines()
            # Return last N lines to keep context small
            recent = lines[-MAX_LOG_LINES:] if len(lines) > MAX_LOG_LINES else lines
            return "\n".join(recent)

    return "(no recent daily log)"


def _cut(text: str, limit: int = SUMMARY_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _is_trap(name: str) -> bool:
    """Is concepts/<name>.md tagged gotcha? A missing or unreadable file is no trap:
    a session-start hook must never fail on one bad article."""
    try:
        with open(KNOWLEDGE_DIR / f"{name}.md", "rb") as fh:
            head = fh.read(TAG_READ_BYTES).decode("utf-8", "replace").replace("\r\n", "\n")
    except OSError:
        return False
    # Only the front matter counts: a body line "tags: [...]" must not make a trap.
    parts = head.split("---", 2)
    if not head.startswith("---") or len(parts) < 3:
        return False
    m = _TAGS_RE.search(parts[1])
    if m:
        tags = m.group(1).split(",")
    else:
        b = _TAGS_BLOCK_RE.search(parts[1])
        tags = [ln.strip()[1:] for ln in b.group(1).splitlines()] if b else []
    return "gotcha" in (t.strip().strip("\"'") for t in tags)


def compact_index(index_text: str, budget: int) -> str:
    """The short knowledge list (K1639): newest articles, repeated traps, search route.

    The table is newest-first and holds one row per compile, so an article updated
    with a new case has several rows. Repeat rows collapse to the article's newest
    row. Traps: gotcha-tagged articles outside the newest part, ranked by their rows
    dated within TRAP_WINDOW_DAYS (the last date in a row), at least TRAP_MIN_ROWS;
    a tie goes to the newest. The footer says how many of how many are shown and
    where to search the rest, so nothing is dropped silently (WI-bugfix-1e55f0).
    """
    rows = [ln for ln in index_text.splitlines() if ln.startswith("| [[")]
    if not rows:
        return index_text[:budget]

    cutoff = (datetime.now().astimezone().date() - timedelta(days=TRAP_WINDOW_DAYS)).isoformat()
    first: dict[str, tuple[int, str, str]] = {}  # name -> (position, summary, date)
    recent_rows: dict[str, int] = {}
    for pos, row in enumerate(rows):
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        # cells: [ [[link]], summary..., compiled-from, updated ]. A "|" inside the
        # summary splits it into more cells, so the summary is everything between the
        # first cell and the last two (code review round 1).
        name = cells[0].strip("[]")
        dates = _DATE_RE.findall(cells[-1]) if len(cells) > 3 else []
        date = dates[-1] if dates else ""
        if name not in first:
            summary = "|".join(cells[1:-2]) if len(cells) > 3 else (cells[1] if len(cells) > 1 else "")
            first[name] = (pos, summary.strip(), date)
        if date >= cutoff:
            recent_rows[name] = recent_rows.get(name, 0) + 1

    newest = sorted(first, key=lambda n: first[n][0])[:NEWEST_ARTICLES]
    candidates = [n for n, c in recent_rows.items() if c >= TRAP_MIN_ROWS and n not in newest]
    # Most rows first; on a tie the newest (lowest table position) wins.
    candidates.sort(key=lambda n: (-recent_rows[n], first[n][0]))
    traps: list[str] = []
    for name in candidates:  # tags are read only until TRAP_COUNT traps are found
        if len(traps) == TRAP_COUNT:
            break
        if _is_trap(name):
            traps.append(name)

    out = ["| Article | Summary | Updated |", "|---|---|---|"]
    out += [f"| [[{n}]] | {_cut(first[n][1])} | {first[n][2]} |" for n in newest]
    if traps:
        out += ["", f"**Most repeated traps (last {TRAP_WINDOW_DAYS} days):**"]
        out += [f"- [[{n}]] — {_cut(first[n][1])} ({recent_rows[n]} new cases in "
                f"{TRAP_WINDOW_DAYS} days)" for n in traps]
    out += ["", f"_({len(newest)} newest + {len(traps)} most repeated traps of {len(first)} articles. "
                f"Search the rest: the `knowledge_search` tool (brainos-context), "
                f"`scripts/query.py`, or Read `knowledge/index.md`.)_"]
    return "\n".join(out)


def build_context(part: str) -> str:
    """Assemble one part of the context to inject into the conversation.

    "log": today's date + the recent daily log; if the log alone overruns the
    budget its OLDEST lines are cut, since the newest carry the most value.
    "index": the knowledge index, compacted explicitly to the budget rather than
    tail-truncated silently (WI-bugfix-1e55f0). Each part is its own hook so
    each gets the full cap (WI-bugfix-3adda1).
    """
    if part == "log":
        today = datetime.now(timezone.utc).astimezone()
        today_part = f"## Today\n{today.strftime('%A, %B %d, %Y')}"
        head = "\n\n---\n\n## Recent Daily Log\n\n"
        recent_log = get_recent_log()
        room = MAX_CONTEXT_CHARS - len(today_part) - len(head)
        if len(recent_log) > room:
            cut_note = "...(earlier lines cut)\n"
            tail = recent_log[-(room - len(cut_note)):]
            # Drop the partial first line so the cut lands on a line boundary.
            recent_log = cut_note + (tail.split("\n", 1)[1] if "\n" in tail else tail)
        return today_part + head + recent_log

    index_budget = MAX_CONTEXT_CHARS - 40

    if INDEX_FILE.exists():
        # Always the short list (K1639), not only when the index overruns the budget.
        index_content = compact_index(INDEX_FILE.read_text(encoding="utf-8"), index_budget)
        index_part = f"## Knowledge Base Index\n\n{index_content}"
    else:
        index_part = "## Knowledge Base Index\n\n(empty - no articles compiled yet)"

    # Hard backstop only — compact_index should keep us under on its own. The
    # marker is counted INSIDE the budget, or the backstop itself breaks the cap.
    if len(index_part) > MAX_CONTEXT_CHARS:
        marker = "\n\n...(truncated)"
        index_part = index_part[: MAX_CONTEXT_CHARS - len(marker)] + marker

    return index_part


def main():
    # Fail loudly: a silent default would hide a settings typo as a missing part.
    args = sys.argv[1:]
    part = args[args.index("--part") + 1] if args[-1:] != ["--part"] and "--part" in args else None
    if part not in ("log", "index"):
        print("session-start.py: needs --part log or --part index (WI-bugfix-3adda1)", file=sys.stderr)
        sys.exit(1)
    context = build_context(part)

    output = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context,
        }
    }

    print(json.dumps(output))


if __name__ == "__main__":
    main()
