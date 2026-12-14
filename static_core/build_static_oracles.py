#!/usr/bin/env python3
"""Reproducible OpenHarmony ArkTS 1.2 (`static_core` 0.1.0.7 + `ets2panda`) toolchain & corpus builder.

Produces deterministic `.tar.zst` Release archives for `erek-rs/erek-oracles` (`#69`, `#142`):
  1. `static-core-cli-linux-x64-v1.tar.zst` (`toolchain-static-v1`)
  2. `corpus-static-v2.tar.zst` (`corpus-static-v2`, preserving `corpus-static-v1`)

Invariants:
  - Zero recursion (all directory/graph walks use explicit iterative queues/stacks; zero self/mutual `def` cycles).
  - Bit-exact deterministic `index.jsonl`, `summary.json`, ZIPs, and `--sort=name` `.tar.zst` archives.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

PANDA_MAGIC = b"PANDA\x00\x00\x00"
EXPECTED_STATIC_VERSION = (0, 1, 0, 7)

SYSTEM_LIB_EXCLUDES = {
    "linux-vdso.so.1",
    "ld-linux-x86-64.so.2",
    "libc.so.6",
    "libm.so.6",
    "libpthread.so.0",
    "libdl.so.2",
    "librt.so.1",
    "libresolv.so.2",
    "libgcc_s.so.1",
    "libstdc++.so.6",
}

CURATED_CASES: tuple[tuple[str, str, bool], ...] = (
    (
        "c01_scalars_and_casts",
        """\
function computeMix(a: int, b: long, c: byte): long {
  let wideA: long = a.toLong();
  let shifted: int = (a << 2) ^ c.toInt();
  let mask: int = shifted & 0xff;
  return wideA + b + mask.toLong();
}

function main(): void {
  let b7: byte = 7;
  let r1: long = computeMix(15, 1000, b7);
  let f: double = r1.toDouble() / 2.0;
  console.log("mix=" + r1 + ",half=" + f);
}
""",
        True,
    ),
    (
        "c02_float_nan_cmp",
        """\
function classifyPair(a: double, b: double): string {
  let lt: boolean = a < b;
  let ge: boolean = a >= b;
  let tag: string = "";
  if (a < b) {
    tag = "lt";
  } else if (a > b) {
    tag = "gt";
  } else if (a == b) {
    tag = "eq";
  } else {
    tag = "nan";
  }
  return tag + ":" + lt + ":" + ge;
}

function main(): void {
  let nanVal: double = Double.NaN;
  console.log(classifyPair(1.5, 2.5));
  console.log(classifyPair(3.0, 3.0));
  console.log(classifyPair(nanVal, 1.0));
  console.log(classifyPair(1.0, nanVal));
}
""",
        True,
    ),
    (
        "c03_class_inheritance_cha",
        """\
interface Measurable {
  measure(scale: int): int;
}

abstract class BaseShape implements Measurable {
  protected bias: int;
  constructor(bias: int) {
    this.bias = bias;
  }
  abstract area(): int;
  measure(scale: int): int {
    return this.area() * scale + this.bias;
  }
}

final class RectShape extends BaseShape {
  private w: int;
  private h: int;
  constructor(w: int, h: int, bias: int) {
    super(bias);
    this.w = w;
    this.h = h;
  }
  override area(): int {
    return this.w * this.h;
  }
}

class SquareShape extends BaseShape {
  private side: int;
  constructor(side: int) {
    super(1);
    this.side = side;
  }
  override area(): int {
    return this.side * this.side;
  }
}

function evalShape(m: Measurable, s: int): int {
  if (m instanceof RectShape) {
    let r: RectShape = m as RectShape;
    return r.measure(s) + 10;
  }
  return m.measure(s);
}

function main(): void {
  let a: Measurable = new RectShape(3, 4, 2);
  let b: Measurable = new SquareShape(5);
  console.log("rect=" + evalShape(a, 2) + ",sq=" + evalShape(b, 3));
}
""",
        True,
    ),
    (
        "c04_closures_and_currying",
        """\
function makeAdder(seed: int): (x: int) => (y: int) => int {
  return (x: int): ((y: int) => int) => {
    return (y: int): int => seed + x + y;
  };
}

function runNonCapturingOuter(): int {
  let outer: () => int = (): int => {
    const factor: int = 7;
    let inner: (v: int) => int = (v: int): int => v * factor;
    return inner(6);
  };
  return outer();
}

function main(): void {
  let f = makeAdder(100);
  let g = f(20);
  console.log("curry=" + g(3) + ",nested=" + runNonCapturingOuter());
}
""",
        True,
    ),
    (
        "c05_typed_try_catch_finally",
        """\
class DomainError extends Error {
  errCode: int;
  constructor(msg: string, errCode: int) {
    super(msg);
    this.errCode = errCode;
  }
}

function riskyOp(mode: int): int {
  let acc: int = 0;
  try {
    if (mode == 1) {
      throw new DomainError("domain", 41);
    }
    if (mode == 2) {
      throw new Error("generic");
    }
    acc = 10;
  } catch (e) {
    if (e instanceof DomainError) {
      acc = (e as DomainError).errCode;
    } else {
      acc = 99;
    }
  } finally {
    acc = acc + 1;
  }
  return acc;
}

function main(): void {
  console.log(riskyOp(0) + "," + riskyOp(1) + "," + riskyOp(2));
}
""",
        True,
    ),
    (
        "c06_typed_arrays_and_loops",
        """\
function sumFiltered(nums: int[]): int {
  let total: int = 0;
  for (let i: int = 0; i < nums.length; i++) {
    let v: int = nums[i];
    if (v < 0) {
      continue;
    }
    if (v > 100) {
      break;
    }
    total = total + v;
  }
  return total;
}

function main(): void {
  let data: int[] = [4, -2, 8, 15, 200, 9];
  let labels: string[] = ["alpha", "beta"];
  console.log(labels[0] + ":" + labels[1] + ":" + sumFiltered(data));
}
""",
        True,
    ),
    (
        "c07_accessors_and_statics",
        """\
class CounterBox {
  static initialBase: int = 10;
  private _value: int;

  constructor(start: int) {
    this._value = CounterBox.initialBase + start;
  }

  get value(): int {
    return this._value;
  }

  set value(next: int) {
    this._value = next >= 0 ? next : 0;
  }
}

function main(): void {
  let c: CounterBox = new CounterBox(5);
  let first: int = c.value;
  c.value = first + 7;
  console.log("first=" + first + ",second=" + c.value);
}
""",
        True,
    ),
    (
        "c08_generics_and_interfaces",
        """\
class Holder<T> {
  private item: T;
  constructor(item: T) {
    this.item = item;
  }
  get(): T {
    return this.item;
  }
}

function main(): void {
  let hs: Holder<string> = new Holder<string>("arkts12");
  let hi: Holder<int> = new Holder<int>(77);
  console.log(hs.get() + ":" + hi.get());
}
""",
        True,
    ),
    (
        "c09_async_await_promise",
        """\
async function stepAsync(x: int): Promise<int> {
  return x * 3 + 1;
}

async function pipelineAsync(seed: int): Promise<string> {
  let v: int = await stepAsync(seed);
  return "async=" + v;
}

function main(): void {
  let p: Promise<string> = pipelineAsync(13);
  p.then((msg: string): void => {
    console.log(msg);
  });
}
""",
        True,
    ),
    (
        "c10_string_builder_and_stdlib",
        """\
function buildTag(parts: string[]): string {
  let sb: StringBuilder = new StringBuilder();
  for (let i: int = 0; i < parts.length; i++) {
    if (i > 0) {
      sb.append("-");
    }
    sb.append(parts[i].trim().toUpperCase());
  }
  return sb.toString();
}

function main(): void {
  let words: string[] = [" erek ", "static", "core "];
  console.log(buildTag(words));
}
""",
        True,
    ),
    (
        "c11_nullable_and_switch",
        """\
function describeOpt(label: string | null, code: int): string {
  let prefix: string = label ?? "none";
  let suffix: string = "other";
  switch (code) {
    case 1:
      suffix = "one";
      break;
    case 2:
      suffix = "two";
      break;
    default:
      suffix = "many";
      break;
  }
  return prefix + ":" + suffix;
}

function main(): void {
  console.log(describeOpt(null, 1) + "|" + describeOpt("ok", 2) + "|" + describeOpt("hi", 9));
}
""",
        True,
    ),
    (
        "c12_ani_native_declarations",
        """\
export class NativeCryptoBridge {
  static native digestHex(payload: string): string;
  native sealToken(token: string, epoch: int): string;

  formatHeader(user: string): string {
    return "hdr:" + user;
  }
}
""",
        False,
    ),
    (
        "c13_enums_and_ordinals",
        """\
enum Priority {
  Low = 1,
  Medium = 5,
  High = 10
}

function scorePriority(p: Priority): string {
  let v: int = p.valueOf();
  let label: string = "low";
  if (p == Priority.High) {
    label = "high";
  } else if (p == Priority.Medium) {
    label = "med";
  }
  return label + "=" + v;
}

function main(): void {
  console.log(scorePriority(Priority.Low) + "," + scorePriority(Priority.Medium) + "," + scorePriority(Priority.High));
}
""",
        True,
    ),
    (
        "c14_generic_pair_and_box",
        """\
class Pair<K, V> {
  readonly key: K;
  readonly val: V;
  constructor(key: K, val: V) {
    this.key = key;
    this.val = val;
  }
}

function swapPair<A, B>(p: Pair<A, B>): Pair<B, A> {
  return new Pair<B, A>(p.val, p.key);
}

function formatPair(p: Pair<string, int>): string {
  let s: Pair<int, string> = swapPair<string, int>(p);
  return p.key + ":" + p.val + "->" + s.key + ":" + s.val;
}

function main(): void {
  let p: Pair<string, int> = new Pair<string, int>("port", 8080);
  console.log(formatPair(p));
}
""",
        True,
    ),
    (
        "c15_multi_interface_dispatch",
        """\
interface Identifiable {
  idTag(): string;
}

interface Weighted {
  weight(): int;
}

class PipelineStage implements Identifiable, Weighted {
  private name: string;
  private cost: int;
  constructor(name: string, cost: int) {
    this.name = name;
    this.cost = cost;
  }
  idTag(): string {
    return "stage:" + this.name;
  }
  weight(): int {
    return this.cost * 2;
  }
}

function summarize(i: Identifiable, w: Weighted): string {
  return i.idTag() + "#" + w.weight();
}

function main(): void {
  let st: PipelineStage = new PipelineStage("lift", 21);
  console.log(summarize(st, st));
}
""",
        True,
    ),
    (
        "c16_nested_try_rethrow_finally",
        """\
class ParseFault extends Error {
  offset: int;
  constructor(msg: string, offset: int) {
    super(msg);
    this.offset = offset;
  }
}

function decodeStep(x: int): string {
  let log: string = "begin";
  try {
    try {
      if (x < 0) {
        throw new ParseFault("neg", -x);
      }
      if (x == 0) {
        throw new Error("zero");
      }
      log = log + ":ok" + x;
    } catch (inner) {
      if (inner instanceof ParseFault) {
        log = log + ":pf" + (inner as ParseFault).offset;
      } else {
        log = log + ":rethrow";
        throw inner;
      }
    } finally {
      log = log + ":inFin";
    }
  } catch (outer) {
    log = log + ":outCatch";
  } finally {
    log = log + ":outFin";
  }
  return log;
}

function main(): void {
  console.log(decodeStep(5) + "|" + decodeStep(-3) + "|" + decodeStep(0));
}
""",
        True,
    ),
    (
        "c17_labeled_nested_loops",
        """\
function scanGrid(rows: int, cols: int, stopAt: int): int {
  let acc: int = 0;
  outer: for (let r: int = 0; r < rows; r++) {
    for (let c: int = 0; c < cols; c++) {
      let cell: int = r * 10 + c;
      if (c == 1) {
        continue;
      }
      if (cell == stopAt) {
        break outer;
      }
      acc = acc + cell;
    }
  }
  return acc;
}

function main(): void {
  console.log("grid=" + scanGrid(4, 4, 22));
}
""",
        True,
    ),
    (
        "c18_static_init_block",
        """\
class CrcSmallTable {
  static table: FixedArray<int> = [0, 0, 0, 0];
  static seed: int = 7;
  static {
    for (let i: int = 0; i < 4; i++) {
      CrcSmallTable.table[i] = (i + 1) * CrcSmallTable.seed;
    }
  }

  static lookup(idx: int): int {
    return CrcSmallTable.table[idx & 3];
  }
}

function main(): void {
  console.log(CrcSmallTable.lookup(0) + "," + CrcSmallTable.lookup(2) + "," + CrcSmallTable.lookup(3));
}
""",
        True,
    ),
    (
        "c19_mutable_closure_capture",
        """\
function makeAccumulator(initial: int): (delta: int) => int {
  let current: int = initial;
  return (delta: int): int => {
    current = current + delta;
    return current;
  };
}

function main(): void {
  let acc = makeAccumulator(10);
  let a1: int = acc(5);
  let a2: int = acc(-3);
  let a3: int = acc(20);
  console.log(a1 + "," + a2 + "," + a3);
}
""",
        True,
    ),
    (
        "c20_string_switch_dispatch",
        """\
function routeOp(op: string, a: int, b: int): int {
  let out: int = 0;
  switch (op) {
    case "add":
      out = a + b;
      break;
    case "sub":
      out = a - b;
      break;
    case "mul":
      out = a * b;
      break;
    default:
      out = -1;
      break;
  }
  return out;
}

function main(): void {
  console.log(routeOp("add", 8, 5) + ":" + routeOp("mul", 6, 7) + ":" + routeOp("nop", 1, 2));
}
""",
        True,
    ),
    (
        "c21_multidim_matrix_trace",
        """\
function buildAndTrace(): int {
  let mat: int[][] = [
    [11, 12, 13],
    [21, 22, 23],
    [31, 32, 33]
  ];
  let diag: int = 0;
  for (let k: int = 0; k < mat.length; k++) {
    diag = diag + mat[k][k];
  }
  return diag + mat[0][2];
}

function main(): void {
  console.log("trace=" + buildAndTrace());
}
""",
        True,
    ),
    (
        "c22_long_bitwise_and_shifts",
        """\
function mixBits64(x: long, y: long): long {
  let rot: long = ((x << 5) | (x >>> 11)) & 0xffffffff;
  let xored: long = (rot ^ y) & 0x7fffffff;
  let signedShift: long = xored >> 2;
  return signedShift + (x & 0xff);
}

function main(): void {
  let r1: long = mixBits64(0x12345, 0x6789);
  let r2: long = mixBits64(0xf00d, 0x0ace);
  console.log("b64=" + r1 + ":" + r2);
}
""",
        True,
    ),
    (
        "c23_default_and_rest_params",
        """\
function foldValues(scale: int = 2, bias: int = 1, ...nums: int[]): int {
  let sum: int = bias;
  for (let i: int = 0; i < nums.length; i++) {
    sum = sum + nums[i] * scale;
  }
  return sum;
}

function main(): void {
  console.log(foldValues() + "," + foldValues(3) + "," + foldValues(2, 10, 4, 5, 6));
}
""",
        True,
    ),
    (
        "c24_async_loop_accumulation",
        """\
async function fetchUnit(idx: int): Promise<int> {
  return (idx + 1) * 10;
}

async function sumAsyncUnits(limit: int): Promise<string> {
  let total: int = 0;
  for (let i: int = 0; i < limit; i++) {
    let part: int = await fetchUnit(i);
    total = total + part;
  }
  return "sum=" + total;
}

function main(): void {
  let p: Promise<string> = sumAsyncUnits(4);
  p.then((res: string): void => {
    console.log(res);
  });
}
""",
        True,
    ),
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


def verify_static_abc_header(raw: bytes) -> tuple[int, int, int, int]:
    if len(raw) < 72:
        raise ValueError(f"truncated static .abc ({len(raw)} bytes < 72)")
    if raw[:8] != PANDA_MAGIC:
        raise ValueError(f"bad PANDA magic: {raw[:8]!r}")
    ver = (raw[12], raw[13], raw[14], raw[15])
    if ver != EXPECTED_STATIC_VERSION:
        raise ValueError(f"expected static .abc version {EXPECTED_STATIC_VERSION}, got {ver}")
    return ver


def iter_files_sorted(root: Path) -> list[Path]:
    """Iterative directory traversal returning sorted files under `root` (zero recursion)."""
    if not root.exists():
        return []
    out: list[Path] = []
    stack: list[Path] = [root]
    while stack:
        cur = stack.pop()
        for entry in sorted(cur.iterdir(), key=lambda p: p.name, reverse=True):
            if entry.is_symlink():
                if entry.is_file():
                    out.append(entry)
            elif entry.is_dir():
                stack.append(entry)
            elif entry.is_file():
                out.append(entry)
    out.sort()
    return out


def copy_tree_iterative(src_root: Path, dst_root: Path) -> None:
    """Copy a directory tree iteratively without `shutil.copytree` recursion."""
    if not src_root.is_dir():
        return
    dst_root.mkdir(parents=True, exist_ok=True)
    for src_file in iter_files_sorted(src_root):
        rel = src_file.relative_to(src_root)
        dst_file = dst_root / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_file, dst_file)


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


def write_deterministic_zip(out_zip: Path, files: list[tuple[str, bytes]]) -> str:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w") as zf:
        for arc_name, payload in sorted(files, key=lambda kv: kv[0]):
            zi = zipfile.ZipInfo(filename=arc_name, date_time=(2020, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, payload)
    return sha256_file(out_zip)


def collect_needed_shared_libs(elf_paths: list[Path], search_lib_dir: Path) -> list[Path]:
    """Iteratively harvest non-glibc shared libraries needed by `elf_paths` via `ldd`."""
    discovered: dict[str, Path] = {}
    queue: list[Path] = list(elf_paths)
    visited: set[Path] = set()
    while queue:
        target = queue.pop()
        real_t = target.resolve()
        if real_t in visited or not real_t.is_file():
            continue
        visited.add(real_t)
        proc = subprocess.run(
            ["ldd", str(real_t)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            line = line.strip()
            if "=>" not in line:
                continue
            left, right = line.split("=>", 1)
            soname = left.strip()
            if soname in SYSTEM_LIB_EXCLUDES:
                continue
            resolved_part = right.strip().split(" (", 1)[0].strip()
            if not resolved_part or resolved_part == "not found":
                cand = search_lib_dir / soname
                if cand.is_file():
                    discovered[soname] = cand.resolve()
                    queue.append(cand)
                continue
            cand_p = Path(resolved_part)
            if cand_p.is_file():
                discovered[soname] = cand_p.resolve()
                queue.append(cand_p)
    return [discovered[k] for k in sorted(discovered)]


def build_relocatable_arktsconfig() -> dict:
    sdk_prefix = "./plugins/ets/sdk"
    stdlib_abc = "./plugins/ets/etsstdlib.abc"
    ohos_apis = (
        "@ohos.buffer",
        "@ohos.util.ArrayList",
        "@ohos.util.Deque",
        "@ohos.util.HashMap",
        "@ohos.util.HashSet",
        "@ohos.util.LightWeightMap",
        "@ohos.util.LightWeightSet",
        "@ohos.util.LinkedList",
        "@ohos.util.List",
        "@ohos.util.PlainArray",
        "@ohos.util.Queue",
        "@ohos.util.Stack",
        "@ohos.util.stream",
        "@ohos.util",
        "@ohos.util.TreeMap",
        "@ohos.util.TreeSet",
        "@ohos.uri",
        "@ohos.url",
        "@ohos.xml",
        "@ohos.base",
    )
    paths: dict[str, list[str]] = {
        api: [f"{sdk_prefix}/api/{api}.ets"] for api in ohos_apis
    }
    paths["@arkts.math.Decimal"] = [f"{sdk_prefix}/arkts/@arkts.math.Decimal.ets"]
    paths["@arkts.collections"] = [f"{sdk_prefix}/arkts/@arkts.collections.ets"]

    stdlib_pkgs = (
        "std/core",
        "std/math",
        "std/math/consts",
        "std/containers",
        "std/interop/js",
        "std/time",
        "std/debug",
        "std/debug/concurrency",
        "std/dfx",
        "std/testing",
        "std/concurrency",
        "std/annotations",
        "std/interop",
        "arkruntime",
        "escompat",
    )
    dependencies = {pkg: {"path": stdlib_abc} for pkg in stdlib_pkgs}
    return {
        "compilerOptions": {
            "baseUrl": "..",
            "cacheDir": "/tmp/erek-ets2panda-cache",
            "paths": paths,
            "dependencies": dependencies,
        }
    }


def package_toolchain(
    build_dir: Path,
    static_core_dir: Path,
    out_archive: Path,
) -> dict:
    stage = Path(tempfile.mkdtemp(prefix="static-core-toolchain-stage-"))
    try:
        bin_dir = stage / "bin"
        lib_dir = stage / "lib"
        ets_dir = stage / "plugins" / "ets"
        bin_dir.mkdir(parents=True, exist_ok=True)
        lib_dir.mkdir(parents=True, exist_ok=True)
        ets_dir.mkdir(parents=True, exist_ok=True)

        lic_src = static_core_dir / "LICENSE"
        if not lic_src.is_file():
            raise FileNotFoundError(f"missing LICENSE at {lic_src}")
        shutil.copyfile(lic_src, stage / "LICENSE")

        core_bins = ("es2panda", "ark", "ark_disasm", "ark_asm", "verifier")
        staged_bins: list[Path] = []
        bin_hashes: dict[str, str] = {}
        for bname in core_bins:
            src_b = build_dir / "bin" / bname
            if not src_b.is_file():
                raise FileNotFoundError(f"missing built binary {src_b}")
            dst_b = bin_dir / bname
            shutil.copyfile(src_b, dst_b)
            dst_b.chmod(0o755)
            subprocess.run(["patchelf", "--set-rpath", "$ORIGIN/../lib", str(dst_b)], check=True)
            bin_hashes[bname] = sha256_file(dst_b)
            staged_bins.append(dst_b)

        # Convenient canonical aliases expected by callers (`ets2panda`, `ark_verifier`).
        os.symlink("es2panda", bin_dir / "ets2panda")
        os.symlink("verifier", bin_dir / "ark_verifier")

        # Copy all built `.so*` from `build_dir/lib` plus any non-glibc runtime `.so` deps.
        build_lib = build_dir / "lib"
        if build_lib.is_dir():
            for item in sorted(build_lib.iterdir(), key=lambda p: p.name):
                if ".so" not in item.name:
                    continue
                dst_so = lib_dir / item.name
                if item.is_symlink():
                    os.symlink(os.readlink(item), dst_so)
                elif item.is_file():
                    shutil.copyfile(item, dst_so)
                    dst_so.chmod(0o755)

        extra_libs = collect_needed_shared_libs(staged_bins, build_lib)
        for real_so in extra_libs:
            # Find the SONAME via patchelf so the loader matches it by exact SONAME.
            soname_proc = subprocess.run(
                ["patchelf", "--print-soname", str(real_so)],
                capture_output=True,
                text=True,
                check=False,
            )
            soname = soname_proc.stdout.strip() or real_so.name
            dst_so = lib_dir / soname
            if not dst_so.exists():
                shutil.copyfile(real_so, dst_so)
                dst_so.chmod(0o755)

        for so_file in sorted(lib_dir.iterdir(), key=lambda p: p.name):
            if so_file.is_file() and not so_file.is_symlink():
                subprocess.run(
                    ["patchelf", "--set-rpath", "$ORIGIN", str(so_file)],
                    check=False,
                )

        # Stage `etsstdlib.abc`, `stdlib/decls`, and `sdk`.
        stdlib_abc_src = build_dir / "plugins" / "ets" / "etsstdlib.abc"
        if not stdlib_abc_src.is_file():
            raise FileNotFoundError(f"missing {stdlib_abc_src}")
        shutil.copyfile(stdlib_abc_src, ets_dir / "etsstdlib.abc")
        copy_tree_iterative(
            build_dir / "plugins" / "ets" / "stdlib" / "decls",
            ets_dir / "stdlib" / "decls",
        )
        copy_tree_iterative(
            static_core_dir / "plugins" / "ets" / "stdlib",
            ets_dir / "stdlib_src",
        )
        copy_tree_iterative(
            static_core_dir / "plugins" / "ets" / "sdk",
            ets_dir / "sdk",
        )

        # Write relocatable `bin/arktsconfig.json`.
        arktsconfig = build_relocatable_arktsconfig()
        (bin_dir / "arktsconfig.json").write_text(
            json.dumps(arktsconfig, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Self-contained relocatability smoke probe (compile -> verify -> disasm -> ark run).
        with tempfile.TemporaryDirectory(prefix="static-core-smoke-") as td:
            td_p = Path(td)
            ets_p = td_p / "smoke.ets"
            abc_p = td_p / "smoke.abc"
            pa_p = td_p / "smoke.pa"
            ets_p.write_text(
                'function main(): void {\n  console.log("static-ok-" + (40 + 2));\n}\n',
                encoding="utf-8",
            )
            subprocess.run(
                [
                    str(bin_dir / "ets2panda"),
                    "--extension=ets",
                    "--opt-level=2",
                    f"--output={abc_p}",
                    str(ets_p),
                ],
                check=True,
            )
            ver = verify_static_abc_header(abc_p.read_bytes())
            subprocess.run([str(bin_dir / "ark_disasm"), str(abc_p), str(pa_p)], check=True)
            if ".language eTS" not in pa_p.read_text(encoding="utf-8"):
                raise RuntimeError("ark_disasm output missing `.language eTS`")
            boot_arg = f"--boot-panda-files={ets_dir / 'etsstdlib.abc'}"
            subprocess.run(
                [
                    str(bin_dir / "ark_verifier"),
                    "--load-runtimes=ets",
                    boot_arg,
                    str(abc_p),
                ],
                check=True,
            )
            run_proc = subprocess.run(
                [
                    str(bin_dir / "ark"),
                    "--load-runtimes=ets",
                    boot_arg,
                    str(abc_p),
                    "smoke.ETSGLOBAL::main",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            if run_proc.stdout.strip() != "static-ok-42":
                raise RuntimeError(f"unexpected ark smoke stdout: {run_proc.stdout!r}")

        manifest = {
            "schema_version": 1,
            "license": "Apache-2.0",
            "release_tag": "OpenHarmony-v7.0-Release",
            "bytecode_version": ".".join(str(x) for x in ver),
            "revisions": {
                "arkcompiler_runtime_core": "4fba38ecc7a9264159a60a87048af831932f2c21",
                "arkcompiler_ets_frontend": "de435fc5934576adedb9f07fc06b208aacf4defc",
            },
            "binaries": bin_hashes,
            "etsstdlib_sha256": sha256_file(ets_dir / "etsstdlib.abc"),
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        digest = create_deterministic_tar_zst(stage, out_archive)
        return {
            "archive": str(out_archive),
            "sha256": digest,
            "size_bytes": out_archive.stat().st_size,
        }
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def compile_and_probe_ets(
    ets2panda: Path,
    ark_disasm: Path,
    ark_verifier: Path,
    ark_bin: Path,
    stdlib_abc: Path,
    case_id: str,
    suite: str,
    ets_src_text: str,
    run_vm: bool,
    out_dir: Path,
) -> dict | None:
    rel_stem = f"{suite}/{case_id}"
    src_rel = f"src/{rel_stem}.ets"
    abc_rel = f"abc/{rel_stem}.abc"
    pa_rel = f"pa/{rel_stem}.pa"

    src_path = out_dir / src_rel
    abc_path = out_dir / abc_rel
    pa_path = out_dir / pa_rel
    src_path.parent.mkdir(parents=True, exist_ok=True)
    abc_path.parent.mkdir(parents=True, exist_ok=True)
    pa_path.parent.mkdir(parents=True, exist_ok=True)

    src_path.write_text(ets_src_text, encoding="utf-8")
    try:
        comp = subprocess.run(
            [
                str(ets2panda),
                "--extension=ets",
                "--opt-level=2",
                f"--output={abc_path}",
                str(src_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        for p in (src_path, abc_path, pa_path):
            if p.exists():
                p.unlink()
        if suite == "curated":
            raise RuntimeError(f"curated case {case_id} timed out in ets2panda")
        return None
    if comp.returncode != 0 or not abc_path.is_file():
        for p in (src_path, abc_path, pa_path):
            if p.exists():
                p.unlink()
        return None

    abc_bytes = abc_path.read_bytes()
    ver = verify_static_abc_header(abc_bytes)

    try:
        dis_proc = subprocess.run(
            [str(ark_disasm), str(abc_path), str(pa_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        for p in (src_path, abc_path, pa_path):
            if p.exists():
                p.unlink()
        if suite == "curated":
            raise RuntimeError(f"curated case {case_id} timed out in ark_disasm")
        return None
    if dis_proc.returncode != 0 or not pa_path.is_file():
        if suite != "curated":
            for p in (src_path, abc_path, pa_path):
                if p.exists():
                    p.unlink()
            return None
        raise RuntimeError(
            f"curated case {case_id} failed ark_disasm (rc={dis_proc.returncode}): {dis_proc.stderr}"
        )

    boot_arg = f"--boot-panda-files={stdlib_abc}"
    try:
        ver_proc = subprocess.run(
            [str(ark_verifier), "--load-runtimes=ets", boot_arg, str(abc_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        for p in (src_path, abc_path, pa_path):
            if p.exists():
                p.unlink()
        if suite == "curated":
            raise RuntimeError(f"curated case {case_id} timed out in ark_verifier")
        return None
    if ver_proc.returncode != 0:
        if suite != "curated":
            for p in (src_path, abc_path, pa_path):
                if p.exists():
                    p.unlink()
            return None
        raise RuntimeError(f"curated case {case_id} failed ark_verifier: {ver_proc.stderr}")

    vm_stdout = ""
    vm_exit: int | None = None
    entry_point: str | None = None
    if run_vm:
        entry_point = f"{case_id}.ETSGLOBAL::main"
        try:
            vm_proc = subprocess.run(
                [
                    str(ark_bin),
                    "--load-runtimes=ets",
                    boot_arg,
                    str(abc_path),
                    entry_point,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired:
            for p in (src_path, abc_path, pa_path):
                if p.exists():
                    p.unlink()
            if suite == "curated":
                raise RuntimeError(f"curated case {case_id} timed out in ark VM")
            return None
        if vm_proc.returncode != 0:
            if suite != "curated":
                for p in (src_path, abc_path, pa_path):
                    if p.exists():
                        p.unlink()
                return None
            raise RuntimeError(
                f"curated case {case_id} failed ark VM (rc={vm_proc.returncode}): {vm_proc.stderr}"
            )
        vm_stdout = vm_proc.stdout
        vm_exit = vm_proc.returncode

    return {
        "id": f"{suite}/{case_id}",
        "suite": suite,
        "case_name": case_id,
        "version": ".".join(str(x) for x in ver),
        "src_path": src_rel,
        "abc_path": abc_rel,
        "abc_sha256": sha256_bytes(abc_bytes),
        "abc_size": len(abc_bytes),
        "pa_path": pa_rel,
        "pa_sha256": sha256_file(pa_path),
        "runnable": run_vm,
        "entry_point": entry_point,
        "vm_exit_code": vm_exit,
        "vm_stdout": vm_stdout,
    }


def build_hybrid_hap_fixtures(
    es2abc: Path,
    ets2panda: Path,
    out_dir: Path,
) -> list[dict]:
    """Build real `es2abc` (1.1) + `ets2panda` (1.2) hybrid `.hap` packages (`#67`, `#69`)."""
    hap_dir = out_dir / "hybrid"
    hap_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="hybrid-hap-build-") as td:
        td_p = Path(td)

        # Fixture 1: Static 1.2 loads Dynamic 1.1 via `ESValue.load` -> static sink.
        dyn1_js = td_p / "dyn_provider.js"
        dyn1_abc = td_p / "dyn_provider.abc"
        dyn1_js.write_text(
            """\
export function readDynamicSecret() {
  return globalThis.__erek_dyn_source__();
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(es2abc),
                "--module",
                "--merge-abc",
                "--output",
                str(dyn1_abc),
                str(dyn1_js),
            ],
            check=True,
        )

        st1_ets = td_p / "static_consumer.ets"
        st1_abc = td_p / "static_consumer.abc"
        st1_ets.write_text(
            """\
class StaticAuditSink {
  static native sendToNativeSink(payload: string): void;
}

export function bridgeFromDynamic(): void {
  let dynMod: ESValue = ESValue.load("./dyn_provider");
  let secretVal: ESValue = dynMod.invokeMethod("readDynamicSecret");
  let unwrapped: string = secretVal.toString();
  StaticAuditSink.sendToNativeSink(unwrapped);
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(ets2panda),
                "--extension=ets",
                "--opt-level=2",
                f"--output={st1_abc}",
                str(st1_ets),
            ],
            check=True,
        )
        verify_static_abc_header(st1_abc.read_bytes())

        mod_json_1 = json.dumps(
            {
                "module": {
                    "name": "entry",
                    "type": "entry",
                    "arkTSMode": "hybrid",
                    "srcEntry": "./ets/entryability/EntryAbility.ets",
                }
            },
            indent=2,
            sort_keys=True,
        ).encode("utf-8")

        hap1_rel = "hybrid/dyn_to_static_esvalue.hap"
        hap1_sha = write_deterministic_zip(
            out_dir / hap1_rel,
            [
                ("module.json", mod_json_1),
                ("ets/modules.abc", dyn1_abc.read_bytes()),
                ("ets/modules_static.abc", st1_abc.read_bytes()),
            ],
        )
        records.append(
            {
                "id": "hybrid/dyn_to_static_esvalue",
                "hap_path": hap1_rel,
                "hap_sha256": hap1_sha,
                "direction": "dynamic_1.1_to_static_1.2",
                "source": "__erek_dyn_source__",
                "sink": "StaticAuditSink.sendToNativeSink",
            }
        )

        # Fixture 2: Static 1.2 produces taint -> `ESValue.load` `invokeMethod` -> Dynamic 1.1 sink.
        dyn2_js = td_p / "dyn_sink.js"
        dyn2_abc = td_p / "dyn_sink.abc"
        dyn2_js.write_text(
            """\
export function forwardToJsSink(token) {
  globalThis.__erek_dyn_sink__(token);
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(es2abc),
                "--module",
                "--merge-abc",
                "--output",
                str(dyn2_abc),
                str(dyn2_js),
            ],
            check=True,
        )

        st2_ets = td_p / "static_producer.ets"
        st2_abc = td_p / "static_producer.abc"
        st2_ets.write_text(
            """\
class StaticTokenSource {
  static native readDeviceSecret(): string;
}

export function pushStaticSecretToJs(): void {
  let tok: string = StaticTokenSource.readDeviceSecret();
  let dynSinkMod: ESValue = ESValue.load("./dyn_sink");
  dynSinkMod.invokeMethod("forwardToJsSink", ESValue.wrapString(tok));
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(ets2panda),
                "--extension=ets",
                "--opt-level=2",
                f"--output={st2_abc}",
                str(st2_ets),
            ],
            check=True,
        )
        verify_static_abc_header(st2_abc.read_bytes())

        hap2_rel = "hybrid/static_to_dyn_esvalue.hap"
        hap2_sha = write_deterministic_zip(
            out_dir / hap2_rel,
            [
                ("module.json", mod_json_1),
                ("ets/modules.abc", dyn2_abc.read_bytes()),
                ("ets/modules_static.abc", st2_abc.read_bytes()),
            ],
        )
        records.append(
            {
                "id": "hybrid/static_to_dyn_esvalue",
                "hap_path": hap2_rel,
                "hap_sha256": hap2_sha,
                "direction": "static_1.2_to_dynamic_1.1",
                "source": "StaticTokenSource.readDeviceSecret",
                "sink": "__erek_dyn_sink__",
            }
        )

        # Fixture 3: Dynamic 1.1 exports getter/property -> Static 1.2 `getProperty` -> static sink.
        dyn3_js = td_p / "dyn_prop_box.js"
        dyn3_abc = td_p / "dyn_prop_box.abc"
        dyn3_js.write_text(
            """\
export function buildSecretObject() {
  return { token: globalThis.__erek_dyn_prop_source__() };
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(es2abc),
                "--module",
                "--merge-abc",
                "--output",
                str(dyn3_abc),
                str(dyn3_js),
            ],
            check=True,
        )

        st3_ets = td_p / "static_prop_reader.ets"
        st3_abc = td_p / "static_prop_reader.abc"
        st3_ets.write_text(
            """\
class StaticPropSink {
  static native auditPropertyLeak(secret: string): void;
}

export function pullDynamicProperty(): void {
  let modVal: ESValue = ESValue.load("./dyn_prop_box");
  let objVal: ESValue = modVal.invokeMethod("buildSecretObject");
  let tokVal: ESValue = objVal.getProperty("token");
  StaticPropSink.auditPropertyLeak(tokVal.toString());
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(ets2panda),
                "--extension=ets",
                "--opt-level=2",
                f"--output={st3_abc}",
                str(st3_ets),
            ],
            check=True,
        )
        verify_static_abc_header(st3_abc.read_bytes())

        hap3_rel = "hybrid/dyn_prop_to_static_sink.hap"
        hap3_sha = write_deterministic_zip(
            out_dir / hap3_rel,
            [
                ("module.json", mod_json_1),
                ("ets/modules.abc", dyn3_abc.read_bytes()),
                ("ets/modules_static.abc", st3_abc.read_bytes()),
            ],
        )
        records.append(
            {
                "id": "hybrid/dyn_prop_to_static_sink",
                "hap_path": hap3_rel,
                "hap_sha256": hap3_sha,
                "direction": "dynamic_1.1_to_static_1.2",
                "source": "__erek_dyn_prop_source__",
                "sink": "StaticPropSink.auditPropertyLeak",
            }
        )

        # Fixture 4: Static 1.2 wraps field via `setProperty` -> Dynamic 1.1 reads property -> JS sink.
        dyn4_js = td_p / "dyn_prop_consumer.js"
        dyn4_abc = td_p / "dyn_prop_consumer.abc"
        dyn4_js.write_text(
            """\
export function makeCarrier() {
  return {};
}

export function consumeCarrier(carrier) {
  globalThis.__erek_dyn_prop_sink__(carrier.secretField);
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(es2abc),
                "--module",
                "--merge-abc",
                "--output",
                str(dyn4_abc),
                str(dyn4_js),
            ],
            check=True,
        )

        st4_ets = td_p / "static_prop_writer.ets"
        st4_abc = td_p / "static_prop_writer.abc"
        st4_ets.write_text(
            """\
class StaticCredentialVault {
  static native fetchVaultKey(): string;
}

export function writeStaticPropertyToJs(): void {
  let key: string = StaticCredentialVault.fetchVaultKey();
  let modVal: ESValue = ESValue.load("./dyn_prop_consumer");
  let carrier: ESValue = modVal.invokeMethod("makeCarrier");
  carrier.setProperty("secretField", ESValue.wrapString(key));
  modVal.invokeMethod("consumeCarrier", carrier);
}
""",
            encoding="utf-8",
        )
        subprocess.run(
            [
                str(ets2panda),
                "--extension=ets",
                "--opt-level=2",
                f"--output={st4_abc}",
                str(st4_ets),
            ],
            check=True,
        )
        verify_static_abc_header(st4_abc.read_bytes())

        hap4_rel = "hybrid/static_prop_to_dyn_sink.hap"
        hap4_sha = write_deterministic_zip(
            out_dir / hap4_rel,
            [
                ("module.json", mod_json_1),
                ("ets/modules.abc", dyn4_abc.read_bytes()),
                ("ets/modules_static.abc", st4_abc.read_bytes()),
            ],
        )
        records.append(
            {
                "id": "hybrid/static_prop_to_dyn_sink",
                "hap_path": hap4_rel,
                "hap_sha256": hap4_sha,
                "direction": "static_1.2_to_dynamic_1.1",
                "source": "StaticCredentialVault.fetchVaultKey",
                "sink": "__erek_dyn_prop_sink__",
            }
        )

    return records


def sample_upstream_runtime_ets(
    ets_tests_dir: Path | None,
    ets2panda: Path,
    ark_disasm: Path,
    ark_verifier: Path,
    ark_bin: Path,
    stdlib_abc: Path,
    out_dir: Path,
    max_cases: int,
) -> list[dict]:
    if ets_tests_dir is None or not ets_tests_dir.is_dir() or max_cases <= 0:
        return []
    candidates = [
        p
        for p in iter_files_sorted(ets_tests_dir)
        if p.suffix == ".ets" and p.stem.isidentifier()
    ]
    accepted: list[dict] = []
    seen_stems: set[str] = set()
    for src_file in candidates:
        if len(accepted) >= max_cases:
            break
        stem = src_file.stem
        if stem in seen_stems:
            continue
        try:
            text = src_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        # Skip negative/compile-only/multi-file directive tests (`/* @@`, `compile-only`, `negative`).
        if (
            "compile-only" in text
            or "negative" in text
            or "error:" in text
            or "import " in text
            or "function main" not in text
        ):
            continue
        rec = compile_and_probe_ets(
            ets2panda=ets2panda,
            ark_disasm=ark_disasm,
            ark_verifier=ark_verifier,
            ark_bin=ark_bin,
            stdlib_abc=stdlib_abc,
            case_id=stem,
            suite="upstream_runtime",
            ets_src_text=text,
            run_vm=True,
            out_dir=out_dir,
        )
        if rec is not None:
            seen_stems.add(stem)
            accepted.append(rec)
    return accepted


def build_corpus(
    static_cli_dir: Path,
    es2abc_bin: Path,
    ets_tests_dir: Path | None,
    out_dir: Path,
    out_archive: Path,
    max_upstream: int,
) -> dict:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    ets2panda = static_cli_dir / "bin" / "ets2panda"
    ark_disasm = static_cli_dir / "bin" / "ark_disasm"
    ark_verifier = static_cli_dir / "bin" / "ark_verifier"
    ark_bin = static_cli_dir / "bin" / "ark"
    stdlib_abc = static_cli_dir / "plugins" / "ets" / "etsstdlib.abc"

    for p in (ets2panda, ark_disasm, ark_verifier, ark_bin, stdlib_abc, es2abc_bin):
        if not p.exists():
            raise FileNotFoundError(f"missing required oracle binary/stdlib: {p}")

    # Include `etsstdlib.abc` metadata for stdlib container/disasm/lift smoke testing (`#63`, `#66`).
    shutil.copyfile(stdlib_abc, out_dir / "etsstdlib.abc")
    stdlib_pa = out_dir / "etsstdlib.pa"
    subprocess.run([str(ark_disasm), str(stdlib_abc), str(stdlib_pa)], check=True)

    entries: list[dict] = []
    for case_name, src_text, run_vm in CURATED_CASES:
        rec = compile_and_probe_ets(
            ets2panda=ets2panda,
            ark_disasm=ark_disasm,
            ark_verifier=ark_verifier,
            ark_bin=ark_bin,
            stdlib_abc=stdlib_abc,
            case_id=case_name,
            suite="curated",
            ets_src_text=src_text,
            run_vm=run_vm,
            out_dir=out_dir,
        )
        if rec is None:
            raise RuntimeError(f"curated ArkTS 1.2 fixture failed to compile: {case_name}")
        entries.append(rec)

    upstream_entries = sample_upstream_runtime_ets(
        ets_tests_dir=ets_tests_dir,
        ets2panda=ets2panda,
        ark_disasm=ark_disasm,
        ark_verifier=ark_verifier,
        ark_bin=ark_bin,
        stdlib_abc=stdlib_abc,
        out_dir=out_dir,
        max_cases=max_upstream,
    )
    entries.extend(upstream_entries)
    entries.sort(key=lambda r: r["id"])

    hybrid_haps = build_hybrid_hap_fixtures(
        es2abc=es2abc_bin,
        ets2panda=ets2panda,
        out_dir=out_dir,
    )

    with (out_dir / "index.jsonl").open("w", encoding="utf-8") as f:
        for row in entries:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    (out_dir / "hybrid_index.json").write_text(
        json.dumps(hybrid_haps, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    summary = {
        "schema_version": 1,
        "bytecode_version": "0.1.0.7",
        "curated_cases": sum(1 for r in entries if r["suite"] == "curated"),
        "upstream_runtime_cases": sum(1 for r in entries if r["suite"] == "upstream_runtime"),
        "total_static_cases": len(entries),
        "runnable_vm_cases": sum(1 for r in entries if r["runnable"]),
        "hybrid_hap_cases": len(hybrid_haps),
        "etsstdlib_sha256": sha256_file(out_dir / "etsstdlib.abc"),
        "etsstdlib_pa_sha256": sha256_file(stdlib_pa),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    digest = create_deterministic_tar_zst(out_dir, out_archive)
    summary["archive"] = str(out_archive)
    summary["sha256"] = digest
    summary["size_bytes"] = out_archive.stat().st_size
    return summary


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_tc = sub.add_parser("package-toolchain", help="Package relocatable static_core Linux x64 CLI")
    p_tc.add_argument("--build-dir", type=Path, required=True)
    p_tc.add_argument("--static-core-dir", type=Path, required=True)
    p_tc.add_argument("--out", type=Path, required=True)

    p_cp = sub.add_parser("build-corpus", help="Build offline ArkTS 1.2 + hybrid 1.1/1.2 corpus")
    p_cp.add_argument("--static-cli-dir", type=Path, required=True)
    p_cp.add_argument("--es2abc-bin", type=Path, required=True)
    p_cp.add_argument("--ets-tests-dir", type=Path, default=None)
    p_cp.add_argument("--out-dir", type=Path, required=True)
    p_cp.add_argument("--archive", type=Path, required=True)
    p_cp.add_argument("--max-upstream", type=int, default=300)

    return ap.parse_args()


def main() -> None:
    args = parse_args()
    if args.cmd == "package-toolchain":
        res = package_toolchain(
            build_dir=args.build_dir,
            static_core_dir=args.static_core_dir,
            out_archive=args.out,
        )
        print(json.dumps(res, indent=2, sort_keys=True))
    elif args.cmd == "build-corpus":
        res = build_corpus(
            static_cli_dir=args.static_cli_dir,
            es2abc_bin=args.es2abc_bin,
            ets_tests_dir=args.ets_tests_dir,
            out_dir=args.out_dir,
            out_archive=args.archive,
            max_upstream=args.max_upstream,
        )
        print(json.dumps(res, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
