import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "skills" / "winlinux-parity" / "scripts" / "parity.py"


def run_git(cwd: Path, args: list[str], stdin_bytes: bytes | None = None) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        input=stdin_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed ({proc.returncode}): "
            f"{proc.stderr.decode('utf-8', 'replace')}"
        )
    return proc.stdout


def init_index_repo(base: Path, files: list[tuple[str, str, bytes]]) -> Path:
    """Create a temp git repo and populate its index via hash-object + update-index --cacheinfo.

    Using --cacheinfo with core.protectNTFS=false (local to the temp repo) writes
    entries directly to the git index without creating working-tree files, so
    case-colliding paths, Windows reserved names, and 100755 modes work
    identically on Windows and Linux CI.
    """
    run_git(base, ["init", "-q"])
    run_git(base, ["config", "core.protectNTFS", "false"])
    for mode, rel_path, content in files:
        sha = run_git(base, ["hash-object", "-w", "--stdin"], stdin_bytes=content).decode("ascii").strip()
        run_git(base, ["update-index", "--add", "--cacheinfo", f"{mode},{sha},{rel_path}"])
    return base


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class TestWinLinuxParity(unittest.TestCase):
    def test_clean_negative_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", ".gitattributes", b"* text=auto\n*.sh text eol=lf\n"),
                    ("100755", "scripts/deploy.sh", b"#!/usr/bin/env bash\nset -euo pipefail\necho ok\n"),
                    ("100644", "src/utils.ts", b"export const x = 1;\n"),
                    ("100644", "src/components/index.tsx", b"export const C = () => null;\n"),
                    (
                        "100644",
                        "src/app.ts",
                        (
                            b"import { x } from './utils';\n"
                            b"import { x as y } from './utils.js';\n"
                            b"import { C } from './components';\n"
                            b"import './generated-not-tracked';\n"
                        ),
                    ),
                    ("100644", "data/config.json", b'{"ok": true}\n'),
                    ("100644", "app/main.py", b"from pathlib import Path\nPath('data/config.json')\nopen('../data/config.json')\n"),
                    ("100644", "docs/guide.md", b"# Guide\nSee [config](../data/config.json).\n```md\n[ignored](../data/CONFIG.json)\n```\n"),
                    ("100644", "Dockerfile", b"FROM python:3.12\nCOPY data/config.json /app/\nCOPY --from=builder /out/App /app/\n"),
                    ("100644", ".github/actions/build/action.yml", b"name: Build\n"),
                    (
                        "100644",
                        ".github/workflows/ci.yml",
                        (
                            b"name: CI\njobs:\n  t:\n    steps:\n"
                            b"      - uses: ./.github/actions/build\n"
                            b"      - run: ./scripts/deploy.sh\n"
                        ),
                    ),
                ],
            )
            proc = run_cli("--root", str(repo), "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(data["passed"])
            self.assertEqual(data["mode"], "git-index")
            self.assertEqual(data["error_count"], 0)
            self.assertEqual(data["warning_count"], 0)
            self.assertEqual(data["findings"], [])

    def test_case_and_nfc_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", "src/Utils.ts", b"export const a = 1;\n"),
                    ("100644", "src/utils.ts", b"export const b = 2;\n"),
                    ("100644", "Docs/a.md", b"a\n"),
                    ("100644", "docs/b.md", b"b\n"),
                    ("100644", "caf\u00e9.txt", b"nfc\n"),
                    ("100644", "cafe\u0301.txt", b"nfd\n"),
                ],
            )
            proc = run_cli("--root", str(repo), "--format", "json", "--fix-commands")
            self.assertEqual(proc.returncode, 1)
            # Output must be pure ASCII even for non-ASCII filenames
            proc.stdout.encode("ascii")
            data = json.loads(proc.stdout)
            codes = [f["code"] for f in data["findings"]]
            self.assertIn("case-collision", codes)
            self.assertIn("nfc-collision", codes)
            # Directory collision + file collision => at least 2 case-collision findings
            self.assertGreaterEqual(codes.count("case-collision"), 2)
            # Fix commands use two-step git mv
            all_fixes = [c for f in data["findings"] for c in f["fix_commands"]]
            self.assertTrue(any("git mv --" in c and ".tmp-rename" in c for c in all_fixes))

    def test_case_mismatched_references_all_languages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", ".gitattributes", b"*.sh text eol=lf\n"),
                    ("100644", "src/utils.ts", b"export const x = 1;\n"),
                    ("100644", "src/widgets/index.ts", b"export const w = 1;\n"),
                    (
                        "100644",
                        "src/app.ts",
                        (
                            b"import { x } from './Utils';\n"
                            b"const m = require('./Widgets');\n"
                            b"import { x as ok } from './utils';\n"
                        ),
                    ),
                    ("100644", "data/config.json", b"{}\n"),
                    ("100644", "app/loader.py", b"from pathlib import Path\nopen('data/Config.json')\nPath('../data/CONFIG.json')\n"),
                    ("100644", "docs/guide.md", b"See [Setup](./Setup.md) and [ok](./setup.md).\n"),
                    ("100644", "docs/setup.md", b"# Setup\n"),
                    ("100644", "Dockerfile", b"FROM alpine\nCOPY --chown=1000:1000 data/Config.json /etc/\nADD [\"docs/Setup.md\", \"/docs/\"]\n"),
                    ("100644", ".github/actions/build/action.yml", b"name: build\n"),
                    ("100755", "scripts/release.sh", b"#!/usr/bin/env bash\necho hi\n"),
                    (
                        "100644",
                        ".github/workflows/ci.yml",
                        (
                            b"name: CI\njobs:\n  build:\n    steps:\n"
                            b"      - uses: ./.github/actions/Build\n"
                            b"      - run: |\n"
                            b"          ./scripts/Release.sh --dry-run\n"
                        ),
                    ),
                ],
            )
            proc = run_cli("--root", str(repo), "--format", "json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            mismatches = [f for f in data["findings"] if f["code"] == "case-mismatch-ref"]
            by_file = {}
            for item in mismatches:
                by_file.setdefault(item["path"], []).append(item)

            self.assertEqual(len(by_file.get("src/app.ts", [])), 2)
            self.assertEqual(len(by_file.get("app/loader.py", [])), 2)
            self.assertEqual(len(by_file.get("docs/guide.md", [])), 1)
            self.assertEqual(len(by_file.get("Dockerfile", [])), 2)
            self.assertEqual(len(by_file.get(".github/workflows/ci.yml", [])), 2)

    def test_shebang_mode_100644_and_crlf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", ".gitattributes", b"*.sh text eol=lf\n"),
                    ("100644", "scripts/not_exec.sh", b"#!/usr/bin/env bash\necho ok\n"),
                    ("100755", "scripts/crlf_exec.sh", b"#!/usr/bin/env bash\r\necho bad\r\n"),
                    ("100644", "bin/tool", b"#!/usr/bin/env python3\r\nprint('hi')\r\n"),
                ],
            )
            proc = run_cli("--root", str(repo), "--format", "json", "--fix-commands")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            pairs = {(f["path"], f["code"]) for f in data["findings"]}
            self.assertIn(("scripts/not_exec.sh", "shebang-not-executable"), pairs)
            self.assertIn(("scripts/crlf_exec.sh", "crlf-shebang"), pairs)
            self.assertIn(("bin/tool", "shebang-not-executable"), pairs)
            self.assertIn(("bin/tool", "crlf-shebang"), pairs)

            chmod_fixes = [
                c
                for f in data["findings"]
                if f["code"] == "shebang-not-executable"
                for c in f["fix_commands"]
            ]
            self.assertIn('git update-index --chmod=+x -- "scripts/not_exec.sh"', chmod_fixes)
            self.assertIn('git update-index --chmod=+x -- "bin/tool"', chmod_fixes)

    def test_windows_illegal_names_via_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", "CON", b"x\n"),
                    ("100644", "pkg/aux.py", b"x = 1\n"),
                    ("100644", "logs/COM1.tar.gz", b"x\n"),
                    ("100644", "dir/LPT9.txt", b"x\n"),
                    ("100644", "notes/trailing.", b"x\n"),
                    ("100644", "spaced /file.txt", b"x\n"),
                    ("100644", "reports/2026:01.txt", b"x\n"),
                    ("100644", "wild/a?b.txt", b"x\n"),
                ],
            )
            proc = run_cli("--root", str(repo), "--format", "json", "--fix-commands")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            pairs = {(f["path"], f["code"]) for f in data["findings"]}
            self.assertIn(("CON", "windows-reserved-name"), pairs)
            self.assertIn(("pkg/aux.py", "windows-reserved-name"), pairs)
            self.assertIn(("logs/COM1.tar.gz", "windows-reserved-name"), pairs)
            self.assertIn(("dir/LPT9.txt", "windows-reserved-name"), pairs)
            self.assertIn(("notes/trailing.", "windows-trailing-dot-space"), pairs)
            self.assertIn(("spaced /file.txt", "windows-trailing-dot-space"), pairs)
            self.assertIn(("reports/2026:01.txt", "windows-illegal-char"), pairs)
            self.assertIn(("wild/a?b.txt", "windows-illegal-char"), pairs)

    def test_max_path_length(self) -> None:
        exact_180 = "a/" * 87 + "123456"  # 174 + 6 = 180
        over_181 = "a/" * 87 + "1234567"  # 181
        self.assertEqual(len(exact_180), 180)
        self.assertEqual(len(over_181), 181)

        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", exact_180, b"ok\n"),
                    ("100644", over_181, b"too long\n"),
                ],
            )
            # Default prefix-len 60 => limit 180
            proc = run_cli("--root", str(repo), "--format", "json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            long_paths = [f["path"] for f in data["findings"] if f["code"] == "path-too-long"]
            self.assertEqual(long_paths, [over_181])

            # Tighter prefix-len 100 => limit 140 => both fail
            proc2 = run_cli("--root", str(repo), "--prefix-len", "100", "--format", "json")
            self.assertEqual(proc2.returncode, 1)
            data2 = json.loads(proc2.stdout)
            long_paths2 = [f["path"] for f in data2["findings"] if f["code"] == "path-too-long"]
            self.assertEqual(sorted(long_paths2), sorted([exact_180, over_181]))

    def test_gitattributes_policy_missing_and_contradictory(self) -> None:
        # Missing .gitattributes when .sh exists => WARNING only (exit 0)
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [("100755", "scripts/ok.sh", b"#!/usr/bin/env bash\necho ok\n")],
            )
            proc = run_cli("--root", str(repo), "--format", "json", "--fix-commands")
            self.assertEqual(proc.returncode, 0)
            data = json.loads(proc.stdout)
            self.assertEqual(data["error_count"], 0)
            self.assertEqual(data["warning_count"], 1)
            self.assertEqual(data["findings"][0]["code"], "gitattributes-missing-sh-eol")
            self.assertIn('printf "*.sh text eol=lf\\n" >> .gitattributes', data["findings"][0]["fix_commands"])

        # Contradictory *.sh eol=crlf => ERROR (exit 1)
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", ".gitattributes", b"*.sh text eol=crlf\n"),
                    ("100755", "scripts/ok.sh", b"#!/usr/bin/env bash\necho ok\n"),
                ],
            )
            proc = run_cli("--root", str(repo), "--format", "json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            codes = [f["code"] for f in data["findings"]]
            self.assertIn("gitattributes-sh-contradictory", codes)

    def test_os_walk_fallback_outside_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "run.sh").write_bytes(b"#!/usr/bin/env bash\r\necho hi\r\n")
            (root / "src").mkdir()
            (root / "src" / "helper.js").write_text("export const h = 1;\n", encoding="utf-8")
            (root / "src" / "main.js").write_text("import { h } from './Helper';\n", encoding="utf-8")

            proc = run_cli("--root", str(root), "--format", "json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertEqual(data["mode"], "os-walk")
            codes = {f["code"] for f in data["findings"]}
            self.assertIn("crlf-shebang", codes)
            self.assertIn("case-mismatch-ref", codes)

    def test_text_output_and_exit_code_2_invalid_usage(self) -> None:
        # Missing directory => exit 2
        proc = run_cli("--root", str(REPO_ROOT / "does-not-exist-xyz"))
        self.assertEqual(proc.returncode, 2)

        # Invalid prefix-len => exit 2
        proc_bad_prefix = run_cli("--root", str(REPO_ROOT), "--prefix-len", "240")
        self.assertEqual(proc_bad_prefix.returncode, 2)

        # Unknown flag => exit 2 (argparse)
        proc_bad_flag = run_cli("--unknown-flag")
        self.assertEqual(proc_bad_flag.returncode, 2)

        # Text output on temp repo with --fix-commands is pure ASCII and shows fix: lines
        with tempfile.TemporaryDirectory() as tmp:
            repo = init_index_repo(
                Path(tmp),
                [
                    ("100644", ".gitattributes", b"*.sh text eol=lf\n"),
                    ("100644", "run.sh", b"#!/bin/sh\necho ok\n"),
                ],
            )
            proc_txt = run_cli("--root", str(repo), "--fix-commands")
            self.assertEqual(proc_txt.returncode, 1)
            proc_txt.stdout.encode("ascii")
            self.assertIn("[ERROR] shebang-not-executable run.sh:1", proc_txt.stdout)
            self.assertIn('fix: git update-index --chmod=+x -- "run.sh"', proc_txt.stdout)


if __name__ == "__main__":
    unittest.main()
