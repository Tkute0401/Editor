"""Repository hygiene tests: prevent hardcoded user/machine paths from returning to tracked text files."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
_FORBIDDEN_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]{1,2}Users[/\\]{1,2}|/(?:Users|home)/[A-Za-z0-9_.-]+|\bLenovo\b|\bKutet\b)"
)


def test_no_hardcoded_machine_paths_in_tracked_files() -> None:
    tracked = subprocess.check_output(["git", "ls-files"], cwd=str(REPO_ROOT), text=True).splitlines()
    offenders: list[str] = []
    for rel in tracked:
        if (
            "node_modules" in rel
            or rel.endswith("package-lock.json")
            or rel.startswith("ds_tutorial_studio/.tmp_audio/")
            or rel == "tools/video_editor/tests/test_repo_hygiene.py"
        ):
            continue
        fp = REPO_ROOT / rel
        if not fp.is_file():
            continue
        try:
            text = fp.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # Skip binary or unreadable tracked files
        for lineno, line in enumerate(text.splitlines(), 1):
            if _FORBIDDEN_PATH_RE.search(line):
                offenders.append(f"{rel}:{lineno}: {line.strip()[:120]}")
    assert not offenders, "Hardcoded machine/user paths found in tracked files:\n" + "\n".join(offenders[:20])


def test_universal_resources_catalog_uses_relative_paths() -> None:
    cat_path = REPO_ROOT / "05_research" / "UNIVERSAL_RESOURCES_CATALOG.json"
    if not cat_path.is_file():
        return
    data = json.loads(cat_path.read_text(encoding="utf-8"))
    incoming = str(data.get("incoming_dir") or "")
    assert incoming and not Path(incoming).is_absolute() and not _FORBIDDEN_PATH_RE.search(incoming)
    for sheet in data.get("contact_sheets", []):
        assert not Path(str(sheet)).is_absolute() and not _FORBIDDEN_PATH_RE.search(str(sheet))
    for item in data.get("items", []):
        assert "abs_path" not in item, f"Found non-portable abs_path in {item.get('rel_path')}"


def test_no_boilerplate_except_comments() -> None:
    boilerplate = "Safe fallback: non-fatal optional probe/" + "cache/cleanup error"
    hits: list[str] = []
    for p in sorted((REPO_ROOT / "tools").rglob("*.py")):
        txt = p.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(txt.splitlines(), 1):
            if boilerplate in line:
                hits.append(f"{p.relative_to(REPO_ROOT)}:{lineno}")
    assert not hits, "Boilerplate except comments found:\n" + "\n".join(hits)


def test_no_private_reference_or_proposal_paths_tracked() -> None:
    tracked = subprocess.check_output(["git", "ls-files"], cwd=str(REPO_ROOT), text=True).splitlines()
    bad = [rel for rel in tracked if rel.startswith("01_input/reference/") or rel.startswith("docs/proposals/")]
    assert not bad, f"Private reference/proposal paths must not be tracked: {bad[:20]}"


def test_reference_ig_root_defaults_under_storage_root(tmp_path: Path, monkeypatch) -> None:
    from tools.video_editor.config import load_config

    monkeypatch.setenv("VIDEO_EDITOR_STORAGE_ROOT", str(tmp_path / "store"))
    cfg = load_config()
    assert cfg.reference_ig_root == (tmp_path / "store" / "reference" / "ig").resolve()
    assert not cfg.reference_ig_root.is_relative_to(cfg.repo_root / "01_input")
    proj = tmp_path / "proj"
    assert cfg.resolve_reference_ig_read_dir(proj) == cfg.reference_ig_root
    (proj / "01_input" / "reference" / "ig").mkdir(parents=True)
    assert cfg.resolve_reference_ig_read_dir(proj) == (proj / "01_input" / "reference" / "ig")
