import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "winlinux-parity"
SKILL_MD = SKILL_DIR / "SKILL.md"
PLUGIN_JSON = REPO_ROOT / ".claude-plugin" / "plugin.json"
MARKETPLACE_JSON = REPO_ROOT / ".claude-plugin" / "marketplace.json"

ALLOWED_FRONTMATTER_KEYS = {
    "name",
    "description",
    "license",
    "allowed-tools",
    "metadata",
    "compatibility",
}
HIDDEN_UNICODE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
FORBIDDEN_MARKERS_RE = re.compile(
    r"\b(?:" + "TO" + "DO|" + "FIX" + "ME|" + "TB" + "D|" + "XX" + "X)\b"
)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    if not m:
        raise AssertionError("SKILL.md missing YAML frontmatter")
    raw, body = m.group(1), text[m.end() :]
    try:
        import yaml

        data = yaml.safe_load(raw)
        if not isinstance(data, dict):
            raise AssertionError("YAML frontmatter must be a mapping")
        return data, body
    except ImportError:
        data = {}
        for line in raw.splitlines():
            if ":" in line and not line.startswith((" ", "\t")):
                k, v = line.split(":", 1)
                data[k.strip()] = v.strip().strip("'\"")
        return data, body


class TestRepoLayout(unittest.TestCase):
    def test_no_root_skill_md(self) -> None:
        self.assertFalse((REPO_ROOT / "SKILL.md").exists(), "Root SKILL.md must not exist")

    def test_skill_md_frontmatter_and_size(self) -> None:
        self.assertTrue(SKILL_MD.is_file())
        text = SKILL_MD.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertLess(len(lines), 150, f"SKILL.md is {len(lines)} lines (must be < 150)")

        fm, _body = parse_frontmatter(text)
        extra_keys = set(fm) - ALLOWED_FRONTMATTER_KEYS
        self.assertEqual(extra_keys, set(), f"Disallowed frontmatter keys: {extra_keys}")

        self.assertEqual(fm.get("name"), "winlinux-parity")
        desc = fm.get("description", "")
        self.assertIsInstance(desc, str)
        self.assertGreaterEqual(len(desc), 80)
        self.assertLessEqual(len(desc), 1024)
        self.assertNotIn("<", desc)
        self.assertNotIn(">", desc)
        self.assertRegex(desc, r"(?i)\b(use|when|whenever)\b")

        self.assertIn("scripts/parity.py", text)
        self.assertIn("references/parity-traps.md", text)
        self.assertIn("${CLAUDE_SKILL_DIR}/scripts/parity.py", text)

    def test_plugin_and_marketplace_json(self) -> None:
        plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "winlinux-parity")
        self.assertEqual(plugin["version"], "0.1.0")
        self.assertEqual(plugin["author"], {"name": "aymrnlac"})
        self.assertEqual(plugin["license"], "MIT")
        self.assertEqual(plugin["repository"], "https://github.com/aymrnlac/winlinux-parity")
        self.assertEqual(plugin["homepage"], "https://github.com/aymrnlac/winlinux-parity")
        self.assertIsInstance(plugin["keywords"], list)
        self.assertGreaterEqual(len(plugin["keywords"]), 3)

        marketplace = json.loads(MARKETPLACE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(marketplace["name"], "winlinux-parity")
        self.assertEqual(marketplace["owner"], {"name": "aymrnlac"})
        self.assertIsInstance(marketplace["plugins"], list)
        self.assertEqual(len(marketplace["plugins"]), 1)
        entry = marketplace["plugins"][0]
        self.assertEqual(entry["name"], "winlinux-parity")
        self.assertEqual(entry["source"], "./")
        self.assertEqual(entry["version"], "0.1.0")
        self.assertTrue(entry["description"])

    def test_skill_files_clean_of_forbidden_markers_and_hidden_unicode(self) -> None:
        self.assertTrue((SKILL_DIR / "scripts" / "parity.py").is_file())
        self.assertTrue((SKILL_DIR / "references" / "parity-traps.md").is_file())
        for path in sorted(SKILL_DIR.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                HIDDEN_UNICODE_RE.search(text),
                f"Hidden Unicode found in {path.relative_to(REPO_ROOT)}",
            )
            self.assertIsNone(
                FORBIDDEN_MARKERS_RE.search(text),
                f"Forbidden placeholder found in {path.relative_to(REPO_ROOT)}",
            )


if __name__ == "__main__":
    unittest.main()
