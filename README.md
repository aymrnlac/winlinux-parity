# winlinux-parity

A zero-dependency Claude Agent Skill and standalone Python 3.12 CLI that inspects a git index (`git ls-files -s` / `git ls-files --eol`, with an `os.walk` fallback outside git repos) to catch Windows vs Linux cross-platform traps before CI fails.

## What It Catches

| Check | Severity | Example Trap |
| --- | --- | --- |
| Case-fold & Unicode NFC collisions | `ERROR` | `docs/README.md` + `docs/readme.md`, or NFC vs NFD names |
| Exact-case relative references | `ERROR` | JS/TS `import`/`require`, Python `open()`/`Path()`, Markdown `](./...)`, Dockerfile `COPY`/`ADD`, GitHub Actions `uses:`/`run:` |
| Non-executable `#!` scripts | `ERROR` | Shebang script committed as mode `100644` instead of `100755` |
| CRLF `.sh` / shebang files | `ERROR` | `i/crlf` or `\r` in `#!` line (`bad interpreter` on Linux) |
| Windows-illegal paths | `ERROR` | `CON`/`PRN`/`AUX`/`NUL`/`COM1`-`COM9`/`LPT1`-`LPT9`, trailing `.`/space, `<>:"\|?*` |
| `MAX_PATH` budget | `ERROR` | Relative path longer than `240 - prefix_len` (default `180` chars) |
| `.gitattributes` `.sh` EOL policy | `ERROR` / `WARNING` | Contradictory `*.sh ... eol=crlf` (`ERROR`) or missing `*.sh text eol=lf` (`WARNING`) |

Read-only by design: `--fix-commands` prints exact `git update-index --chmod=+x`, two-step `git mv`, and `.gitattributes` commands without modifying any files.

## Install for Claude Code / Agent Skills

**1. Agent Skills CLI (`npx skills`)**

```bash
npx skills add aymrnlac/winlinux-parity
```

**2. Claude Code Plugin Marketplace**

```text
/plugin marketplace add aymrnlac/winlinux-parity
/plugin install winlinux-parity@winlinux-parity
```

**3. Manual Copy**

```bash
git clone https://github.com/aymrnlac/winlinux-parity.git
cp -r winlinux-parity/skills/winlinux-parity ~/.claude/skills/winlinux-parity
```

## CLI Usage

```bash
python skills/winlinux-parity/scripts/parity.py [--root .] [--format text|json] [--prefix-len 60] [--fix-commands]
```

Exit codes: `0` when no `ERROR` findings exist, `1` on any `ERROR` finding, `2` on invalid CLI arguments.

## Sample Output

Verified output from running `parity.py --root . --fix-commands` against a fixture repository containing a case collision, a Windows reserved filename, a `100644` CRLF shell script, a case-mismatched TS import, and no `.gitattributes`:

```text
winlinux-parity: scanned 6 file(s) via git-index (max path: 180 chars, prefix-len: 60)
[ERROR] case-collision docs/README.md: Case-insensitive path collision on Windows/macOS: docs/README.md, docs/readme.md
  fix: git mv -- "docs/readme.md" "docs/readme.md.tmp-rename" && git mv -- "docs/readme.md.tmp-rename" "docs/readme.md-renamed"
[ERROR] windows-reserved-name pkg/aux.py: Path segment 'aux.py' uses Windows reserved device name 'AUX'
  fix: git mv -- "pkg/aux.py" "pkg/_aux.py"
[ERROR] crlf-shebang scripts/deploy.sh:1: Shell/shebang script has CRLF line endings (git index EOL is i/crlf; shebang line ends with CR (\r); breaks Linux interpreter lookup)
  fix: printf "*.sh text eol=lf\n" >> .gitattributes
  fix: git add --renormalize -- "scripts/deploy.sh"
[ERROR] shebang-not-executable scripts/deploy.sh:1: File starts with '#!' but is tracked as mode 100644 (fails with Permission denied on Linux)
  fix: git update-index --chmod=+x -- "scripts/deploy.sh"
[ERROR] case-mismatch-ref src/app.ts:1: Relative reference './Utils' does not match exact case in git index (tracked as: src/utils.ts)
  fix: # Update reference in src/app.ts:1 to match 'src/utils.ts'
[WARNING] gitattributes-missing-sh-eol .gitattributes: Repository tracks 1 .sh file(s) without a root .gitattributes enforcing '*.sh text eol=lf'
  fix: printf "*.sh text eol=lf\n" >> .gitattributes
Summary: 5 error(s), 1 warning(s)
```

## Development & Tests

Tests construct isolated temporary git repositories via `git init` and `git update-index --add --cacheinfo` so every case-collision, mode-bit, CRLF, and Windows-reserved-name test runs identically on Windows and Linux CI:

```bash
python -m unittest discover -s tests -v
```

## License

MIT - see [LICENSE](LICENSE).
