# Windows vs Linux Git Parity Traps

Short reference for why each finding from `scripts/parity.py` passes on one OS and breaks on another, plus the clean git fix.

## 1. Git Index Executable Mode (`100644` vs `100755`)

Windows NTFS has no POSIX execute bit, so Git for Windows sets `core.filemode = false` and commits new `#!` scripts as `100644`. Locally in Git Bash or WSL a script may run via `bash ./script.sh`, while Linux CI invokes `./script.sh` directly and fails with `Permission denied`.

Fix directly in the git index from any OS (including Windows):

```bash
git update-index --chmod=+x -- "scripts/deploy.sh"
```

Verify with `git ls-files -s -- "scripts/deploy.sh"` (first column should read `100755`).

## 2. Case Sensitivity & Unicode NFC Collisions

Linux ext4/xfs treats `Utils.ts` and `utils.ts` as distinct files; Windows NTFS and default macOS APFS treat them as the same path.

Two failure modes occur:

- **Tracked collisions** (`case-collision`, `nfc-collision`): Two tracked files differ only by letter case or Unicode NFC/NFD normalization. A Windows/macOS checkout overwrites one with the other and immediately shows a dirty working tree.
- **Exact-case reference mismatches** (`case-mismatch-ref`): Code imports `./Utils` while git tracks `utils.ts`, or a workflow runs `./scripts/Build.sh` while git tracks `scripts/build.sh`. It resolves on Windows/macOS and fails on Linux CI with `ENOENT` or `Cannot find module`.

To rename a file's casing on a case-insensitive filesystem, always use a two-step `git mv`:

```bash
git mv -- "src/Utils.ts" "src/Utils.ts.tmp-rename"
git mv -- "src/Utils.ts.tmp-rename" "src/utils.ts"
```

## 3. CRLF Shebangs (`i/crlf` or `\r` in `#!`)

When a shell script is committed with Windows CRLF line endings (`i/crlf` in `git ls-files --eol`), the Linux kernel reads the interpreter path as `/usr/bin/env bash\r` or `/bin/sh\r` and aborts with:

```text
/usr/bin/env: 'bash\r': No such file or directory
```

Inspect index vs working-tree line endings with `git ls-files --eol`. Checking `i/crlf` (index EOL) avoids false positives from `core.autocrlf=true` in a Windows working tree while catching every script that will break on Linux.

Fix by enforcing LF in `.gitattributes` and renormalizing:

```gitattributes
*.sh text eol=lf
```

```bash
git add --renormalize -- "scripts/deploy.sh"
```

## 4. Windows Reserved Names & Illegal Characters

Win32 path APIs reject or misdirect any path segment whose base name (before the first dot) is a DOS device name, regardless of extension or case:

`CON`, `PRN`, `AUX`, `NUL`, `COM1`..`COM9`, `LPT1`..`LPT9` (for example `aux.py`, `con.json`, `nul.tar.gz`).

Windows also disallows:

- Trailing dot (`.`) or trailing space (` `) on any path segment (`foo.`, `dir /file.txt`).
- Characters `< > : " | ? *` and ASCII control bytes `0x00`-`0x1f`.

Linux authors can commit these paths effortlessly, breaking `git clone` for every Windows contributor.

## 5. Windows MAX_PATH Budget

Classic Win32 APIs cap paths at 260 characters (`MAX_PATH`) unless both the OS policy and `git config core.longpaths true` are enabled. Because a repository is checked out inside a user or CI workspace prefix (often 50-80 characters, e.g. `C:\Users\runneradmin\actions-runner\_work\org\repo\`), `parity.py` enforces a default relative path budget of `240 - prefix_len` (180 characters at `--prefix-len 60`).

## 6. `.gitattributes` Policy for Shell Scripts

Relying on every contributor's global `core.autocrlf` setting is fragile. Adding a root `.gitattributes` with `*.sh text eol=lf` guarantees LF in both the git index and every checkout. A rule such as `*.sh text eol=crlf` actively breaks Linux execution and is flagged as an error.
