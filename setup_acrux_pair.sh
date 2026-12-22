#!/usr/bin/env bash
# Acrux 初回設置用。引数なしは事前確認のみ。
set -euo pipefail
base=/home/controlteam/1p85comissioning/Analysis
src="$base/Kato/sd-analysis-nanten2-test"
deps=/media/ControlTeamHDD1/1p85comissioning/Analysis/kuroyanagi/pipeline_test/environment-acrux-wheels-b5O5joO9
python="$base/Kato/sd-analysis-nanten2-test/.venv/bin/python"
conf=12co-NANTEN2-multi_260331TO.conf
files=(nanten2_pipeline.py nanten2_sdfits_converter.py analyze_existing_sdfits_test.py
       nanten2_raw_diagnostics.py check_pipeline_environment.py)
stable="$base/nanten2_pipeline"
pre="$base/nanten2_pipeline_pre"
fail() { echo "ERROR: $*" >&2; exit 1; }
unset PYTHONPATH PYTHONHOME
export PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg
record_versions() (
    root="$1"
    py="$root/.venv/bin/python"
    [[ -x "$py" ]] || fail "$py が見つかりません"
    cd "$root/scripts"
    mkdir -p "$root/versions"
    out=$(mktemp -d "$root/versions/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX")
    "$py" -m pip --isolated --disable-pip-version-check list --format=freeze |
        LC_ALL=C sort > "$out/packages.txt"
    "$py" - > "$out/environment.txt" <<'PY'
from datetime import datetime, timezone
import platform
import sys
import nanten2_pipeline as p

print("UTC", datetime.now(timezone.utc).isoformat())
print("Python", platform.python_version(), sys.executable)
print("Platform", platform.platform())
print("Pipeline", p.PIPELINE_ENTRY_REVISION)
print("Analysis", p.analyzer.PIPELINE_REVISION)
print("Converter wrapper", p.converter.CONVERTER_WRAPPER_REVISION)
PY
    if [[ ${2:-} == initial ]]; then cp "$out/packages.txt" "$root/packages.txt"; fi
    echo "Versions saved: $out"
)
if [[ $# == 1 && $1 == --record-versions ]]; then
    record_versions "$stable"
    if [[ -d "$pre/.venv" ]]; then record_versions "$pre"; fi
    exit 0
fi
usage="bash $0 [--check-stable | --install-stable | --install-pre | --install-pre-bundle | --install | --record-versions]"
[[ $# -le 1 ]] || fail "$usage"
case ${1:-} in
    --check-stable|--install-stable) targets=("$stable") ;;
    --install-pre) targets=("$pre") ;;
    --install-pre-bundle)
        targets=("$pre")
        src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
        python="$stable/.venv/bin/python"
        ;;
    ""|--install)
        targets=("$stable" "$pre")
        files+=(start_nanten2_pipeline_background.py verify_completed_analysis.py)
        ;;
    *) fail "$usage" ;;
esac
[[ -w "$base" && -x "$base" ]] || fail "$base に作成できません"
for root in "${targets[@]}"; do
    [[ ! -e "$root" && ! -L "$root" ]] || fail "既存の設置先を確認してください $root"
done
[[ -x "$python" ]] || fail "$python"
"$python" -c 'import sys; print(sys.version); sys.exit(0 if sys.version_info[:2] == (3,11) else "Python 3.11 required")'
shopt -s nullglob
wheels=()
for package in necstdb sd_radio_spectral_fits sd_radio_spectral_fits_tools; do
    matches=("$deps/wheels/$package"-*.whl)
    [[ ${#matches[@]} == 1 ]] || fail "$package のwheelを1つ指定できません $deps/wheels"
    wheels+=("${matches[0]}")
done
for file in "${files[@]/#/$src/}" "$src/$conf" "$deps/EXPORT_COMPLETE" "$deps/constraints-acrux.txt" "${wheels[@]}"; do
    [[ -f "$file" && -r "$file" ]] || fail "$file が読めません"
    echo "$file"
done
mode=${1:-}
check_version() (
    cd "$1"
    "$2" - "$mode" <<'PY'
import nanten2_pipeline as p
versions = (p.PIPELINE_ENTRY_REVISION, p.analyzer.PIPELINE_REVISION, p.converter.CONVERTER_WRAPPER_REVISION)
print(*versions, sep="\n")
import sys
entries = ("2026-10-26-parallel-if-conversion-v50", "2026-12-21-observation-output-v51", "2026-12-22-selected-raw-v52")
if sys.argv[1] == "--install-pre-bundle":
    entries = ("2026-12-22-selected-raw-v52-pre",)
if versions[0] not in entries or versions[1:] != (
    "2026-10-26-necstdb-raw-diagnostics-v78", "2026-10-26-parallel-if-conversion-v28"
):
    raise SystemExit(f"Expected {entries} / v78 / v28")
if not versions[0].endswith("-v50"):
    import inspect
    for func, parameter in ((p.analyzer.main, "working_directory"), (p.converter.convert_all, "output_root"),
                            (p.converter.build_conversion_plan, "output_root")):
        if parameter not in inspect.signature(func).parameters:
            raise SystemExit("v51用の解析・変換スクリプトを一緒に更新してください")
PY
)
check_version "$src" "$python"
echo "Preflight OK"
[[ ${1:-} == --install* ]] || exit 0
for root in "${targets[@]}"; do
    echo "Installing $root"
    mkdir "$root"
    mkdir "$root/scripts" "$root/config" "$root/bin"
    for file in "${files[@]}"; do
        cp "$src/$file" "$root/scripts/"
    done
    cp "$src/$conf" "$root/config/"
    "$python" -m venv "$root/.venv"
    py="$root/.venv/bin/python"
    "$py" -I -m pip --isolated install --constraint "$deps/constraints-acrux.txt" "${wheels[@]}"
    "$py" -I -m pip --isolated check
    check_version "$root/scripts" "$py"
    name=nanten2-pipeline
    if [[ "$root" == "$pre" ]]; then name=nanten2-pipeline-pre; fi
    cat > "$root/bin/$name" <<'LAUNCH'
#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
unset PYTHONPATH PYTHONHOME
export VIRTUAL_ENV="$root/.venv"
export PATH="$VIRTUAL_ENV/bin:$PATH"
export MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1
py="$VIRTUAL_ENV/bin/python"
converter="$VIRTUAL_ENV/bin/necst_v4_sdfits_converter"
config="$root/config/12co-NANTEN2-multi_260331TO.conf"
if [[ ${1:-} == --check ]]; then
    exec "$py" "$root/scripts/check_pipeline_environment.py" --converter-command "$converter"
fi
exec "$py" "$root/scripts/nanten2_pipeline.py" --converter-config "$config" --converter-command "$converter" "$@"
LAUNCH
    chmod 755 "$root/bin/$name"
    "$root/bin/$name" --check
    "$root/bin/$name" --help >/dev/null
    record_versions "$root" initial
    for file in "${files[@]}"; do cmp "$src/$file" "$root/scripts/$file"; done
    cmp "$src/$conf" "$root/config/$conf"
done
if [[ ${#targets[@]} == 2 ]]; then
    diff -u "$stable/packages.txt" "$pre/packages.txt"
    for file in "${files[@]}"; do cmp "$stable/scripts/$file" "$pre/scripts/$file"; done
    cmp "$stable/config/$conf" "$pre/config/$conf"
fi
echo "Setup OK"
