# winlinux-parity

Everything works on your Windows laptop. You push to GitHub, Linux CI runs, and suddenly imports fail, a shell script throws `Permission denied`, or bash complains about `\r` line endings.

Windows ignores uppercase vs lowercase filenames and doesn't care about Unix execute bits. Linux cares about both. `winlinux-parity` checks your git index directly and catches those mismatches *before* you push, then prints the exact git commands to fix them.

Works as a **Claude Code skill** or a standalone zero-dependency Python 3.12 script.

## Video walkthrough

Watch the 48-second toolkit explainer (`winlinux-parity` appears at `0:24` and `0:36`):

https://github.com/user-attachments/assets/3174f9c0-a9b6-4846-af2a-9958787c93bb

## What it catches before CI breaks

- **Filename case collisions:** Two tracked files like `docs/README.md` and `docs/readme.md` that collide on Windows and macOS.
- **Wrong letter case in imports and links:** Writing `import './Utils'` when the tracked file is actually `src/utils.ts` (also checks Python `open()`/`Path()`, Markdown links, Dockerfile `COPY`/`ADD`, and GitHub Actions paths).
- **Non-executable scripts:** Files starting with `#!/bin/bash` or `#!/usr/bin/env python3` committed as mode `100644` on Windows, which fail with `Permission denied` on Linux.
- **Windows CRLF line endings in `.sh` scripts:** Causes `bad interpreter` errors on Linux.
- **Windows-forbidden filenames and long paths:** Names like `CON`, `AUX`, `NUL`, trailing dots/spaces, or paths that blow past Windows's `MAX_PATH` limit.
- **Missing `.gitattributes` rules** for `.sh` files.

The script never modifies your files. Pass `--fix-commands` to get copy-pasteable `git update-index --chmod=+x` and `git mv` commands.

## Install in Claude Code

```bash
# Option 1: Skills CLI
npx skills add aymrnlac/winlinux-parity
```

```text
# Option 2: Inside Claude Code
/plugin marketplace add aymrnlac/winlinux-parity
/plugin install winlinux-parity@winlinux-parity
```

```bash
# Option 3: Manual copy
git clone https://github.com/aymrnlac/winlinux-parity.git
cp -r winlinux-parity/skills/winlinux-parity ~/.claude/skills/winlinux-parity
```

## Run it yourself

Run it against any git repository (or plain folder):

```bash
python skills/winlinux-parity/scripts/parity.py --root . --fix-commands
```

Sample output on a repo with common Windows-to-Linux traps:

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

Options: `--format text|json`, `--prefix-len 60` (leaves room for the checkout directory length), `--fix-commands`. Exit codes: `0` clean, `1` errors found, `2` bad arguments.

## Running the tests

Tests create tiny temporary git repos using `git update-index`, so every check runs identically on Windows and Ubuntu CI:

```bash
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).
