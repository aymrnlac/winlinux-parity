#!/usr/bin/env python3
"""Detect Windows vs Linux cross-platform parity traps in a git repository.

Zero external dependencies (Python 3.12 stdlib + optional git CLI).
Read-only: inspects git index (or falls back to os.walk outside git repos)
and never modifies any repository files.

Exit codes:
    0  No ERROR findings
    1  One or more ERROR findings
    2  Invalid CLI usage or target path error
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import posixpath
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

MAX_CONTENT_BYTES = 2 * 1024 * 1024  # 2 MiB cap for content scanning
MAX_WIN_PATH_BASE = 240
DEFAULT_PREFIX_LEN = 60

SKIP_WALK_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        ".tox",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

WINDOWS_ILLEGAL_CHARS = frozenset('<>:"|?*\\')

SHELL_EXTS = frozenset({".sh", ".bash", ".zsh", ".ksh"})
JS_TS_EXTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"})
JS_TS_RESOLVE_EXTS = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".json")
JS_TS_INDEX_FILES = (
    "index.ts",
    "index.tsx",
    "index.js",
    "index.jsx",
    "index.mjs",
    "index.cjs",
    "index.mts",
    "index.cts",
)
MD_EXTS = frozenset({".md", ".markdown"})
WORKFLOW_EXTS = frozenset({".yml", ".yaml"})

JS_IMPORT_FROM_RE = re.compile(
    r"""(?:^|[\s;{}])(?:import|export)\s+(?:[^'"\n]*?\s+from\s+)?['"](\.\.?/[^'"]+)['"]"""
)
JS_FROM_ONLY_RE = re.compile(r"""(?:^|[\s}])from\s+['"](\.\.?/[^'"]+)['"]""")
JS_CALL_RE = re.compile(r"""\b(?:require|import)\s*\(\s*['"](\.\.?/[^'"]+)['"]\s*\)""")
PY_PATH_RE = re.compile(
    r"""\b(?:open|Path|PurePath|PurePosixPath|PureWindowsPath)\s*\(\s*[rRuU]?['"]([^'"]+)['"]"""
)
MD_LINK_RE = re.compile(r"""\]\(\s*(<[^>\n]+>|[^)\s]+)(?:\s+["'][^)"']*["'])?\s*\)""")
WF_USES_RE = re.compile(r"""^\s*(?:-\s*)?uses\s*:\s*['"]?(\./[^'"\s#@]+)(?:@[^\s#]+)?['"]?""")
WF_RUN_KEY_RE = re.compile(r"""^(\s*)(?:-\s*)?run\s*:\s*(.*)$""")
WF_LOCAL_PATH_RE = re.compile(r"""(?:^|[\s"'&|;(])(\./[A-Za-z0-9_./-]+)""")
EOL_INDEX_RE = re.compile(r"""\bi/([^\s\t]+)""")


@dataclass(frozen=True)
class Entry:
    path: str  # normalized POSIX relative path
    mode: str | None  # e.g. "100644", "100755", "120000", "160000", or None in os.walk mode
    sha: str | None  # git blob hash when in git mode
    index_eol: str | None  # e.g. "lf", "crlf", "mixed", "none", "-text"


@dataclass(frozen=True)
class Finding:
    severity: str  # "ERROR" or "WARNING"
    code: str
    path: str
    message: str
    line: int | None = None
    fix_commands: tuple[str, ...] = ()


def ascii_safe(text: str) -> str:
    """Return a pure-ASCII representation of text."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def run_git_bytes(root: Path, args: list[str], stdin_bytes: bytes | None = None) -> tuple[int, bytes, bytes] | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            input=stdin_bytes,
            capture_output=True,
            timeout=30,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError):
        return None


def is_git_worktree(root: Path) -> bool:
    res = run_git_bytes(root, ["rev-parse", "--is-inside-work-tree"])
    return res is not None and res[0] == 0 and res[1].strip() == b"true"


def collect_git_entries(root: Path) -> list[Entry] | None:
    ls_res = run_git_bytes(root, ["ls-files", "-s", "-z"])
    if ls_res is None or ls_res[0] != 0:
        return None

    eol_map: dict[str, str] = {}
    eol_res = run_git_bytes(root, ["ls-files", "--eol", "-z"])
    if eol_res is not None and eol_res[0] == 0:
        for rec in eol_res[1].split(b"\x00"):
            if not rec or b"\t" not in rec:
                continue
            meta_b, path_b = rec.split(b"\t", 1)
            meta = meta_b.decode("utf-8", "replace")
            path = path_b.decode("utf-8", "replace").replace("\\", "/")
            m = EOL_INDEX_RE.search(meta)
            if m:
                eol_map[path] = m.group(1)

    by_path: dict[str, tuple[int, Entry]] = {}
    for rec in ls_res[1].split(b"\x00"):
        if not rec or b"\t" not in rec:
            continue
        meta_b, path_b = rec.split(b"\t", 1)
        parts = meta_b.decode("ascii", "replace").split()
        if len(parts) < 3:
            continue
        mode, sha, stage_str = parts[0], parts[1], parts[2]
        try:
            stage = int(stage_str)
        except ValueError:
            stage = 0
        path = path_b.decode("utf-8", "replace").replace("\\", "/")
        entry = Entry(path=path, mode=mode, sha=sha, index_eol=eol_map.get(path))
        prev = by_path.get(path)
        if prev is None or (stage == 0 and prev[0] != 0):
            by_path[path] = (stage, entry)

    return [by_path[p][1] for p in sorted(by_path)]


def collect_walk_entries(root: Path) -> list[Entry]:
    entries: list[Entry] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_WALK_DIRS)
        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            try:
                rel = full.relative_to(root).as_posix()
            except ValueError:
                continue
            mode = "120000" if full.is_symlink() else None
            entries.append(Entry(path=rel, mode=mode, sha=None, index_eol=None))
    return entries


def read_git_blobs(root: Path, shas: list[str]) -> dict[str, bytes]:
    """Read multiple git blobs in a single cat-file --batch call."""
    unique = sorted(set(shas))
    if not unique:
        return {}
    stdin_data = ("\n".join(unique) + "\n").encode("ascii")
    res = run_git_bytes(root, ["cat-file", "--batch"], stdin_bytes=stdin_data)
    if res is None or res[0] != 0:
        return {}
    out = res[1]
    blobs: dict[str, bytes] = {}
    pos = 0
    total = len(out)
    while pos < total:
        nl = out.find(b"\n", pos)
        if nl == -1:
            break
        header = out[pos:nl].decode("ascii", "replace")
        pos = nl + 1
        parts = header.split()
        if len(parts) < 2 or parts[1] == "missing":
            continue
        sha = parts[0]
        if len(parts) < 3:
            continue
        try:
            size = int(parts[2])
        except ValueError:
            break
        if pos + size > total:
            break
        if size <= MAX_CONTENT_BYTES:
            blobs[sha] = out[pos : pos + size]
        pos += size
        if pos < total and out[pos : pos + 1] == b"\n":
            pos += 1
    return blobs


def is_regular_entry(entry: Entry) -> bool:
    return entry.mode not in ("120000", "160000")


def needs_content(entry: Entry) -> bool:
    """Return True if we need file bytes for shebang, EOL, gitattributes, or ref checks."""
    if not is_regular_entry(entry):
        return False
    # All regular files could start with #! (even extensionless scripts), so read small blobs.
    return True


def load_contents(root: Path, entries: list[Entry], git_mode: bool) -> dict[str, bytes]:
    contents: dict[str, bytes] = {}
    if git_mode:
        shas = [e.sha for e in entries if e.sha and needs_content(e)]
        blobs = read_git_blobs(root, shas)
        for e in entries:
            if e.sha and e.sha in blobs:
                contents[e.path] = blobs[e.sha]
    else:
        for e in entries:
            if not needs_content(e):
                continue
            full = root / e.path
            try:
                if full.stat().st_size > MAX_CONTENT_BYTES:
                    continue
                contents[e.path] = full.read_bytes()
            except OSError:
                continue
    return contents


def build_path_index(entries: list[Entry]) -> tuple[set[str], dict[str, list[str]], set[str], dict[str, list[str]]]:
    exact_files: set[str] = set()
    folded_files: dict[str, list[str]] = {}
    exact_dirs: set[str] = set()
    folded_dirs: dict[str, list[str]] = {}

    for e in entries:
        p = e.path
        exact_files.add(p)
        folded_files.setdefault(p.casefold(), []).append(p)
        parts = p.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            if d not in exact_dirs:
                exact_dirs.add(d)
                folded_dirs.setdefault(d.casefold(), []).append(d)

    for bucket in folded_files.values():
        bucket.sort()
    for bucket in folded_dirs.values():
        bucket.sort()
    return exact_files, folded_files, exact_dirs, folded_dirs


def check_collisions(entries: list[Entry], findings: list[Finding]) -> None:
    # 1. File-level NFC collisions and case-fold collisions
    by_nfc: dict[str, list[str]] = {}
    by_fold: dict[str, list[str]] = {}
    for e in entries:
        nfc = unicodedata.normalize("NFC", e.path)
        by_nfc.setdefault(nfc, []).append(e.path)
        by_fold.setdefault(nfc.casefold(), []).append(e.path)

    reported_pairs: set[tuple[str, ...]] = set()

    for group in by_nfc.values():
        if len(group) > 1:
            key = tuple(sorted(group))
            reported_pairs.add(key)
            first, others = key[0], key[1:]
            fixes = tuple(
                f'git mv -- "{ascii_safe(p)}" "{ascii_safe(p)}.tmp-rename" '
                f'&& git mv -- "{ascii_safe(p)}.tmp-rename" "{ascii_safe(p)}-nfc"'
                for p in others
            )
            findings.append(
                Finding(
                    severity="ERROR",
                    code="nfc-collision",
                    path=first,
                    message=(
                        "Unicode NFC path collision across tracked files: "
                        + ", ".join(ascii_safe(p) for p in key)
                    ),
                    fix_commands=fixes,
                )
            )

    for group in by_fold.values():
        if len(group) > 1:
            key = tuple(sorted(group))
            if key in reported_pairs:
                continue
            first, others = key[0], key[1:]
            fixes = tuple(
                f'git mv -- "{ascii_safe(p)}" "{ascii_safe(p)}.tmp-rename" '
                f'&& git mv -- "{ascii_safe(p)}.tmp-rename" "{ascii_safe(p)}-renamed"'
                for p in others
            )
            findings.append(
                Finding(
                    severity="ERROR",
                    code="case-collision",
                    path=first,
                    message=(
                        "Case-insensitive path collision on Windows/macOS: "
                        + ", ".join(ascii_safe(p) for p in key)
                    ),
                    fix_commands=fixes,
                )
            )

    # 2. Directory-level case collisions (e.g. Src/a.py and src/b.py)
    dir_groups: dict[str, set[str]] = {}
    for e in entries:
        parts = e.path.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            fold = unicodedata.normalize("NFC", d).casefold()
            dir_groups.setdefault(fold, set()).add(d)

    for fold in sorted(dir_groups):
        dirs = sorted(dir_groups[fold])
        if len(dirs) > 1:
            first, others = dirs[0], dirs[1:]
            fixes = tuple(
                f'git mv -- "{ascii_safe(d)}" "{ascii_safe(d)}.tmp-rename" '
                f'&& git mv -- "{ascii_safe(d)}.tmp-rename" "{ascii_safe(first)}"'
                for d in others
            )
            findings.append(
                Finding(
                    severity="ERROR",
                    code="case-collision",
                    path=first,
                    message=(
                        "Case-insensitive directory collision on Windows/macOS: "
                        + ", ".join(ascii_safe(d) for d in dirs)
                    ),
                    fix_commands=fixes,
                )
            )


def normalize_rel(base_dir: str, ref: str) -> str | None:
    cleaned = ref.replace("\\", "/")
    if cleaned.startswith("/"):
        return None
    joined = posixpath.join(base_dir, cleaned) if base_dir else cleaned
    norm = posixpath.normpath(joined)
    if norm in ("", ".") or norm == ".." or norm.startswith("../"):
        return None
    return norm


def resolve_candidate_list(
    candidates: list[str],
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    allow_dir: bool = False,
) -> list[str] | None:
    """Return None if an exact match exists or no case-folded match exists;
    otherwise return the list of actual case-mismatched tracked paths."""
    for cand in candidates:
        if cand in exact_files:
            return None
        if allow_dir and cand in exact_dirs:
            return None

    mismatches: list[str] = []
    for cand in candidates:
        cf = cand.casefold()
        if cf in folded_files:
            mismatches.extend(folded_files[cf])
        elif allow_dir and cf in folded_dirs:
            mismatches.extend(folded_dirs[cf])
    return sorted(set(mismatches)) if mismatches else None


def make_case_ref_finding(
    source_path: str, line: int, raw_ref: str, actual_paths: list[str]
) -> Finding:
    actual_display = ", ".join(ascii_safe(p) for p in actual_paths)
    first_actual = actual_paths[0]
    return Finding(
        severity="ERROR",
        code="case-mismatch-ref",
        path=source_path,
        line=line,
        message=(
            f"Relative reference '{ascii_safe(raw_ref)}' does not match exact case in git index "
            f"(tracked as: {actual_display})"
        ),
        fix_commands=(
            f"# Update reference in {ascii_safe(source_path)}:{line} to match '{ascii_safe(first_actual)}'",
        ),
    )


def scan_js_ts(
    path: str,
    text: str,
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    base_dir = posixpath.dirname(path)
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        refs: list[str] = []
        for rx in (JS_IMPORT_FROM_RE, JS_FROM_ONLY_RE, JS_CALL_RE):
            for m in rx.finditer(line):
                refs.append(m.group(1))
        seen: set[str] = set()
        for raw_ref in refs:
            if raw_ref in seen:
                continue
            seen.add(raw_ref)
            clean = raw_ref.split("?", 1)[0].split("#", 1)[0]
            target = normalize_rel(base_dir, clean)
            if target is None:
                continue
            candidates: list[str] = [target + ext for ext in JS_TS_RESOLVE_EXTS]
            # TypeScript ESM convention: import './foo.js' resolves to './foo.ts' or './foo.tsx'
            if target.endswith(".js"):
                stem = target[:-3]
                candidates.extend([stem + ".ts", stem + ".tsx"])
            elif target.endswith(".mjs"):
                candidates.append(target[:-4] + ".mts")
            elif target.endswith(".cjs"):
                candidates.append(target[:-4] + ".cts")
            candidates.extend(f"{target}/{idx}" for idx in JS_TS_INDEX_FILES)

            mismatches = resolve_candidate_list(
                candidates, exact_files, folded_files, exact_dirs, folded_dirs, allow_dir=False
            )
            if mismatches:
                findings.append(make_case_ref_finding(path, lineno, raw_ref, mismatches))


def scan_python(
    path: str,
    text: str,
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    base_dir = posixpath.dirname(path)
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        for m in PY_PATH_RE.finditer(line):
            raw_ref = m.group(1).strip()
            if (
                not raw_ref
                or raw_ref.startswith(("/", "~"))
                or "://" in raw_ref
                or any(ch in raw_ref for ch in "{}%*?")
            ):
                continue
            candidates: list[str] = []
            rel_to_file = normalize_rel(base_dir, raw_ref)
            if rel_to_file:
                candidates.append(rel_to_file)
            rel_to_root = normalize_rel("", raw_ref)
            if rel_to_root and rel_to_root not in candidates:
                candidates.append(rel_to_root)
            if not candidates:
                continue
            mismatches = resolve_candidate_list(
                candidates, exact_files, folded_files, exact_dirs, folded_dirs, allow_dir=True
            )
            if mismatches:
                findings.append(make_case_ref_finding(path, lineno, raw_ref, mismatches))


def scan_markdown(
    path: str,
    text: str,
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    base_dir = posixpath.dirname(path)
    in_fence = False
    fence_char = ""
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            ch = stripped[0]
            if not in_fence:
                in_fence = True
                fence_char = ch
            elif ch == fence_char:
                in_fence = False
            continue
        if in_fence:
            continue
        for m in MD_LINK_RE.finditer(line):
            raw_ref = m.group(1).strip()
            if raw_ref.startswith("<") and raw_ref.endswith(">"):
                raw_ref = raw_ref[1:-1].strip()
            if (
                not raw_ref
                or raw_ref.startswith(("#", "/", "mailto:", "data:", "tel:"))
                or "://" in raw_ref
            ):
                continue
            clean = unquote(raw_ref.split("#", 1)[0].split("?", 1)[0]).rstrip("/")
            if not clean:
                continue
            target = normalize_rel(base_dir, clean)
            if target is None:
                continue
            mismatches = resolve_candidate_list(
                [target], exact_files, folded_files, exact_dirs, folded_dirs, allow_dir=True
            )
            if mismatches:
                findings.append(make_case_ref_finding(path, lineno, raw_ref, mismatches))


def iter_dockerfile_instructions(text: str) -> list[tuple[int, str]]:
    """Join Dockerfile backslash-continued lines while preserving starting line numbers."""
    instructions: list[tuple[int, str]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start_line = i + 1
        cur = lines[i].strip()
        while cur.endswith("\\") and i + 1 < len(lines):
            i += 1
            cur = cur[:-1].rstrip() + " " + lines[i].strip()
        if cur and not cur.startswith("#"):
            instructions.append((start_line, cur))
        i += 1
    return instructions


def scan_dockerfile(
    path: str,
    text: str,
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    for lineno, inst in iter_dockerfile_instructions(text):
        parts = inst.split(None, 1)
        if len(parts) < 2 or parts[0].upper() not in ("COPY", "ADD"):
            continue
        rest = parts[1].strip()
        # Strip leading --flag=... options
        tokens = rest.split()
        skip_from = False
        idx = 0
        while idx < len(tokens) and tokens[idx].startswith("--"):
            if tokens[idx].lower().startswith("--from="):
                skip_from = True
            idx += 1
        if skip_from:
            continue
        remainder = " ".join(tokens[idx:]).strip()
        if not remainder:
            continue
        if remainder.startswith("["):
            try:
                parsed = json.loads(remainder)
                if isinstance(parsed, list) and len(parsed) >= 2:
                    sources = [str(x) for x in parsed[:-1]]
                else:
                    continue
            except json.JSONDecodeError:
                continue
        else:
            args = tokens[idx:]
            if len(args) < 2:
                continue
            sources = args[:-1]

        for src in sources:
            if (
                not src
                or "://" in src
                or src.startswith("/")
                or "$" in src
                or any(ch in src for ch in "*?[")
            ):
                continue
            clean = src.rstrip("/")
            target = normalize_rel("", clean)
            if target is None:
                continue
            mismatches = resolve_candidate_list(
                [target], exact_files, folded_files, exact_dirs, folded_dirs, allow_dir=True
            )
            if mismatches:
                findings.append(make_case_ref_finding(path, lineno, src, mismatches))


def scan_workflow(
    path: str,
    text: str,
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    in_run_block = False
    run_block_indent = 0

    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)

        if in_run_block:
            if stripped and indent <= run_block_indent:
                in_run_block = False
            else:
                if stripped and not stripped.startswith("#"):
                    _check_workflow_run_line(
                        path, lineno, stripped, exact_files, folded_files, exact_dirs, folded_dirs, findings
                    )
                continue

        if not stripped or stripped.startswith("#"):
            continue

        m_uses = WF_USES_RE.match(line)
        if m_uses:
            raw_ref = m_uses.group(1)
            target = normalize_rel("", raw_ref.rstrip("/"))
            if target:
                mismatches = resolve_candidate_list(
                    [target], exact_files, folded_files, exact_dirs, folded_dirs, allow_dir=True
                )
                if mismatches:
                    findings.append(make_case_ref_finding(path, lineno, raw_ref, mismatches))
            continue

        m_run = WF_RUN_KEY_RE.match(line)
        if m_run:
            val = m_run.group(2).strip()
            if val in ("|", ">", "|-", ">-", "|+", ">+"):
                in_run_block = True
                run_block_indent = len(m_run.group(1))
            elif val:
                _check_workflow_run_line(
                    path, lineno, val, exact_files, folded_files, exact_dirs, folded_dirs, findings
                )


def _check_workflow_run_line(
    path: str,
    lineno: int,
    cmd_line: str,
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    seen: set[str] = set()
    for m in WF_LOCAL_PATH_RE.finditer(cmd_line):
        raw_ref = m.group(1).rstrip(".,;:")
        if raw_ref in seen or raw_ref == "./":
            continue
        seen.add(raw_ref)
        target = normalize_rel("", raw_ref.rstrip("/"))
        if target is None:
            continue
        mismatches = resolve_candidate_list(
            [target], exact_files, folded_files, exact_dirs, folded_dirs, allow_dir=True
        )
        if mismatches:
            findings.append(make_case_ref_finding(path, lineno, raw_ref, mismatches))


def is_dockerfile_name(path: str) -> bool:
    name = posixpath.basename(path).lower()
    return name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile")


def is_workflow_path(path: str) -> bool:
    lower = path.lower()
    if not lower.startswith(".github/workflows/"):
        return False
    return posixpath.splitext(lower)[1] in WORKFLOW_EXTS


def check_case_references(
    entries: list[Entry],
    contents: dict[str, bytes],
    exact_files: set[str],
    folded_files: dict[str, list[str]],
    exact_dirs: set[str],
    folded_dirs: dict[str, list[str]],
    findings: list[Finding],
) -> None:
    for e in entries:
        raw = contents.get(e.path)
        if raw is None or b"\x00" in raw:
            continue
        ext = posixpath.splitext(e.path)[1].lower()
        is_df = is_dockerfile_name(e.path)
        is_wf = is_workflow_path(e.path)
        if ext not in JS_TS_EXTS and ext != ".py" and ext not in MD_EXTS and not is_df and not is_wf:
            continue
        text = raw.decode("utf-8", "replace")
        if ext in JS_TS_EXTS:
            scan_js_ts(e.path, text, exact_files, folded_files, exact_dirs, folded_dirs, findings)
        elif ext == ".py":
            scan_python(e.path, text, exact_files, folded_files, exact_dirs, folded_dirs, findings)
        elif ext in MD_EXTS:
            scan_markdown(e.path, text, exact_files, folded_files, exact_dirs, folded_dirs, findings)
        elif is_df:
            scan_dockerfile(e.path, text, exact_files, folded_files, exact_dirs, folded_dirs, findings)
        elif is_wf:
            scan_workflow(e.path, text, exact_files, folded_files, exact_dirs, folded_dirs, findings)


def check_shebang_and_crlf(
    entries: list[Entry],
    contents: dict[str, bytes],
    git_mode: bool,
    findings: list[Finding],
) -> None:
    for e in entries:
        if not is_regular_entry(e):
            continue
        raw = contents.get(e.path)
        ext = posixpath.splitext(e.path)[1].lower()
        has_shebang = bool(raw is not None and raw.startswith(b"#!"))
        is_shell = ext in SHELL_EXTS

        if has_shebang and git_mode and e.mode == "100644":
            findings.append(
                Finding(
                    severity="ERROR",
                    code="shebang-not-executable",
                    path=e.path,
                    line=1,
                    message="File starts with '#!' but is tracked as mode 100644 (fails with Permission denied on Linux)",
                    fix_commands=(f'git update-index --chmod=+x -- "{ascii_safe(e.path)}"',),
                )
            )

        if has_shebang or is_shell:
            first_line = raw.split(b"\n", 1)[0] if raw is not None else b""
            shebang_has_cr = has_shebang and b"\r" in first_line
            index_is_crlf = e.index_eol in ("crlf", "mixed")
            raw_has_crlf = raw is not None and b"\r\n" in raw

            if shebang_has_cr or index_is_crlf or (not git_mode and raw_has_crlf) or (is_shell and raw_has_crlf):
                reasons: list[str] = []
                if index_is_crlf:
                    reasons.append(f"git index EOL is i/{e.index_eol}")
                if shebang_has_cr:
                    reasons.append("shebang line ends with CR (\\r)")
                elif raw_has_crlf and not index_is_crlf:
                    reasons.append("file contains CRLF line endings")
                findings.append(
                    Finding(
                        severity="ERROR",
                        code="crlf-shebang",
                        path=e.path,
                        line=1,
                        message=(
                            "Shell/shebang script has CRLF line endings ("
                            + "; ".join(reasons)
                            + "; breaks Linux interpreter lookup)"
                        ),
                        fix_commands=(
                            'printf "*.sh text eol=lf\\n" >> .gitattributes',
                            f'git add --renormalize -- "{ascii_safe(e.path)}"',
                        ),
                    )
                )


def safe_windows_suggestion(path: str) -> str:
    safe_parts: list[str] = []
    for seg in path.split("/"):
        cleaned = "".join("_" if (ch in WINDOWS_ILLEGAL_CHARS or ord(ch) < 32) else ch for ch in seg)
        cleaned = cleaned.rstrip(" .")
        if not cleaned:
            cleaned = "renamed"
        stem = cleaned.split(".", 1)[0].rstrip(" ").upper()
        if stem in WINDOWS_RESERVED_NAMES:
            cleaned = f"_{cleaned}"
        safe_parts.append(cleaned)
    return "/".join(safe_parts)


def check_windows_names(entries: list[Entry], findings: list[Finding]) -> None:
    for e in entries:
        segments = e.path.split("/")
        for seg in segments:
            if not seg or seg in (".", ".."):
                continue
            bad_chars = sorted({ch for ch in seg if ch in WINDOWS_ILLEGAL_CHARS or ord(ch) < 32})
            if bad_chars:
                shown = "".join(ascii_safe(c) for c in bad_chars)
                suggestion = safe_windows_suggestion(e.path)
                findings.append(
                    Finding(
                        severity="ERROR",
                        code="windows-illegal-char",
                        path=e.path,
                        message=f"Path segment '{ascii_safe(seg)}' contains Windows-illegal character(s): {shown}",
                        fix_commands=(f'git mv -- "{ascii_safe(e.path)}" "{ascii_safe(suggestion)}"',),
                    )
                )
            if seg.endswith(".") or seg.endswith(" "):
                suggestion = safe_windows_suggestion(e.path)
                findings.append(
                    Finding(
                        severity="ERROR",
                        code="windows-trailing-dot-space",
                        path=e.path,
                        message=f"Path segment '{ascii_safe(seg)}' ends with a trailing dot or space (illegal on Windows)",
                        fix_commands=(f'git mv -- "{ascii_safe(e.path)}" "{ascii_safe(suggestion)}"',),
                    )
                )
            stem = seg.split(".", 1)[0].rstrip(" ").upper()
            if stem in WINDOWS_RESERVED_NAMES:
                suggestion = safe_windows_suggestion(e.path)
                findings.append(
                    Finding(
                        severity="ERROR",
                        code="windows-reserved-name",
                        path=e.path,
                        message=f"Path segment '{ascii_safe(seg)}' uses Windows reserved device name '{stem}'",
                        fix_commands=(f'git mv -- "{ascii_safe(e.path)}" "{ascii_safe(suggestion)}"',),
                    )
                )


def check_path_lengths(entries: list[Entry], prefix_len: int, findings: list[Finding]) -> None:
    limit = MAX_WIN_PATH_BASE - prefix_len
    for e in entries:
        if len(e.path) > limit:
            findings.append(
                Finding(
                    severity="ERROR",
                    code="path-too-long",
                    path=e.path,
                    message=(
                        f"Relative path length {len(e.path)} exceeds Windows MAX_PATH budget "
                        f"{limit} (240 - prefix-len {prefix_len})"
                    ),
                    fix_commands=(
                        f'# Shorten directory/file names with git mv (target <= {limit} chars): "{ascii_safe(e.path)}"',
                    ),
                )
            )


def parse_gitattributes(text: str) -> list[tuple[int, str, list[str]]]:
    rules: list[tuple[int, str, list[str]]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        rules.append((lineno, parts[0], parts[1:]))
    return rules


def pattern_matches_sh(pattern: str, sample_path: str) -> bool:
    pat = pattern.lstrip("/")
    if "/" in pat:
        return fnmatch.fnmatchcase(sample_path, pat)
    return fnmatch.fnmatchcase(posixpath.basename(sample_path), pat)


def check_gitattributes(
    entries: list[Entry], contents: dict[str, bytes], findings: list[Finding]
) -> None:
    sh_paths = [e.path for e in entries if posixpath.splitext(e.path)[1].lower() == ".sh"]
    ga_raw = contents.get(".gitattributes")

    if ga_raw is None:
        if sh_paths:
            findings.append(
                Finding(
                    severity="WARNING",
                    code="gitattributes-missing-sh-eol",
                    path=".gitattributes",
                    message=(
                        f"Repository tracks {len(sh_paths)} .sh file(s) without a root .gitattributes "
                        "enforcing '*.sh text eol=lf'"
                    ),
                    fix_commands=('printf "*.sh text eol=lf\\n" >> .gitattributes',),
                )
            )
        return

    rules = parse_gitattributes(ga_raw.decode("utf-8", "replace"))
    # Evaluate explicit .sh rule contradictions even if no .sh files are present yet.
    sample_targets = sh_paths if sh_paths else ["script.sh"]

    saw_crlf_line: int | None = None
    missing_lf_samples: list[str] = []

    for sample in sample_targets:
        effective_eol: str | None = None
        effective_line: int | None = None
        is_binary = False
        for lineno, pat, attrs in rules:
            if not pattern_matches_sh(pat, sample):
                continue
            for attr in attrs:
                low = attr.lower()
                if low == "binary" or low == "-text":
                    is_binary = True
                    effective_eol = None
                    effective_line = lineno
                elif low == "text" or low.startswith("text="):
                    is_binary = False
                elif low.startswith("eol="):
                    is_binary = False
                    effective_eol = low.split("=", 1)[1]
                    effective_line = lineno

        if effective_eol == "crlf":
            saw_crlf_line = effective_line
        elif sh_paths and (effective_eol != "lf" or is_binary):
            missing_lf_samples.append(sample)

    if saw_crlf_line is not None:
        findings.append(
            Finding(
                severity="ERROR",
                code="gitattributes-sh-contradictory",
                path=".gitattributes",
                line=saw_crlf_line,
                message=".gitattributes sets eol=crlf for .sh scripts (breaks Linux shebang execution)",
                fix_commands=("# Replace eol=crlf for .sh in .gitattributes with: *.sh text eol=lf",),
            )
        )
    elif missing_lf_samples:
        findings.append(
            Finding(
                severity="WARNING",
                code="gitattributes-missing-sh-eol",
                path=".gitattributes",
                message=(
                    ".gitattributes does not enforce eol=lf for .sh scripts "
                    f"(e.g. {ascii_safe(missing_lf_samples[0])})"
                ),
                fix_commands=('printf "*.sh text eol=lf\\n" >> .gitattributes',),
            )
        )


def scan_repo(root: Path, prefix_len: int = DEFAULT_PREFIX_LEN) -> dict:
    git_mode = False
    entries: list[Entry] | None = None
    if is_git_worktree(root):
        entries = collect_git_entries(root)
        if entries is not None:
            git_mode = True
    if entries is None:
        entries = collect_walk_entries(root)

    contents = load_contents(root, entries, git_mode)
    exact_files, folded_files, exact_dirs, folded_dirs = build_path_index(entries)

    findings: list[Finding] = []
    check_collisions(entries, findings)
    check_case_references(
        entries, contents, exact_files, folded_files, exact_dirs, folded_dirs, findings
    )
    check_shebang_and_crlf(entries, contents, git_mode, findings)
    check_windows_names(entries, findings)
    check_path_lengths(entries, prefix_len, findings)
    check_gitattributes(entries, contents, findings)

    findings.sort(key=lambda f: (0 if f.severity == "ERROR" else 1, f.path, f.line or 0, f.code))
    error_count = sum(1 for f in findings if f.severity == "ERROR")
    warning_count = sum(1 for f in findings if f.severity == "WARNING")

    return {
        "root": ascii_safe(str(root)),
        "mode": "git-index" if git_mode else "os-walk",
        "scanned_files": len(entries),
        "prefix_len": prefix_len,
        "max_path_len": MAX_WIN_PATH_BASE - prefix_len,
        "error_count": error_count,
        "warning_count": warning_count,
        "passed": error_count == 0,
        "findings": findings,
    }


def format_json(report: dict, include_fixes: bool) -> str:
    payload = {k: v for k, v in report.items() if k != "findings"}
    serialized: list[dict] = []
    for f in report["findings"]:
        item: dict = {
            "severity": f.severity,
            "code": f.code,
            "path": ascii_safe(f.path),
            "line": f.line,
            "message": ascii_safe(f.message),
        }
        if include_fixes:
            item["fix_commands"] = [ascii_safe(c) for c in f.fix_commands]
        serialized.append(item)
    payload["findings"] = serialized
    return json.dumps(payload, indent=2, ensure_ascii=True)


def format_text(report: dict, include_fixes: bool) -> str:
    lines = [
        (
            f"winlinux-parity: scanned {report['scanned_files']} file(s) via {report['mode']} "
            f"(max path: {report['max_path_len']} chars, prefix-len: {report['prefix_len']})"
        )
    ]
    findings: list[Finding] = report["findings"]
    for f in findings:
        loc = f"{ascii_safe(f.path)}:{f.line}" if f.line is not None else ascii_safe(f.path)
        lines.append(f"[{f.severity}] {f.code} {loc}: {ascii_safe(f.message)}")
        if include_fixes:
            for cmd in f.fix_commands:
                lines.append(f"  fix: {ascii_safe(cmd)}")

    if not findings:
        lines.append("OK: 0 error(s), 0 warning(s)")
    else:
        lines.append(f"Summary: {report['error_count']} error(s), {report['warning_count']} warning(s)")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="parity.py",
        description="Detect Windows vs Linux cross-platform parity traps in a repository.",
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Repository or directory root to scan (default: .)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format: text or json (default: text)",
    )
    parser.add_argument(
        "--prefix-len",
        type=int,
        default=DEFAULT_PREFIX_LEN,
        help=f"Assumed checkout root path length for MAX_PATH check (default: {DEFAULT_PREFIX_LEN})",
    )
    parser.add_argument(
        "--fix-commands",
        action="store_true",
        help="Print exact git remediation commands without modifying any files",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.prefix_len < 0 or args.prefix_len >= MAX_WIN_PATH_BASE:
        print(
            f"error: --prefix-len must be between 0 and {MAX_WIN_PATH_BASE - 1}",
            file=sys.stderr,
        )
        return 2

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"error: {ascii_safe(str(root))} is not a directory", file=sys.stderr)
        return 2

    report = scan_repo(root, prefix_len=args.prefix_len)
    if args.format == "json":
        print(format_json(report, include_fixes=args.fix_commands))
    else:
        print(format_text(report, include_fixes=args.fix_commands))

    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
