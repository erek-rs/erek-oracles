#!/usr/bin/env python3
"""Stage an existing x64.release build; do not rebuild or copy the monorepo."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]

TEST262_COMMIT = "747bed2e8aaafe8fdf2c65e8a10dd7ae64f66c47"
TEST262_REPO = "https://github.com/tc39/test262.git"
MANIFEST_TAG_DEFAULT = "OpenHarmony-7.0-Release"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


TEST262_TREE = "108f92392a2eb006170782c598a3336617715b87"  # git tree of TEST262_COMMIT


def verify_test262():
    """Verify the test262 git submodule is checked out exactly at the pinned
    commit; performs no download. Integrity is git object identity itself:
    HEAD must equal TEST262_COMMIT (whose tree is TEST262_TREE) and the
    worktree must be clean. On dabai, github access goes through the proxy:
    proxychains4 -q git submodule update --init"""
    checkout = REPO / "test262"
    hint = ("run: git submodule update --init (on dabai, github access goes "
            "through the proxy: proxychains4 -q git submodule update --init)")
    if not (checkout / ".git").exists():
        raise ValueError("test262 submodule is not initialized; " + hint)
    head = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    if head != TEST262_COMMIT:
        raise ValueError(
            "test262 submodule is at %s, expected %s; " % (head, TEST262_COMMIT) + hint)
    tree = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD^{tree}"], text=True).strip()
    if tree != TEST262_TREE:
        raise ValueError("test262 tree hash mismatch: %s != %s" % (tree, TEST262_TREE))
    if subprocess.call(["git", "-C", str(checkout), "diff", "--quiet", "HEAD", "--"]):
        raise ValueError("test262 submodule worktree is dirty; do not edit submodule contents")
    return checkout, tree


def parse_frontmatter(text, path):
    """Parse the simple YAML subset used by test262 /*--- ... ---*/ blocks."""
    start = text.find("/*---")
    if start < 0:
        return {}
    end = text.find("---*/", start)
    if end < 0:
        raise ValueError("unterminated frontmatter: " + path)
    lines = text[start + 5:end].splitlines()
    indents = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    if indents and min(indents):
        pad = min(indents)
        lines = [l[pad:] if l.strip() else l for l in lines]
    meta = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.strip().startswith("#"):
            continue
        if line[0] in " \t":
            raise ValueError("unexpected indentation in frontmatter of %s: %r" % (path, line))
        key, sep, value = line.strip().partition(":")
        if not sep:
            raise ValueError("frontmatter line without key in %s: %r" % (path, line))
        key = key.strip()
        value = value.strip()
        if value.startswith("["):
            while "]" not in value:
                if i >= len(lines):
                    raise ValueError("unterminated inline list in frontmatter of " + path)
                value += " " + lines[i].strip()
                i += 1
            inner = value[1:value.index("]")]
            meta[key] = [x.strip().strip("'\"") for x in inner.split(",") if x.strip()]
        elif value in (">", "|", ">-", "|-", ">+", "|+"):
            folded = []
            while i < len(lines) and (not lines[i].strip() or lines[i][0] in " \t"):
                folded.append(lines[i].strip())
                i += 1
            meta[key] = " ".join(folded).strip()
        elif value == "":
            items, mapping = [], {}
            while i < len(lines) and lines[i].strip() and lines[i][0] in " \t":
                sub = lines[i].strip()
                i += 1
                if sub.startswith("- "):
                    items.append(sub[2:].strip().strip("'\""))
                else:
                    k2, sep2, v2 = sub.partition(":")
                    if not sep2:
                        raise ValueError("bad nested frontmatter in %s: %r" % (path, sub))
                    mapping[k2.strip()] = v2.strip().strip("'\"")
            meta[key] = items if items else mapping
        else:
            meta[key] = value.strip("'\"")
    return meta


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def read_ci_names(ci_list):
    """CI_tests.txt, order-preserving and deduplicated (the upstream list
    itself repeats a handful of entries)."""
    seen, names = set(), []
    for line in ci_list.read_text().splitlines():
        name = line.strip()
        if name and not name.startswith("#") and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def stage_test262(checkout, tree, frontend, sources, cases):
    """Stage the arkcompiler CI_tests.txt subset of test262, preprocessed per
    INTERPRETING.md and upstream es2panda/test/test262util.py:
    - Legacy plain tests (no extra includes, non-async, script mode, no $262
      reference) keep the exact sta.js + assert.js strict preamble for bit-exact
      continuity with corpus-abc-v1.
    - Widened tests (includes, async, module, or $262 host hooks) prepend
      es2panda/test/test262harness.js, inline requested harness/*.js files
      (plus doneprintHandle.js for async), and compile in --module mode when
      flagged `module`.
    Tests needing raw/noStrict/CanBlock* become counted skip entries."""
    ci_list = frontend / "test262/CI_tests.txt"
    if not ci_list.exists():
        raise ValueError("missing test262 CI list: " + str(ci_list))
    harness_262_path = frontend / "es2panda/test/test262harness.js"
    if not harness_262_path.is_file():
        raise ValueError("missing test262harness.js: " + str(harness_262_path))
    harness_262_raw = harness_262_path.read_text()
    harness_262 = harness_262_raw.replace("$SOURCE", json.dumps(harness_262_raw))
    sta_txt = (checkout / "harness/sta.js").read_text()
    assert_txt = (checkout / "harness/assert.js").read_text()
    done_txt = (checkout / "harness/doneprintHandle.js").read_text()
    legacy_harness = '"use strict";\n' + sta_txt + "\n" + assert_txt + "\n"

    names = read_ci_names(ci_list)
    for name in names:
        source = checkout / "test" / name
        cid = "test262/" + (name[:-3] if name.endswith(".js") else name)
        if not source.is_file():
            # arkcompiler's CI list tracks its own fork pin; entries absent at
            # the upstream pin are a counted bucket, never a silent drop.
            cases.append({"id": cid, "tags": ["test262", name.split("/", 1)[0]],
                          "origin": {"kind": "test262", "license": "BSD-3-Clause",
                                     "upstream-commit": TEST262_COMMIT, "path": "test/" + name},
                          "test262": {"flags": [], "negative": None},
                          "skip": "missing"})
            continue
        text = source.read_text(errors="replace")
        meta = parse_frontmatter(text, name)
        flags = as_list(meta.get("flags"))
        includes = as_list(meta.get("includes"))
        negative = meta.get("negative") or None
        if negative is not None and not isinstance(negative, dict):
            raise ValueError("unexpected negative block in " + name)
        if ("raw" in flags or "noStrict" in flags
                or "CanBlockIsFalse" in flags or "CanBlockIsTrue" in flags):
            skip = "flags"
        else:
            skip = None
        case = {"id": cid, "tags": ["test262", name.split("/", 1)[0]],
                "origin": {"kind": "test262", "license": "BSD-3-Clause",
                           "upstream-commit": TEST262_COMMIT, "path": "test/" + name},
                "test262": {"flags": flags, "negative": negative}}
        if skip:
            case["skip"] = skip
        else:
            is_mod = "module" in flags
            is_async = "async" in flags
            case["source"] = "test262/" + name
            case["versions"] = ["24.0.0.0"]
            case["profiles"] = ["baseline"]
            case["runtime_reason"] = "test262 raw behavior record"
            if is_mod:
                case["mode"] = "module"
            dest = sources / "test262" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not includes and not is_async and not is_mod and "$262" not in text:
                dest.write_text(legacy_harness + text)
            else:
                parts = []
                if not is_mod:
                    parts.append('"use strict";')
                parts.append(harness_262)
                parts.append(sta_txt)
                parts.append(assert_txt)
                for inc in includes:
                    if inc in ("sta.js", "assert.js", "doneprintHandle.js"):
                        continue
                    inc_path = checkout / "harness" / inc
                    if not inc_path.is_file():
                        raise ValueError("missing test262 harness include %s for %s" % (inc, name))
                    parts.append(inc_path.read_text())
                if is_async:
                    parts.append(done_txt)
                parts.append(text)
                dest.write_text("\n".join(parts))
        cases.append(case)
    return {"commit": TEST262_COMMIT, "tree": tree,
            "ci_list": "arkcompiler/ets_frontend/test262/CI_tests.txt",
            "ci_list_sha256": sha(ci_list),
            "harness": "arkcompiler/ets_frontend/es2panda/test/test262harness.js",
            "harness_sha256": sha(harness_262_path),
            "tests": len(names)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--openharmony", type=Path, default=REPO / "OpenHarmony-7.0-Release")
    p.add_argument("--toolchain-dir", type=Path, default=None,
                   help="prebuilt toolchain directory containing bin/, lib/, and optional licenses/third_party")
    p.add_argument("--update-lock", action="store_true", help="explicitly accept new upstream revisions and selected source hashes")
    args = p.parse_args()
    oh = args.openharmony.resolve()
    out = args.toolchain_dir.resolve() if args.toolchain_dir else (oh / "out/x64.release")
    frontend = oh / "arkcompiler/ets_frontend"
    test = frontend / "es2panda/test"
    cases = json.loads((REPO / "config/local-cases.json").read_text())
    revisions = {}
    for name in ["ets_frontend", "runtime_core", "ets_runtime"]:
        component = oh / "arkcompiler" / name
        revisions[name] = subprocess.check_output(["git", "-C", str(component), "rev-parse", "HEAD"], text=True).strip()
        if subprocess.check_output(["git", "-C", str(component), "diff", "HEAD", "--"], text=True):
            raise ValueError("upstream tracked source is dirty: " + name)
    files = {}
    source_locations = {}
    overrides = {e["path"]: e for e in json.loads((REPO / "config/upstream-cases.json").read_text())}
    # These are the direct source inputs in the three agreed compiler suites.
    # Expected-output files, harnesses and C++ tests are deliberately excluded.
    candidate_paths = []
    for suite in ["bytecode", "optimizer", "type_extractor"]:
        candidate_paths += sorted((test / suite).rglob("*.js"))
        candidate_paths += sorted((test / suite).rglob("*.ts"))
    candidate_paths = [p for p in candidate_paths if "-expected" not in p.stem]
    version_control = test / "version_control"
    version_specs = {}
    vc_rules = [
        ("API11", "11.0.2.0", ["--target-api-version=11"], ["syntax_feature", "bytecode_feature"]),
        ("API12beta1_and_beta2", "12.0.2.0", ["--target-api-version=12", "--target-api-sub-version=beta1"], ["syntax_feature", "bytecode_feature"]),
        ("API12beta3", "12.0.6.0", ["--target-api-version=12", "--target-api-sub-version=beta3"], ["syntax_feature", "bytecode_feature"]),
        ("API18", "13.0.1.0", ["--target-api-version=18"], ["bytecode_feature"]),
        ("API20", "13.0.1.0", ["--target-api-version=20", "--enable-annotations"], ["bytecode_feature"]),
        ("API24", "24.0.0.0", ["--target-api-version=24", "--enable-callable-name"], ["bytecode_feature"]),
    ]
    for directory, version, compile_args, suites in vc_rules:
        for suite in suites:
            root = version_control / directory / suite
            for source in sorted(root.rglob("*.js")) + sorted(root.rglob("*.ts")):
                if "-expected" in source.stem:
                    continue
                candidate_paths.append(source)
                version_specs[str(source)] = (version, compile_args, "module" if source.suffix == ".ts" or suite == "syntax_feature" else "script")
    runtime_test = oh / "arkcompiler/ets_runtime/test/executiontest/js"
    candidate_paths += sorted(runtime_test.glob("*.js"))
    for source in candidate_paths:
        vc = version_specs.get(str(source))
        try:
            relative = str(source.relative_to(test))
            component, suite_path = "ets_frontend", "es2panda/test/" + relative
        except ValueError:
            relative = "ets_runtime/test/executiontest/js/" + source.name
            component, suite_path = "ets_runtime", relative
        entry = overrides.get(relative, {})
        files[relative] = sha(source)
        source_locations[relative] = source
        tags = entry.get("tags", [relative.split("/", 1)[0], "upstream"])
        mode = entry.get("mode", "module" if relative.endswith((".js", ".ts")) and
                              any(line.lstrip().startswith(("import ", "export "))
                                  for line in source.read_text(errors="replace").splitlines()) else "script")
        if "commonjs" in relative:
            mode = "commonjs"
        case = {"id": "upstream/" + str(Path(relative).with_suffix("")),
                "source": "upstream/" + relative, "tags": tags,
                "origin": {"kind": "upstream", "component": component,
                           "revision": revisions[component], "path": suite_path,
                           "license": "Apache-2.0"},
                "mode": mode}
        if vc:
            case["versions"] = [vc[0]]
            case["compile_args"] = vc[1]
            case["mode"] = vc[2]
            case["tags"] = ["version-control", "isa", "source"]
        for key in ["mode", "expected_stdout", "runtime_reason", "versions", "profiles"]:
            if key in entry:
                case[key] = entry[key]
        if "expected_file" in entry:
            expected = test / entry["expected_file"]
            files[entry["expected_file"]] = sha(expected)
            case["expected_stdout"] = expected.read_text()
            case["origin"]["expected_path"] = "es2panda/test/" + entry["expected_file"]
        cases.append(case)

    def has_esm_syntax(txt):
        return any(
            line.lstrip().startswith(("import ", "export "))
            for line in txt.splitlines()
        )

    def infer_file_mode(path_obj, txt, bgn_txt=""):
        if ("is_commonjs = true" in bgn_txt or "commonjs" in str(path_obj).lower()) and not has_esm_syntax(txt):
            return "commonjs"
        if ("is_module = true" in bgn_txt or path_obj.suffix == ".ts" or has_esm_syntax(txt)):
            return "module"
        return "script"

    # P0.1: arkcompiler/ets_runtime/test/moduletest/
    # Two dirs (`async`, `inline_property`) trigger an upstream `ark_disasm`
    # `UNREACHABLE()` SIGABRT (-6) when generating `reference.pa`.
    mt_upstream_disasm_skip = {"async", "inline_property"}
    mt_runtime = json.loads((REPO / "config/moduletest-runtime.json").read_text())
    mt_root = oh / "arkcompiler/ets_runtime/test/moduletest"
    for d in sorted(p for p in mt_root.iterdir() if p.is_dir()):
        if d.name in mt_upstream_disasm_skip:
            continue
        srcs = sorted(
            p for p in d.rglob("*")
            if p.is_file() and p.suffix in (".js", ".ts") and not p.name.endswith(".d.ts")
        )
        if not srcs:
            continue
        bgn_path = d / "BUILD.gn"
        bgn_txt = bgn_path.read_text(errors="replace") if bgn_path.is_file() else ""
        for s in srcs:
            rel_s = "ets_runtime/test/moduletest/" + str(s.relative_to(mt_root))
            files[rel_s] = sha(s)
            source_locations[rel_s] = s
        prefer_exts = (".ts", ".js") if 'src_postfix = "ts"' in bgn_txt else (".js", ".ts")
        primary = next(
            (d / (d.name + ext) for ext in prefer_exts if (d / (d.name + ext)).is_file()),
            srcs[0],
        )
        rel_primary = "ets_runtime/test/moduletest/" + str(primary.relative_to(mt_root))
        ptxt = primary.read_text(errors="replace")
        extra_args = []
        if "--enable-annotations" in bgn_txt or "@" in ptxt:
            extra_args.append("--enable-annotations")
        if d.name == "callthisrangewithname":
            extra_args.append("--enable-callable-name")
        mt_case = {
            "id": "upstream/" + str(Path(rel_primary).with_suffix("")),
            "source": "upstream/" + rel_primary,
            "versions": ["24.0.0.0"],
            "origin": {
                "kind": "upstream",
                "component": "ets_runtime",
                "revision": revisions["ets_runtime"],
                "path": rel_primary,
                "license": "Apache-2.0",
            },
        }
        if extra_args:
            mt_case["compile_args"] = list(extra_args)
        distinct_recs = len({str(s.relative_to(d).with_suffix("")) for s in srcs}) == len(srcs)
        is_explicit_merge = (
            len(srcs) > 1
            and distinct_recs
            and ("is_merge_abc = true" in bgn_txt or (d / "merge.txt").is_file() or "module_list" in bgn_txt)
        )
        if is_explicit_merge:
            merge_entries = []
            need_anno = "--enable-annotations" in extra_args
            for s in srcs:
                rel_s = "ets_runtime/test/moduletest/" + str(s.relative_to(mt_root))
                stxt = s.read_text(errors="replace")
                if "@" in stxt:
                    need_anno = True
                fmode = infer_file_mode(s, stxt, bgn_txt)
                rec = str(s.relative_to(d).with_suffix("")).replace("\\", "/")
                merge_entries.append({
                    "source": "upstream/" + rel_s,
                    "record": rec,
                    "kind": "commonjs" if fmode == "commonjs" else "esm",
                    "pkg": d.name,
                })
            if need_anno and "--enable-annotations" not in extra_args:
                mt_case["compile_args"] = list(extra_args) + ["--enable-annotations"]
            mt_case["merge_entries"] = merge_entries
            mt_case["profiles"] = ["baseline"]
            mt_case["tags"] = ["moduletest", "merge-abc", "upstream"]
            mt_case["runtime_reason"] = "Multi-module moduletest bundle; structural/CFG/rewrite fixture."
        elif len(srcs) == 1 and d.name in mt_runtime:
            exp_file = d / "expect_output.txt"
            exp_rel = "ets_runtime/test/moduletest/" + d.name + "/expect_output.txt"
            files[exp_rel] = sha(exp_file)
            exp_txt = "".join(exp_file.read_text(errors="replace").splitlines(True)[13:])
            if mt_runtime[d.name].get("append_newline"):
                exp_txt += "\n"
            mt_case["mode"] = infer_file_mode(primary, ptxt, bgn_txt)
            mt_case["profiles"] = ["baseline", "debug-info", "optimized"]
            mt_case["tags"] = ["moduletest", "runtime", "upstream"]
            mt_case["expected_stdout"] = exp_txt
            mt_case["origin"]["expected_path"] = exp_rel
        else:
            mt_case["mode"] = infer_file_mode(primary, ptxt, bgn_txt)
            if mt_case["mode"] == "module" and "is_merge_abc = true" in bgn_txt:
                mt_case["compile_args"] = extra_args + ["--merge-abc"]
            mt_case["profiles"] = ["baseline"]
            mt_case["tags"] = ["moduletest", "upstream"]
            mt_case["runtime_reason"] = (
                "Upstream moduletest requiring host ArkTools/assert/ICU flags or intentional error; structural fixture."
            )
        cases.append(mt_case)

    # P0.2: arkcompiler/runtime_core/libabckit/tests/{ut,scenarios,clean_scenarios}/
    abckit_root = oh / "arkcompiler/runtime_core/libabckit/tests"
    abckit_skip = {"ut/isa/isa_dynamic/async/asyncuseconcurrent_dynamic.js"}
    for sub in ["ut", "scenarios", "clean_scenarios"]:
        sub_dir = abckit_root / sub
        for s in sorted(sub_dir.rglob("*")):
            if not s.is_file() or s.suffix not in (".js", ".ts") or s.name.endswith(".d.ts"):
                continue
            sub_rel = str(s.relative_to(abckit_root))
            if sub_rel in abckit_skip:
                continue
            rel_s = "runtime_core/libabckit/tests/" + sub_rel
            files[rel_s] = sha(s)
            source_locations[rel_s] = s
            stxt = s.read_text(errors="replace")
            fmode = infer_file_mode(s, stxt)
            cargs = []
            if fmode == "module":
                cargs.append("--merge-abc")
            if "@" in stxt:
                cargs.append("--enable-annotations")
            ab_case = {
                "id": "upstream/" + str(Path(rel_s).with_suffix("")),
                "source": "upstream/" + rel_s,
                "versions": ["24.0.0.0"],
                "profiles": ["baseline"],
                "mode": fmode,
                "tags": ["libabckit", sub, "upstream"],
                "origin": {
                    "kind": "upstream",
                    "component": "runtime_core",
                    "revision": revisions["runtime_core"],
                    "path": "libabckit/tests/" + sub_rel,
                    "license": "Apache-2.0",
                },
                "runtime_reason": "Upstream libabckit dynamic instrumentation fixture.",
            }
            if cargs:
                ab_case["compile_args"] = cargs
            cases.append(ab_case)

    dyn_scenarios = abckit_root / "clean_scenarios/c_api/dynamic"
    if dyn_scenarios.is_dir():
        for sc_dir in sorted(p for p in dyn_scenarios.iterdir() if p.is_dir()):
            mod_dir = sc_dir / "modules"
            if not mod_dir.is_dir():
                continue
            sc_srcs = sorted(
                p for p in sc_dir.rglob("*")
                if p.is_file() and p.suffix in (".js", ".ts") and not p.name.endswith(".d.ts")
            )
            if len(sc_srcs) < 2:
                continue
            entry_src = next(
                (p for p in sc_srcs if p.parent == sc_dir),
                sc_srcs[0],
            )
            rel_entry = "runtime_core/libabckit/tests/" + str(entry_src.relative_to(abckit_root))
            merge_entries = []
            need_anno = False
            for p in sc_srcs:
                rel_p = "runtime_core/libabckit/tests/" + str(p.relative_to(abckit_root))
                ptxt = p.read_text(errors="replace")
                if "@" in ptxt:
                    need_anno = True
                fmode = infer_file_mode(p, ptxt)
                rec = str(p.relative_to(sc_dir).with_suffix("")).replace("\\", "/")
                merge_entries.append({
                    "source": "upstream/" + rel_p,
                    "record": rec,
                    "kind": "commonjs" if fmode == "commonjs" else "esm",
                    "pkg": sc_dir.name,
                })
            sc_case = {
                "id": "upstream/runtime_core/libabckit/tests/clean_scenarios/c_api/dynamic/" + sc_dir.name + "/bundle",
                "source": "upstream/" + rel_entry,
                "merge_entries": merge_entries,
                "versions": ["24.0.0.0"],
                "profiles": ["baseline"],
                "tags": ["libabckit", "clean_scenarios", "merge-abc", "upstream"],
                "origin": {
                    "kind": "upstream",
                    "component": "runtime_core",
                    "revision": revisions["runtime_core"],
                    "path": "libabckit/tests/" + str(entry_src.relative_to(abckit_root)),
                    "license": "Apache-2.0",
                },
                "runtime_reason": "Multi-module libabckit clean_scenario bundle.",
            }
            if need_anno:
                sc_case["compile_args"] = ["--enable-annotations"]
            cases.append(sc_case)

    # P1.3: arkcompiler/runtime_core/disassembler/tests/ (.js/.ts + sourceLang bundle)
    dis_root = oh / "arkcompiler/runtime_core/disassembler/tests"
    for s in sorted(dis_root.rglob("*")):
        if not s.is_file() or s.suffix not in (".js", ".ts") or s.name.endswith(".d.ts"):
            continue
        sub_rel = str(s.relative_to(dis_root))
        rel_s = "runtime_core/disassembler/tests/" + sub_rel
        files[rel_s] = sha(s)
        source_locations[rel_s] = s
        stxt = s.read_text(errors="replace")
        cargs = []
        if sub_rel.startswith(("annotations/", "sourceLang/")):
            fmode = "module"
            cargs = ["--enable-annotations", "--merge-abc"]
        elif "etsImplements" in sub_rel:
            fmode = "module"
            cargs = ["--enable-ets-implements"]
        elif sub_rel.startswith(("module/", "ts/")) or has_esm_syntax(stxt):
            fmode = "module"
            cargs = ["--merge-abc"]
        else:
            fmode = "script"
        dis_case = {
            "id": "upstream/" + str(Path(rel_s).with_suffix("")),
            "source": "upstream/" + rel_s,
            "versions": ["24.0.0.0"],
            "profiles": ["baseline"],
            "mode": fmode,
            "tags": ["disassembler", "file", "upstream"],
            "origin": {
                "kind": "upstream",
                "component": "runtime_core",
                "revision": revisions["runtime_core"],
                "path": "disassembler/tests/" + sub_rel,
                "license": "Apache-2.0",
            },
            "runtime_reason": "Upstream disassembler metadata/annotation/module fixture.",
        }
        if cargs:
            dis_case["compile_args"] = cargs
        cases.append(dis_case)

    # P1.4: arkcompiler/ets_frontend/es2panda/test/compiler/{merge_hap,bytecodehar,sendable,annotations,interpreter}
    comp_root = test / "compiler"
    for sub in ["merge_hap", "bytecodehar", "sendable", "annotations", "interpreter"]:
        sub_dir = comp_root / sub
        for s in sorted(sub_dir.rglob("*")):
            if (not s.is_file() or s.suffix not in (".js", ".ts")
                    or s.name.endswith(".d.ts") or "-expected" in s.stem):
                continue
            rel_s = str(s.relative_to(test))
            files[rel_s] = sha(s)
            source_locations[rel_s] = s
            stxt = s.read_text(errors="replace")
            cargs = []
            if "@" in stxt or sub == "annotations":
                cargs.append("--enable-annotations")
            if "commonjs" in rel_s.lower() and not has_esm_syntax(stxt):
                fmode = "commonjs"
            elif sub == "sendable":
                fmode = "module"
            elif s.suffix == ".ts" or sub in ("merge_hap", "bytecodehar", "annotations") or has_esm_syntax(stxt):
                fmode = "module"
                if sub in ("merge_hap", "bytecodehar"):
                    cargs.append("--merge-abc")
            else:
                fmode = "script"
            comp_case = {
                "id": "upstream/" + str(Path(rel_s).with_suffix("")),
                "source": "upstream/" + rel_s,
                "versions": ["24.0.0.0"],
                "mode": fmode,
                "tags": ["compiler", sub, "upstream"],
                "origin": {
                    "kind": "upstream",
                    "component": "ets_frontend",
                    "revision": revisions["ets_frontend"],
                    "path": "es2panda/test/" + rel_s,
                    "license": "Apache-2.0",
                },
            }
            if cargs:
                comp_case["compile_args"] = cargs
            exp_file = s.with_name(s.stem + "-expected.txt")
            if sub in ("interpreter", "sendable") and exp_file.is_file():
                exp_rel = str(exp_file.relative_to(test))
                files[exp_rel] = sha(exp_file)
                comp_case["profiles"] = ["baseline", "debug-info", "optimized"]
                comp_case["expected_stdout"] = exp_file.read_text()
                comp_case["origin"]["expected_path"] = "es2panda/test/" + exp_rel
            else:
                comp_case["profiles"] = ["baseline"]
                comp_case["runtime_reason"] = "Upstream es2panda compiler structural fixture."
            cases.append(comp_case)

    # Collect all upstream .pa assembly & verifier-tests inputs for lock & staging.
    pandasm_sources = []
    for pa_category, pa_root in [
        ("checked", oh / "arkcompiler/runtime_core/tests/checked"),
        ("regression", oh / "arkcompiler/runtime_core/tests/regression"),
        ("disassembler", oh / "arkcompiler/runtime_core/disassembler/tests"),
        ("verifier-tests", oh / "arkcompiler/runtime_core/tests/verifier-tests"),
    ]:
        for pa_src in sorted(pa_root.rglob("*.pa")):
            pa_rel = str(pa_src.relative_to(oh / "arkcompiler"))
            pandasm_sources.append((pa_category, pa_rel, pa_src))
    pandasm_hashes = {pa_rel: sha(pa_src) for _, pa_rel, pa_src in pandasm_sources}

    checkout, test262_tree = verify_test262()
    ci_list = frontend / "test262/CI_tests.txt"
    if not ci_list.exists():
        raise ValueError("missing test262 CI list: " + str(ci_list))
    harness_262_path = frontend / "es2panda/test/test262harness.js"
    if not harness_262_path.is_file():
        raise ValueError("missing test262harness.js: " + str(harness_262_path))
    ci_names = read_ci_names(ci_list)
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case IDs")
    lock_path = REPO / "upstream.lock.json"
    previous = json.loads(lock_path.read_text()) if lock_path.exists() else {}
    lock = {"manifest_tag": previous.get("manifest_tag", MANIFEST_TAG_DEFAULT),
            "revisions": revisions, "selected_files_sha256": files,
            "pandasm_files_sha256": pandasm_hashes,
            "isa_sha256": sha(oh / "arkcompiler/runtime_core/isa/isa.yaml"),
            "test262": {"commit": TEST262_COMMIT, "tree": test262_tree,
                        "ci_list": "arkcompiler/ets_frontend/test262/CI_tests.txt",
                        "ci_list_sha256": sha(ci_list),
                        "harness": "arkcompiler/ets_frontend/es2panda/test/test262harness.js",
                        "harness_sha256": sha(harness_262_path),
                        "tests": len(ci_names)}}
    if args.update_lock:
        write(lock_path, lock)
    elif not lock_path.exists() or json.loads(lock_path.read_text()) != lock:
        raise ValueError("upstream lock mismatch/missing; inspect changes then use --update-lock")
    stage = REPO / ".stage"
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "bin").mkdir(parents=True)
    (stage / "lib").mkdir()
    binaries = {
        "bin/es2abc": "bin/es2abc" if args.toolchain_dir else "arkcompiler/ets_frontend/es2abc",
        "bin/ark_disasm": "bin/ark_disasm" if args.toolchain_dir else "arkcompiler/runtime_core/ark_disasm",
        "bin/ark_js_vm": "bin/ark_js_vm" if args.toolchain_dir else "arkcompiler/ets_runtime/ark_js_vm",
        "lib/libark_jsruntime.so": "lib/libark_jsruntime.so" if args.toolchain_dir else "arkcompiler/ets_runtime/libark_jsruntime.so"}
    artifact_info = {}
    for target, source in binaries.items():
        src = out / source
        if src.read_bytes()[:5] != b"\x7fELF\x02":
            raise ValueError("expected ELF64 artifact: " + str(src))
        shutil.copy2(src, stage / target)
        artifact_info[target] = {"sha256": sha(src), "bytes": src.stat().st_size,
                                 "ldd": subprocess.check_output(["ldd", str(src)], text=True)
                                 .replace(str(oh) + "/", "<build>/")}
    sources = stage / "sources"
    shutil.copytree(REPO / "cases", sources / "local")
    for rel, source in source_locations.items():
        dst = sources / "upstream" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dst)
    stage_test262(checkout, test262_tree, frontend, sources, cases)
    # The image is consumed as a non-root user; never propagate host umasks.
    for path in sorted(sources.rglob("*")):
        path.chmod(0o755 if path.is_dir() else 0o644)
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case IDs")
    pandasm = stage / "pandasm"
    pandasm.mkdir()
    pandasm_index = []
    for pa_category, rel, source in pandasm_sources:
        dst = pandasm / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dst)
        pandasm_index.append({"path": rel, "sha256": pandasm_hashes[rel],
                              "category": pa_category,
                              "origin": "runtime_core", "license": "Apache-2.0"})
    write(pandasm / "index.json", {"schema_version": 1, "files": pandasm_index})
    # Wild OHOS system-image haps: prebuilt packages staged verbatim —
    # they ARE the artifact (no compilation). Manifest sha256s are
    # re-checked at staging so a corrupt upload fails the build loudly.
    wild_src = REPO / "wild-haps"
    if wild_src.is_dir():
        wild = stage / "wild-haps"
        shutil.copytree(wild_src, wild)
        manifest = json.loads((wild / "manifest.json").read_text())
        for pkg in manifest["packages"]:
            f = wild / pkg["path"]
            if not f.is_file() or sha(f) != pkg["sha256"]:
                raise ValueError("wild-haps manifest mismatch: " + pkg["path"])
        for path in sorted(wild.rglob("*")):
            path.chmod(0o755 if path.is_dir() else 0o644)
        print(json.dumps({"wild_haps": len(manifest["packages"])}))
    for name in ["versions.json", "profiles.json"]:
        shutil.copy2(REPO / "config" / name, stage / name)
    # Keep notices with copied source and statically linked third-party code.
    licenses = stage / "licenses"
    licenses.mkdir()
    shutil.copy2(REPO / "LICENSE", licenses / "arkcompiler-test-LICENSE")
    shutil.copy2(checkout / "LICENSE", licenses / "test262-LICENSE")
    for component in [oh / "arkcompiler", oh / "third_party"]:
        if not component.is_dir():
            continue
        for f in sorted(component.rglob("*")):
            if f.is_file() and f.name.upper().startswith(("LICENSE", "LICENCE", "NOTICE", "COPYING", "COPYRIGHT")):
                dst = licenses / f.relative_to(oh)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst)
    if args.toolchain_dir and (out / "licenses/third_party").is_dir():
        tp_dst = licenses / "third_party"
        if not tp_dst.exists():
            shutil.copytree(out / "licenses/third_party", tp_dst)
    write(stage / "cases.json", cases)
    generator_hashes = {}
    for directory in ["app", "scripts", "config", "cases"]:
        for path in sorted((REPO / directory).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                generator_hashes[str(path.relative_to(REPO))] = sha(path)
    write(stage / "build-info.json", {"schema_version": 1, "upstream": lock,
          "build": "x64.release", "platform": "linux/amd64", "artifacts": artifact_info,
          "build_command": "python3 ark.py x64.release es2panda ark_disasm ark_js_vm -j8",
          "generator_revision": subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip() if (REPO / ".git/refs/heads/main").exists() else "initial-working-tree",
          "cases_sha256": sha(stage / "cases.json")})
    info = json.loads((stage / "build-info.json").read_text())
    info["generator_files_sha256"] = generator_hashes
    write(stage / "build-info.json", info)
    print(json.dumps({"stage": str(stage), "cases": len(cases), "artifacts": list(binaries)}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        sys.exit(str(e))
