"""Validate HACS and hassfest metadata contracts."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
COMP = ROOT / "custom_components" / "ha_shutdown"


class TestHacsAndHassfestMetadata(unittest.TestCase):
    def test_hacs_json(self) -> None:
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertIn("name", hacs)
        self.assertTrue(hacs.get("render_readme"))
        self.assertFalse(hacs.get("content_in_root", False))

    def test_manifest_hassfest_key_order_and_fields(self) -> None:
        manifest = json.loads((COMP / "manifest.json").read_text(encoding="utf-8"))
        keys = list(manifest.keys())
        self.assertEqual(keys[0], "domain")
        self.assertEqual(keys[1], "name")
        self.assertEqual(keys[2:], sorted(keys[2:]))
        self.assertEqual(manifest["domain"], "ha_shutdown")
        self.assertTrue(manifest["config_flow"])
        self.assertEqual(manifest["requirements"], [])
        self.assertIn("version", manifest)
        self.assertIn("documentation", manifest)
        self.assertIn("issue_tracker", manifest)
        self.assertIn("codeowners", manifest)
        self.assertIn("iot_class", manifest)

    def test_strings_and_en_translation_match(self) -> None:
        strings = json.loads((COMP / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((COMP / "translations" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(strings, en)


if __name__ == "__main__":
    unittest.main()
