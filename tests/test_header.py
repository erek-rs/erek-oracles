"""Independent synthetic headers check truncation, checksum and version handling."""
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

spec = importlib.util.spec_from_file_location("arktest", Path(__file__).resolve().parents[1] / "app/arktest.py")
ark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ark)


class HeaderTest(unittest.TestCase):
    def abc(self):
        data = bytearray(60)
        data[:8] = b"PANDA\0\0\0"
        data[12:16] = bytes([24, 0, 0, 0])
        struct.pack_into("<I", data, 16, len(data))
        struct.pack_into("<I", data, 8, zlib.adler32(data[12:]))
        return data

    def inspect(self, data):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "input.abc"
            p.write_bytes(data)
            return ark.inspect(p)

    def test_valid_header(self):
        self.assertEqual(self.inspect(self.abc())["version"], "24.0.0.0")

    def test_truncation(self):
        with self.assertRaises(ValueError):
            self.inspect(self.abc()[:20])

    def test_declared_length(self):
        data = self.abc(); data += b"x"
        with self.assertRaises(ValueError):
            self.inspect(data)

    def test_checksum(self):
        data = self.abc(); data[-1] ^= 1
        with self.assertRaises(ValueError):
            self.inspect(data)

    def test_path_escape(self):
        with self.assertRaises(ValueError):
            ark.safe_path(Path('/tmp/corpus'), '../escape.abc')

    def test_verify_detects_pandasm_tampering(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            abc_rel = "24.0.0.0/local/arith/baseline/input.abc"
            pa_rel = "24.0.0.0/local/arith/baseline/reference.pa"
            src_rel = "sources/local/arith.js"
            ms_rel = "sources/local/helper.js"
            for rel, content in [
                (abc_rel, bytes(self.abc())),
                (pa_rel, b"# source binary: input.abc\n"),
                (src_rel, b"print(1);\n"),
                (ms_rel, b"export const x = 1;\n"),
            ]:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
            row = {
                "schema_version": 1,
                "case": "local/arith",
                "version": "24.0.0.0",
                "profile": "baseline",
                "source": src_rel,
                "abc": abc_rel,
                "pandasm": pa_rel,
                "header": ark.inspect(root / abc_rel),
                "source_sha256": ark.digest(root / src_rel),
                "pandasm_sha256": ark.digest(root / pa_rel),
                "merge_sources": [{"path": ms_rel, "sha256": ark.digest(root / ms_rel)}],
                "runtime": {"status": "not-applicable", "reason": "unit test"},
            }
            ark.write_json(root / "24.0.0.0/local/arith/baseline/metadata.json", row)
            (root / "index.jsonl").write_text(ark.json.dumps(row, sort_keys=True) + "\n")
            pa_suite_file = root / "pandasm/runtime_core/tests/verifier-tests/sample.pa"
            pa_suite_file.parent.mkdir(parents=True, exist_ok=True)
            pa_suite_file.write_text(".function void main() { return.void }\n")
            ark.write_json(
                root / "pandasm/index.json",
                {
                    "schema_version": 1,
                    "files": [
                        {
                            "path": "runtime_core/tests/verifier-tests/sample.pa",
                            "sha256": ark.digest(pa_suite_file),
                            "category": "verifier-tests",
                        }
                    ],
                },
            )
            self.assertEqual(ark.verify(root)["verified"], 1)
            pa_suite_file.write_text("tampered\n")
            with self.assertRaises(ValueError):
                ark.verify(root)
