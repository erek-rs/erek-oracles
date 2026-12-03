import importlib.util
from pathlib import Path
import unittest


def load_builder():
    script = Path(__file__).resolve().parent.parent / "hbc" / "build_hbc_oracles.py"
    spec = importlib.util.spec_from_file_location("build_hbc_oracles", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestHbcOracles(unittest.TestCase):
    def test_error_tag_extraction_and_header_validation(self):
        mod = load_builder()
        self.assertEqual(mod.extract_hermes_error_tag(""), "")
        self.assertEqual(
            mod.extract_hermes_error_tag("Uncaught TypeError: boom\n    at global (a.js:1:1)\n"),
            "TypeError",
        )
        self.assertEqual(
            mod.extract_hermes_error_tag("Uncaught Test262Error: expected 1\n"),
            "Test262Error",
        )
        self.assertEqual(mod.extract_hermes_error_tag("Uncaught 123\n"), "123")

        valid_hdr = (
            mod.HBC_MAGIC.to_bytes(8, "little")
            + (96).to_bytes(4, "little")
            + bytes(128 - 12)
        )
        mod.verify_hbc_header(valid_hdr, 96)
        with self.assertRaises(ValueError):
            mod.verify_hbc_header(valid_hdr, 84)

    def test_toolchains_lock_present(self):
        lock_path = Path(__file__).resolve().parent.parent / "hbc" / "toolchains.lock.toml"
        text = lock_path.read_text(encoding="utf-8")
        for ver in ("v84", "v89", "v96", "v98", "v99"):
            self.assertIn(f"[toolchains.{ver}]", text)


if __name__ == "__main__":
    unittest.main()
