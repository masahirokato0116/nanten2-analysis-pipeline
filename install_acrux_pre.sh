#!/usr/bin/env bash
# Mac から安定版と独立した開発版を新規設置する。既存の開発版は上書きしない。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
COPYFILE_DISABLE=1 tar -cf - setup_acrux_pair.sh \
    nanten2_pipeline.py nanten2_raw_diagnostics.py nanten2_sdfits_converter.py \
    analyze_existing_sdfits_test.py check_pipeline_environment.py |
ssh controlteam@192.168.100.50 '
    set -eu
    base=/home/controlteam/1p85comissioning/Analysis
    stage=$(mktemp -d)
    tar -xf - -C "$stage"
    sed -i "s/2026-12-22-selected-raw-v52\"/2026-12-22-selected-raw-v52-pre\"/" "$stage/nanten2_pipeline.py"
    cp "$base/nanten2_pipeline/config/12co-NANTEN2-multi_260331TO.conf" "$stage/"
    bash "$stage/setup_acrux_pair.sh" --install-pre-bundle
'
