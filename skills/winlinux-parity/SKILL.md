---
name: winlinux-parity
description: "Audit a git repository for Windows vs Linux cross-platform traps before CI fails: case/NFC collisions, exact-case relative path mismatches, 100644 or CRLF shebangs, Windows reserved names, MAX_PATH limits, and .gitattributes gaps. Use when preparing PRs, fixing 'works on Windows/macOS, fails on Linux CI' errors, or reviewing cross-platform repos."
license: MIT
compatibility: "Python 3.12+ standard library only; uses git CLI when inside a git repo and falls back to os.walk otherwise."
metadata:
  author: aymrnlac
  version: "0.1.0"
---

# winlinux-parity

Run a deterministic check against the git index (`git ls-files -s` and `git ls-files --eol`, falling back to `os.walk` outside git repos) to catch filesystem, line-ending, and executable-bit bugs that pass locally on Windows/macOS and break on Linux CI (or vice versa).

## When to Run

- Before pushing a PR developed on Windows or macOS to Linux CI.
- When Linux CI fails with `Permission denied`, `bad interpreter`, `No such file or directory`, or module-not-found on a file that exists locally.
- Before onboarding Windows contributors onto a Linux-authored repository.

## Run the Scanner

Prefer the skill directory variable, with a relative-path fallback if it is unset:

```bash
python "${CLAUDE_SKILL_DIR}/scripts/parity.py" --root . --fix-commands
```

Fallback from a repository checkout:

```bash
python skills/winlinux-parity/scripts/parity.py --root . --fix-commands
```

Useful flags:

- `--root PATH` - directory or git repository to scan (default `.`)
- `--format text|json` - human-readable ASCII summary or machine-readable JSON
- `--prefix-len N` - assumed checkout path prefix length for MAX_PATH budget (`240 - N`, default `60`)
- `--fix-commands` - print exact copy-paste `git update-index`, two-step `git mv`, and `.gitattributes` remediation commands (never modifies files)

Exit codes: `0` when no `ERROR` findings exist, `1` when any `ERROR` finding is reported, `2` on invalid CLI arguments.

## What It Checks

1. **Case-fold & Unicode NFC collisions** - tracked files or directories that collide on NTFS/APFS (`README.md` vs `readme.md`, or NFC vs NFD names).
2. **Exact-case relative references** - JS/TS `import`/`require`/`from` (with extension and `index.*` resolution), Python `open()`/`Path()`, Markdown `](./...)` links, Dockerfile `COPY`/`ADD`, and `.github/workflows/*.yml` `uses:` / `run:` paths verified against exact git-index casing.
3. **Shebang mode & CRLF** - `#!` scripts stored with mode `100644` instead of `100755`, and `.sh` or shebang files with `i/crlf` or `\r` in the `#!` line.
4. **Windows-illegal paths** - reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9` with any extension), trailing dot/space segments, and `<>:"|?*` characters.
5. **MAX_PATH budget** - tracked paths longer than `240 - prefix_len` characters.
6. **`.gitattributes` `.sh` EOL policy** - contradictory `eol=crlf` rules (`ERROR`) or missing `*.sh ... eol=lf` policy when `.sh` scripts exist (`WARNING`).

## Interpreting & Fixing Findings

- Never guess casing or mode fixes from memory; run `scripts/parity.py --fix-commands` and quote its exact output.
- Inspect `references/parity-traps.md` for why each trap fails across OS boundaries and how two-step `git mv`, `git update-index --chmod=+x`, and `.gitattributes` resolve it cleanly.
- The scanner is strictly read-only. Review suggested commands with the user before running git index or rename mutations.
