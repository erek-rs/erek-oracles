# Hermes Oracle (`toolchain-hermes-v1` & `corpus-hbc-v1`)

Reproducible Meta Hermes Legacy (`v84`, `v89`, `v96`) CLI toolchain bundle and offline `.hbc` + React Native container corpus for `erek-rs/erek` (`#110`, `ADR-25` / `ADR-26`).

## Published GitHub Releases

1. **`toolchain-hermes-v1` (`hermes-cli-linux-x64-v1.tar.zst`)**:
   - Repackages official MIT-licensed `facebook/hermes` Linux x64 binaries (`hermesc`, `hermes`, `hbcdump`) locked by SHA-256 in [`toolchains.lock.toml`](toolchains.lock.toml):
     - `v84` (`v0.11.0`, commit `204045369cbbfac531867b780d72716422a2443d`)
     - `v89` (`v0.12.0`, commit `7d3e091b59ff5e5a9e722718c01d81dab52d4300`)
     - `v96` (`v0.13.0`, commit `4b3bf912cc0f705b51b71ce1a5b8bd79b93a451b`)
2. **`corpus-hbc-v1` (`corpus-hbc-v1.tar.zst`)**:
   - Deterministic `.hbc` corpus compiled from the `corpus-abc-v1` JavaScript sources (`project`, `upstream`, and preprocessed `tc39/test262` script fixtures):
     - `project` + `upstream` JS fixtures across `v84` / `v89` / `v96` × `{baseline (-O0), debug-info (-O0 -g), optimized (-O)}`;
     - `test262` JS fixtures across `v96/baseline` plus a deterministic 1-in-10 stratified `v84/baseline` + `v89/baseline` slice;
     - Synthetic React Native Metro multi-module `.apk` (`containers/rn-metro-demo.apk`) and `.ipa` (`containers/rn-metro-demo.ipa`) containers;
     - Recorded Hermes VM execution ground truth (`exit_code`, `stdout`, `stderr_error_name`) in `index.jsonl` for `erek-rs/erek`'s `hbc-pipeline` Dream Gate.

## Rebuilding Deterministically

```sh
python3 hbc/build_hbc_oracles.py package-toolchain \
  --hermes-cli-dir /path/to/hermes-cli \
  --license /path/to/hermes-LICENSE \
  --out dist/hermes-cli-linux-x64-v1.tar.zst

python3 hbc/build_hbc_oracles.py build-corpus \
  --abc-corpus-dir /path/to/exports/corpus \
  --hermes-cli-dir /path/to/hermes-cli \
  --out-dir /path/to/exports/hbc-corpus \
  --archive dist/corpus-hbc-v1.tar.zst
```
