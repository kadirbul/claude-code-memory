"""WI-bugfix-692f06: a trap article whose tags are a block list ('tags:' then '- gotcha' lines)
is a trap too; the inline form still works, and a body line never counts."""
from __future__ import annotations

import importlib.util
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "session-start.py"
_spec = importlib.util.spec_from_file_location("session_start_692f06", HOOK)
ss = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ss)


def _art(tmp_path: Path, name: str, front: str, body: str = "body\n") -> None:
    (tmp_path / f"{name}.md").write_text(f"---\ntitle: x\n{front}---\n\n{body}", encoding="utf-8")


def test_block_list_and_inline_tags(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "KNOWLEDGE_DIR", tmp_path)
    _art(tmp_path, "block", "tags:\n  - git\n  - gotcha\nsources: []\n")
    _art(tmp_path, "blockq", 'tags:\n- "gotcha"\n')
    _art(tmp_path, "inline", "tags: [git, gotcha]\n")
    _art(tmp_path, "none", "tags:\n  - git\nnote: gotcha\n")
    _art(tmp_path, "bodyonly", "tags: [git]\n", "tags:\n- gotcha\n")
    assert ss._is_trap("block") and ss._is_trap("blockq") and ss._is_trap("inline")
    assert not ss._is_trap("none") and not ss._is_trap("bodyonly")
