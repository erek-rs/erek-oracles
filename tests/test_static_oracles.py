import ast
import importlib.util
from pathlib import Path
import tempfile
import unittest


def load_static_builder():
    script = Path(__file__).resolve().parent.parent / "static_core" / "build_static_oracles.py"
    spec = importlib.util.spec_from_file_location("build_static_oracles", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, script


class TestStaticOracles(unittest.TestCase):
    def test_static_abc_header_validation(self):
        mod, _ = load_static_builder()
        valid_hdr = (
            b"PANDA\x00\x00\x00"
            + (0).to_bytes(4, "little")
            + bytes([0, 1, 0, 7])
            + bytes(72 - 16)
        )
        self.assertEqual(mod.verify_static_abc_header(valid_hdr), (0, 1, 0, 7))

        bad_ver = (
            b"PANDA\x00\x00\x00"
            + (0).to_bytes(4, "little")
            + bytes([12, 0, 11, 0])
            + bytes(72 - 16)
        )
        with self.assertRaises(ValueError):
            mod.verify_static_abc_header(bad_ver)
        with self.assertRaises(ValueError):
            mod.verify_static_abc_header(b"PANDA\x00\x00\x00short")

    def test_relocatable_arktsconfig_and_iterative_walk(self):
        mod, _ = load_static_builder()
        cfg = mod.build_relocatable_arktsconfig()
        opts = cfg["compilerOptions"]
        self.assertEqual(opts["baseUrl"], "..")
        self.assertEqual(opts["cacheDir"], "/tmp/erek-ets2panda-cache")
        self.assertEqual(
            opts["dependencies"]["std/interop"]["path"],
            "./plugins/ets/etsstdlib.abc",
        )
        self.assertEqual(
            opts["dependencies"]["std/core"]["path"],
            "./plugins/ets/etsstdlib.abc",
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "b" / "nested").mkdir(parents=True)
            (root / "a").mkdir(parents=True)
            (root / "b" / "nested" / "two.ets").write_text("x", encoding="utf-8")
            (root / "a" / "one.ets").write_text("y", encoding="utf-8")
            rels = [str(p.relative_to(root)) for p in mod.iter_files_sorted(root)]
            self.assertEqual(rels, ["a/one.ets", "b/nested/two.ets"])

    def test_zero_recursion_in_builder_and_lock_present(self):
        _, script = load_static_builder()
        src = script.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(script))
        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        edges: dict[str, set[str]] = {name: set() for name in funcs}
        for name, fn_node in funcs.items():
            stack = list(ast.iter_child_nodes(fn_node))
            while stack:
                cur = stack.pop()
                if isinstance(cur, ast.Call) and isinstance(cur.func, ast.Name):
                    if cur.func.id in funcs:
                        edges[name].add(cur.func.id)
                stack.extend(ast.iter_child_nodes(cur))

        # Iterative reachability check: no function may reach itself.
        for start in funcs:
            seen: set[str] = set()
            work = list(edges[start])
            while work:
                nxt = work.pop()
                self.assertNotEqual(nxt, start, f"recursive cycle detected at {start}")
                if nxt not in seen:
                    seen.add(nxt)
                    work.extend(edges[nxt])

        lock_path = script.parent / "toolchains.lock.toml"
        lock_text = lock_path.read_text(encoding="utf-8")
        self.assertIn("4fba38ecc7a9264159a60a87048af831932f2c21", lock_text)
        self.assertIn("de435fc5934576adedb9f07fc06b208aacf4defc", lock_text)
        self.assertIn("toolchain-static-v1", lock_text)
        self.assertIn("corpus-static-v1", lock_text)


if __name__ == "__main__":
    unittest.main()
