# Hermes Oracle (`toolchain-hermes-v2` & `corpus-hbc-v2`)

Reproducible Meta Hermes Legacy (`v84`, `v89`, `v96`) + Hermes V1 (`v98`, `v99`) CLI toolchain bundle and offline `.hbc` + React Native container corpus for `erek-rs/erek` (`#110`, `#111`, `ADR-25` / `ADR-26`).

## Published GitHub Releases

1. **`toolchain-hermes-v2` (`hermes-cli-linux-x64-v2.tar.zst`)**:
   - Bundles MIT-licensed `facebook/hermes` Linux x64 binaries (`hermesc`, `hermes`, `hbcdump`) locked in [`toolchains.lock.toml`](toolchains.lock.toml):
     - `v84` (`v0.11.0`, commit `204045369cbbfac531867b780d72716422a2443d`)
     - `v89` (`v0.12.0`, commit `7d3e091b59ff5e5a9e722718c01d81dab52d4300`)
     - `v96` (`v0.13.0`, commit `4b3bf912cc0f705b51b71ce1a5b8bd79b93a451b`)
     - `v98` (`hermes-v250829098.0.19`, commit `40b4c8d4e22ed2b9af46aba81aec3ca8aa5e169c`, statically linked)
     - `v99` (`hermes-v260318099.0.9`, commit `68272abc6b3079246c1972be443f595be07dde08`, statically linked)
2. **`corpus-hbc-v2` (`corpus-hbc-v2.tar.zst`)**:
   - Deterministic `.hbc` corpus compiled from the `corpus-abc-v1` JavaScript sources (`project`, `upstream`, and preprocessed `tc39/test262` script fixtures):
     - `project` + `upstream` JS fixtures across `v84` / `v89` / `v96` / `v98` / `v99` × `{baseline (-O0), debug-info (-O0 -g), optimized (-O)}`;
     - `test262` JS fixtures across `v96/baseline` and `v99/baseline` plus deterministic 1-in-10 stratified `v84` / `v89` / `v98` slices;
     - Synthetic React Native Metro multi-module `.apk` (`containers/rn-metro-demo.apk`, `containers/rn-metro-v99.apk`) and `.ipa` (`containers/rn-metro-demo.ipa`) containers;
     - Recorded Hermes VM execution ground truth (`exit_code`, `stdout`, `stderr_error_name`) in `index.jsonl` for `erek-rs/erek`'s `hbc-pipeline` Dream Gate and `erek-hbc-lower` `v99` VM parity gate.
