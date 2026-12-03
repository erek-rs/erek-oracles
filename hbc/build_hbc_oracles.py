#!/usr/bin/env python3
"""Reproducible Meta Hermes (`v84`, `v89`, `v96`, `v98`, `v99`) toolchain & offline `.hbc` corpus builder.

Produces two deterministic `.tar.zst` Release archives for `erek-rs/erek-oracles`:
  1. `hermes-cli-linux-x64-v2.tar.zst` (`toolchain-hermes-v2`)
  2. `corpus-hbc-v2.tar.zst` (`corpus-hbc-v2`)

Invariants:
  - Zero recursion (all walks iterative; zero self/mutual `def` cycles; zero `eval`/`exec`).
  - Bit-exact deterministic `index.jsonl`, `summary.json`, and `--sort=name --mtime=@0` tarballs.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

HBC_MAGIC = 0x1F1903C103BC1FC6
VERSIONS = (
    ("v84", 84),
    ("v89", 89),
    ("v96", 96),
    ("v98", 98),
    ("v99", 99),
)
PROFILES = (
    ("baseline", ("-O0",)),
    ("debug-info", ("-O0", "-g")),
    ("optimized", ("-O",)),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def extract_hermes_error_tag(stderr: str) -> str:
    if not stderr:
        return ""
    first = stderr.splitlines()[0].strip()
    if first.startswith("Uncaught "):
        rest = first[len("Uncaught ") :]
        head = rest.split(":", 1)[0].strip()
        if head and head.isidentifier():
            return head
        return rest[:120]
    return first[:120]


def create_deterministic_tar_zst(src_dir: Path, out_archive: Path) -> str:
    out_archive.parent.mkdir(parents=True, exist_ok=True)
    if out_archive.exists():
        out_archive.unlink()
    entries = sorted(p.name for p in src_dir.iterdir())
    env = dict(os.environ)
    env["ZSTD_CLEVEL"] = "19"
    env["ZSTD_NBTHREADS"] = str(min(8, os.cpu_count() or 4))
    subprocess.run(
        [
            "tar",
            "--sort=name",
            "--mtime=UTC 2020-01-01",
            "--owner=0",
            "--group=0",
            "--numeric-owner",
            "--zstd",
            "-C",
            str(src_dir),
            "-cf",
            str(out_archive),
            *entries,
        ],
        env=env,
        check=True,
    )
    return sha256_file(out_archive)


def verify_hbc_header(raw: bytes, expected_ver: int) -> None:
    if len(raw) < 128:
        raise ValueError(f"truncated .hbc ({len(raw)} bytes)")
    magic = int.from_bytes(raw[:8], "little")
    ver = int.from_bytes(raw[8:12], "little")
    if magic != HBC_MAGIC:
        raise ValueError(f"bad HBC magic: {magic:#x}")
    if ver != expected_ver:
        raise ValueError(f"expected HBC v{expected_ver}, got v{ver}")


def package_toolchain(hermes_cli_dir: Path, license_path: Path, out_archive: Path) -> dict:
    stage_parent = Path(tempfile.mkdtemp(prefix="hermes-toolchain-stage-"))
    try:
        shutil.copyfile(license_path, stage_parent / "LICENSE")
        manifest_versions: dict[str, dict] = {}
        for ver_name, ver_num in VERSIONS:
            vdir = stage_parent / ver_name
            vdir.mkdir(parents=True, exist_ok=True)
            bin_hashes: dict[str, str] = {}
            for bin_name in ("hermesc", "hermes", "hbcdump"):
                src_bin = hermes_cli_dir / ver_name / bin_name
                if not src_bin.is_file():
                    raise FileNotFoundError(f"missing {src_bin}")
                dst_bin = vdir / bin_name
                shutil.copyfile(src_bin, dst_bin)
                dst_bin.chmod(0o755)
                bin_hashes[bin_name] = sha256_file(dst_bin)

            with tempfile.TemporaryDirectory(prefix=f"probe-{ver_name}-") as td:
                js_p = Path(td) / "probe.js"
                hbc_p = Path(td) / "probe.hbc"
                js_p.write_text("print(40 + 2);\n", encoding="utf-8")
                subprocess.run(
                    [str(vdir / "hermesc"), "-emit-binary", "-out", str(hbc_p), str(js_p)],
                    check=True,
                )
                verify_hbc_header(hbc_p.read_bytes(), ver_num)

            manifest_versions[ver_name] = {
                "bytecode_version": ver_num,
                "binaries": bin_hashes,
            }

        manifest = {
            "schema_version": 1,
            "license": "MIT",
            "upstream": "https://github.com/facebook/hermes",
            "versions": manifest_versions,
        }
        (stage_parent / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Keep local hermes_cli_dir clean and synchronized with the packaged contents.
        shutil.copyfile(stage_parent / "LICENSE", hermes_cli_dir / "LICENSE")
        shutil.copyfile(stage_parent / "manifest.json", hermes_cli_dir / "manifest.json")

        digest = create_deterministic_tar_zst(stage_parent, out_archive)
        return {
            "archive": str(out_archive),
            "sha256": digest,
            "size_bytes": out_archive.stat().st_size,
        }
    finally:
        shutil.rmtree(stage_parent, ignore_errors=True)


def write_deterministic_zip(out_zip: Path, files: list[tuple[str, bytes]]) -> str:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w") as zf:
        for arc_name, payload in sorted(files, key=lambda kv: kv[0]):
            zi = zipfile.ZipInfo(filename=arc_name, date_time=(2020, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, payload)
    return sha256_file(out_zip)


def build_metro_containers(hermesc_v96: Path, hermesc_v99: Path, out_dir: Path) -> list[dict]:
    metro_src = """\
var __modules = {};
function __d(factory, moduleId, dependencyMap, verboseName) {
  __modules[moduleId] = { factory: factory, deps: dependencyMap, name: verboseName, exports: {}, loaded: false };
}
function __r(moduleId) {
  var m = __modules[moduleId];
  if (!m.loaded) {
    m.loaded = true;
    var modObj = { exports: m.exports };
    m.factory(this, __r, null, null, modObj, modObj.exports, m.deps);
    m.exports = modObj.exports;
  }
  return m.exports;
}
__d(function(global, _$$_REQUIRE, _$$_IMPORT_DEFAULT, _$$_IMPORT_ALL, module, exports, _dependencyMap) {
  var util = _$$_REQUIRE(_dependencyMap[0]);
  print("metro:" + util.greet("rn"));
}, 0, [1], "index.js");
__d(function(global, _$$_REQUIRE, _$$_IMPORT_DEFAULT, _$$_IMPORT_ALL, module, exports, _dependencyMap) {
  exports.greet = function(tag) { return "hello-" + tag; };
}, 1, [], "lib/util.js");
__r(0);
"""
    with tempfile.TemporaryDirectory(prefix="metro-hbc-") as td:
        js_p = Path(td) / "bundle.js"
        hbc96_p = Path(td) / "bundle96.hbc"
        hbc99_p = Path(td) / "bundle99.hbc"
        js_p.write_text(metro_src, encoding="utf-8")
        subprocess.run(
            [str(hermesc_v96), "-emit-binary", "-O", "-w", "-out", str(hbc96_p), str(js_p)],
            check=True,
        )
        subprocess.run(
            [str(hermesc_v99), "-emit-binary", "-O", "-w", "-out", str(hbc99_p), str(js_p)],
            check=True,
        )
        bundle_bytes = hbc96_p.read_bytes()
        bundle_v99_bytes = hbc99_p.read_bytes()
        verify_hbc_header(bundle_bytes, 96)
        verify_hbc_header(bundle_v99_bytes, 99)

    cdir = out_dir / "containers"
    apk_path = cdir / "rn-metro-demo.apk"
    ipa_path = cdir / "rn-metro-demo.ipa"
    apk_v99_path = cdir / "rn-metro-v99.apk"

    apk_sha = write_deterministic_zip(
        apk_path,
        [
            ("AndroidManifest.xml", b"<manifest package=\"dev.erek.rndemo\"/>\n"),
            ("assets/index.android.bundle", bundle_bytes),
        ],
    )
    ipa_sha = write_deterministic_zip(
        ipa_path,
        [
            ("Payload/RnDemo.app/Info.plist", b"<?xml version=\"1.0\"?><plist version=\"1.0\"></plist>\n"),
            ("Payload/RnDemo.app/main.jsbundle", bundle_bytes),
        ],
    )
    apk_v99_sha = write_deterministic_zip(
        apk_v99_path,
        [
            ("AndroidManifest.xml", b"<manifest package=\"dev.erek.rndemov99\"/>\n"),
            ("assets/index.android.bundle", bundle_v99_bytes),
        ],
    )
    records = [
        {
            "container": "containers/rn-metro-demo.apk",
            "kind": "AndroidApk",
            "entry": "assets/index.android.bundle",
            "bytecode_version": 96,
            "expected_stdout": "metro:hello-rn\n",
            "sha256": apk_sha,
            "file_size": apk_path.stat().st_size,
        },
        {
            "container": "containers/rn-metro-demo.ipa",
            "kind": "IosIpa",
            "entry": "Payload/RnDemo.app/main.jsbundle",
            "bytecode_version": 96,
            "expected_stdout": "metro:hello-rn\n",
            "sha256": ipa_sha,
            "file_size": ipa_path.stat().st_size,
        },
        {
            "container": "containers/rn-metro-v99.apk",
            "kind": "AndroidApk",
            "entry": "assets/index.android.bundle",
            "bytecode_version": 99,
            "expected_stdout": "metro:hello-rn\n",
            "sha256": apk_v99_sha,
            "file_size": apk_v99_path.stat().st_size,
        },
    ]
    (cdir / "manifest.json").write_text(
        json.dumps({"schema_version": 1, "containers": records}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return records


def load_unique_js_sources(abc_corpus_dir: Path) -> list[dict]:
    idx_path = abc_corpus_dir / "index.jsonl"
    by_source: dict[str, dict] = {}
    with idx_path.open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            src = row["source"]
            if not src.endswith(".js") or src in by_source:
                continue
            by_source[src] = {
                "source": src,
                "case": row["case"],
                "origin": row["origin"],
                "abc_runtime_status": row["runtime"]["status"],
                "source_sha256": row["source_sha256"],
            }
    return [by_source[k] for k in sorted(by_source)]


def build_corpus(
    abc_corpus_dir: Path,
    hermes_cli_dir: Path,
    out_dir: Path,
    out_archive: Path,
    jobs: int,
) -> dict:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Copy license notices so corpus-hbc-v1.tar.zst is self-contained.
    lic_dir = out_dir / "licenses"
    lic_dir.mkdir(parents=True, exist_ok=True)
    for lic_name in ("arkcompiler-test-LICENSE", "test262-LICENSE"):
        src_lic = abc_corpus_dir / "licenses" / lic_name
        if src_lic.is_file():
            shutil.copyfile(src_lic, lic_dir / lic_name)
    hermes_lic = hermes_cli_dir / "LICENSE"
    if hermes_lic.is_file():
        shutil.copyfile(hermes_lic, lic_dir / "hermes-MIT-LICENSE")

    sources = load_unique_js_sources(abc_corpus_dir)

    # Build deterministic job matrix:
    # 1. All project + upstream .js cases across v84/v89/v96/v98/v99 x {baseline, debug-info, optimized}.
    # 2. All test262 .js cases on v96/baseline and v99/baseline, plus stratified 1-in-10 slice across v84/v89/v98.
    tasks: list[tuple[dict, str, int, str, tuple[str, ...]]] = []
    t262_idx = 0
    for item in sources:
        kind = item["origin"]["kind"]
        if kind == "test262":
            tasks.append((item, "v96", 96, "baseline", ("-O0",)))
            tasks.append((item, "v99", 99, "baseline", ("-O0",)))
            if t262_idx % 10 == 0:
                tasks.append((item, "v84", 84, "baseline", ("-O0",)))
                tasks.append((item, "v89", 89, "baseline", ("-O0",)))
                tasks.append((item, "v98", 98, "baseline", ("-O0",)))
            t262_idx += 1
        else:
            for ver_name, ver_num in VERSIONS:
                for prof_name, prof_flags in PROFILES:
                    tasks.append((item, ver_name, ver_num, prof_name, prof_flags))

    # First compute ground-truth v96 runtime behavior per runnable source once so v84 rows
    # (whose 2022 `hermes` binary faults inside glibc >= 2.38 `~HadesGC` teardown after stdout)
    # share clean, deterministic Hermes VM ground truth.
    runnable_sources = [
        it for it in sources if it["abc_runtime_status"] in ("passed", "recorded")
    ]
    hc96 = hermes_cli_dir / "v96" / "hermesc"
    hm96 = hermes_cli_dir / "v96" / "hermes"
    hc99 = hermes_cli_dir / "v99" / "hermesc"

    def eval_v96_ground_truth(item: dict) -> tuple[str, dict | None]:
        src_path = abc_corpus_dir / item["source"]
        with tempfile.NamedTemporaryFile(suffix=".hbc") as tmp:
            rc = subprocess.run(
                [str(hc96), "-emit-binary", "-O0", "-w", "-out", tmp.name, str(src_path)],
                capture_output=True,
                text=True,
            )
            if rc.returncode != 0:
                return (item["source"], None)
            try:
                rv = subprocess.run(
                    [str(hm96), "-b", tmp.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                return (
                    item["source"],
                    {
                        "vm": "v96",
                        "status": "recorded",
                        "exit_code": rv.returncode,
                        "stdout": rv.stdout,
                        "stderr_error_name": extract_hermes_error_tag(rv.stderr),
                        "timeout": False,
                    },
                )
            except subprocess.TimeoutExpired:
                return (
                    item["source"],
                    {
                        "vm": "v96",
                        "status": "recorded",
                        "exit_code": -1,
                        "stdout": "",
                        "stderr_error_name": "TIMEOUT",
                        "timeout": True,
                    },
                )

    v96_truth: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        for src_key, truth in ex.map(eval_v96_ground_truth, runnable_sources):
            if truth is not None:
                v96_truth[src_key] = truth

    def build_one(task: tuple[dict, str, int, str, tuple[str, ...]]) -> tuple[str, dict | None, str | None]:
        item, ver_name, ver_num, prof_name, prof_flags = task
        src_path = abc_corpus_dir / item["source"]
        rel_hbc = f"{ver_name}/{item['case']}/{prof_name}/input.hbc"
        dst_hbc = out_dir / rel_hbc
        dst_hbc.parent.mkdir(parents=True, exist_ok=True)
        hc = hermes_cli_dir / ver_name / "hermesc"

        rc = subprocess.run(
            [str(hc), "-emit-binary", *prof_flags, "-w", "-out", str(dst_hbc), str(src_path)],
            capture_output=True,
            text=True,
        )
        if rc.returncode != 0:
            if dst_hbc.exists():
                dst_hbc.unlink()
            return (item["origin"]["kind"], None, f"{ver_name}:{item['case']}")

        raw = dst_hbc.read_bytes()
        verify_hbc_header(raw, ver_num)
        hbc_sha = sha256_bytes(raw)

        if item["abc_runtime_status"] not in ("passed", "recorded"):
            runtime = {
                "vm": "none",
                "status": "not-applicable",
                "exit_code": 0,
                "stdout": "",
                "stderr_error_name": "",
                "timeout": False,
            }
        elif ver_name == "v84":
            runtime = dict(
                v96_truth.get(
                    item["source"],
                    {
                        "vm": "none",
                        "status": "not-applicable",
                        "exit_code": 0,
                        "stdout": "",
                        "stderr_error_name": "",
                        "timeout": False,
                    },
                )
            )
        elif ver_name == "v96" and prof_name == "baseline" and item["source"] in v96_truth:
            runtime = dict(v96_truth[item["source"]])
        else:
            hm = hermes_cli_dir / ver_name / "hermes"
            try:
                rv = subprocess.run(
                    [str(hm), "-b", str(dst_hbc)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                runtime = {
                    "vm": ver_name,
                    "status": "recorded",
                    "exit_code": rv.returncode,
                    "stdout": rv.stdout,
                    "stderr_error_name": extract_hermes_error_tag(rv.stderr),
                    "timeout": False,
                }
            except subprocess.TimeoutExpired:
                runtime = {
                    "vm": ver_name,
                    "status": "recorded",
                    "exit_code": -1,
                    "stdout": "",
                    "stderr_error_name": "TIMEOUT",
                    "timeout": True,
                }

        row = {
            "schema_version": 1,
            "hbc": rel_hbc,
            "case": item["case"],
            "version": ver_name,
            "bytecode_version": ver_num,
            "profile": prof_name,
            "origin": item["origin"],
            "source": item["source"],
            "source_sha256": item["source_sha256"],
            "file_size": len(raw),
            "sha256": hbc_sha,
            "runtime": runtime,
        }
        return (item["origin"]["kind"], row, None)

    rows: list[dict] = []
    skipped_hermesc_cant: dict[str, int] = {"project": 0, "upstream": 0, "test262": 0}
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        for kind, row, skipped in ex.map(build_one, tasks):
            if row is not None:
                rows.append(row)
            elif skipped is not None:
                skipped_hermesc_cant[kind] = skipped_hermesc_cant.get(kind, 0) + 1

    # Remove any empty directories left by hermesc rejections iteratively.
    all_dirs: list[Path] = []
    stack: list[Path] = [out_dir]
    while stack:
        cur = stack.pop()
        for child in cur.iterdir():
            if child.is_dir():
                all_dirs.append(child)
                stack.append(child)
    for d in sorted(all_dirs, key=lambda p: len(p.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()

    rows.sort(key=lambda r: r["hbc"])
    containers = build_metro_containers(hc96, hc99, out_dir)

    with (out_dir / "index.jsonl").open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    by_version: dict[str, int] = {}
    by_origin: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for row in rows:
        by_version[row["version"]] = by_version.get(row["version"], 0) + 1
        k = row["origin"]["kind"]
        by_origin[k] = by_origin.get(k, 0) + 1
        st = row["runtime"]["status"]
        by_status[st] = by_status.get(st, 0) + 1

    summary = {
        "schema_version": 1,
        "total_hbc_fixtures": len(rows),
        "total_containers": len(containers),
        "by_version": dict(sorted(by_version.items())),
        "by_origin": dict(sorted(by_origin.items())),
        "by_runtime_status": dict(sorted(by_status.items())),
        "skipped_hermesc_syntax_unsupported": dict(sorted(skipped_hermesc_cant.items())),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    digest = create_deterministic_tar_zst(out_dir, out_archive)
    return {
        "archive": str(out_archive),
        "sha256": digest,
        "size_bytes": out_archive.stat().st_size,
        "summary": summary,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build EREK Hermes toolchain & HBC corpus archives.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_tc = sub.add_parser("package-toolchain")
    p_tc.add_argument("--hermes-cli-dir", type=Path, required=True)
    p_tc.add_argument("--license", type=Path, required=True)
    p_tc.add_argument("--out", type=Path, required=True)

    p_cp = sub.add_parser("build-corpus")
    p_cp.add_argument("--abc-corpus-dir", type=Path, required=True)
    p_cp.add_argument("--hermes-cli-dir", type=Path, required=True)
    p_cp.add_argument("--out-dir", type=Path, required=True)
    p_cp.add_argument("--archive", type=Path, required=True)
    p_cp.add_argument("--jobs", type=int, default=8)

    args = parser.parse_args()
    if args.cmd == "package-toolchain":
        info = package_toolchain(args.hermes_cli_dir, args.license, args.out)
        print(json.dumps(info, indent=2, sort_keys=True))
    elif args.cmd == "build-corpus":
        info = build_corpus(
            args.abc_corpus_dir,
            args.hermes_cli_dir,
            args.out_dir,
            args.archive,
            args.jobs,
        )
        print(json.dumps(info, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
