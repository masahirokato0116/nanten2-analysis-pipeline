#!/usr/bin/env python3
"""Analyze already converted NANTEN2 SDFITS files for a quick-look test.

Pass the NECST raw-data directory only so that the observation instruction and
its directory-name prefix can be read.  This test entry point never invokes the
raw-to-SDFITS converter.  It loads available files from ``data_test/fits_data``
below the execution directory, then calibrates and combines the IFs and saves
diagnostic spectra, time series, OTF cubes and moment-0 maps below
``data_test``.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import inspect
import json
import math
import os
import re
import shutil
import sys
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, Mapping, Sequence

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - converter自体もPython 3.11+が必要
    tomllib = None


TEST_DATA_DIRECTORY: Final = Path("data_test")
OUTPUT_DIRECTORY: Final = TEST_DATA_DIRECTORY / "fits_data"
DIAGNOSTIC_DIRECTORY: Final = TEST_DATA_DIRECTORY / "diagnostics"
PROCESSED_DIRECTORY: Final = TEST_DATA_DIRECTORY / "processed_sdfits"
FINAL_SDFITS_ROOT: Final = TEST_DATA_DIRECTORY / "final_sdfits"
MAP_DIRECTORY: Final = TEST_DATA_DIRECTORY / "maps"
PIPELINE_REVISION: Final = "2026-10-26-necstdb-raw-diagnostics-v78"
DIAGNOSTIC_PDF_DPI: Final = 150
RAW_SINGLE_IF_FONT_SCALE: Final = 0.65
RAW_TOTAL_POWER_TITLES: Final = {
    "total-power": "relative total power",
    "total-power-count-deviation": "total-power count deviation",
}
RAW_TOTAL_POWER_STATISTICS_LABELS: Final = {
    "median": "10 s median",
    "mean": "10 s mean",
}
RAW_SHARED_LOWER_LINES: Final = ("13CO(1-0)", "C18O(1-0)")
RAW_SHARED_LOWER_LINE_NAME: Final = "13CO/C18O(1-0)"
RAW_SHARED_LOWER_OUTPUT_LABEL: Final = "13CO_C18O_1-0"
OBSERVATION_REVIEW_SUMMARY_SCHEMA_VERSION: Final = 2
ANALYSIS_COMPLETE_SCHEMA_VERSION: Final = 1
COMPLETED_BUNDLE_HASH_MAX_BYTES: Final = 64 * 1024 * 1024
GRID_DEBUG_ONLY = False
MAP_BASELINE_MODE = "auto_3d"
C18O_RESTFREQ_GHZ: Final = 109.782173
LINE_RESTFREQ_HZ: Final = {
    "12CO(2-1)": 230.5380000e9,
    "12CO(1-0)": 115.2712018e9,
    "13CO(1-0)": 110.2013540e9,
    "C18O(1-0)": 109.7821734e9,
}
SDFITS_RESTFREQ_TOLERANCE_HZ: Final = 5.0e6
MAX_POINTING_CENTER_SEPARATION_DEG: Final = 5.0
MAP_INTEGRATION_TIME_EXPONENT: Final = 1.0
AUTO_VELOCITY_EDGE_GUARD_CHANNELS: Final = 2
AUTO_VELOCITY_MIN_CHANNELS: Final = 32
AUTO_SIGNAL_MIN_PEAK_SIGMA: Final = 6.0
AUTO_SIGNAL_MIN_SIGNIFICANT_RUN_CHANNELS: Final = 5
AUTO_SIGNAL_RELATIVE_SCORE_MIN: Final = 0.05
AUTO_SIGNAL_BASELINE_MARGIN_KMS: Final = 30.0
AUTO_SIGNAL_MARGIN_WIDTH_FACTOR: Final = 1.5
ROW_LINEFREE_SMOOTH_WIDTH_CHANNELS: Final = 101
ROW_LINEFREE_SIGMA: Final = 4.0
ROW_LINEFREE_ITERATIONS: Final = 6
ROW_LINEFREE_PADDING_CHANNELS: Final = 5
ROW_LINEFREE_MIN_FRACTION: Final = 0.35
ROW_LINEFREE_CONSERVATIVE_QUANTILE: Final = 0.90
POST_QC_SPUR_NSIGMA: Final = 7.0
POST_QC_SPUR_MAX_WIDTH_CHANNELS: Final = 2
CROSS_IF_MIN_PRODUCTS: Final = 3
CROSS_IF_SPECTRAL_PEAK_NSIGMA: Final = 7.0
CROSS_IF_SPECTRAL_NORMALIZED_RMS: Final = 0.5
CROSS_IF_REFERENCE_MODE_VARIABILITY_FRACTION: Final = 0.25
CROSS_IF_REFERENCE_MODE_STEP_NSIGMA: Final = 7.0
CROSS_IF_REFERENCE_MODE_GROUP_GAP_NSIGMA: Final = 7.0
CROSS_IF_REFERENCE_MODE_MIN_GROUP_SIZE: Final = 3
CROSS_IF_STEP_COINCIDENCE_SPACING_FACTOR: Final = 1.5
CROSS_IF_RECEIVER_WIDE_COVERAGE_FRACTION: Final = 0.75
CROSS_IF_SPECTRAL_REASON_CODES: Final = frozenset(
    {
        "large_peer_normalized_spectral_residual",
        "localized_peer_spectral_residual",
        "localized_residual_with_zero_peer_mad",
    }
)
CROSS_IF_REFERENCE_TIME_REASON_CODES: Final = frozenset(
    {
        "large_reference_mode_time_variability",
        "reference_mode_abrupt_step",
        "reference_mode_two_group_separation",
    }
)

# beam 2を基準に手入力された各ビームの相対応答比。
# L偏波の値はLU/LL、R偏波の値はRU/RLに共通して用いる。
# beam 2の強度スケールへ揃える際は、この応答比の逆数をデータへ乗じる。
BEAM_RESPONSE_RATIO_BY_POLARIZATION: Final = {
    "L": {
        2: 1.0,
        3: 0.982911971984236,
        4: 0.624349875828429,
        5: 0.85173023293112,
    },
    "R": {
        2: 1.0,
        3: 0.83454712754691,
        4: 0.700282480345859,
        5: 0.921436748992665,
    },
}
BUILTIN_BEAM_SCALE_SOURCE: Final = (
    "builtin:2026-03-Orion-KL-manual-relative-response"
)
BEAM_SCALE_SCHEMA_VERSION: Final = 1
BEAM_SCALE_REFERENCE_BEAM: Final = 2
BEAM_SCALE_POLARIZATIONS: Final = ("L", "R")
BEAM_SCALE_FDNUMS: Final = (2, 3, 4, 5)
RELATIVE_SCALE_KEY_COLUMNS: Final = ("FDNUM",)

# converter出力で記録される、診断図に必要な行ごとのメタデータ。
SPECTRAL_WCS_KEYS: Final = (
    "CTYPE1",
    "CUNIT1",
    "CRVAL1",
    "CDELT1",
    "CRPIX1",
    "RESTFRQ",
    "RESTFREQ",
    "SPECSYS",
)


@dataclass(frozen=True)
class ConversionGroup:
    """同じ輝線・出力接尾辞を使うIF群。"""

    line_name: str
    stream_names: tuple[str, ...]
    output_suffix: str = ""
    restfreq_ghz: float | None = None


@dataclass(frozen=True)
class ConversionProduct:
    """一つのIF/輝線に対して作成されたSDFITS。"""

    line_name: str
    stream_name: str
    path: Path


@dataclass(frozen=True)
class IfDiagnosticSeries:
    """各IFの2種類の診断図に使う配列。"""

    channel: Any
    spectral_axis: Any
    spectral_axis_unit: str
    elapsed_seconds: Any
    modes: Any
    weighted_mean_spectra: dict[str, Any]
    spectral_integrated_intensity: Any
    intensity_unit: str
    integrated_intensity_unit: str
    row_count: int = 0
    flagged_row_count: int = 0
    spur_candidate_channels: tuple[int, ...] = ()
    spur_repaired_channels: tuple[int, ...] = ()
    spur_processing_mode: str | None = None
    spur_candidate_before_values: tuple[tuple[int, float], ...] = ()
    velocity_axis_kms: Any | None = None
    velocity_axis_label: str | None = None
    raw_total_counts: Any | None = None
    raw_source: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class CandidateChannelTrace:
    """One retained detector channel used to investigate an IF candidate."""

    elapsed_seconds: Any
    modes: Any
    values: Any
    flagged_rows: Any
    intensity_unit: str


@dataclass(frozen=True)
class LineReductionConfig:
    """輝線ごとの校正・速度軸・マップ基準値。"""

    line_name: str
    output_label: str
    stream_names: tuple[str, ...]
    calibration_vlsrk_range_kms: tuple[float, float] | None
    velocity_min_kms: float | None
    velocity_max_kms: float | None
    velocity_step_kms: float
    baseline_poly_order: int
    baseline_clip_iterations: int
    baseline_clip_sigma: float
    beam_fwhm_arcsec: float
    calibration_qc_sigma: float | None = None
    row_qc_sigma: float | None = None
    row_qc_abs_peak_k: float | None = None
    make_combined: bool = True


@dataclass(frozen=True)
class ReducedIfProduct:
    """校正・速度再グリッド・ベースライン減算後の1 IF。"""

    source: ConversionProduct
    scantable: Any
    path: Path

    @property
    def line_name(self) -> str:
        return self.source.line_name

    @property
    def stream_name(self) -> str:
        return self.source.stream_name


@dataclass(frozen=True)
class ReducedLineProduct:
    """一つの輝線の個別IFと、利用可能IFを結合したScantable。"""

    config: LineReductionConfig
    individual_ifs: tuple[ReducedIfProduct, ...]
    combined_scantable: Any | None
    combined_path: Path | None


@dataclass(frozen=True)
class AutoMapGeometry:
    """観測点範囲から決定したマップグリッドの記録。"""

    data_x_min_arcsec: float
    data_x_max_arcsec: float
    data_y_min_arcsec: float
    data_y_max_arcsec: float
    padding_arcsec: float
    x0_arcsec: float
    y0_arcsec: float
    nx: int
    ny: int
    cell_arcsec: float


@dataclass(frozen=True)
class OtfMapProduct:
    """個別IFまたは合成IFから保存したOTFキューブと積分強度図。"""

    line_name: str
    stream_name: str
    fits_path: Path
    png_path: Path
    geometry: AutoMapGeometry
    rms_png_path: Path | None = None
    scan_png_path: Path | None = None


@dataclass(frozen=True)
class MapSummaryEntry:
    """Small 2-D arrays retained only until an all-IF summary is rendered."""

    line_name: str
    stream_name: str
    moment0: Any
    rms: Any
    geometry: AutoMapGeometry


@dataclass(frozen=True)
class ObservationCenter:
    """Observation center read from one or more NECST instruction files."""

    coordinate: Any
    ra_deg: float
    dec_deg: float
    source_paths: tuple[Path, ...]


@dataclass(frozen=True)
class ProvenanceArtifact:
    """Small immutable input artifact retained with a completed analysis."""

    path: Path
    sha256: str


@dataclass(frozen=True)
class PipelineRunOptions:
    """Observation-independent choices supplied at pipeline invocation."""

    velocity_range_kms: tuple[float, float] | None = None
    raw_diagnostic_velocity_range_kms: tuple[float, float] | None = None
    raw_diagnostic_frequency_range_ghz: tuple[float, float] | None = None
    linefree_ranges_kms: tuple[tuple[float, float], ...] = ()
    spur_mode: str = "flag"
    beam_response_ratios: Mapping[str, Mapping[int, float]] | None = None
    beam_scale_source: str = BUILTIN_BEAM_SCALE_SOURCE
    beam_scale_config_path: Path | None = None
    beam_scale_config_sha256: str | None = None
    provenance_artifacts: tuple[ProvenanceArtifact, ...] = ()

# 1LU is the 230 GHz receiver stream for 12CO(J=2-1).
CO12_2_1_IF_NAMES: Final = ("1LU",)

# The remaining eight streams are for 12CO(J=1-0).
CO12_1_0_IF_NAMES: Final = (
    "2LU",
    "2RU",
    "3LU",
    "3RU",
    "4LU",
    "4RU",
    "5LU",
    "5RU",
)

# 13CO(1-0)とC18O(1-0)は同じlower-sideband IFデータを別の静止周波数で使う。
# 3LLも装置構成上の候補に含めるが、rawに存在しない観測では事前検査でスキップする。
LOWER_IF_NAMES: Final = (
    "2LL",
    "2RL",
    "3LL",
    "3RL",
    "4LL",
    "4RL",
    "5LL",
    "5RL",
)

CONVERSION_GROUPS: Final = (
    ConversionGroup(
        line_name="12CO(2-1)",
        stream_names=CO12_2_1_IF_NAMES,
    ),
    ConversionGroup(
        line_name="12CO(1-0)",
        stream_names=CO12_1_0_IF_NAMES,
    ),
    ConversionGroup(
        line_name="13CO(1-0)",
        stream_names=LOWER_IF_NAMES,
    ),
    ConversionGroup(
        line_name="C18O(1-0)",
        stream_names=LOWER_IF_NAMES,
        output_suffix="_C18O",
        restfreq_ghz=C18O_RESTFREQ_GHZ,
    ),
)


# No source velocity is stored here.  The exact LSRK range is resolved for
# each observation from the common WCS/VFRAME coverage of its available IFs.
# The 0.2 km/s channel width is an output resolution, not a source velocity.
# 相対応答比の逆数は校正直後に適用する。
LINE_REDUCTION_CONFIGS: Final = (
    LineReductionConfig(
        line_name="12CO(2-1)",
        output_label="12CO_2-1",
        stream_names=CO12_2_1_IF_NAMES,
        calibration_vlsrk_range_kms=None,
        velocity_min_kms=None,
        velocity_max_kms=None,
        velocity_step_kms=0.2,
        baseline_poly_order=1,
        baseline_clip_iterations=6,
        baseline_clip_sigma=4.0,
        beam_fwhm_arcsec=78.0,
        # nanten_otf_OriKL.ipynbの1LUスプリアス除去条件。
        # 固定line-free速度窓は天体依存なので引き継がず、自動検出した
        # line-free channel上でreference-shape QCとOTF gross-row QCを行う。
        calibration_qc_sigma=5.0,
        row_qc_sigma=3.0,
        row_qc_abs_peak_k=40.0,
        # v18以降で試した事前補間は、40 Kを超える不良dumpを行QC前に
        # 薄めてしまい点状スプリアスを再発させた。実機で良好だった
        # v17と同様、未補間のスペクトルから不良行そのものを除外する。
        make_combined=False,
    ),
    LineReductionConfig(
        line_name="12CO(1-0)",
        output_label="12CO_1-0",
        stream_names=CO12_1_0_IF_NAMES,
        calibration_vlsrk_range_kms=None,
        velocity_min_kms=None,
        velocity_max_kms=None,
        velocity_step_kms=0.2,
        baseline_poly_order=1,
        baseline_clip_iterations=6,
        baseline_clip_sigma=4.0,
        beam_fwhm_arcsec=156.0,
    ),
    LineReductionConfig(
        line_name="13CO(1-0)",
        output_label="13CO_1-0",
        stream_names=LOWER_IF_NAMES,
        calibration_vlsrk_range_kms=None,
        velocity_min_kms=None,
        velocity_max_kms=None,
        velocity_step_kms=0.2,
        baseline_poly_order=1,
        baseline_clip_iterations=6,
        baseline_clip_sigma=4.0,
        beam_fwhm_arcsec=156.0,
    ),
    LineReductionConfig(
        line_name="C18O(1-0)",
        output_label="C18O_1-0",
        stream_names=LOWER_IF_NAMES,
        calibration_vlsrk_range_kms=None,
        velocity_min_kms=None,
        velocity_max_kms=None,
        velocity_step_kms=0.2,
        baseline_poly_order=1,
        baseline_clip_iterations=6,
        baseline_clip_sigma=4.0,
        beam_fwhm_arcsec=156.0,
    ),
)

LINE_REDUCTION_CONFIG_BY_NAME: Final = {
    config.line_name: config for config in LINE_REDUCTION_CONFIGS
}


def _validated_velocity_range(
    values: Sequence[float],
    *,
    option_name: str,
) -> tuple[float, float]:
    """Validate one CLI velocity pair and return increasing finite bounds."""
    if len(values) != 2:
        raise ValueError(f"{option_name} には下限と上限の2値が必要です。")
    lower, upper = (float(values[0]), float(values[1]))
    if not math.isfinite(lower) or not math.isfinite(upper):
        raise ValueError(f"{option_name} は有限値で指定してください: {values}")
    if upper <= lower:
        raise ValueError(
            f"{option_name} は下限 < 上限で指定してください: "
            f"{lower:g}..{upper:g} km/s"
        )
    return lower, upper


def _validated_frequency_range_ghz(
    values: Sequence[float],
    *,
    option_name: str,
) -> tuple[float, float]:
    """Validate one CLI frequency pair and return increasing GHz bounds."""
    if len(values) != 2:
        raise ValueError(f"{option_name} には下限と上限の2値が必要です。")
    lower, upper = (float(values[0]), float(values[1]))
    if not math.isfinite(lower) or not math.isfinite(upper):
        raise ValueError(f"{option_name} は有限値で指定してください: {values}")
    if lower <= 0.0 or upper <= lower:
        raise ValueError(
            f"{option_name} は 0 < 下限 < 上限で指定してください: "
            f"{lower:g}..{upper:g} GHz"
        )
    return lower, upper


def _copy_beam_response_ratios(
    ratios: Mapping[str, Mapping[int, float]],
) -> dict[str, dict[int, float]]:
    """Return a detached, deterministically ordered ratio mapping."""
    return {
        polarization: {
            int(fdnum): float(value)
            for fdnum, value in sorted(
                ratios[polarization].items(),
                key=lambda item: int(item[0]),
            )
        }
        for polarization in BEAM_SCALE_POLARIZATIONS
    }


def effective_beam_response_ratios(
    ratios: Mapping[str, Mapping[int, float]] | None,
) -> dict[str, dict[int, float]]:
    """Resolve an optional run policy to the built-in calibration values."""
    return _copy_beam_response_ratios(
        BEAM_RESPONSE_RATIO_BY_POLARIZATION
        if ratios is None
        else ratios
    )


def load_beam_scale_config(
    config_path: Path,
) -> tuple[dict[str, dict[int, float]], str, Path, str]:
    """Load one strictly validated beam-relative-response JSON document."""
    resolved_path = config_path.expanduser().resolve()
    if not resolved_path.is_file():
        raise FileNotFoundError(
            f"ビーム相対応答設定JSONがありません: {resolved_path}"
        )
    config_bytes = resolved_path.read_bytes()
    config_sha256 = hashlib.sha256(config_bytes).hexdigest()
    try:
        document = json.loads(config_bytes.decode("utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(
            "ビーム相対応答設定JSONを解釈できません: "
            f"{resolved_path}:{error.lineno}:{error.colno}: {error.msg}"
        ) from error
    if not isinstance(document, dict):
        raise ValueError(
            "ビーム相対応答設定JSONの最上位はobjectである必要があります: "
            f"{resolved_path}"
        )
    expected_keys = {
        "schema_version",
        "source",
        "reference_beam",
        "polarizations",
    }
    unknown_keys = set(document) - expected_keys
    missing_keys = expected_keys - set(document)
    if missing_keys or unknown_keys:
        details = []
        if missing_keys:
            details.append("missing=" + ",".join(sorted(missing_keys)))
        if unknown_keys:
            details.append("unknown=" + ",".join(sorted(unknown_keys)))
        raise ValueError(
            "ビーム相対応答設定JSONのキーが不正です: "
            + "; ".join(details)
        )
    if (
        isinstance(document["schema_version"], bool)
        or not isinstance(document["schema_version"], int)
        or document["schema_version"] != BEAM_SCALE_SCHEMA_VERSION
    ):
        raise ValueError(
            "未対応のビーム相対応答設定schema_versionです: "
            f"{document['schema_version']!r}; "
            f"expected={BEAM_SCALE_SCHEMA_VERSION}"
        )
    source = document["source"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError(
            "ビーム相対応答設定のsourceには測定日・対象などの出典を"
            "空でない文字列として記録してください。"
        )
    reference_beam = document["reference_beam"]
    if (
        isinstance(reference_beam, bool)
        or not isinstance(reference_beam, int)
        or reference_beam != BEAM_SCALE_REFERENCE_BEAM
    ):
        raise ValueError(
            "ビーム相対応答設定のreference_beamは"
            f"{BEAM_SCALE_REFERENCE_BEAM}である必要があります: "
            f"{reference_beam!r}"
        )
    polarizations = document["polarizations"]
    if not isinstance(polarizations, dict):
        raise ValueError(
            "ビーム相対応答設定のpolarizationsはobjectで指定してください。"
        )
    expected_polarizations = set(BEAM_SCALE_POLARIZATIONS)
    if set(polarizations) != expected_polarizations:
        raise ValueError(
            "ビーム相対応答設定のpolarizationsにはLとRを過不足なく"
            "指定してください: "
            f"actual={sorted(map(str, polarizations))}"
        )

    validated: dict[str, dict[int, float]] = {}
    expected_fdnum_keys = {str(fdnum) for fdnum in BEAM_SCALE_FDNUMS}
    for polarization in BEAM_SCALE_POLARIZATIONS:
        entries = polarizations[polarization]
        if not isinstance(entries, dict):
            raise ValueError(
                f"{polarization}偏波の係数はbeam番号をキーとするobjectで"
                "指定してください。"
            )
        if set(entries) != expected_fdnum_keys:
            raise ValueError(
                f"{polarization}偏波にはbeam 2,3,4,5を過不足なく"
                f"指定してください: actual={sorted(map(str, entries))}"
            )
        validated_entries: dict[int, float] = {}
        for fdnum in BEAM_SCALE_FDNUMS:
            raw_value = entries[str(fdnum)]
            if isinstance(raw_value, bool) or not isinstance(
                raw_value,
                (int, float),
            ):
                raise ValueError(
                    f"{polarization}偏波 beam {fdnum} の相対応答比は"
                    f"数値で指定してください: {raw_value!r}"
                )
            value = float(raw_value)
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(
                    f"{polarization}偏波 beam {fdnum} の相対応答比は"
                    f"正の有限値で指定してください: {raw_value!r}"
                )
            validated_entries[fdnum] = value
        reference_ratio = validated_entries[BEAM_SCALE_REFERENCE_BEAM]
        if not math.isclose(reference_ratio, 1.0, rel_tol=0.0, abs_tol=1e-12):
            raise ValueError(
                f"{polarization}偏波の基準beam "
                f"{BEAM_SCALE_REFERENCE_BEAM} の相対応答比は1.0である"
                f"必要があります: {reference_ratio!r}"
            )
        validated[polarization] = validated_entries
    return validated, source.strip(), resolved_path, config_sha256


def build_run_options(args: argparse.Namespace) -> PipelineRunOptions:
    """Turn parsed CLI values into one validated, immutable run policy."""
    velocity_range = (
        None
        if args.velocity_range is None
        else _validated_velocity_range(
            args.velocity_range,
            option_name="--velocity-range",
        )
    )
    raw_diagnostic_velocity_range = (
        None
        if getattr(args, "raw_diagnostic_velocity_range", None) is None
        else _validated_velocity_range(
            args.raw_diagnostic_velocity_range,
            option_name="--raw-diagnostic-velocity-range",
        )
    )
    raw_diagnostic_frequency_range = (
        None
        if getattr(args, "raw_diagnostic_frequency_range", None) is None
        else _validated_frequency_range_ghz(
            args.raw_diagnostic_frequency_range,
            option_name="--raw-diagnostic-frequency-range",
        )
    )
    if (
        raw_diagnostic_velocity_range is not None
        and raw_diagnostic_frequency_range is not None
    ):
        raise ValueError(
            "rawバンキャラの追加表示範囲は速度または周波数の"
            "どちらか一方だけ指定してください。"
        )
    linefree_ranges = tuple(
        sorted(
            (
                _validated_velocity_range(
                    values,
                    option_name="--line-free-range",
                )
                for values in (args.linefree_ranges or ())
            ),
            key=lambda pair: pair[0],
        )
    )
    for previous, current in zip(linefree_ranges, linefree_ranges[1:]):
        if current[0] < previous[1]:
            raise ValueError(
                "--line-free-range 同士が重なっています: "
                f"{previous[0]:g}..{previous[1]:g} and "
                f"{current[0]:g}..{current[1]:g} km/s"
            )
    spur_mode = str(args.spur_mode).strip().lower()
    if spur_mode not in {"off", "flag", "repair"}:
        raise ValueError(f"未対応の --spur-mode です: {spur_mode!r}")
    beam_scale_config = getattr(args, "beam_scale_config", None)
    if beam_scale_config is None:
        beam_response_ratios = effective_beam_response_ratios(None)
        beam_scale_source = BUILTIN_BEAM_SCALE_SOURCE
        beam_scale_config_path = None
        beam_scale_config_sha256 = None
    else:
        (
            beam_response_ratios,
            beam_scale_source,
            beam_scale_config_path,
            beam_scale_config_sha256,
        ) = load_beam_scale_config(beam_scale_config)
    provenance_artifacts: list[ProvenanceArtifact] = []
    seen_provenance_paths: set[Path] = set()
    for requested_path in getattr(args, "provenance_artifact_paths", None) or ():
        resolved_path = requested_path.expanduser().resolve()
        if resolved_path in seen_provenance_paths:
            raise ValueError(
                f"同じ入力来歴ファイルが重複指定されています: {resolved_path}"
            )
        if not resolved_path.is_file():
            raise FileNotFoundError(
                f"完成版へ保存する入力来歴ファイルがありません: {resolved_path}"
            )
        seen_provenance_paths.add(resolved_path)
        provenance_artifacts.append(
            ProvenanceArtifact(
                path=resolved_path,
                sha256=hashlib.sha256(resolved_path.read_bytes()).hexdigest(),
            )
        )
    return PipelineRunOptions(
        velocity_range_kms=velocity_range,
        raw_diagnostic_velocity_range_kms=(
            raw_diagnostic_velocity_range
        ),
        raw_diagnostic_frequency_range_ghz=(
            raw_diagnostic_frequency_range
        ),
        linefree_ranges_kms=linefree_ranges,
        spur_mode=spur_mode,
        beam_response_ratios=beam_response_ratios,
        beam_scale_source=beam_scale_source,
        beam_scale_config_path=beam_scale_config_path,
        beam_scale_config_sha256=beam_scale_config_sha256,
        provenance_artifacts=tuple(provenance_artifacts),
    )


def apply_spur_mode_to_configs(
    configs: dict[str, LineReductionConfig],
    *,
    spur_mode: str,
) -> dict[str, LineReductionConfig]:
    """Disable automatic rejection as well as repair in an unprocessed run."""
    if spur_mode != "off":
        return dict(configs)
    return {
        line_name: replace(
            config,
            calibration_qc_sigma=None,
            row_qc_sigma=None,
            row_qc_abs_peak_k=None,
        )
        for line_name, config in configs.items()
    }


def apply_requested_velocity_range(
    broad_configs: dict[str, LineReductionConfig],
    requested_range_kms: tuple[float, float],
) -> dict[str, LineReductionConfig]:
    """Apply an exact user range after proving every selected line covers it."""
    requested_min, requested_max = requested_range_kms
    resolved: dict[str, LineReductionConfig] = {}
    for line_name, config in broad_configs.items():
        available_min, available_max = resolved_velocity_bounds(config)
        tolerance = max(1.0e-9, float(config.velocity_step_kms) * 1.0e-6)
        if (
            requested_min < available_min - tolerance
            or requested_max > available_max + tolerance
        ):
            raise ValueError(
                f"--velocity-range {requested_min:g}..{requested_max:g} km/s "
                f"は {line_name} の共通SDFITS帯域 "
                f"{available_min:g}..{available_max:g} km/s の外です。"
            )
        channel_count = (
            int(
                math.floor(
                    (requested_max - requested_min)
                    / float(config.velocity_step_kms)
                    + tolerance
                )
            )
            + 1
        )
        if channel_count < AUTO_VELOCITY_MIN_CHANNELS:
            raise ValueError(
                f"{line_name} の --velocity-range が狭すぎます: "
                f"{channel_count} channels < {AUTO_VELOCITY_MIN_CHANNELS}"
            )
        resolved[line_name] = replace(
            config,
            calibration_vlsrk_range_kms=(requested_min, requested_max),
            velocity_min_kms=requested_min,
            velocity_max_kms=requested_max,
        )
        print(
            f"Manual LSRK analysis grid [{line_name}]: "
            f"{requested_min:g}..{requested_max:g} km/s, "
            f"dv={config.velocity_step_kms:g} km/s, "
            f"channels={channel_count}",
            flush=True,
        )
    return resolved


def validate_linefree_ranges_for_configs(
    configs: dict[str, LineReductionConfig],
    ranges_kms: Sequence[tuple[float, float]],
) -> None:
    """Reject manual baseline windows that are outside any selected grid."""
    if not ranges_kms:
        return
    for line_name, config in configs.items():
        velocity_min, velocity_max = resolved_velocity_bounds(config)
        usable_width = 0.0
        for lower, upper in ranges_kms:
            if lower < velocity_min or upper > velocity_max:
                raise ValueError(
                    f"--line-free-range {lower:g}..{upper:g} km/s は "
                    f"{line_name} の解析帯域 "
                    f"{velocity_min:g}..{velocity_max:g} km/s の外です。"
                )
            usable_width += upper - lower
        approximate_channels = int(
            math.floor(usable_width / float(config.velocity_step_kms))
        )
        if approximate_channels <= config.baseline_poly_order:
            raise ValueError(
                f"{line_name} の手動line-free channelが不足しています: "
                f"approximately {approximate_channels} channels"
            )


def configure_astropy_iers_for_offline_use() -> None:
    """Permit bundled IERS predictions when a current table is unavailable.

    Astropy normally refuses Earth-orientation predictions older than 30 days.
    That stops the LSRK correction on an offline analysis PC.  The default
    auto-download setting is left unchanged, so an online machine can still
    obtain a current table; this only permits the bundled fallback.
    """
    try:
        from astropy.utils import iers
    except ImportError as error:
        raise RuntimeError(
            "AstropyのIERS設定を読み込めません。解析環境を確認してください。"
        ) from error
    iers.conf.auto_max_age = None


def _import_coordinate_dependencies() -> tuple[Any, Any]:
    """Import only the Astropy coordinate classes needed for map centers."""
    try:
        import astropy.units as u
        from astropy.coordinates import FK4, FK5, SkyCoord
    except ImportError as error:
        raise RuntimeError(
            "観測指示書の中心座標を読むためにAstropyが必要です。"
        ) from error
    return (u, (SkyCoord, FK4, FK5))


def discover_observation_instruction_files(data_dir: Path) -> tuple[Path, ...]:
    """Find NECST ``.obs`` instruction files below a raw-data directory."""
    data_dir = data_dir.expanduser().resolve()
    if not data_dir.is_dir():
        raise NotADirectoryError(f"rawデータのパスがディレクトリではありません: {data_dir}")
    paths = tuple(
        sorted(
            (
                path
                for path in data_dir.rglob("*")
                if path.is_file() and path.suffix.lower() == ".obs"
            ),
            key=lambda path: str(path),
        )
    )
    if not paths:
        raise FileNotFoundError(
            "rawデータディレクトリ内に観測指示書 (*.obs) が"
            f"見つかりません: {data_dir}"
        )
    return paths


def _strip_obs_toml_comment(text: str) -> str:
    """Remove an unquoted TOML comment from one value string."""
    quote: str | None = None
    escaped = False
    for index, character in enumerate(text):
        if escaped:
            escaped = False
            continue
        if character == "\\" and quote == '"':
            escaped = True
            continue
        if character in {'"', "'"}:
            if quote is None:
                quote = character
            elif quote == character:
                quote = None
            continue
        if character == "#" and quote is None:
            return text[:index].rstrip()
    return text.strip()


def _minimal_toml_value(text: str) -> Any:
    """Parse the scalar values used by NECST coordinate sections."""
    value = _strip_obs_toml_comment(text).strip()
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if value == "{}":
        return {}
    try:
        return ast.literal_eval(value)
    except (SyntaxError, ValueError) as error:
        raise RuntimeError(f"値を解釈できません: {value!r}") from error


def _load_obs_coordinate_section_without_tomllib(path: Path) -> dict[str, Any]:
    """Read just ``[coordinate]`` on Python versions without tomllib."""
    coordinate: dict[str, Any] = {}
    active_section = ""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = path.read_text(encoding="latin-1").splitlines()

    for line_number, original_line in enumerate(lines, start=1):
        line = original_line.strip()
        if not line or line.startswith("#"):
            continue
        section_match = re.fullmatch(r"\[\s*([^]]+?)\s*\]\s*(?:#.*)?", line)
        if section_match:
            active_section = section_match.group(1).strip().lower()
            continue
        if active_section != "coordinate" or "=" not in line:
            continue
        key_text, value_text = line.split("=", 1)
        key_text = key_text.strip()
        try:
            key = (
                ast.literal_eval(key_text)
                if key_text[:1] in {'"', "'"}
                else key_text
            )
            coordinate[str(key)] = _minimal_toml_value(value_text)
        except (RuntimeError, SyntaxError, ValueError) as error:
            raise RuntimeError(
                f"{path}:{line_number} のcoordinate設定を解釈できません。"
            ) from error
    return coordinate


def load_observation_coordinate_section(path: Path) -> dict[str, Any]:
    """Load the coordinate section from one NECST TOML-format ``.obs`` file."""
    if tomllib is None:
        coordinate = _load_obs_coordinate_section_without_tomllib(path)
    else:
        try:
            with path.open("rb") as obs_file:
                document = tomllib.load(obs_file)
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise RuntimeError(f"観測指示書をTOMLとして読めません: {path}") from error
        coordinate = document.get("coordinate", {})
        if not isinstance(coordinate, dict):
            raise RuntimeError(
                f"観測指示書の [coordinate] がtableではありません: {path}"
            )
    if not coordinate:
        raise RuntimeError(f"観測指示書に [coordinate] がありません: {path}")
    return dict(coordinate)


def _finite_float(value: Any, *, key: str, path: Path) -> float:
    """Convert an instruction value to a finite float with a useful error."""
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"{path}: {key} が数値ではありません: {value!r}") from error
    if not (-float("inf") < number < float("inf")):
        raise RuntimeError(f"{path}: {key} が有限値ではありません: {value!r}")
    return number


def skycoord_from_observation_instruction(path: Path) -> Any:
    """Read a NECST instruction center and return it in ICRS coordinates."""
    coordinate = load_observation_coordinate_section(path)
    lon_key = "lambda_on[deg]"
    lat_key = "beta_on[deg]"
    if lon_key not in coordinate or lat_key not in coordinate:
        raise RuntimeError(
            f"{path}: [coordinate] に {lon_key} / {lat_key} がありません。"
        )
    lon = _finite_float(coordinate[lon_key], key=lon_key, path=path)
    lat = _finite_float(coordinate[lat_key], key=lat_key, path=path)
    frame_text = str(coordinate.get("coord_sys", "J2000")).strip().upper()

    u, coordinate_classes = _import_coordinate_dependencies()
    SkyCoord, FK4, FK5 = coordinate_classes
    if frame_text in {"J2000", "FK5"}:
        source = SkyCoord(
            lon * u.deg,
            lat * u.deg,
            frame=FK5(equinox="J2000"),
        )
    elif frame_text in {"ICRS", "RADEC", "EQUATORIAL"}:
        source = SkyCoord(lon * u.deg, lat * u.deg, frame="icrs")
    elif frame_text in {"B1950", "FK4"}:
        source = SkyCoord(
            lon * u.deg,
            lat * u.deg,
            frame=FK4(equinox="B1950"),
        )
    elif frame_text in {"GALACTIC", "GAL"}:
        source = SkyCoord(l=lon * u.deg, b=lat * u.deg, frame="galactic")
    else:
        raise RuntimeError(
            f"{path}: coord_sys={frame_text!r} は時刻・観測地なしで"
            "ICRSへ変換できないため対応していません。"
        )
    return source.icrs


def read_observation_center(data_dir: Path) -> ObservationCenter:
    """Read and cross-check map centers from all usable ``.obs`` files."""
    instruction_paths = discover_observation_instruction_files(data_dir)
    valid: list[tuple[Path, Any]] = []
    failures: list[str] = []
    for path in instruction_paths:
        try:
            valid.append((path, skycoord_from_observation_instruction(path)))
        except RuntimeError as error:
            failures.append(str(error))

    if not valid:
        details = "\n  - ".join(failures)
        raise RuntimeError(
            "raw内の観測指示書から有効な天球中心座標を読めません。"
            + (f"\n  - {details}" if details else "")
        )

    u, _ = _import_coordinate_dependencies()
    reference_path, reference = valid[0]
    inconsistent: list[tuple[Path, float]] = []
    for path, center in valid[1:]:
        separation_arcsec = float(reference.separation(center).to_value(u.arcsec))
        if separation_arcsec > 1.0:
            inconsistent.append((path, separation_arcsec))
    if inconsistent:
        differences = "\n".join(
            f"  - {path}: 先頭の指示書と {separation:.3f} arcsec 異なる"
            for path, separation in inconsistent
        )
        raise RuntimeError(
            "raw内の観測指示書で中心座標が一致しません。\n"
            f"  - 基準: {reference_path}\n{differences}"
        )

    ra_deg = float(reference.ra.to_value(u.deg))
    dec_deg = float(reference.dec.to_value(u.deg))
    sources = tuple(path for path, _ in valid)
    print(
        f"Map center (ICRS): RA={ra_deg:.8f} deg, Dec={dec_deg:.8f} deg "
        f"from {len(sources)} observation instruction file(s)"
    )
    for path in sources:
        print(f"  Center source: {path}")
    if failures:
        print(
            f"Ignoring {len(failures)} .obs file(s) without a usable celestial center."
        )
    return ObservationCenter(
        coordinate=reference,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
        source_paths=sources,
    )


def _import_analysis_dependencies() -> tuple[Any, Any, Any, Any]:
    """SDFITS診断時だけ、解析ライブラリを読み込む。

    raw→SDFITS変換のプリフライトは標準ライブラリだけで実行できる
    よう、これらをモジュールのトップレベルでimportしない。
    """
    try:
        import numpy as np
        import pandas as pd
        from sd_radio_spectral_fits import fitsio
        from sd_radio_spectral_fits.axis import freq_axis_from_wcs
    except ImportError as error:
        raise RuntimeError(
            "SDFITS解析に必要なパッケージを読み込めません。"
            "sd-radio-spectral-fitsのPoetry環境でこのPythonファイルを実行してください。"
        ) from error
    return np, pd, fitsio, freq_axis_from_wcs


def _import_reduction_dependencies() -> tuple[Any, Any, Any, Any, Any]:
    """較正からScantable結合までの現行APIを遅延importする。"""
    try:
        import sd_radio_spectral_fits.baseline as baseline
        import sd_radio_spectral_fits.calibrate as calibrate
        import sd_radio_spectral_fits.fitsio as fitsio
        import sd_radio_spectral_fits.regrid_vlsrk as regrid_vlsrk
        import sd_radio_spectral_fits.scantable_utils as scantable_utils
    except ImportError as error:
        raise RuntimeError(
            "Ta*校正以降の解析に必要なsd-radio-spectral-fitsを"
            "読み込めません。Poetryの解析環境で実行してください。"
        ) from error
    return calibrate, regrid_vlsrk, baseline, scantable_utils, fitsio


def resolved_velocity_bounds(
    config: LineReductionConfig,
) -> tuple[float, float]:
    """Return a runtime-resolved velocity range or fail before reduction."""
    if (
        config.velocity_min_kms is None
        or config.velocity_max_kms is None
    ):
        raise RuntimeError(
            f"{config.line_name} のLSRK速度範囲が未解決です。"
            "SDFITS WCS/VFRAMEの自動プリフライトを先に実行してください。"
        )
    velocity_min = float(config.velocity_min_kms)
    velocity_max = float(config.velocity_max_kms)
    if (
        not math.isfinite(velocity_min)
        or not math.isfinite(velocity_max)
        or velocity_max <= velocity_min
    ):
        raise RuntimeError(
            f"{config.line_name} のLSRK速度範囲が不正です: "
            f"{velocity_min}..{velocity_max} km/s"
        )
    return velocity_min, velocity_max


def ensure_vframe_for_velocity_preflight(
    scantable: Any,
    *,
    calibrate_module: Any,
    vcorr_chunk_sec: float = 10.0,
) -> Any:
    """Populate VFRAME exactly as calibration would, without calibrating DATA.

    Converter SDFITS may omit VFRAME while still carrying the RA/DEC, time and
    NANTEN2 site metadata needed to calculate it.  The Ta* calibrator normally
    performs this calculation.  Velocity-grid preflight happens before Ta*
    calibration, so it must use the same Doppler helper explicitly instead of
    requiring a pre-existing column.
    """
    np, pd, _, _ = _import_analysis_dependencies()
    selected = scantable.copy()
    table = selected.table.copy()
    meta = dict(selected.meta or {})

    specsys_value: Any = meta.get("SPECSYS", meta.get("SSYSOBS", "TOPOCENT"))
    if "SPECSYS" in table.columns:
        finite_specsys = [
            value
            for value in table["SPECSYS"]
            if value is not None
            and str(value).strip().upper() not in {"", "NAN", "NONE"}
        ]
        if finite_specsys:
            specsys_value = finite_specsys[0]
    if isinstance(specsys_value, bytes):
        specsys_value = specsys_value.decode(errors="replace")
    specsys = str(specsys_value).strip().upper()
    if "TOPO" not in specsys:
        selected.table = table
        return selected

    for column, scale in (
        ("VFRAME", 1.0),
        ("VELOSYS", 1.0),
        ("V_CORR_KMS", 1000.0),
    ):
        if column not in table.columns:
            continue
        values = pd.to_numeric(
            table[column],
            errors="coerce",
        ).to_numpy(dtype=float)
        if bool(np.all(np.isfinite(values))):
            table["VFRAME"] = values * scale
            selected.table = table
            return selected

    required_helpers = (
        "_resolve_table_timestamps",
        "_choose_effective_coord_frame",
        "_resolve_lonlat_columns",
        "compute_vcorr_series",
    )
    missing_helpers = [
        name
        for name in required_helpers
        if not hasattr(calibrate_module, name)
    ]
    if missing_helpers:
        raise RuntimeError(
            "校正モジュールにVFRAME自動計算用APIがありません: "
            + ", ".join(missing_helpers)
        )

    timestamps = calibrate_module._resolve_table_timestamps(table)
    if timestamps is None or len(timestamps) != len(table):
        raise RuntimeError(
            "VFRAME自動計算に必要な行時刻をSDFITSから取得できません。"
        )
    timestamps = pd.DatetimeIndex(
        pd.to_datetime(timestamps, utc=True, errors="coerce")
    )
    if bool(timestamps.isna().any()):
        raise RuntimeError(
            "VFRAME自動計算に使うSDFITS行時刻に欠損があります。"
        )

    coord_frame = calibrate_module._choose_effective_coord_frame(
        table,
        None,
        meta,
    )
    lon_column, lat_column = calibrate_module._resolve_lonlat_columns(
        table,
        coord_frame,
    )
    if lon_column is None or lat_column is None:
        raise RuntimeError(
            "VFRAME自動計算に必要なRA/DECまたはGLON/GLAT列が"
            "SDFITSにありません。"
        )
    longitude = pd.to_numeric(
        table[lon_column],
        errors="coerce",
    ).to_numpy(dtype=float)
    latitude = pd.to_numeric(
        table[lat_column],
        errors="coerce",
    ).to_numpy(dtype=float)
    if not bool(
        np.all(np.isfinite(longitude))
        and np.all(np.isfinite(latitude))
    ):
        raise RuntimeError(
            "VFRAME自動計算に使う天球座標に欠損があります。"
        )

    configure_astropy_iers_for_offline_use()
    unix_seconds = np.asarray(
        (
            timestamps
            - pd.Timestamp("1970-01-01", tz="UTC")
        )
        / pd.Timedelta(seconds=1),
        dtype=float,
    )
    if not bool(np.all(np.isfinite(unix_seconds))):
        raise RuntimeError(
            "VFRAME自動計算に使う時刻をUnix秒へ変換できません。"
        )

    should_decimate = (
        float(vcorr_chunk_sec) > 0.0
        and len(table) > 2
        and unix_seconds[-1] > unix_seconds[0]
    )
    if should_decimate:
        duration = float(unix_seconds[-1] - unix_seconds[0])
        number_of_steps = max(
            1,
            int(math.ceil(duration / float(vcorr_chunk_sec))),
        )
        grid_times = np.linspace(
            unix_seconds[0],
            unix_seconds[-1],
            num=number_of_steps + 1,
        )
        sample_indices = np.clip(
            np.unique(np.searchsorted(unix_seconds, grid_times)),
            0,
            len(table) - 1,
        )
        sparse_vcorr_kms = calibrate_module.compute_vcorr_series(
            times=timestamps[sample_indices],
            ra_deg=longitude[sample_indices],
            dec_deg=latitude[sample_indices],
            meta=meta,
            coord_frame=coord_frame,
        )
        vcorr_kms = np.interp(
            unix_seconds,
            unix_seconds[sample_indices],
            sparse_vcorr_kms,
        )
    else:
        vcorr_kms = calibrate_module.compute_vcorr_series(
            times=timestamps,
            ra_deg=longitude,
            dec_deg=latitude,
            meta=meta,
            coord_frame=coord_frame,
        )
    vcorr_kms = np.asarray(vcorr_kms, dtype=float)
    if not bool(np.all(np.isfinite(vcorr_kms))):
        raise RuntimeError(
            "RA/Dec・時刻・観測地点から計算したVFRAMEが非有限です。"
        )
    table["VFRAME"] = vcorr_kms * 1000.0
    selected.table = table
    print(
        "Velocity preflight: computed row VFRAME from "
        f"{coord_frame} coordinates, timestamps and SDFITS site metadata "
        f"(rows={len(table)}, samples="
        f"{len(sample_indices) if should_decimate else len(table)}, "
        f"min/median/max={float(np.min(vcorr_kms)):.6g}/"
        f"{float(np.median(vcorr_kms)):.6g}/"
        f"{float(np.max(vcorr_kms)):.6g} km/s)",
        flush=True,
    )
    return selected


def resolve_observation_velocity_configs(
    products: Sequence[ConversionProduct],
) -> dict[str, LineReductionConfig]:
    """Resolve one common, source-independent LSRK grid per spectral line.

    The converter writes every configured frequency-axis channel.  Here each SDFITS WCS
    and row-wise VFRAME are inspected without materializing a regridded data
    matrix.  The intersection of the available IF coverages is quantized
    inward to the requested output channel spacing.  Consequently every IF
    in a line has the same grid and can be merged safely, while no systemic
    source velocity is assumed.
    """
    np, _, _, _ = _import_analysis_dependencies()
    calibrate, regrid_vlsrk, _, _, fitsio = (
        _import_reduction_dependencies()
    )
    products_by_line: dict[str, list[ConversionProduct]] = {
        config.line_name: [] for config in LINE_REDUCTION_CONFIGS
    }
    for product in products:
        if product.line_name not in products_by_line:
            raise RuntimeError(
                f"LSRK速度範囲を決められない未定義の輝線です: "
                f"{product.line_name}"
            )
        products_by_line[product.line_name].append(product)

    resolved: dict[str, LineReductionConfig] = {}
    for template in LINE_REDUCTION_CONFIGS:
        line_products = products_by_line[template.line_name]
        if not line_products:
            continue
        velocity_step = float(template.velocity_step_kms)
        if not math.isfinite(velocity_step) or velocity_step <= 0.0:
            raise RuntimeError(
                f"{template.line_name} の速度チャンネル幅が不正です: "
                f"{template.velocity_step_kms}"
            )

        coverages: list[tuple[str, float, float, int]] = []
        for product in line_products:
            scantable = fitsio.read_scantable(str(product.path))
            table = scantable.table
            use = ~_flagged_rows(table)
            if "OBSMODE" in table.columns:
                use &= observation_modes(table) == "ON"
            if not bool(np.any(use)):
                raise RuntimeError(
                    f"{template.line_name}/{product.stream_name} の"
                    "LSRK範囲を決める有効なON行がありません。"
                )
            selected = scantable.copy()
            selected.table = table.loc[use].reset_index(drop=True)
            if isinstance(scantable.data, list):
                selected.data = [
                    scantable.data[index]
                    for index in np.flatnonzero(use)
                ]
            else:
                selected.data = np.asarray(scantable.data)[use]
            selected = ensure_vframe_for_velocity_preflight(
                selected,
                calibrate_module=calibrate,
                vcorr_chunk_sec=10.0,
            )
            standardizer = regrid_vlsrk.Standardizer(
                selected,
                target_grid=None,
                v_corr_col="VFRAME",
                auto_grid_mode="legacy_envelope",
                auto_grid_anchor_kms=0.0,
            )
            grid = standardizer.auto_determine_grid(dv=velocity_step)
            nchan = int(grid.nchan)
            first = float(grid.v0_kms)
            last = first + (nchan - 1) * float(grid.dv_kms)
            coverage_min = min(first, last)
            coverage_max = max(first, last)
            if (
                nchan < 2
                or not math.isfinite(coverage_min)
                or not math.isfinite(coverage_max)
                or coverage_max <= coverage_min
            ):
                raise RuntimeError(
                    f"{template.line_name}/{product.stream_name} の"
                    "SDFITSから有効なLSRK範囲を決定できません。"
                )
            coverages.append(
                (
                    product.stream_name,
                    coverage_min,
                    coverage_max,
                    nchan,
                )
            )

        common_min = max(item[1] for item in coverages)
        common_max = min(item[2] for item in coverages)
        edge_guard = (
            AUTO_VELOCITY_EDGE_GUARD_CHANNELS * velocity_step
        )
        guarded_min = common_min + edge_guard
        guarded_max = common_max - edge_guard
        tolerance = max(1.0e-10, velocity_step * 1.0e-9)
        velocity_min = (
            math.ceil((guarded_min - tolerance) / velocity_step)
            * velocity_step
        )
        velocity_max = (
            math.floor((guarded_max + tolerance) / velocity_step)
            * velocity_step
        )
        output_nchan = (
            int(round((velocity_max - velocity_min) / velocity_step)) + 1
        )
        if (
            velocity_max <= velocity_min
            or output_nchan < AUTO_VELOCITY_MIN_CHANNELS
        ):
            details = ", ".join(
                f"{stream}={vmin:.6g}..{vmax:.6g}({nchan}ch)"
                for stream, vmin, vmax, nchan in coverages
            )
            raise RuntimeError(
                f"{template.line_name} の全IFに共通するLSRK帯域が"
                f"不足しています: {details}"
            )

        runtime_config = replace(
            template,
            calibration_vlsrk_range_kms=(
                velocity_min,
                velocity_max,
            ),
            velocity_min_kms=velocity_min,
            velocity_max_kms=velocity_max,
        )
        resolved[template.line_name] = runtime_config
        print(
            f"Automatic common LSRK grid [{template.line_name}]: "
            f"{velocity_min:.6g}..{velocity_max:.6g} km/s, "
            f"dv={velocity_step:.6g} km/s, channels={output_nchan}; "
            "source=WCS+row-VFRAME intersection; "
            f"edge_guard={AUTO_VELOCITY_EDGE_GUARD_CHANNELS} channels",
            flush=True,
        )
        for stream, coverage_min, coverage_max, nchan in coverages:
            print(
                f"  {stream}: available="
                f"{coverage_min:.6g}..{coverage_max:.6g} km/s "
                f"({nchan} auto-grid channels)",
                flush=True,
            )
    if not resolved:
        raise RuntimeError(
            "LSRK速度範囲を自動決定できるSDFITSがありません。"
        )
    return resolved


def calibrate_if_product(
    product: ConversionProduct,
    config: LineReductionConfig,
) -> Any:
    """1 IFのraw SDFITSをTa*校正する。"""
    calibrate, _, _, _, fitsio = _import_reduction_dependencies()
    if product.line_name != config.line_name:
        raise RuntimeError(
            f"輝線設定が一致しません: "
            f"product={product.line_name}, config={config.line_name}"
        )
    if product.stream_name not in config.stream_names:
        raise RuntimeError(
            f"{config.line_name} の対象外IFです: {product.stream_name}"
        )
    if not product.path.is_file():
        raise FileNotFoundError(f"SDFITSが存在しません: {product.path}")

    raw_scantable = fitsio.read_scantable(str(product.path))
    if "OBSMODE" not in raw_scantable.table.columns:
        raise RuntimeError(f"SDFITSにOBSMODE列がありません: {product.path}")
    configure_astropy_iers_for_offline_use()
    print(
        f"Calibrating {product.stream_name} [{product.line_name}] to Ta* ...",
        flush=True,
    )
    if config.calibration_qc_sigma is not None:
        print(
            "Applying receiver-reference QC: "
            f"sigma={config.calibration_qc_sigma:g}, FLAGROW=True "
            f"for {product.line_name}/{product.stream_name}",
            flush=True,
        )
    return calibrate.run_tastar_calibration(
        input_data=raw_scantable,
        vlsrk_range_kms=config.calibration_vlsrk_range_kms,
        vcorr_chunk_sec=10,
        dtype="float32",
        qc_sigma=config.calibration_qc_sigma,
        qc_apply_flagrow=(config.calibration_qc_sigma is not None),
        verbose=True,
    )


def regrid_and_subtract_baseline(
    calibrated_scantable: Any,
    config: LineReductionConfig,
    *,
    linefree_ranges_kms: Sequence[tuple[float, float]] = (),
) -> Any:
    """Regrid to LSRK and fit rows in automatic or manual line-free data."""
    _, regrid_vlsrk, baseline, _, _ = _import_reduction_dependencies()
    velocity_min, velocity_max = resolved_velocity_bounds(config)
    velocity_scantable = regrid_vlsrk.run_velocity_regrid(
        input_data=calibrated_scantable,
        vmin_kms=velocity_min,
        vmax_kms=velocity_max,
        dv_kms=config.velocity_step_kms,
        overwrite=True,
    )
    manual_linefree = tuple(linefree_ranges_kms)
    if manual_linefree:
        line_windows = None
        baseline_windows = [
            f"{lower:g}:{upper:g}"
            for lower, upper in manual_linefree
        ]
        baseline_source = "manual line-free windows"
    else:
        line_windows = detect_row_baseline_signal_windows(
            velocity_scantable,
            config=config,
        )
        # vwin=[] has different empty-window semantics in the package's fit
        # and QC paths.  An explicit full span is required for line_vwin to
        # be subtracted reliably.  This is not a target-specific window.
        baseline_windows = [f"{velocity_min:g}:{velocity_max:g}"]
        baseline_source = "full analysis band minus auto-detected signal"
    row_qc_enabled = (
        config.row_qc_sigma is not None
        or config.row_qc_abs_peak_k is not None
    )
    if row_qc_enabled:
        print(
            "Applying 1LU OTF gross-row QC before gridding: "
            f"diff-MAD sigma={config.row_qc_sigma}, "
            f"absolute peak={config.row_qc_abs_peak_k} K, "
            "diff-MAD scope=automatically detected line-free channels, "
            "absolute-peak scope=contiguous analysis span, FLAGROW=True",
            flush=True,
        )
    if row_qc_enabled:
        print(
            f"Row baseline and gross-row QC [{config.line_name}]: "
            f"source={baseline_source}; v17-compatible single pass; "
            "absolute-peak QC sees the selected span",
            flush=True,
        )
        return baseline.run_baseline_fit(
            input_data=velocity_scantable,
            vwin=baseline_windows,
            line_vwin=line_windows or None,
            poly_order=config.baseline_poly_order,
            iter_max=config.baseline_clip_iterations,
            iter_sigma=config.baseline_clip_sigma,
            qc_sigma=config.row_qc_sigma,
            qc_abs_peak_k=config.row_qc_abs_peak_k,
            # qc_sigma is evaluated only in the detected line-free windows.
            # qc_span intentionally includes gaps between those windows so
            # large dump-local spurs are still rejected even when the global
            # detector labels their velocity as an artifact/signal window.
            qc_abs_peak_scope="qc_span",
            qc_apply_flagrow=True,
            overwrite=True,
        )

    print(
        f"Row baseline [{config.line_name}]: {baseline_source}, "
        f"{config.baseline_clip_sigma:g}-sigma clipping x "
        f"{config.baseline_clip_iterations}, polynomial order "
        f"{config.baseline_poly_order}",
        flush=True,
    )
    return baseline.run_baseline_fit(
        input_data=velocity_scantable,
        vwin=baseline_windows,
        line_vwin=line_windows or None,
        poly_order=config.baseline_poly_order,
        iter_max=config.baseline_clip_iterations,
        iter_sigma=config.baseline_clip_sigma,
        qc_sigma=None,
        qc_abs_peak_k=None,
        qc_abs_peak_scope="qc_window",
        qc_apply_flagrow=False,
        overwrite=True,
    )


def _contiguous_channel_runs(
    channels: Sequence[int],
) -> list[tuple[int, int]]:
    """Return inclusive contiguous runs from an arbitrary channel sequence."""
    ordered = sorted({int(channel) for channel in channels})
    if not ordered:
        return []
    runs: list[tuple[int, int]] = []
    start = previous = ordered[0]
    for channel in ordered[1:]:
        if channel == previous + 1:
            previous = channel
            continue
        runs.append((start, previous))
        start = previous = channel
    runs.append((start, previous))
    return runs


def _repair_selected_recurrent_negative_channels(
    scantable: Any,
    promoted_channels: Sequence[int],
    *,
    max_width: int,
) -> tuple[Any, tuple[int, ...], dict[int, float]]:
    """Interpolate only recurrent, negative narrow channels in all rows.

    ``sd-radio-spectral-fits.spur`` also repairs dump-local detections.  At
    this stage those local repairs are intentionally not used: 1LU's gross
    rows have already been rejected, and changing additional isolated samples
    would make the final product harder to audit.  A promoted run is retained
    only when its mean bridge residual is negative, matching the known 1LU
    backend dip without deleting positive astronomical emission.
    """
    import numpy as np

    if not isinstance(scantable.data, np.ndarray):
        raise TypeError(
            "1LU post-QC spur repair supports only a 2-D numpy Scantable.data."
        )
    data_in = np.asarray(scantable.data)
    if data_in.ndim != 2:
        raise ValueError(
            "1LU post-QC spur repair expected 2-D data; "
            f"got shape={data_in.shape!r}."
        )

    nrow, nchan = data_in.shape
    data_work = np.asarray(data_in, dtype=float)
    accepted_runs: list[tuple[int, int]] = []
    residual_by_channel: dict[int, float] = {}
    for start, stop in _contiguous_channel_runs(promoted_channels):
        width = stop - start + 1
        if (
            width > int(max_width)
            or start <= 0
            or stop >= nchan - 1
        ):
            continue
        left = data_work[:, start - 1]
        right = data_work[:, stop + 1]
        span = float(stop - start + 2)
        run_residuals: list[Any] = []
        for channel in range(start, stop + 1):
            fraction = float(channel - start + 1) / span
            bridge = left + fraction * (right - left)
            residual = data_work[:, channel] - bridge
            finite = np.isfinite(residual)
            mean_residual = (
                float(np.nanmean(residual[finite]))
                if bool(np.any(finite))
                else float("nan")
            )
            residual_by_channel[channel] = mean_residual
            run_residuals.append(residual)
        stacked = np.column_stack(run_residuals)
        finite_run = np.isfinite(stacked)
        mean_run_residual = (
            float(np.nanmean(stacked[finite_run]))
            if bool(np.any(finite_run))
            else float("nan")
        )
        if np.isfinite(mean_run_residual) and mean_run_residual < 0.0:
            accepted_runs.append((start, stop))

    repaired_channels = tuple(
        channel
        for start, stop in accepted_runs
        for channel in range(start, stop + 1)
    )
    if not repaired_channels:
        return scantable.copy(), repaired_channels, residual_by_channel

    data_out = data_work.copy()
    for start, stop in accepted_runs:
        left = data_work[:, start - 1]
        right = data_work[:, stop + 1]
        span = float(stop - start + 2)
        for channel in range(start, stop + 1):
            fraction = float(channel - start + 1) / span
            bridge = left + fraction * (right - left)
            finite_bridge = np.isfinite(left) & np.isfinite(right)
            data_out[finite_bridge, channel] = bridge[finite_bridge]

    repaired = scantable.copy()
    original_dtype = data_in.dtype
    if np.issubdtype(original_dtype, np.floating):
        repaired.data = data_out.astype(original_dtype, copy=False)
    else:
        repaired.data = data_out
    history = dict(repaired.history or {})
    history["post_qc_spur_enabled"] = True
    history["post_qc_spur_stage"] = "after_gross_row_qc_and_baseline"
    history["post_qc_spur_repaired_channels"] = json.dumps(
        list(repaired_channels)
    )
    history["post_qc_spur_mean_bridge_residual_k"] = json.dumps(
        {
            str(channel): residual_by_channel[channel]
            for channel in repaired_channels
        },
        sort_keys=True,
    )
    repaired.history = history
    return repaired, repaired_channels, residual_by_channel


def _post_qc_weighted_mean_spur_candidates(
    scantable: Any,
    *,
    nsigma: float,
    max_width: int,
) -> tuple[tuple[int, ...], Any, Any, float, int]:
    """Detect a narrow negative 1LU artifact in the weighted mean spectrum.

    The remaining backend dip can be confined to fewer than 5% of retained
    dumps, so a per-row recurrence threshold misses it even though it is
    highly significant after time integration. Detection here uses the same
    integration-time weighting as diagnostics and accepts only negative
    1--``max_width`` channel runs above a robust local-residual threshold.
    """
    import numpy as np

    if not isinstance(scantable.data, np.ndarray):
        raise TypeError(
            "1LU weighted-mean spur detection supports only a 2-D "
            "numpy Scantable.data."
        )
    spectra = np.asarray(scantable.data, dtype=float)
    if spectra.ndim != 2:
        raise ValueError(
            "1LU weighted-mean spur detection expected 2-D data; "
            f"got shape={spectra.shape!r}."
        )
    nrow, nchan = spectra.shape
    if len(scantable.table) != nrow:
        raise ValueError(
            "1LU weighted-mean spur detection row mismatch: "
            f"table={len(scantable.table)}, data={nrow}."
        )
    if nchan < 7:
        raise ValueError(
            "1LU weighted-mean spur detection requires at least 7 channels; "
            f"got {nchan}."
        )

    table = scantable.table

    def normalized_text(value: Any) -> str:
        if isinstance(value, bytes):
            value = value.decode(errors="replace")
        return str(value).strip().upper()

    valid_rows = np.ones(nrow, dtype=bool)
    if "FLAGROW" in table.columns:
        flagged = np.asarray(
            [
                normalized_text(value)
                in {"TRUE", "T", "1", "YES", "Y", "ON"}
                for value in table["FLAGROW"]
            ],
            dtype=bool,
        )
        valid_rows &= ~flagged
    if "OBSMODE" in table.columns:
        modes = np.asarray(
            [normalized_text(value) for value in table["OBSMODE"]],
            dtype=object,
        )
        on_rows = modes == "ON"
        if bool(np.any(valid_rows & on_rows)):
            valid_rows &= on_rows

    exposure_column = next(
        (
            column
            for column in ("EXPOSURE", "INTTIME", "DUR")
            if column in table.columns
        ),
        None,
    )
    if exposure_column is None:
        raise RuntimeError(
            "1LU weighted-mean spur detection requires "
            "EXPOSURE/INTTIME/DUR."
        )
    try:
        weights = np.asarray(
            [float(value) for value in table[exposure_column]],
            dtype=float,
        )
    except (TypeError, ValueError) as error:
        raise RuntimeError(
            f"{exposure_column}を積分時間として数値化できません。"
        ) from error
    valid_rows &= np.isfinite(weights) & (weights > 0.0)
    used_rows = int(np.count_nonzero(valid_rows))
    if used_rows == 0:
        raise RuntimeError(
            "1LU weighted-mean spur detection has no usable ON rows."
        )

    selected = spectra[valid_rows]
    selected_weights = weights[valid_rows, None]
    finite = (
        np.isfinite(selected)
        & np.isfinite(selected_weights)
        & (selected_weights > 0.0)
    )
    numerator = np.sum(
        np.where(finite, selected * selected_weights, 0.0),
        axis=0,
    )
    denominator = np.sum(
        np.where(finite, selected_weights, 0.0),
        axis=0,
    )
    weighted_mean = np.full(nchan, np.nan, dtype=float)
    np.divide(
        numerator,
        denominator,
        out=weighted_mean,
        where=denominator > 0.0,
    )

    local_residual = np.full(nchan, np.nan, dtype=float)
    for channel in range(2, nchan - 2):
        window = weighted_mean[channel - 2:channel + 3]
        finite_window = window[np.isfinite(window)]
        if finite_window.size >= 3 and np.isfinite(weighted_mean[channel]):
            local_residual[channel] = (
                weighted_mean[channel] - float(np.nanmedian(finite_window))
            )

    finite_residual = local_residual[np.isfinite(local_residual)]
    if finite_residual.size == 0:
        raise RuntimeError(
            "1LU weighted-mean spur detection has no finite local residual."
        )
    residual_center = float(np.nanmedian(finite_residual))
    residual_mad = float(
        np.nanmedian(np.abs(finite_residual - residual_center))
    )
    robust_sigma = 1.4826 * residual_mad
    if not np.isfinite(robust_sigma) or robust_sigma <= 0.0:
        robust_sigma = float(np.nanstd(finite_residual))
    if not np.isfinite(robust_sigma) or robust_sigma <= 0.0:
        raise RuntimeError(
            "1LU weighted-mean spur detection could not estimate noise."
        )

    negative = np.flatnonzero(
        local_residual
        < (residual_center - float(nsigma) * robust_sigma)
    )
    accepted_runs = [
        (start, stop)
        for start, stop in _contiguous_channel_runs(negative)
        if (
            stop - start + 1 <= int(max_width)
            and start > 0
            and stop < nchan - 1
        )
    ]
    channels = tuple(
        channel
        for start, stop in accepted_runs
        for channel in range(start, stop + 1)
    )
    return (
        channels,
        weighted_mean,
        local_residual,
        robust_sigma,
        used_rows,
    )


def repair_1lu_recurrent_spur_after_row_qc(
    reduced_scantable: Any,
    product: ConversionProduct,
    *,
    repair: bool = True,
) -> Any:
    """Detect the residual 1LU dip and optionally repair its values."""
    if product.stream_name != "1LU":
        return reduced_scantable

    (
        promoted_channels,
        weighted_mean,
        local_residual,
        robust_sigma,
        used_rows,
    ) = _post_qc_weighted_mean_spur_candidates(
        reduced_scantable,
        nsigma=POST_QC_SPUR_NSIGMA,
        max_width=POST_QC_SPUR_MAX_WIDTH_CHANNELS,
    )

    if repair:
        repaired, repaired_channels, residuals = (
            _repair_selected_recurrent_negative_channels(
                reduced_scantable,
                promoted_channels,
                max_width=POST_QC_SPUR_MAX_WIDTH_CHANNELS,
            )
        )
    else:
        repaired = reduced_scantable.copy()
        repaired_channels = ()
        residuals = {}
    history = dict(repaired.history or {})
    history["post_qc_spur_detector"] = (
        "exposure_weighted_mean_local_median"
    )
    history["post_qc_spur_nsigma"] = POST_QC_SPUR_NSIGMA
    history["post_qc_spur_max_width"] = POST_QC_SPUR_MAX_WIDTH_CHANNELS
    history["post_qc_spur_weighted_mean_rows"] = used_rows
    history["post_qc_spur_weighted_mean_robust_sigma_k"] = robust_sigma
    history["post_qc_spur_mode"] = "repair" if repair else "flag"
    history["post_qc_spur_enabled"] = bool(repair)
    history["post_qc_spur_promoted_candidates"] = json.dumps(
        list(promoted_channels)
    )
    history["post_qc_spur_weighted_mean_k"] = json.dumps(
        {
            str(channel): float(weighted_mean[channel])
            for channel in promoted_channels
        },
        sort_keys=True,
    )
    history["post_qc_spur_weighted_mean_local_residual_k"] = json.dumps(
        {
            str(channel): float(local_residual[channel])
            for channel in promoted_channels
        },
        sort_keys=True,
    )
    repaired.history = history

    formatted_residuals = ", ".join(
        f"{channel}:{float(local_residual[channel]):+.4g} K"
        for channel in promoted_channels
    )
    print(
        "[SPUR post-QC] 1LU exposure-weighted-mean narrow-negative "
        f"detector after gross-row rejection: rows={used_rows}, "
        f"robust_sigma={robust_sigma:.6g} K, "
        f"candidates={list(promoted_channels)}, "
        f"local_residuals=[{formatted_residuals or 'none'}], "
        f"mode={'repair' if repair else 'flag'}, "
        f"negative_repaired={list(repaired_channels)}",
        flush=True,
    )
    if not repair and promoted_channels:
        print(
            "[SPUR post-QC] Candidate channels were recorded without "
            "interpolation (--spur-mode flag).",
            flush=True,
        )
    elif not repaired_channels:
        print(
            "[SPUR post-QC] No recurrent negative 1LU channel met the "
            "automatic repair conditions; data were left unchanged.",
            flush=True,
        )
    return repaired


def apply_manual_beam_relative_scale(
    calibrated_scantable: Any,
    product: ConversionProduct,
    *,
    beam_response_ratios: Mapping[str, Mapping[int, float]] | None = None,
) -> None:
    """Scale each polarization to its beam-2 response using FDNUM."""
    if product.stream_name == "1LU":
        return
    stream_match = re.fullmatch(r"\d+([LR])[UL]", product.stream_name)
    if stream_match is None:
        raise RuntimeError(
            f"相対強度補正用にIF名を解釈できません: {product.stream_name}"
        )
    polarization = stream_match.group(1)
    response_ratios = effective_beam_response_ratios(
        beam_response_ratios
    )[polarization]

    table = calibrated_scantable.table
    missing_columns = [
        column
        for column in RELATIVE_SCALE_KEY_COLUMNS
        if column not in table.columns
    ]
    if missing_columns:
        raise RuntimeError(
            f"{product.stream_name} [{product.line_name}] に相対強度係数の"
            "照合列がありません: " + ", ".join(missing_columns)
        )
    observed_fdnums = set(table["FDNUM"].drop_duplicates().tolist())
    unmapped_fdnums = observed_fdnums - set(response_ratios)
    if unmapped_fdnums:
        examples = sorted(unmapped_fdnums, key=str)[:8]
        raise RuntimeError(
            f"{product.stream_name} [{product.line_name}] に手入力の"
            f"{polarization}偏波ビーム相対応答比が未定義の行があります。"
            f" key_columns={RELATIVE_SCALE_KEY_COLUMNS}, "
            f"未定義FDNUM例={examples}"
        )
    active_scale_map = {
        fdnum: 1.0 / response_ratios[fdnum]
        for fdnum in observed_fdnums
    }
    _, _, _, scantable_utils, _ = _import_reduction_dependencies()
    scale_summary = ", ".join(
        f"FDNUM={fdnum}: response_ratio={response_ratios[fdnum]:.15g}, "
        f"multiplier={active_scale_map[fdnum]:.15g}"
        for fdnum in sorted(observed_fdnums)
    )
    print(
        f"Applying manual beam scale to {product.stream_name} "
        f"(polarization={polarization}, keys={RELATIVE_SCALE_KEY_COLUMNS}): "
        f"{scale_summary}",
        flush=True,
    )
    scantable_utils.apply_relative_scale(
        calibrated_scantable,
        active_scale_map,
        key_columns=RELATIVE_SCALE_KEY_COLUMNS,
        strict=True,
        invalidate_derived=True,
        verbose=True,
    )


def reduce_if_product(
    product: ConversionProduct,
    config: LineReductionConfig,
    output_directory: Path,
    *,
    linefree_ranges_kms: Sequence[tuple[float, float]] = (),
    spur_mode: str = "flag",
    beam_response_ratios: Mapping[str, Mapping[int, float]] | None = None,
) -> ReducedIfProduct:
    """1 IFの校正・速度再グリッド・baseline減算を実行して保存する。"""
    _, _, _, _, fitsio = _import_reduction_dependencies()
    calibrated_scantable = calibrate_if_product(product, config)
    apply_manual_beam_relative_scale(
        calibrated_scantable,
        product,
        beam_response_ratios=beam_response_ratios,
    )
    reduced_scantable = regrid_and_subtract_baseline(
        calibrated_scantable,
        config,
        linefree_ranges_kms=linefree_ranges_kms,
    )
    if spur_mode in {"flag", "repair"}:
        reduced_scantable = repair_1lu_recurrent_spur_after_row_qc(
            reduced_scantable,
            product,
            repair=(spur_mode == "repair"),
        )

    output_directory.mkdir(parents=True, exist_ok=True)
    output_path = output_directory / f"{product.path.stem}-TaStar-vlsrk-bsl.fits"
    fitsio.write_scantable(
        str(output_path),
        reduced_scantable,
        overwrite=True,
    )
    print(f"Saved: {output_path}")
    return ReducedIfProduct(
        source=product,
        scantable=reduced_scantable,
        path=output_path,
    )


def reduce_all_lines(
    products: Sequence[ConversionProduct],
    output_directory: Path,
    observation_name: str,
    runtime_configs: dict[str, LineReductionConfig],
    *,
    linefree_ranges_kms: Sequence[tuple[float, float]] = (),
    spur_mode: str = "flag",
    beam_response_ratios: Mapping[str, Mapping[int, float]] | None = None,
) -> list[ReducedLineProduct]:
    """全IFを処理し、各J=1-0輝線で利用可能IFを一つに結合する。"""
    _, _, _, scantable_utils, fitsio = _import_reduction_dependencies()
    if not products:
        raise RuntimeError("校正できるSDFITSがありません。")

    seen: set[tuple[str, str]] = set()
    reduced_by_line: dict[str, list[ReducedIfProduct]] = {
        line_name: [] for line_name in runtime_configs
    }
    for product in products:
        key = (product.line_name, product.stream_name)
        if key in seen:
            raise RuntimeError(
                f"同じ輝線/IFのSDFITSが重複しています: {key}"
            )
        seen.add(key)
        try:
            config = runtime_configs[product.line_name]
        except KeyError as error:
            raise RuntimeError(
                f"LSRK速度範囲が未解決の輝線です: {product.line_name}"
            ) from error
        reduced = reduce_if_product(
            product,
            config,
            output_directory,
            linefree_ranges_kms=linefree_ranges_kms,
            spur_mode=spur_mode,
            beam_response_ratios=beam_response_ratios,
        )
        reduced_by_line[product.line_name].append(reduced)

    results: list[ReducedLineProduct] = []
    for template in LINE_REDUCTION_CONFIGS:
        config = runtime_configs.get(template.line_name)
        if config is None:
            continue
        stream_order = {name: index for index, name in enumerate(config.stream_names)}
        individual = tuple(
            sorted(
                reduced_by_line[config.line_name],
                key=lambda item: stream_order[item.stream_name],
            )
        )
        if not individual:
            print(f"Skipping reduction group {config.line_name}: usable IF is absent.")
            continue

        combined_scantable = None
        combined_path = None
        if config.make_combined:
            print(
                f"Combining {len(individual)} available IFs for {config.line_name}: "
                + ", ".join(item.stream_name for item in individual),
                flush=True,
            )
            combined_scantable = scantable_utils.merge_scantables(
                [item.scantable for item in individual],
                sort_by_time=False,
                shift_scan_id=False,
            )
            combined_path = output_directory / (
                f"{observation_name}-{config.output_label}-COMBINED-TaStar-vlsrk-bsl.fits"
            )
            fitsio.write_scantable(
                str(combined_path),
                combined_scantable,
                overwrite=True,
            )
            print(f"Saved: {combined_path}")

        results.append(
            ReducedLineProduct(
                config=config,
                individual_ifs=individual,
                combined_scantable=combined_scantable,
                combined_path=combined_path,
            )
        )
    return results


def _import_mapping_dependencies() -> tuple[Any, Any, Any]:
    """マップ範囲計算とOTF griddingの現行APIを遅延importする。"""
    try:
        import sd_radio_spectral_fits.map_3d as map_3d
        import sd_radio_spectral_fits.scantable_utils as scantable_utils
        from sd_radio_spectral_fits.map_3d.wcs_proj import project_to_plane
    except ImportError as error:
        raise RuntimeError(
            "マップ作成に必要なsd-radio-spectral-fits.map_3dを読み込めません。"
        ) from error
    return map_3d, scantable_utils, project_to_plane


def gridder_icrs_offsets(
    scantable: Any,
    *,
    ref_coord: Any,
) -> tuple[Any, Any]:
    """OTFグリッダーと同じ投影関数でICRSオフセットを計算する。"""
    np, pd, _, _ = _import_analysis_dependencies()
    _, _, project_to_plane = _import_mapping_dependencies()
    table = scantable.table
    missing = [name for name in ("RA", "DEC") if name not in table.columns]
    if missing:
        raise RuntimeError(
            "ICRSマップに必要な座標列がありません: "
            + ", ".join(missing)
        )
    if not hasattr(ref_coord, "icrs"):
        raise RuntimeError("マップ中心座標をICRSへ変換できません。")
    reference = ref_coord.icrs
    lon0 = float(reference.ra.deg)
    lat0 = float(reference.dec.deg)
    lon = pd.to_numeric(table["RA"], errors="coerce").to_numpy(float)
    lat = pd.to_numeric(table["DEC"], errors="coerce").to_numpy(float)
    x, y = project_to_plane(
        lon,
        lat,
        lon0,
        lat0,
        projection="SFL",
    )
    return np.asarray(x, dtype=float), np.asarray(y, dtype=float)


def _import_map_baseline_dependency() -> Any:
    """Import the library's automatic 3-D line-free baseline module."""
    try:
        import sd_radio_spectral_fits.map_3d.baseline_subtraction as map_baseline
    except ImportError as error:
        raise RuntimeError(
            "3次元マップの自動line-free検出モジュールを読み込めません。"
        ) from error
    return map_baseline


def _contiguous_mask_windows(axis: Any, mask: Any) -> list[str]:
    """Convert true runs on a spectral axis to ``lo:hi`` window strings."""
    np, _, _, _ = _import_analysis_dependencies()
    values = np.asarray(axis, dtype=float).reshape(-1)
    selected = np.asarray(mask, dtype=bool).reshape(-1)
    if values.shape != selected.shape:
        raise ValueError(
            "自動信号maskと速度軸の長さが一致しません: "
            f"axis={values.shape}, mask={selected.shape}"
        )
    selected &= np.isfinite(values)
    indices = np.flatnonzero(selected)
    if indices.size == 0:
        return []
    split_points = np.flatnonzero(np.diff(indices) > 1) + 1
    runs = np.split(indices, split_points)
    windows: list[str] = []
    for run in runs:
        lo = float(min(values[int(run[0])], values[int(run[-1])]))
        hi = float(max(values[int(run[0])], values[int(run[-1])]))
        windows.append(f"{lo:.10g}:{hi:.10g}")
    return windows


def spectral_axis_in_display_unit(
    scantable: Any,
    *,
    nchan: int | None = None,
) -> tuple[Any, str]:
    """Build the common regridded spectral axis in GHz or km/s."""
    np, _, _, _ = _import_analysis_dependencies()
    if nchan is None:
        nchan = int(rectangular_spectral_data(scantable.data).shape[1])
    else:
        nchan = int(nchan)
        if nchan <= 0:
            raise ValueError("スペクトル軸のチャンネル数は1以上が必要です。")
    scale, display_unit = _spectral_display_scale(scantable)
    metadata = row_spectral_wcs(scantable, row_index=0)
    try:
        crval1 = float(metadata["CRVAL1"])
        crpix1 = float(metadata.get("CRPIX1", 1.0))
        cdelt1 = float(metadata["CDELT1"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(
            "SDFITSのCRVAL1/CDELT1/CRPIX1からスペクトル軸を作れません。"
        ) from error
    channel = np.arange(nchan, dtype=float)
    axis = (
        crval1 + ((channel + 1.0) - crpix1) * cdelt1
    ) * scale
    if not np.all(np.isfinite(axis)):
        raise RuntimeError("自動line-free検出用のスペクトル軸が非有限です。")
    return axis, display_unit


def detect_row_baseline_signal_windows(
    scantable: Any,
    *,
    config: LineReductionConfig,
) -> list[str]:
    """Detect target-independent global signal windows from ON spectra.

    Median aggregation finds widespread emission, while upper/lower
    conservative quantiles retain spatially localized emission or absorption.
    The returned windows are excluded from every row's polynomial fit.
    """
    np, _, _, _ = _import_analysis_dependencies()
    map_baseline = _import_map_baseline_dependency()
    spectra = rectangular_spectral_data(scantable.data)
    if len(scantable.table) != spectra.shape[0]:
        raise RuntimeError(
            "自動line-free検出時にtableとDATAの行数が一致しません。"
        )
    use = ~_flagged_rows(scantable.table)
    if "OBSMODE" in scantable.table.columns:
        use &= observation_modes(scantable.table) == "ON"
    use &= np.any(np.isfinite(spectra), axis=1)
    if not np.any(use):
        raise RuntimeError(
            f"{config.line_name} の自動line-free検出に使えるON行がありません。"
        )

    velocity_axis, axis_unit = spectral_axis_in_display_unit(
        scantable,
        nchan=spectra.shape[1],
    )
    if axis_unit != "km/s":
        raise RuntimeError(
            "行ベースライン前の自動信号検出は速度再グリッド後の"
            f"km/s軸を必要とします: unit={axis_unit}"
        )
    linefree_config = map_baseline.LineFreeConfig(
        mask_kind="global_1d",
        auto_method="agg_1d",
        smooth_width=ROW_LINEFREE_SMOOTH_WIDTH_CHANNELS,
        sigma=ROW_LINEFREE_SIGMA,
        iters=ROW_LINEFREE_ITERATIONS,
        pad_chan=ROW_LINEFREE_PADDING_CHANNELS,
        min_linefree_frac=ROW_LINEFREE_MIN_FRACTION,
        conservative_quantile=ROW_LINEFREE_CONSERVATIVE_QUANTILE,
        conservative_both_tails=True,
    )
    # The API expects (channel, y, x).  Treat ON rows as one spatial dimension;
    # its median and conservative quantiles then aggregate the whole scan.
    detection_cube = np.moveaxis(
        np.asarray(spectra[use], dtype=np.float32),
        1,
        0,
    )[:, :, np.newaxis]
    try:
        linefree = map_baseline.estimate_linefree_mask_from_cube(
            detection_cube,
            cfg=linefree_config,
            velocity_axis_kms=velocity_axis,
        )
    except (RuntimeError, ValueError) as error:
        raise RuntimeError(
            f"{config.line_name} の行ベースライン用自動line-free検出に"
            f"失敗しました: {error}"
        ) from error
    linefree = np.asarray(linefree, dtype=bool)
    if linefree.shape != velocity_axis.shape:
        raise RuntimeError(
            "行ベースライン用の自動line-free検出が1次元maskを"
            f"返しませんでした: {linefree.shape}"
        )
    finite_axis = np.isfinite(velocity_axis)
    usable_count = int(np.count_nonzero(linefree & finite_axis))
    finite_count = int(np.count_nonzero(finite_axis))
    if usable_count <= config.baseline_poly_order:
        raise RuntimeError(
            f"{config.line_name} の自動line-free channelが不足しています: "
            f"{usable_count}/{finite_count}"
        )
    signal_windows = _contiguous_mask_windows(
        velocity_axis,
        finite_axis & (~linefree),
    )
    window_text = (
        "none (no significant global signal)"
        if not signal_windows
        else ", ".join(signal_windows)
    )
    print(
        f"Automatic row line-free [{config.line_name}]: "
        f"ON rows={int(np.count_nonzero(use))}, "
        f"line-free channels={usable_count}/{finite_count}, "
        f"excluded signal windows [km/s]={window_text}",
        flush=True,
    )
    return signal_windows


def exposure_weighted_mean_on_spectrum(
    scantable: Any,
) -> tuple[Any, int]:
    """Return the integration-time weighted mean of usable ON spectra."""
    np, _, _, _ = _import_analysis_dependencies()
    spectra = rectangular_spectral_data(scantable.data)
    table = scantable.table
    if len(table) != spectra.shape[0]:
        raise RuntimeError(
            "時間重み付き平均時にtableとDATAの行数が一致しません。"
        )
    use = ~_flagged_rows(table)
    if "OBSMODE" in table.columns:
        use &= observation_modes(table) == "ON"
    use &= np.any(np.isfinite(spectra), axis=1)
    if not bool(np.any(use)):
        raise RuntimeError(
            "自動解析帯域を決める有効なONスペクトルがありません。"
        )
    weights = integration_times_seconds(
        table,
        required_rows=use,
    )
    selected = np.asarray(spectra[use], dtype=float)
    selected_weights = np.asarray(weights[use], dtype=float)[:, np.newaxis]
    finite = np.isfinite(selected)
    numerator = np.sum(
        np.where(finite, selected * selected_weights, 0.0),
        axis=0,
    )
    denominator = np.sum(
        np.where(finite, selected_weights, 0.0),
        axis=0,
    )
    weighted_mean = np.full(selected.shape[1], np.nan, dtype=float)
    np.divide(
        numerator,
        denominator,
        out=weighted_mean,
        where=denominator > 0.0,
    )
    return weighted_mean, int(np.count_nonzero(use))


def select_automatic_signal_analysis_range(
    velocity_scantable: Any,
    *,
    config: LineReductionConfig,
    signal_windows: Sequence[str],
) -> tuple[float, float]:
    """Select the dominant real line and surrounding baseline automatically.

    The broad converter band is used only for discovery.  Candidate windows
    from automatic line-free detection are scored on the exposure-weighted
    mean spectrum.  Edge features, weak remote ripples and opposite-polarity
    spurs are rejected; significant components with the same polarity as the
    strongest candidate are retained.
    """
    np, _, _, _ = _import_analysis_dependencies()
    broad_min, broad_max = resolved_velocity_bounds(config)
    velocity_axis, axis_unit = spectral_axis_in_display_unit(
        velocity_scantable
    )
    if axis_unit != "km/s":
        raise RuntimeError(
            "自動解析帯域選択にはLSRK km/s軸が必要です。"
        )
    weighted_mean, used_rows = exposure_weighted_mean_on_spectrum(
        velocity_scantable
    )
    if weighted_mean.shape != velocity_axis.shape:
        raise RuntimeError(
            "自動解析帯域選択で平均スペクトルと速度軸が一致しません。"
        )

    finite_differences = np.diff(weighted_mean)
    finite_differences = finite_differences[
        np.isfinite(finite_differences)
    ]
    if finite_differences.size < 8:
        raise RuntimeError(
            "自動解析帯域選択用のスペクトル雑音を推定できません。"
        )
    difference_center = float(np.nanmedian(finite_differences))
    difference_mad = float(
        np.nanmedian(
            np.abs(finite_differences - difference_center)
        )
    )
    robust_sigma = 1.4826 * difference_mad / math.sqrt(2.0)
    if not math.isfinite(robust_sigma) or robust_sigma <= 0.0:
        robust_sigma = float(np.nanstd(finite_differences)) / math.sqrt(2.0)
    if not math.isfinite(robust_sigma) or robust_sigma <= 0.0:
        raise RuntimeError(
            "自動解析帯域選択用のrobust sigmaを決定できません。"
        )

    candidate_mask = np.zeros(velocity_axis.shape, dtype=bool)
    parsed_windows: list[tuple[str, float, float, Any]] = []
    for window_text in signal_windows:
        pieces = str(window_text).split(":", 1)
        if len(pieces) != 2:
            raise RuntimeError(
                f"自動信号速度窓を解釈できません: {window_text!r}"
            )
        try:
            window_min = min(float(pieces[0]), float(pieces[1]))
            window_max = max(float(pieces[0]), float(pieces[1]))
        except ValueError as error:
            raise RuntimeError(
                f"自動信号速度窓を数値化できません: {window_text!r}"
            ) from error
        indices = np.flatnonzero(
            np.isfinite(velocity_axis)
            & (velocity_axis >= window_min)
            & (velocity_axis <= window_max)
        )
        if indices.size == 0:
            continue
        candidate_mask[indices] = True
        parsed_windows.append(
            (str(window_text), window_min, window_max, indices)
        )
    if not parsed_windows:
        raise RuntimeError(
            f"{config.line_name} の広帯域スペクトルから"
            "有意な信号候補を検出できませんでした。"
        )

    candidates: list[dict[str, Any]] = []
    narrow_artifact_count = 0
    edge_guard = max(
        ROW_LINEFREE_PADDING_CHANNELS + 2,
        AUTO_VELOCITY_EDGE_GUARD_CHANNELS,
    )
    for window_text, window_min, window_max, indices in parsed_windows:
        first_index = int(indices[0])
        last_index = int(indices[-1])
        if (
            first_index <= edge_guard
            or last_index >= len(velocity_axis) - 1 - edge_guard
        ):
            print(
                "Automatic signal-band candidate rejected at spectral edge: "
                f"{window_text}",
                flush=True,
            )
            continue
        run_length = int(indices.size)
        flank_width = max(25, 2 * run_length)
        flank_start = max(0, first_index - flank_width)
        flank_stop = min(
            len(velocity_axis),
            last_index + flank_width + 1,
        )
        flank_mask = np.zeros(velocity_axis.shape, dtype=bool)
        flank_mask[flank_start:first_index] = True
        flank_mask[last_index + 1:flank_stop] = True
        flank_mask &= ~candidate_mask
        flank_mask &= np.isfinite(weighted_mean)
        if int(np.count_nonzero(flank_mask)) < 10:
            flank_mask = (
                (~candidate_mask)
                & np.isfinite(weighted_mean)
            )
        if int(np.count_nonzero(flank_mask)) < 10:
            continue
        continuum = float(np.nanmedian(weighted_mean[flank_mask]))
        residual = weighted_mean[indices] - continuum
        finite_residual = residual[np.isfinite(residual)]
        if finite_residual.size == 0:
            continue
        positive_peak = max(0.0, float(np.nanmax(finite_residual)))
        negative_peak = max(0.0, -float(np.nanmin(finite_residual)))
        if positive_peak >= negative_peak:
            polarity = "emission"
            peak = positive_peak
            signed_residual = residual
        else:
            polarity = "absorption"
            peak = negative_peak
            signed_residual = -residual
        significant = (
            np.isfinite(signed_residual)
            & (
                signed_residual
                >= AUTO_SIGNAL_MIN_PEAK_SIGMA * robust_sigma
            )
        )
        significant_indices = np.flatnonzero(significant)
        if significant_indices.size == 0:
            maximum_significant_run = 0
        else:
            split_points = (
                np.flatnonzero(np.diff(significant_indices) > 1) + 1
            )
            maximum_significant_run = max(
                int(run.size)
                for run in np.split(significant_indices, split_points)
            )
        if (
            maximum_significant_run
            < AUTO_SIGNAL_MIN_SIGNIFICANT_RUN_CHANNELS
        ):
            narrow_artifact_count += 1
            print(
                "Automatic signal-band candidate rejected as narrow "
                f"channel artifact: {window_text} km/s, "
                f"polarity={polarity}, "
                f"peak={peak:.6g} K ({peak / robust_sigma:.3g} sigma), "
                f"significant_run={maximum_significant_run} channels "
                f"(<{AUTO_SIGNAL_MIN_SIGNIFICANT_RUN_CHANNELS})",
                flush=True,
            )
            continue
        score = peak * math.sqrt(float(maximum_significant_run))
        candidates.append(
            {
                "text": window_text,
                "minimum": window_min,
                "maximum": window_max,
                "polarity": polarity,
                "peak": peak,
                "peak_sigma": peak / robust_sigma,
                "score": score,
                "channels": run_length,
                "significant_run": maximum_significant_run,
            }
        )
    if not candidates:
        if narrow_artifact_count:
            raise RuntimeError(
                f"{config.line_name} の自動信号候補はすべて狭い"
                "channel artifactでした。天体線を安全に自動選択"
                "できないため、手動 --velocity-range を指定してください。"
            )
        raise RuntimeError(
            f"{config.line_name} の信号候補がすべて帯域端または"
            "評価不能でした。変換帯域が不足している可能性があります。"
        )

    candidates.sort(key=lambda item: float(item["score"]), reverse=True)
    strongest = candidates[0]
    if float(strongest["peak_sigma"]) < AUTO_SIGNAL_MIN_PEAK_SIGMA:
        raise RuntimeError(
            f"{config.line_name} の最強信号候補が"
            f"{float(strongest['peak_sigma']):.3g} sigmaしかありません。"
            "天体線を安全に自動選択できないため停止しました。"
        )
    minimum_score = (
        float(strongest["score"]) * AUTO_SIGNAL_RELATIVE_SCORE_MIN
    )
    minimum_peak = max(
        AUTO_SIGNAL_MIN_PEAK_SIGMA * robust_sigma,
        float(strongest["peak"]) * AUTO_SIGNAL_RELATIVE_SCORE_MIN,
    )
    selected_candidates = [
        candidate
        for candidate in candidates
        if (
            candidate["polarity"] == strongest["polarity"]
            and float(candidate["score"]) >= minimum_score
            and float(candidate["peak"]) >= minimum_peak
        )
    ]

    for candidate in candidates:
        selected_label = (
            "SELECT"
            if candidate in selected_candidates
            else "reject"
        )
        print(
            "Automatic signal-band candidate "
            f"[{selected_label}]: {candidate['text']} km/s, "
            f"polarity={candidate['polarity']}, "
            f"peak={float(candidate['peak']):.6g} K "
            f"({float(candidate['peak_sigma']):.3g} sigma), "
            f"channels={int(candidate['channels'])}, "
            "significant_run="
            f"{int(candidate['significant_run'])}, "
            f"score={float(candidate['score']):.6g}",
            flush=True,
        )

    signal_min = min(
        float(candidate["minimum"])
        for candidate in selected_candidates
    )
    signal_max = max(
        float(candidate["maximum"])
        for candidate in selected_candidates
    )
    signal_width = max(
        float(config.velocity_step_kms),
        signal_max - signal_min,
    )
    margin = max(
        AUTO_SIGNAL_BASELINE_MARGIN_KMS,
        AUTO_SIGNAL_MARGIN_WIDTH_FACTOR * signal_width,
    )
    velocity_step = float(config.velocity_step_kms)
    tolerance = max(1.0e-10, velocity_step * 1.0e-9)
    analysis_min = max(
        broad_min,
        math.floor(
            (signal_min - margin + tolerance) / velocity_step
        )
        * velocity_step,
    )
    analysis_max = min(
        broad_max,
        math.ceil(
            (signal_max + margin - tolerance) / velocity_step
        )
        * velocity_step,
    )
    output_channels = (
        int(round((analysis_max - analysis_min) / velocity_step)) + 1
    )
    if output_channels < AUTO_VELOCITY_MIN_CHANNELS:
        raise RuntimeError(
            f"{config.line_name} の自動解析帯域が狭すぎます: "
            f"{analysis_min}..{analysis_max} km/s"
        )
    print(
        f"Automatic source-independent analysis band [{config.line_name}]: "
        f"{analysis_min:.6g}..{analysis_max:.6g} km/s "
        f"({output_channels} channels); "
        f"selected signal={signal_min:.6g}..{signal_max:.6g} km/s; "
        f"baseline margin={margin:.6g} km/s; "
        f"reference ON rows={used_rows}",
        flush=True,
    )
    return analysis_min, analysis_max


def refine_velocity_configs_from_detected_signal(
    products: Sequence[ConversionProduct],
    broad_configs: dict[str, LineReductionConfig],
    *,
    beam_response_ratios: Mapping[str, Mapping[int, float]] | None = None,
) -> dict[str, LineReductionConfig]:
    """Discover the source line once, then apply its band to every CO line."""
    _, regrid_vlsrk, _, _, _ = _import_reduction_dependencies()
    preferred_lines = (
        "12CO(1-0)",
        "12CO(2-1)",
        "13CO(1-0)",
        "C18O(1-0)",
    )
    reference_product: ConversionProduct | None = None
    reference_config: LineReductionConfig | None = None
    for line_name in preferred_lines:
        config = broad_configs.get(line_name)
        if config is None:
            continue
        line_products = [
            product
            for product in products
            if product.line_name == line_name
        ]
        if not line_products:
            continue
        stream_order = {
            name: index
            for index, name in enumerate(config.stream_names)
        }
        line_products.sort(
            key=lambda product: stream_order.get(
                product.stream_name,
                len(stream_order),
            )
        )
        reference_product = line_products[0]
        reference_config = config
        break
    if reference_product is None or reference_config is None:
        raise RuntimeError(
            "自動解析帯域を探索できるCO参照IFがありません。"
        )

    broad_min, broad_max = resolved_velocity_bounds(reference_config)
    print(
        "Discovering source-independent analysis band from "
        f"{reference_product.line_name}/{reference_product.stream_name} "
        f"over {broad_min:.6g}..{broad_max:.6g} km/s ...",
        flush=True,
    )
    calibrated = calibrate_if_product(
        reference_product,
        reference_config,
    )
    apply_manual_beam_relative_scale(
        calibrated,
        reference_product,
        beam_response_ratios=beam_response_ratios,
    )
    broad_velocity = regrid_vlsrk.run_velocity_regrid(
        input_data=calibrated,
        vmin_kms=broad_min,
        vmax_kms=broad_max,
        dv_kms=reference_config.velocity_step_kms,
        overwrite=True,
    )
    discovery_windows = detect_row_baseline_signal_windows(
        broad_velocity,
        config=reference_config,
    )
    analysis_min, analysis_max = select_automatic_signal_analysis_range(
        broad_velocity,
        config=reference_config,
        signal_windows=discovery_windows,
    )
    del broad_velocity, calibrated

    refined: dict[str, LineReductionConfig] = {}
    for line_name, config in broad_configs.items():
        line_min, line_max = resolved_velocity_bounds(config)
        refined_min = max(line_min, analysis_min)
        refined_max = min(line_max, analysis_max)
        output_channels = (
            int(
                round(
                    (refined_max - refined_min)
                    / float(config.velocity_step_kms)
                )
            )
            + 1
        )
        if (
            refined_max <= refined_min
            or output_channels < AUTO_VELOCITY_MIN_CHANNELS
        ):
            raise RuntimeError(
                f"{line_name} のSDFITS帯域と自動検出した天体線帯域が"
                "十分に重なりません。広帯域のv15変換を確認してください。"
            )
        refined[line_name] = replace(
            config,
            calibration_vlsrk_range_kms=(
                refined_min,
                refined_max,
            ),
            velocity_min_kms=refined_min,
            velocity_max_kms=refined_max,
        )
        print(
            f"Final automatic LSRK analysis grid [{line_name}]: "
            f"{refined_min:.6g}..{refined_max:.6g} km/s, "
            f"dv={config.velocity_step_kms:.6g} km/s, "
            f"channels={output_channels}",
            flush=True,
        )
    return refined


def baseline_bundle_statistics(bundle: Any) -> dict[str, Any]:
    """Return compact QC counts for an auto/manual baselined OTF bundle."""
    np, _, _, _ = _import_analysis_dependencies()
    data = np.asarray(bundle.data)
    image_ext = getattr(bundle, "image_ext", {})

    linefree = image_ext.get("LINEFREE3D_USED")
    if linefree is None:
        linefree = image_ext.get("LINEFREE_USED")
    signal = image_ext.get("SIGNAL_MASK3D_USED")
    if signal is None:
        signal = image_ext.get("SIGNAL_MASK_USED")
    moment0 = image_ext.get("MOMENT0")
    base_flag = image_ext.get("BASE_FLG")

    finite_moment0 = (
        np.asarray([], dtype=float)
        if moment0 is None
        else np.asarray(moment0)[np.isfinite(np.asarray(moment0))]
    )
    return {
        "finite_cube": int(np.count_nonzero(np.isfinite(data))),
        "linefree_true": (
            0 if linefree is None else int(np.count_nonzero(linefree))
        ),
        "signal_true": (
            0 if signal is None else int(np.count_nonzero(signal))
        ),
        "moment0_finite": int(finite_moment0.size),
        "moment0_nonzero": int(np.count_nonzero(finite_moment0)),
        "moment0_min": (
            None
            if finite_moment0.size == 0
            else float(np.min(finite_moment0))
        ),
        "moment0_max": (
            None
            if finite_moment0.size == 0
            else float(np.max(finite_moment0))
        ),
        "baseline_good_pixels": (
            0
            if base_flag is None
            else int(np.count_nonzero(np.asarray(base_flag) == 0))
        ),
    }


def add_linefree_rms_map(bundle: Any) -> Any:
    """Calculate per-pixel RMS from the exact line-free mask used in fitting.

    The OTF cube is ordered ``(spectral, y, x)``.  Automatic local-3D
    processing stores a mask with the same shape, while global automatic and
    manual processing may store a one-dimensional spectral mask.  Both are
    accepted; no signal channel is allowed to leak into the noise estimate.
    """
    np, _, _, _ = _import_analysis_dependencies()
    cube = np.asarray(bundle.data, dtype=float)
    if cube.ndim != 3:
        raise RuntimeError(
            "RMSマップのOTF cubeが3次元ではありません: "
            f"shape={cube.shape!r}"
        )
    image_ext = getattr(bundle, "image_ext", None)
    if not isinstance(image_ext, dict):
        raise RuntimeError("RMSマップ用のimage extensionsがありません。")
    linefree_source = None
    linefree = None
    for name in ("LINEFREE3D_USED", "LINEFREE_USED"):
        candidate = image_ext.get(name)
        if candidate is not None:
            linefree_source = name
            linefree = np.asarray(candidate, dtype=bool)
            break
    if linefree is None or linefree_source is None:
        raise RuntimeError(
            "ベースライン処理で使ったline-free maskがないため"
            "RMSマップを作れません。"
        )
    if linefree.shape == cube.shape:
        linefree_3d = linefree
    elif linefree.ndim == 1 and linefree.shape[0] == cube.shape[0]:
        linefree_3d = np.broadcast_to(
            linefree[:, np.newaxis, np.newaxis],
            cube.shape,
        )
    else:
        raise RuntimeError(
            "line-free maskとOTF cubeのshapeが一致しません: "
            f"mask={linefree.shape!r}, cube={cube.shape!r}"
        )

    usable = linefree_3d & np.isfinite(cube)
    count = np.count_nonzero(usable, axis=0)
    squared_sum = np.sum(
        np.where(usable, np.square(cube), 0.0),
        axis=0,
    )
    rms = np.full(cube.shape[1:], np.nan, dtype=float)
    np.sqrt(
        np.divide(
            squared_sum,
            count,
            out=np.zeros_like(squared_sum, dtype=float),
            where=count > 0,
        ),
        out=rms,
        where=count > 0,
    )
    support_mask = getattr(bundle, "support_mask", None)
    if support_mask is not None:
        support = np.asarray(support_mask, dtype=bool)
        if support.shape != rms.shape:
            raise RuntimeError(
                "OTF support maskとRMSマップのshapeが一致しません: "
                f"support={support.shape!r}, rms={rms.shape!r}"
            )
        rms[~support] = np.nan
    if not bool(np.any(np.isfinite(rms))):
        raise RuntimeError("line-free channelから有限なRMSを計算できません。")
    image_ext["RMS"] = rms
    image_ext["RMS_NCHAN"] = count.astype("int32", copy=False)
    meta = dict(getattr(bundle, "meta", {}) or {})
    meta["pipeline_rms_method"] = "sqrt(mean(linefree_baselined_data**2))"
    meta["pipeline_rms_linefree_source"] = linefree_source
    bundle.meta = meta
    print(
        "RMS map QC: "
        f"linefree_source={linefree_source}, "
        f"finite_pixels={int(np.count_nonzero(np.isfinite(rms)))}, "
        f"channels_per_pixel="
        f"{int(np.min(count[count > 0]))}..{int(np.max(count))}",
        flush=True,
    )
    return rms


def validate_written_map_extensions(
    fits_path: Path,
    required_extensions: Sequence[str],
) -> None:
    """Prove the bundle writer retained every authoritative QC image."""
    try:
        from astropy.io import fits
    except ImportError as error:
        raise RuntimeError("OTF FITS extension検査にAstropyが必要です。") from error
    with fits.open(
        fits_path,
        mode="readonly",
        memmap=True,
        lazy_load_hdus=True,
    ) as hdul:
        extension_names = {
            str(hdu.header.get("EXTNAME", "")).strip().upper()
            for hdu in hdul
        }
    required = {str(name).strip().upper() for name in required_extensions}
    missing = sorted(required - extension_names)
    if missing:
        raise RuntimeError(
            "OTF FITS writerが必須QC extensionを保存しませんでした: "
            f"{fits_path}; missing={missing}; "
            f"written={sorted(extension_names)}"
        )
    print(
        f"OTF FITS extension QC: {fits_path.name}: "
        + ", ".join(sorted(required)),
        flush=True,
    )


def baseline_bundle_has_detected_signal(bundle: Any) -> bool:
    """Whether a baselined bundle contains finite data and a usable signal map."""
    statistics = baseline_bundle_statistics(bundle)
    return bool(
        statistics["finite_cube"] > 0
        and statistics["signal_true"] > 0
        and statistics["moment0_finite"] > 0
        and statistics["moment0_nonzero"] > 0
    )


def print_baseline_bundle_statistics(
    bundle: Any,
    *,
    strategy: str,
) -> dict[str, Any]:
    """Print and return stable one-line baseline QC diagnostics."""
    statistics = baseline_bundle_statistics(bundle)
    print(
        "Baseline QC: "
        f"strategy={strategy}, "
        f"finite_cube={statistics['finite_cube']}, "
        f"linefree_true={statistics['linefree_true']}, "
        f"signal_true={statistics['signal_true']}, "
        f"good_pixels={statistics['baseline_good_pixels']}, "
        f"moment0_finite={statistics['moment0_finite']}, "
        f"moment0_nonzero={statistics['moment0_nonzero']}, "
        f"moment0_min={statistics['moment0_min']}, "
        f"moment0_max={statistics['moment0_max']}",
        flush=True,
    )
    return statistics


def build_auto_map_config(
    scantables: Sequence[Any],
    line_config: LineReductionConfig,
    *,
    ref_coord: Any,
    padding_beams: float = 1.0,
) -> tuple[Any, AutoMapGeometry]:
    """ON観測点の4ビーム共通範囲からMapConfigを自動生成する。

    グリッディングカーネルが端で切れないよう、デフォルトで
    観測点の最小・最大から1ビーム幅をパディングする。
    """
    np, _, _, _ = _import_analysis_dependencies()
    map_3d, _, _ = _import_mapping_dependencies()
    if not scantables:
        raise RuntimeError("マップ範囲を決めるScantableがありません。")
    if ref_coord is None:
        raise RuntimeError("マップ範囲の計算に中心座標が必要です。")
    padding_beams = float(padding_beams)
    if not np.isfinite(padding_beams) or padding_beams < 0.0:
        raise ValueError("padding_beamsは0以上の有限値で指定してください。")

    x_parts: list[Any] = []
    y_parts: list[Any] = []
    for index, scantable in enumerate(scantables):
        table = scantable.table
        if len(table) == 0:
            continue
        x, y = gridder_icrs_offsets(
            scantable,
            ref_coord=ref_coord,
        )
        if len(x) != len(table) or len(y) != len(table):
            raise RuntimeError(
                f"IF index={index} で座標offset数とtable行数が一致しません。"
            )
        use = np.ones(len(table), dtype=bool)
        if "OBSMODE" in table.columns:
            use &= observation_modes(table) == "ON"
        use &= ~_flagged_rows(table)
        use &= np.isfinite(x) & np.isfinite(y)
        if use.any():
            x_parts.append(x[use])
            y_parts.append(y[use])

    if not x_parts:
        raise RuntimeError(
            "ONかつ非FLAGROWの有効なRA/Dec観測点がありません。"
        )
    x_all = np.concatenate(x_parts)
    y_all = np.concatenate(y_parts)
    data_x_min = float(np.min(x_all))
    data_x_max = float(np.max(x_all))
    data_y_min = float(np.min(y_all))
    data_y_max = float(np.max(y_all))

    beam = float(line_config.beam_fwhm_arcsec)
    cell = beam / 3.0
    padding = beam * padding_beams
    x0 = float(np.floor((data_x_min - padding) / cell) * cell)
    x1 = float(np.ceil((data_x_max + padding) / cell) * cell)
    y0 = float(np.floor((data_y_min - padding) / cell) * cell)
    y1 = float(np.ceil((data_y_max + padding) / cell) * cell)
    nx = max(2, int(round((x1 - x0) / cell)) + 1)
    ny = max(2, int(round((y1 - y0) / cell)) + 1)

    geometry = AutoMapGeometry(
        data_x_min_arcsec=data_x_min,
        data_x_max_arcsec=data_x_max,
        data_y_min_arcsec=data_y_min,
        data_y_max_arcsec=data_y_max,
        padding_arcsec=padding,
        x0_arcsec=x0,
        y0_arcsec=y0,
        nx=nx,
        ny=ny,
        cell_arcsec=cell,
    )
    map_config = map_3d.MapConfig(
        x0=x0,
        y0=y0,
        nx=nx,
        ny=ny,
        cell_arcsec=cell,
        beam_fwhm_arcsec=beam,
        kernel="sf",
        convsupport=3,
        min_abs_weight_ratio=0.25,
        min_cancel_ratio=0.35,
        # uniform kernel weight multiplied by EXPOSURE**1.0.  This makes
        # individual and merged-IF maps integration-time weighted without
        # introducing a target-dependent noise model.
        weight_mode="uniform",
        beta_tint=MAP_INTEGRATION_TIME_EXPONENT,
        estimate_effective_beam=True,
    )
    print(
        f"Auto map grid [{line_config.line_name}]: "
        f"x={x0:.1f}..{x1:.1f} arcsec ({nx} px), "
        f"y={y0:.1f}..{y1:.1f} arcsec ({ny} px), cell={cell:.1f} arcsec"
        f", dump weighting=integration_time^{MAP_INTEGRATION_TIME_EXPONENT:g}"
    )
    return map_config, geometry


def validate_gridding_integration_times(
    scantable: Any,
    *,
    line_name: str,
    stream_name: str,
) -> None:
    """Require positive integration time for every gridded ON dump."""
    np, pd, _, _ = _import_analysis_dependencies()
    table = scantable.table
    column = next(
        (
            name
            for name in ("EXPOSURE", "INTTIME", "DUR")
            if name in table.columns
        ),
        None,
    )
    if column is None:
        raise RuntimeError(
            "積分時間重み付きグリッディングに必要な"
            f"EXPOSURE/INTTIME/DUR列がありません: "
            f"{line_name}/{stream_name}"
        )
    values = pd.to_numeric(table[column], errors="coerce").to_numpy(
        dtype=float
    )
    use = ~_flagged_rows(table)
    if "OBSMODE" in table.columns:
        use &= observation_modes(table) == "ON"
    if not np.any(use):
        raise RuntimeError(
            f"積分時間を検査できるON行がありません: "
            f"{line_name}/{stream_name}"
        )
    invalid = use & (~np.isfinite(values) | (values <= 0.0))
    if np.any(invalid):
        raise RuntimeError(
            f"{line_name}/{stream_name} の{column}に非有限または0以下の"
            f"ON行があります: {int(np.count_nonzero(invalid))}/"
            f"{int(np.count_nonzero(use))} rows"
        )
    selected = values[use]
    print(
        f"Integration-time weighting [{line_name}/{stream_name}]: "
        f"column={column}, exponent={MAP_INTEGRATION_TIME_EXPONENT:g}, "
        f"rows={selected.size}, min/median/max="
        f"{float(np.min(selected)):.8g}/"
        f"{float(np.median(selected)):.8g}/"
        f"{float(np.max(selected)):.8g} s",
        flush=True,
    )


def _import_map_plotting_dependencies() -> tuple[Any, Any, Any]:
    """map_3d quicklookと複数ページPDF出力を遅延importする。"""
    try:
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
        import sd_radio_spectral_fits.map_3d.plotting as map_plotting
    except ImportError as error:
        raise RuntimeError(
            "積分強度マップの作図にmatplotlibとmap_3d.plottingが必要です。"
        ) from error
    return map_plotting, plt, PdfPages


def shared_map_color_limits(
    images: Sequence[Any],
    *,
    nonnegative: bool,
) -> tuple[float, float]:
    """Return robust shared limits so every IF is visually comparable."""
    np, _, _, _ = _import_analysis_dependencies()
    finite_parts = []
    for image in images:
        array = np.asarray(image, dtype=float)
        finite = array[np.isfinite(array)]
        if finite.size:
            finite_parts.append(finite)
    if not finite_parts:
        raise RuntimeError(
            "全IFマップ一覧の共通カラースケールを決める有限値がありません。"
        )
    values = np.concatenate(finite_parts)
    lower = float(np.percentile(values, 1.0))
    upper = float(np.percentile(values, 99.0))
    if nonnegative:
        lower = 0.0
    if not math.isfinite(lower) or not math.isfinite(upper) or upper <= lower:
        lower = 0.0 if nonnegative else float(np.min(values))
        upper = float(np.max(values))
    if upper <= lower:
        padding = max(abs(lower) * 1.0e-6, 1.0e-12)
        if nonnegative:
            upper = lower + padding
        else:
            lower -= padding
            upper += padding
    return lower, upper


def _map_summary_image(
    image: Any,
    *,
    entry: MapSummaryEntry,
    extension_name: str,
) -> Any:
    """Validate one summary image against the recorded map geometry."""
    np, _, _, _ = _import_analysis_dependencies()
    array = np.squeeze(np.asarray(image, dtype=float))
    expected_shape = (entry.geometry.ny, entry.geometry.nx)
    if array.ndim != 2 or array.shape != expected_shape:
        raise RuntimeError(
            f"全IF一覧用{extension_name}のshapeがマップgeometryと"
            f"一致しません: {entry.line_name}/{entry.stream_name}; "
            f"actual={array.shape}, expected={expected_shape}"
        )
    return array


def create_line_map_summary_figure(
    entries: Sequence[MapSummaryEntry],
    *,
    plt: Any | None = None,
    color_limits: Any | None = None,
) -> Any:
    """Render all individual IF moment-0/RMS pairs on one line-level page."""
    if not entries:
        raise ValueError("全IFマップ一覧に並べる個別IFがありません。")
    if len(entries) > 4:
        raise ValueError("マップ一覧は1ページ最大4IFです。ページ分割を使用してください。")
    if plt is None:
        try:
            import matplotlib.pyplot as plt
        except ImportError as error:
            raise RuntimeError(
                "全IFマップ一覧の作図にmatplotlibが必要です。"
            ) from error
    line_name = entries[0].line_name
    if any(entry.line_name != line_name for entry in entries):
        raise ValueError("全IFマップ一覧に複数の輝線が混在しています。")
    moment_images = [
        _map_summary_image(
            entry.moment0,
            entry=entry,
            extension_name="MOMENT0",
        )
        for entry in entries
    ]
    rms_images = [
        _map_summary_image(
            entry.rms,
            entry=entry,
            extension_name="RMS",
        )
        for entry in entries
    ]
    moment_limits = shared_map_color_limits(
        moment_images,
        nonnegative=False,
    )
    rms_limits = shared_map_color_limits(
        rms_images,
        nonnegative=True,
    )
    if color_limits is not None:
        moment_limits, rms_limits = color_limits
    columns = min(4, len(entries))
    groups = int(math.ceil(len(entries) / columns))
    figure, axes = plt.subplots(
        groups * 2,
        columns,
        figsize=(20, 11),
        squeeze=False,
        constrained_layout=True,
    )
    figure.suptitle(
        f"{line_name} | all individual IF maps | shared scales | "
        f"{len(entries)} IF(s)",
        fontsize=22,
    )
    moment_axes = []
    rms_axes = []
    moment_artist = None
    rms_artist = None
    for index, (entry, moment_image, rms_image) in enumerate(
        zip(entries, moment_images, rms_images)
    ):
        group, column = divmod(index, columns)
        moment_axis = axes[group * 2, column]
        rms_axis = axes[group * 2 + 1, column]
        x_min = float(entry.geometry.x0_arcsec)
        x_max = x_min + float(
            (entry.geometry.nx - 1) * entry.geometry.cell_arcsec
        )
        y_min = float(entry.geometry.y0_arcsec)
        y_max = y_min + float(
            (entry.geometry.ny - 1) * entry.geometry.cell_arcsec
        )
        extent = (x_min, x_max, y_min, y_max)
        moment_artist = moment_axis.imshow(
            moment_image,
            origin="lower",
            extent=extent,
            cmap="inferno",
            vmin=moment_limits[0],
            vmax=moment_limits[1],
            interpolation="nearest",
            aspect="equal",
        )
        rms_artist = rms_axis.imshow(
            rms_image,
            origin="lower",
            extent=extent,
            cmap="viridis",
            vmin=rms_limits[0],
            vmax=rms_limits[1],
            interpolation="nearest",
            aspect="equal",
        )
        moment_axis.set_title(f"{entry.stream_name} | moment-0", fontsize=18)
        rms_axis.set_title(f"{entry.stream_name} | line-free RMS", fontsize=18)
        for axis in (moment_axis, rms_axis):
            axis.set_xlabel("ICRS longitude offset [arcsec]", fontsize=14)
            axis.set_ylabel("ICRS latitude offset [arcsec]", fontsize=14)
            axis.tick_params(labelsize=12)
        moment_axes.append(moment_axis)
        rms_axes.append(rms_axis)
    for index in range(len(entries), groups * columns):
        group, column = divmod(index, columns)
        axes[group * 2, column].set_axis_off()
        axes[group * 2 + 1, column].set_axis_off()
    if moment_artist is not None:
        colorbar = figure.colorbar(
            moment_artist,
            ax=moment_axes,
            shrink=0.82,
            label="Moment-0 [K km/s]",
        )
        colorbar.ax.tick_params(labelsize=14)
        colorbar.set_label("Moment-0 [K km/s]", fontsize=16)
    if rms_artist is not None:
        colorbar = figure.colorbar(
            rms_artist,
            ax=rms_axes,
            shrink=0.82,
            label="RMS [K]",
        )
        colorbar.ax.tick_params(labelsize=14)
        colorbar.set_label("RMS [K]", fontsize=16)
    return figure


def create_line_map_summary_pages(entries: Sequence[MapSummaryEntry], *, plt: Any = None) -> Any:
    """Yield at most four IFs per page, sharing limits across the entire line."""
    if not entries:
        return
    if len({entry.line_name for entry in entries}) != 1:
        raise ValueError("全IFマップ一覧に複数の輝線が混在しています。")
    limits = (
        shared_map_color_limits([_map_summary_image(e.moment0, entry=e, extension_name="MOMENT0") for e in entries], nonnegative=False),
        shared_map_color_limits([_map_summary_image(e.rms, entry=e, extension_name="RMS") for e in entries], nonnegative=True),
    )
    count = math.ceil(len(entries) / 4)
    for start in range(0, len(entries), 4):
        figure = create_line_map_summary_figure(entries[start:start + 4], plt=plt, color_limits=limits)
        figure.suptitle(f"{entries[0].line_name} | individual IF maps | shared scales | page {start // 4 + 1}/{count}", fontsize=22)
        yield figure


def _require_callable_keywords(
    target: Any,
    *,
    label: str,
    keywords: Sequence[str] = (),
) -> None:
    """Fail early when an installed dependency cannot accept our API call."""
    if not callable(target):
        raise RuntimeError(f"依存APIがcallableではありません: {label}")
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError) as error:
        raise RuntimeError(
            f"依存APIのsignatureを検査できません: {label}"
        ) from error
    parameters = signature.parameters
    accepts_arbitrary_keywords = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    missing = []
    positional_only = []
    for keyword in keywords:
        parameter = parameters.get(keyword)
        if parameter is None:
            if not accepts_arbitrary_keywords:
                missing.append(keyword)
        elif parameter.kind == inspect.Parameter.POSITIONAL_ONLY:
            positional_only.append(keyword)
    if missing or positional_only:
        details = []
        if missing:
            details.append("missing=" + ",".join(missing))
        if positional_only:
            details.append("positional_only=" + ",".join(positional_only))
        raise RuntimeError(
            f"依存APIがパイプラインと互換ではありません: "
            f"{label}{signature}; " + "; ".join(details)
        )


def _required_attribute(owner: Any, name: str, *, label: str) -> Any:
    try:
        return getattr(owner, name)
    except AttributeError as error:
        raise RuntimeError(f"依存APIがありません: {label}.{name}") from error


def validate_analysis_dependency_api() -> None:
    """Import and signature-check every external API before long processing."""
    calibrate, regrid_vlsrk, baseline, scantable_utils, fitsio = (
        _import_reduction_dependencies()
    )
    map_3d, _, project_to_plane = _import_mapping_dependencies()
    map_baseline = _import_map_baseline_dependency()
    map_plotting, _, _ = _import_map_plotting_dependencies()

    checks = (
        (
            _required_attribute(
                calibrate,
                "run_tastar_calibration",
                label="calibrate",
            ),
            "calibrate.run_tastar_calibration",
            (
                "input_data",
                "vlsrk_range_kms",
                "vcorr_chunk_sec",
                "dtype",
                "qc_sigma",
                "qc_apply_flagrow",
                "verbose",
            ),
        ),
        (
            _required_attribute(calibrate, "compute_vcorr_series", label="calibrate"),
            "calibrate.compute_vcorr_series",
            ("times", "ra_deg", "dec_deg", "meta", "coord_frame"),
        ),
        (
            _required_attribute(regrid_vlsrk, "run_velocity_regrid", label="regrid_vlsrk"),
            "regrid_vlsrk.run_velocity_regrid",
            ("input_data", "vmin_kms", "vmax_kms", "dv_kms", "overwrite"),
        ),
        (
            _required_attribute(regrid_vlsrk, "Standardizer", label="regrid_vlsrk"),
            "regrid_vlsrk.Standardizer",
            ("target_grid", "v_corr_col", "auto_grid_mode", "auto_grid_anchor_kms"),
        ),
        (
            _required_attribute(
                _required_attribute(regrid_vlsrk, "Standardizer", label="regrid_vlsrk"),
                "auto_determine_grid",
                label="regrid_vlsrk.Standardizer",
            ),
            "regrid_vlsrk.Standardizer.auto_determine_grid",
            ("dv",),
        ),
        (
            _required_attribute(baseline, "run_baseline_fit", label="baseline"),
            "baseline.run_baseline_fit",
            (
                "input_data",
                "vwin",
                "line_vwin",
                "poly_order",
                "iter_max",
                "iter_sigma",
                "qc_sigma",
                "qc_abs_peak_k",
                "qc_abs_peak_scope",
                "qc_apply_flagrow",
                "overwrite",
            ),
        ),
        (
            _required_attribute(scantable_utils, "apply_relative_scale", label="scantable_utils"),
            "scantable_utils.apply_relative_scale",
            ("key_columns", "strict", "invalidate_derived", "verbose"),
        ),
        (
            _required_attribute(scantable_utils, "merge_scantables", label="scantable_utils"),
            "scantable_utils.merge_scantables",
            ("sort_by_time", "shift_scan_id"),
        ),
        (
            _required_attribute(fitsio, "read_scantable", label="fitsio"),
            "fitsio.read_scantable",
            (),
        ),
        (
            _required_attribute(fitsio, "write_scantable", label="fitsio"),
            "fitsio.write_scantable",
            ("overwrite",),
        ),
        (
            _required_attribute(map_3d, "MapConfig", label="map_3d"),
            "map_3d.MapConfig",
            (
                "x0", "y0", "nx", "ny", "cell_arcsec",
                "beam_fwhm_arcsec", "kernel", "convsupport",
                "min_abs_weight_ratio", "min_cancel_ratio", "weight_mode",
                "beta_tint", "estimate_effective_beam",
            ),
        ),
        (
            _required_attribute(map_3d, "grid_otf_family", label="map_3d"),
            "map_3d.grid_otf_family",
            (
                "family_label", "config", "coord_sys", "projection",
                "out_scale", "ref_coord", "dv_kms", "vmin_kms", "vmax_kms",
                "linefree_velocity_windows_kms", "otf_scan_png",
                "otf_input_state", "verbose",
            ),
        ),
        (
            _required_attribute(map_3d, "write_otf_bundle", label="map_3d"),
            "map_3d.write_otf_bundle",
            ("overwrite",),
        ),
        (
            project_to_plane,
            "map_3d.wcs_proj.project_to_plane",
            ("projection",),
        ),
        (
            _required_attribute(map_baseline, "LineFreeConfig", label="map_baseline"),
            "map_baseline.LineFreeConfig",
            (
                "mask_kind", "auto_method", "smooth_width", "sigma", "iters",
                "pad_chan", "min_linefree_frac", "conservative_quantile",
                "conservative_both_tails", "auto_mask_profile",
                "lf3d_detect_spatial_fwhm_arcsec",
                "lf3d_detect_spectral_width_chan", "lf3d_min_run_kms",
                "lf3d_seed_spatial_fwhm_arcsec", "lf3d_seed_median_width_kms",
                "lf3d_seed_threshold_sigma",
            ),
        ),
        (
            _required_attribute(
                map_baseline,
                "estimate_linefree_mask_from_cube",
                label="map_baseline",
            ),
            "map_baseline.estimate_linefree_mask_from_cube",
            ("cfg", "velocity_axis_kms"),
        ),
        (
            _required_attribute(map_baseline, "BaselineConfig", label="map_baseline"),
            "map_baseline.BaselineConfig",
            ("poly_order", "ripple", "robust", "robust_mode", "voxel_solver"),
        ),
        (
            _required_attribute(
                map_baseline,
                "subtract_baseline_from_bundle",
                label="map_baseline",
            ),
            "map_baseline.subtract_baseline_from_bundle",
            (
                "linefree_cfg", "linefree_mode", "linefree_velocity_windows_kms",
                "load_prior_from_input", "baseline_cfg", "add_qc_hdus",
                "update_mosaic_products", "gain_min",
            ),
        ),
        (
            _required_attribute(map_plotting, "quicklook", label="map_plotting"),
            "map_plotting.quicklook",
            (
                "ext", "mode", "vel_range", "spectral_unit", "cmap",
                "norm_mode", "title", "beam", "save", "save_dpi", "show",
            ),
        ),
    )
    for target, label, keywords in checks:
        _require_callable_keywords(
            target,
            label=label,
            keywords=keywords,
        )

    for private_helper in (
        "_resolve_table_timestamps",
        "_choose_effective_coord_frame",
        "_resolve_lonlat_columns",
    ):
        _require_callable_keywords(
            _required_attribute(calibrate, private_helper, label="calibrate"),
            label=f"calibrate.{private_helper}",
        )
    print(
        f"Dependency API preflight passed: {len(checks) + 3} callables",
        flush=True,
    )


def create_otf_maps(
    line_products: Sequence[ReducedLineProduct],
    *,
    ref_coord: Any,
    output_directory: Path,
    observation_name: str,
    linefree_ranges_kms: Sequence[tuple[float, float]] = (),
) -> tuple[list[OtfMapProduct], Path, Path | None, list[Path]]:
    """Return maps, detail PDF, summary PDF (except grid debug), and summary PNGs."""
    np, _, _, _ = _import_analysis_dependencies()
    map_3d, _, _ = _import_mapping_dependencies()
    map_baseline = _import_map_baseline_dependency()
    map_plotting, plt, PdfPages = _import_map_plotting_dependencies()
    if not line_products:
        raise RuntimeError("マップ作成対象の処理済みIFがありません。")
    if ref_coord is None:
        raise RuntimeError("マップ作成に中心座標が必要です。")
    output_directory.mkdir(parents=True, exist_ok=True)
    manual_linefree = tuple(linefree_ranges_kms)
    effective_baseline_mode = (
        "manual"
        if manual_linefree
        else str(MAP_BASELINE_MODE).strip().lower()
    )
    if GRID_DEBUG_ONLY:
        pdf_suffix = "grid-debug"
    elif effective_baseline_mode == "manual":
        pdf_suffix = "moment0-manual"
    else:
        pdf_suffix = "moment0-maps"
    pdf_stem = f"{observation_name}-{pdf_suffix}"
    pdf_path = output_directory / (
        f"{pdf_stem}.pdf" if GRID_DEBUG_ONLY else f"{pdf_stem}-details.pdf"
    )
    summary_pdf_path = (
        None
        if GRID_DEBUG_ONLY
        else output_directory / f"{pdf_stem}-summary.pdf"
    )
    map_products: list[OtfMapProduct] = []
    summary_png_paths: list[Path] = []

    with ExitStack() as stack:
        pdf = stack.enter_context(PdfPages(pdf_path))
        summary_pdf = (
            None
            if summary_pdf_path is None
            else stack.enter_context(PdfPages(summary_pdf_path))
        )
        for line_product in line_products:
            line_config = line_product.config
            velocity_min, velocity_max = resolved_velocity_bounds(
                line_config
            )
            individual_scantables = [
                item.scantable for item in line_product.individual_ifs
            ]
            map_config, geometry = build_auto_map_config(
                individual_scantables,
                line_config,
                ref_coord=ref_coord,
            )
            targets: list[tuple[str, Any]] = [
                (item.stream_name, item.scantable)
                for item in line_product.individual_ifs
            ]
            if line_config.make_combined:
                if line_product.combined_scantable is None:
                    raise RuntimeError(
                        f"{line_config.line_name} の合成Scantableがありません。"
                    )
                # merge_scantables()後も各行のRA/Decは保持される。診断図と
                # 同じ合成データを使い、ここで個別表を二重結合しない。
                targets.append(("COMBINED", line_product.combined_scantable))

            line_summary_entries: list[MapSummaryEntry] = []
            for stream_name, map_input in targets:
                output_stem = (
                    f"{observation_name}-{line_config.output_label}-{stream_name}"
                )
                if GRID_DEBUG_ONLY:
                    fits_path = output_directory / (
                        f"{output_stem}-otf-cube-prebaseline.fits"
                    )
                    png_path = output_directory / (
                        f"{output_stem}-moment0-full-auto-range-prebaseline.png"
                    )
                    hit_png_path = output_directory / (
                        f"{output_stem}-hit-prebaseline.png"
                    )
                elif effective_baseline_mode == "manual":
                    fits_path = output_directory / (
                        f"{output_stem}-otf-cube-manual-bsl.fits"
                    )
                    png_path = output_directory / (
                        f"{output_stem}-moment0-manual.png"
                    )
                    rms_png_path = output_directory / (
                        f"{output_stem}-rms-manual.png"
                    )
                    hit_png_path = None
                else:
                    fits_path = output_directory / (
                        f"{output_stem}-otf-cube-auto-bsl.fits"
                    )
                    png_path = output_directory / (
                        f"{output_stem}-moment0-auto.png"
                    )
                    rms_png_path = output_directory / (
                        f"{output_stem}-rms-auto.png"
                    )
                    hit_png_path = None
                scan_png_path = output_directory / f"{output_stem}-scan-region.png"
                print(
                    f"Gridding {stream_name} [{line_config.line_name}] ...",
                    flush=True,
                )
                validate_gridding_integration_times(
                    map_input,
                    line_name=line_config.line_name,
                    stream_name=stream_name,
                )
                preflight_x, preflight_y = gridder_icrs_offsets(
                    map_input,
                    ref_coord=ref_coord,
                )
                preflight_use = np.isfinite(preflight_x) & np.isfinite(
                    preflight_y
                )
                preflight_table = map_input.table
                if "OBSMODE" in preflight_table.columns:
                    preflight_use &= (
                        observation_modes(preflight_table) == "ON"
                    )
                preflight_use &= ~_flagged_rows(preflight_table)
                if not np.any(preflight_use):
                    raise RuntimeError(
                        "OTFグリッディング前に有効なON座標がありません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                data_x_min = float(np.min(preflight_x[preflight_use]))
                data_x_max = float(np.max(preflight_x[preflight_use]))
                data_y_min = float(np.min(preflight_y[preflight_use]))
                data_y_max = float(np.max(preflight_y[preflight_use]))
                grid_x_min = float(map_config.x0)
                grid_x_max = float(
                    map_config.x0
                    + (map_config.nx - 1) * map_config.cell_arcsec
                )
                grid_y_min = float(map_config.y0)
                grid_y_max = float(
                    map_config.y0
                    + (map_config.ny - 1) * map_config.cell_arcsec
                )
                support_radius = float(
                    map_config.convsupport * map_config.cell_arcsec
                )
                overlaps_grid = (
                    (preflight_x >= grid_x_min - support_radius)
                    & (preflight_x <= grid_x_max + support_radius)
                    & (preflight_y >= grid_y_min - support_radius)
                    & (preflight_y <= grid_y_max + support_radius)
                )
                overlap_count = int(
                    np.count_nonzero(preflight_use & overlaps_grid)
                )
                print(
                    "OTF coordinate preflight: "
                    f"data_x={data_x_min:.1f}..{data_x_max:.1f}, "
                    f"data_y={data_y_min:.1f}..{data_y_max:.1f}; "
                    f"grid_x={grid_x_min:.1f}..{grid_x_max:.1f}, "
                    f"grid_y={grid_y_min:.1f}..{grid_y_max:.1f}; "
                    f"overlap={overlap_count}/"
                    f"{int(np.count_nonzero(preflight_use))}",
                    flush=True,
                )
                if overlap_count == 0:
                    raise RuntimeError(
                        "観測座標とOTFグリッド範囲が重なりません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                gridded_bundle = map_3d.grid_otf_family(
                    map_input,
                    family_label=stream_name,
                    config=map_config,
                    coord_sys="icrs",
                    projection="SFL",
                    out_scale="TA*",
                    ref_coord=ref_coord,
                    dv_kms=line_config.velocity_step_kms,
                    vmin_kms=velocity_min,
                    vmax_kms=velocity_max,
                    linefree_velocity_windows_kms=None,
                    otf_scan_png=str(scan_png_path),
                    otf_input_state="with_turnarounds",
                    verbose=True,
                )
                support_mask = getattr(gridded_bundle, "support_mask", None)
                if (
                    support_mask is None
                    or not np.any(np.asarray(support_mask, dtype=bool))
                ):
                    raise RuntimeError(
                        "OTFグリッディング後の有効画素が0です: "
                        f"{line_config.line_name}/{stream_name}。"
                        "中心座標、RA/Dec、マップ範囲、OTF走査判定を確認してください。"
                    )
                hit_map = getattr(gridded_bundle, "image_ext", {}).get("HIT")
                support_count = int(
                    np.count_nonzero(np.asarray(support_mask, dtype=bool))
                )
                hit_pixel_count = (
                    0
                    if hit_map is None
                    else int(np.count_nonzero(np.asarray(hit_map) > 0))
                )
                hit_max = (
                    0
                    if hit_map is None or np.asarray(hit_map).size == 0
                    else int(np.nanmax(np.asarray(hit_map)))
                )
                print(
                    "OTF grid QC: "
                    f"support_pixels={support_count}, "
                    f"hit_pixels={hit_pixel_count}, max_hit={hit_max}",
                    flush=True,
                )
                if GRID_DEBUG_ONLY:
                    rms_png_path = None
                    map_3d.write_otf_bundle(
                        gridded_bundle,
                        str(fits_path),
                        overwrite=True,
                    )
                    hit_result = map_plotting.quicklook(
                        gridded_bundle,
                        ext="HIT",
                        mode="identity",
                        cmap="viridis",
                        norm_mode="linear",
                        title=(
                            f"{line_config.line_name} / {stream_name} "
                            "(pre-baseline hit count)"
                        ),
                        beam=None,
                        save=str(hit_png_path),
                        save_dpi=180,
                        show=False,
                    )
                    hit_figure = hit_result.get("fig")
                    if hit_figure is None:
                        raise RuntimeError(
                            "HIT quicklookがFigureを返しません: "
                            f"{line_config.line_name}/{stream_name}"
                        )
                    pdf.savefig(hit_figure)
                    plt.close(hit_figure)

                    moment_result = map_plotting.quicklook(
                        gridded_bundle,
                        mode="moment0",
                        vel_range=(velocity_min, velocity_max),
                        spectral_unit="km/s",
                        cmap="inferno",
                        norm_mode="asinh",
                        title=(
                            f"{line_config.line_name} / {stream_name} "
                            "(pre-baseline, full auto-derived range)"
                        ),
                        beam="auto",
                        save=str(png_path),
                        save_dpi=180,
                        show=False,
                    )
                    moment_figure = moment_result.get("fig")
                    if moment_figure is None:
                        raise RuntimeError(
                            "pre-baseline moment0 quicklookがFigureを返しません: "
                            f"{line_config.line_name}/{stream_name}"
                        )
                    pdf.savefig(moment_figure)
                    plt.close(moment_figure)
                    map_products.append(
                        OtfMapProduct(
                            line_name=line_config.line_name,
                            stream_name=stream_name,
                            fits_path=fits_path,
                            png_path=png_path,
                            geometry=geometry,
                            scan_png_path=scan_png_path,
                        )
                    )
                    print(f"Saved: {fits_path}")
                    print(f"Saved: {hit_png_path}")
                    print(f"Saved: {png_path}")
                    del hit_figure, hit_result
                    del moment_figure, moment_result
                    del gridded_bundle
                    continue
                baseline_mode = effective_baseline_mode
                if baseline_mode == "manual":
                    print(
                        "Manual 3-D cube baseline: "
                        f"{line_config.line_name}/{stream_name}; "
                        "line-free="
                        + ", ".join(
                            f"{lower:g}..{upper:g} km/s"
                            for lower, upper in manual_linefree
                        ),
                        flush=True,
                    )
                    # In the current library API, manual mode uses these
                    # windows as the exact fit mask; no auto config is needed.
                    linefree_config = None
                    linefree_mode = "manual"
                    linefree_windows = list(manual_linefree)
                    map_title_suffix = "manual line-free windows"
                elif baseline_mode == "auto_3d":
                    print(
                        f"Automatic 3-D line-free detection and baseline: "
                        f"{line_config.line_name}/{stream_name}",
                        flush=True,
                    )
                    linefree_config = map_baseline.LineFreeConfig(
                        mask_kind="voxel_3d",
                        auto_method="local_3d_poly",
                        auto_mask_profile="default",
                        # This API value is an additional Gaussian smoothing
                        # kernel FWHM, not a requested final/target beam.
                        lf3d_detect_spatial_fwhm_arcsec=(
                            line_config.beam_fwhm_arcsec
                        ),
                        lf3d_detect_spectral_width_chan=5,
                        lf3d_min_run_kms=(
                            2.0 * line_config.velocity_step_kms
                        ),
                        lf3d_seed_spatial_fwhm_arcsec=(
                            line_config.beam_fwhm_arcsec
                        ),
                        lf3d_seed_median_width_kms=4.0,
                        lf3d_seed_threshold_sigma=4.0,
                    )
                    linefree_mode = "auto"
                    linefree_windows = None
                    map_title_suffix = "auto-detected signal"
                else:
                    raise RuntimeError(
                        "未対応のMAP_BASELINE_MODEです: "
                        f"{effective_baseline_mode!r}"
                    )
                baseline_config = map_baseline.BaselineConfig(
                    poly_order=line_config.baseline_poly_order,
                    ripple=False,
                    robust=True,
                    robust_mode="selective",
                    voxel_solver="qr",
                )
                bundle = None
                baseline_strategy = baseline_mode
                primary_error: Exception | None = None
                try:
                    bundle = map_baseline.subtract_baseline_from_bundle(
                        gridded_bundle,
                        linefree_cfg=linefree_config,
                        linefree_mode=linefree_mode,
                        linefree_velocity_windows_kms=linefree_windows,
                        load_prior_from_input=False,
                        baseline_cfg=baseline_config,
                        add_qc_hdus=True,
                        update_mosaic_products=True,
                        gain_min=0.5,
                    )
                except (RuntimeError, ValueError) as error:
                    if baseline_mode != "auto_3d":
                        raise
                    primary_error = error
                    print(
                        "Automatic 3-D baseline failed; trying automatic "
                        f"global-1D fallback: {error}",
                        flush=True,
                    )

                if (
                    baseline_mode == "auto_3d"
                    and (
                        bundle is None
                        or not baseline_bundle_has_detected_signal(bundle)
                    )
                ):
                    if bundle is not None:
                        print_baseline_bundle_statistics(
                            bundle,
                            strategy="auto_3d_rejected",
                        )
                    global_linefree_config = map_baseline.LineFreeConfig(
                        mask_kind="global_1d",
                        auto_method="agg_1d",
                        smooth_width=51,
                        sigma=4.0,
                        iters=6,
                        pad_chan=3,
                        min_linefree_frac=0.35,
                        conservative_quantile=0.90,
                        conservative_both_tails=True,
                    )
                    bundle = map_baseline.subtract_baseline_from_bundle(
                        gridded_bundle,
                        linefree_cfg=global_linefree_config,
                        linefree_mode="auto",
                        linefree_velocity_windows_kms=None,
                        load_prior_from_input=False,
                        baseline_cfg=baseline_config,
                        add_qc_hdus=True,
                        update_mosaic_products=True,
                        gain_min=0.5,
                    )
                    baseline_strategy = "auto_global_1d_fallback"
                    map_title_suffix = (
                        "auto-detected signal; global-1D fallback"
                    )

                if bundle is None:
                    raise RuntimeError(
                        "ベースライン処理結果がありません: "
                        f"{line_config.line_name}/{stream_name}; "
                        f"primary_error={primary_error}"
                    )
                bundle.meta["pipeline_baseline_strategy"] = baseline_strategy
                if manual_linefree:
                    bundle.meta["pipeline_linefree_ranges_kms"] = json.dumps(
                        [list(pair) for pair in manual_linefree]
                    )
                baseline_statistics = print_baseline_bundle_statistics(
                    bundle,
                    strategy=baseline_strategy,
                )
                if baseline_statistics["finite_cube"] == 0:
                    raise RuntimeError(
                        "ベースライン処理後のcubeに有限値がありません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                if "MOMENT0" not in getattr(bundle, "image_ext", {}):
                    raise RuntimeError(
                        "自動line-free検出後にMOMENT0が作られていません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                if (
                    baseline_statistics["signal_true"] == 0
                    or baseline_statistics["moment0_finite"] == 0
                    or baseline_statistics["moment0_nonzero"] == 0
                ):
                    raise RuntimeError(
                        "3Dおよびglobal-1Dの自動信号検出で、有効な"
                        "MOMENT0を作れません: "
                        f"{line_config.line_name}/{stream_name}。"
                        "速度範囲またはS/Nを確認してください。"
                    )
                add_linefree_rms_map(bundle)
                map_3d.write_otf_bundle(
                    bundle,
                    str(fits_path),
                    overwrite=True,
                )
                validate_written_map_extensions(
                    fits_path,
                    ("MOMENT0", "RMS", "RMS_NCHAN"),
                )
                plot_result = map_plotting.quicklook(
                    bundle,
                    ext="MOMENT0",
                    mode="identity",
                    cmap="inferno",
                    norm_mode="asinh",
                    title=(
                        f"{line_config.line_name} / {stream_name} "
                        f"({map_title_suffix})"
                    ),
                    beam="auto",
                    save=str(png_path),
                    save_dpi=180,
                    show=False,
                )
                figure = plot_result.get("fig")
                if figure is None:
                    raise RuntimeError(
                        f"quicklookがFigureを返しません: {line_config.line_name}/{stream_name}"
                    )
                pdf.savefig(figure)
                plt.close(figure)
                rms_result = map_plotting.quicklook(
                    bundle,
                    ext="RMS",
                    mode="identity",
                    cmap="viridis",
                    norm_mode="linear",
                    title=(
                        f"{line_config.line_name} / {stream_name} "
                        "(line-free RMS)"
                    ),
                    beam="auto",
                    save=str(rms_png_path),
                    save_dpi=180,
                    show=False,
                )
                rms_figure = rms_result.get("fig")
                if rms_figure is None:
                    raise RuntimeError(
                        "RMS quicklookがFigureを返しません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                pdf.savefig(rms_figure)
                plt.close(rms_figure)
                map_products.append(
                    OtfMapProduct(
                        line_name=line_config.line_name,
                        stream_name=stream_name,
                        fits_path=fits_path,
                        png_path=png_path,
                        geometry=geometry,
                        rms_png_path=rms_png_path,
                        scan_png_path=scan_png_path,
                    )
                )
                if stream_name != "COMBINED":
                    line_summary_entries.append(
                        MapSummaryEntry(
                            line_name=line_config.line_name,
                            stream_name=stream_name,
                            moment0=np.array(
                                bundle.image_ext["MOMENT0"],
                                dtype=float,
                                copy=True,
                            ),
                            rms=np.array(
                                bundle.image_ext["RMS"],
                                dtype=float,
                                copy=True,
                            ),
                            geometry=geometry,
                        )
                    )
                print(f"Saved: {fits_path}")
                print(f"Saved: {png_path}")
                print(f"Saved: {rms_png_path}")
                # The FITS and PNG are authoritative outputs.  Keeping every
                # 3-D cube and its QC extensions in map_products makes a
                # full-IF run retain several GB unnecessarily.
                del figure, plot_result
                del rms_figure, rms_result
                del bundle, gridded_bundle

            if line_summary_entries:
                assert summary_pdf is not None
                for page, summary_figure in enumerate(create_line_map_summary_pages(line_summary_entries, plt=plt), 1):
                    summary_png_path = output_directory / (
                        f"{observation_name}-{line_config.output_label}-"
                        f"all-if-moment0-rms-summary-page{page:02d}.png"
                    )
                    summary_figure.savefig(summary_png_path, dpi=180)
                    summary_pdf.savefig(summary_figure)
                    plt.close(summary_figure)
                    summary_png_paths.append(summary_png_path)
                    print(f"Saved: {summary_png_path}")

    print(f"Saved: {pdf_path}")
    if summary_pdf_path is not None:
        print(f"Saved: {summary_pdf_path}")
    return map_products, pdf_path, summary_pdf_path, summary_png_paths


def read_diagnostic_scantable(fits_path: Path) -> Any:
    """SDFITSを読み、行数とスペクトル配列を検証する。"""
    np, _, fitsio, _ = _import_analysis_dependencies()
    scantable = fitsio.read_scantable(str(fits_path))
    spectra = rectangular_spectral_data(scantable.data, source=fits_path)
    if len(scantable.table) != spectra.shape[0]:
        raise RuntimeError(
            f"SDFITSの行数とDATAの行数が一致しません: {fits_path} "
            f"(table={len(scantable.table)}, DATA={spectra.shape[0]})"
        )
    # 後続処理で同じ検査を繰り返さないよう矩形配列に揃える。
    scantable.data = np.asarray(spectra, dtype=float)
    return scantable


def rectangular_spectral_data(data: Any, source: Path | str = "SDFITS") -> Any:
    """Scantable.dataを ``(row, channel)`` の浮動小数配列にする。"""
    np, _, _, _ = _import_analysis_dependencies()
    if isinstance(data, np.ndarray) and data.ndim == 2:
        if data.shape[0] == 0 or data.shape[1] == 0:
            raise RuntimeError(f"SDFITSのDATAが空です: {source}")
        return np.asarray(data, dtype=float)

    try:
        rows = [np.asarray(row, dtype=float).reshape(-1) for row in data]
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"SDFITSのDATAを2次元配列として読めません: {source}") from error
    if not rows or rows[0].size == 0:
        raise RuntimeError(f"SDFITSのDATAが空です: {source}")
    channel_counts = {int(row.size) for row in rows}
    if len(channel_counts) != 1:
        raise RuntimeError(
            f"SDFITS内でチャンネル数が行ごとに異なります: {source} "
            f"(NCHAN={sorted(channel_counts)})"
        )
    return np.stack(rows, axis=0)


def observation_modes(table: Any) -> Any:
    """OBSMODEを大文字の行配列に正規化する。"""
    np, _, _, _ = _import_analysis_dependencies()
    if "OBSMODE" not in table.columns:
        return np.full(len(table), "UNKNOWN", dtype=object)

    def normalize(value: Any) -> str:
        if isinstance(value, bytes):
            value = value.decode(errors="replace")
        text = str(value).strip().upper()
        return text if text and text not in {"NAN", "NONE", "<NA>"} else "UNKNOWN"

    return np.asarray([normalize(value) for value in table["OBSMODE"]], dtype=object)


def integration_times_seconds(
    table: Any,
    *,
    required_rows: Any | None = None,
) -> Any:
    """EXPOSURE/INTTIME/DURから行ごとの積分時間[s]を得る。

    積分時間重みを保証するため、使用対象行の欠損・非有限・0以下を
    等重みへ黙って置換せずエラーにする。
    """
    np, pd, _, _ = _import_analysis_dependencies()
    if required_rows is None:
        required = np.ones(len(table), dtype=bool)
    else:
        required = np.asarray(required_rows, dtype=bool)
        if required.shape != (len(table),):
            raise ValueError(
                "required_rowsの長さが観測tableと一致しません。"
            )
    for column in ("EXPOSURE", "INTTIME", "DUR"):
        if column not in table.columns:
            continue
        values = pd.to_numeric(table[column], errors="coerce").to_numpy(dtype=float)
        invalid = required & (~np.isfinite(values) | (values <= 0.0))
        if np.any(invalid):
            raise RuntimeError(
                f"{column}に非有限または0以下の使用対象行があります: "
                f"{int(np.count_nonzero(invalid))}/"
                f"{int(np.count_nonzero(required))} rows"
            )
        return values
    raise RuntimeError(
        "積分時間重みに必要なEXPOSURE/INTTIME/DUR列がありません。"
    )


def _numeric_time_to_datetime(values: Any, pd: Any, np: Any) -> Any | None:
    """MJDまたはUnix secondsの数値列をUTC時刻にする。"""
    numeric = pd.to_numeric(values, errors="coerce").to_numpy(dtype=float)
    finite = numeric[np.isfinite(numeric)]
    if finite.size == 0:
        return None
    if float(np.nanmedian(np.abs(finite))) < 1.0e6:
        return pd.DatetimeIndex(
            pd.to_datetime(
                numeric,
                unit="D",
                origin=pd.Timestamp("1858-11-17"),
                utc=True,
                errors="coerce",
            )
        )
    return pd.DatetimeIndex(pd.to_datetime(numeric, unit="s", utc=True, errors="coerce"))


def _elapsed_from_datetimes(timestamps: Any, pd: Any, np: Any) -> Any | None:
    valid = ~timestamps.isna()
    if not valid.any():
        return None
    start = timestamps[valid].min()
    elapsed = np.full(len(timestamps), np.nan, dtype=float)
    elapsed[valid] = (
        timestamps[valid] - start
    ).total_seconds().to_numpy(dtype=float)
    return elapsed


def elapsed_seconds_from_table(table: Any) -> Any:
    """観測開始を0 sとする行ごとの経過時間を得る。

    時刻の優先順位はパッケージ本体と合わせ、TIMESTAMP、MJD、
    DATE-OBS/DATEOBS (+ TIME)、legacy TIMEとする。
    """
    np, pd, _, _ = _import_analysis_dependencies()
    if len(table) == 0:
        raise RuntimeError("SDFITSの観測tableが空です。")

    if "TIMESTAMP" in table.columns:
        series = table["TIMESTAMP"]
        if pd.api.types.is_numeric_dtype(series.dtype):
            timestamps = _numeric_time_to_datetime(series, pd, np)
        else:
            timestamps = pd.DatetimeIndex(pd.to_datetime(series, utc=True, errors="coerce"))
        if timestamps is not None:
            elapsed = _elapsed_from_datetimes(timestamps, pd, np)
            if elapsed is not None:
                return elapsed

    if "MJD" in table.columns:
        timestamps = _numeric_time_to_datetime(table["MJD"], pd, np)
        if timestamps is not None:
            elapsed = _elapsed_from_datetimes(timestamps, pd, np)
            if elapsed is not None:
                return elapsed

    for date_column in ("DATE-OBS", "DATEOBS"):
        if date_column not in table.columns:
            continue
        timestamps = pd.DatetimeIndex(
            pd.to_datetime(table[date_column], utc=True, errors="coerce")
        )
        valid = ~timestamps.isna()
        if not valid.any():
            continue
        if "TIME" in table.columns:
            time_seconds = pd.to_numeric(table["TIME"], errors="coerce").to_numpy(dtype=float)
            # DATE-OBSが日付のみならTIMEをその日の秒数として足す。
            midnight_only = bool(
                (timestamps[valid] == timestamps[valid].normalize()).all()
            )
            if midnight_only and np.isfinite(time_seconds).any():
                offsets = np.where(np.isfinite(time_seconds), time_seconds, 0.0)
                timestamps = timestamps + pd.to_timedelta(offsets, unit="s")
        elapsed = _elapsed_from_datetimes(timestamps, pd, np)
        if elapsed is not None:
            return elapsed

    if "TIME" in table.columns:
        raw_time = pd.to_numeric(table["TIME"], errors="coerce").to_numpy(dtype=float)
        finite = np.isfinite(raw_time)
        if finite.any():
            median_abs = float(np.nanmedian(np.abs(raw_time[finite])))
            if median_abs >= 1.0e4:
                timestamps = _numeric_time_to_datetime(table["TIME"], pd, np)
                if timestamps is not None:
                    elapsed = _elapsed_from_datetimes(timestamps, pd, np)
                    if elapsed is not None:
                        return elapsed
            elapsed = np.full(len(table), np.nan, dtype=float)
            elapsed[finite] = raw_time[finite] - np.nanmin(raw_time[finite])
            return elapsed

    raise RuntimeError(
        "SDFITSに時刻列(TIMESTAMP/MJD/DATE-OBS/DATEOBS/TIME)がありません。"
    )


def row_spectral_wcs(scantable: Any, row_index: int = 0) -> dict[str, Any]:
    """指定行のカラム値を優先してスペクトルWCSを組み立てる。"""
    np, pd, _, _ = _import_analysis_dependencies()
    if not 0 <= row_index < len(scantable.table):
        raise IndexError(
            f"SDFITS行番号が範囲外です: {row_index} "
            f"(rows={len(scantable.table)})"
        )
    metadata = dict(scantable.meta or {})
    row = scantable.table.iloc[row_index]
    for key in SPECTRAL_WCS_KEYS:
        if key not in scantable.table.columns:
            continue
        value = row[key]
        if isinstance(value, bytes):
            value = value.decode(errors="replace")
        if not np.isscalar(value) or pd.isna(value):
            continue
        if isinstance(value, np.generic):
            value = value.item()
        if str(value).strip():
            metadata[key] = value
    return metadata


def frequency_axis_hz(scantable: Any, row_index: int = 0) -> Any:
    """converterが記録した行ごとのFITS WCSから周波数軸[Hz]を作る。"""
    np, _, _, freq_axis_from_wcs = _import_analysis_dependencies()
    spectra = rectangular_spectral_data(scantable.data)
    metadata = row_spectral_wcs(scantable, row_index=row_index)
    ctype1 = str(metadata.get("CTYPE1", "FREQ")).strip().upper()
    if not ctype1.startswith("FREQ"):
        raise RuntimeError(
            f"SDFITSのスペクトル軸が周波数ではありません: CTYPE1={ctype1}"
        )
    try:
        axis = freq_axis_from_wcs(metadata, nchan=spectra.shape[1])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(
            "SDFITSのCRVAL1/CDELT1/CRPIX1から周波数軸を作れません。"
        ) from error
    return np.asarray(axis, dtype=float)


def _flagged_rows(table: Any) -> Any:
    """FLAGROWの真値を安全にbool配列へ変換する。"""
    np, _, _, _ = _import_analysis_dependencies()
    if "FLAGROW" not in table.columns:
        return np.zeros(len(table), dtype=bool)

    def as_bool(value: Any) -> bool:
        if isinstance(value, bytes):
            value = value.decode(errors="replace")
        if isinstance(value, str):
            return value.strip().lower() in {"true", "t", "1", "yes", "y", "on"}
        try:
            return bool(value) if value is not None else False
        except (TypeError, ValueError):
            return False

    return np.asarray([as_bool(value) for value in table["FLAGROW"]], dtype=bool)


def _ordered_modes(modes: Any, valid_rows: Any) -> tuple[str, ...]:
    """ON/HOT/OFFを先頭にし、その他は出現順で並べる。"""
    found = list(dict.fromkeys(str(mode) for mode in modes[valid_rows]))
    preferred = [mode for mode in ("ON", "HOT", "OFF") if mode in found]
    return tuple(preferred + [mode for mode in found if mode not in preferred])


def _weighted_nanmean(spectra: Any, weights: Any) -> Any:
    """チャンネルごとにNaNを除いた重み付き平均を得る。"""
    np, _, _, _ = _import_analysis_dependencies()
    spectra = np.asarray(spectra, dtype=float)
    weights = np.asarray(weights, dtype=float).reshape(-1, 1)
    finite = np.isfinite(spectra) & np.isfinite(weights) & (weights > 0.0)
    numerator = np.sum(np.where(finite, spectra * weights, 0.0), axis=0)
    denominator = np.sum(np.where(finite, weights, 0.0), axis=0)
    result = np.full(spectra.shape[1], np.nan, dtype=float)
    np.divide(numerator, denominator, out=result, where=denominator > 0.0)
    return result


def _history_channel_list(scantable: Any, key: str) -> tuple[int, ...]:
    """Read a JSON channel list written by the auditable spur stage."""
    value = (getattr(scantable, "history", {}) or {}).get(key, "[]")
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
        return tuple(sorted({int(channel) for channel in parsed}))
    except (TypeError, ValueError, json.JSONDecodeError):
        print(
            f"Warning: ignoring malformed {key} in Scantable history: "
            f"{value!r}",
            file=sys.stderr,
        )
        return ()


def _history_channel_value_pairs(
    scantable: Any,
    key: str,
) -> tuple[tuple[int, float], ...]:
    """Read a JSON channel-to-value mapping written by the spur detector."""
    value = (getattr(scantable, "history", {}) or {}).get(key, "{}")
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
        if not isinstance(parsed, dict):
            raise TypeError("expected object")
        pairs = []
        for channel, raw_value in parsed.items():
            channel_number = int(channel)
            numeric_value = float(raw_value)
            if channel_number < 0 or not math.isfinite(numeric_value):
                raise ValueError("channel/value must be nonnegative/finite")
            pairs.append((channel_number, numeric_value))
        return tuple(sorted(pairs))
    except (TypeError, ValueError, json.JSONDecodeError):
        print(
            f"Warning: ignoring malformed {key} in Scantable history: "
            f"{value!r}",
            file=sys.stderr,
        )
        return ()


def _history_optional_text(scantable: Any, key: str) -> str | None:
    """Return one nonempty history value as normalized text."""
    value = (getattr(scantable, "history", {}) or {}).get(key)
    if isinstance(value, bytes):
        value = value.decode(errors="replace")
    if value is None or not str(value).strip():
        return None
    return str(value).strip()


def _intensity_unit(scantable: Any) -> str:
    """BUNITをmeta、次いでtableから得る。"""
    value = (scantable.meta or {}).get("BUNIT")
    if value is not None and str(value).strip():
        return str(value).strip()
    if "BUNIT" in scantable.table.columns:
        for value in scantable.table["BUNIT"]:
            if isinstance(value, bytes):
                value = value.decode(errors="replace")
            if value is not None and str(value).strip() not in {"", "nan", "None"}:
                return str(value).strip()
    return "Intensity"


def diagnostic_intensity_unit(
    scantable: Any,
    *,
    raw_detector_values: bool = False,
) -> str:
    """Return a display unit without presenting detector counts as Kelvin.

    Some converter generations label the uncalibrated ``CALSTAT=RAW`` DATA
    column as K/Ta*.  The pre-calibration diagnostic intentionally plots those
    detector values before chopper-wheel calibration, so its physical unit
    must not be inferred from that premature FITS label.
    """
    if raw_detector_values:
        return "raw detector units"
    return _intensity_unit(scantable)


def _spectral_display_scale(scantable: Any) -> tuple[float, str]:
    """CTYPE1/CUNIT1から表示・積分用の単位変換を決める。"""
    _, pd, _, _ = _import_analysis_dependencies()
    metadata = row_spectral_wcs(scantable, row_index=0)
    ctype1 = str(metadata.get("CTYPE1", "FREQ")).strip().upper()
    if "CUNIT1" in scantable.table.columns:
        units = {
            str(value.decode(errors="replace") if isinstance(value, bytes) else value)
            .strip()
            .lower()
            .replace(" ", "")
            for value in scantable.table["CUNIT1"]
            if value is not None and not pd.isna(value)
        }
    else:
        units = {
            str(metadata.get("CUNIT1", "")).strip().lower().replace(" ", "")
        }

    if ctype1.startswith("FREQ"):
        scale_by_unit = {
            "": 1.0e-9,
            "hz": 1.0e-9,
            "khz": 1.0e-6,
            "mhz": 1.0e-3,
            "ghz": 1.0,
        }
        display_unit = "GHz"
    elif ctype1.startswith(("VRAD", "VELO")):
        scale_by_unit = {
            "": 1.0e-3,
            "m/s": 1.0e-3,
            "ms-1": 1.0e-3,
            "m.s-1": 1.0e-3,
            "km/s": 1.0,
            "kms-1": 1.0,
            "km.s-1": 1.0,
        }
        display_unit = "km/s"
    else:
        raise RuntimeError(f"非対応のスペクトル軸です: CTYPE1={ctype1}")

    unsupported = units - set(scale_by_unit)
    if unsupported:
        raise RuntimeError(
            f"{ctype1} で非対応のCUNIT1です: "
            + ", ".join(sorted(unsupported))
        )
    scales = {scale_by_unit[unit] for unit in units} or {scale_by_unit[""]}
    if len(scales) != 1:
        raise RuntimeError(
            f"SDFITS内でCUNIT1のスケールが統一されていません: {sorted(units)}"
        )
    return scales.pop(), display_unit


def _spectral_integral_per_row(
    scantable: Any,
    spectra: Any,
) -> tuple[Any, Any, str]:
    """各行を周波数[GHz]または速度[km/s]で台形積分する。"""
    np, pd, _, _ = _import_analysis_dependencies()
    spectra = np.asarray(spectra, dtype=float)
    scale, display_unit = _spectral_display_scale(scantable)
    if spectra.shape[1] < 2:
        return (
            np.full(spectra.shape[0], np.nan, dtype=float),
            np.arange(spectra.shape[1], dtype=float),
            display_unit,
        )

    meta_cdelt1 = (scantable.meta or {}).get("CDELT1", np.nan)
    try:
        meta_cdelt1 = float(meta_cdelt1)
    except (TypeError, ValueError):
        meta_cdelt1 = np.nan
    if "CDELT1" in scantable.table.columns:
        cdelt1 = pd.to_numeric(
            scantable.table["CDELT1"], errors="coerce"
        ).to_numpy(dtype=float)
        cdelt1 = np.where(np.isfinite(cdelt1), cdelt1, meta_cdelt1)
    else:
        cdelt1 = np.full(spectra.shape[0], meta_cdelt1, dtype=float)
    if not np.all(np.isfinite(cdelt1)):
        raise RuntimeError("SDFITSに有効なCDELT1がありません。")
    widths = np.abs(cdelt1) * scale

    spectral_axis, axis_unit = spectral_axis_in_display_unit(
        scantable,
        nchan=spectra.shape[1],
    )
    if axis_unit != display_unit:
        raise RuntimeError(
            "スペクトル積分軸の単位が内部で一致しません: "
            f"{axis_unit} != {display_unit}"
        )

    left = spectra[:, :-1]
    right = spectra[:, 1:]
    valid_pair = np.isfinite(left) & np.isfinite(right)
    pair_areas = np.where(valid_pair, 0.5 * (left + right), 0.0)
    integrals = np.sum(pair_areas, axis=1) * widths
    integrals[~valid_pair.any(axis=1)] = np.nan
    return integrals, spectral_axis, display_unit


def calculate_if_diagnostics(
    scantable: Any,
    *,
    raw_detector_values: bool = False,
) -> IfDiagnosticSeries:
    """1 IFの重み付き平均とスペクトル軸積分時系列を作る。"""
    np, _, _, _ = _import_analysis_dependencies()
    spectra = rectangular_spectral_data(scantable.data)
    if len(scantable.table) != spectra.shape[0]:
        raise RuntimeError(
            "SDFITSの観測tableとスペクトルの行数が一致しません。"
        )

    flagged = _flagged_rows(scantable.table)
    modes = observation_modes(scantable.table)
    exposure = integration_times_seconds(
        scantable.table,
        required_rows=~flagged,
    )
    elapsed = elapsed_seconds_from_table(scantable.table)
    valid_rows = (~flagged) & np.isfinite(exposure) & (exposure > 0.0)
    if not valid_rows.any():
        raise RuntimeError("FLAGROWを除くと使用できるSDFITS行がありません。")

    mode_names = _ordered_modes(modes, valid_rows)
    weighted_spectra = {
        mode: _weighted_nanmean(
            spectra[valid_rows & (modes == mode)],
            exposure[valid_rows & (modes == mode)],
        )
        for mode in mode_names
    }
    integrated, spectral_axis, spectral_axis_unit = _spectral_integral_per_row(
        scantable,
        spectra,
    )
    integrated[flagged] = np.nan
    raw_counts = None
    if raw_detector_values:
        # A channel sum, not a frequency integral; incomplete rows are excluded.
        raw_counts = np.sum(spectra, axis=1, dtype=float)
        raw_counts[flagged | ~np.all(np.isfinite(spectra), axis=1)] = np.nan
    intensity_unit = diagnostic_intensity_unit(
        scantable,
        raw_detector_values=raw_detector_values,
    )
    return IfDiagnosticSeries(
        channel=np.arange(spectra.shape[1], dtype=int),
        spectral_axis=spectral_axis,
        spectral_axis_unit=spectral_axis_unit,
        elapsed_seconds=elapsed,
        modes=modes,
        weighted_mean_spectra=weighted_spectra,
        spectral_integrated_intensity=integrated,
        raw_total_counts=raw_counts,
        intensity_unit=intensity_unit,
        integrated_intensity_unit=f"{intensity_unit} {spectral_axis_unit}",
        row_count=int(len(scantable.table)),
        flagged_row_count=int(np.count_nonzero(flagged)),
        spur_candidate_channels=_history_channel_list(
            scantable,
            "post_qc_spur_promoted_candidates",
        ),
        spur_repaired_channels=_history_channel_list(
            scantable,
            "post_qc_spur_repaired_channels",
        ),
        spur_processing_mode=_history_optional_text(
            scantable,
            "post_qc_spur_mode",
        ),
        spur_candidate_before_values=_history_channel_value_pairs(
            scantable,
            "post_qc_spur_weighted_mean_k",
        ),
    )


def _linear_coordinate_at_channel(values: Any, channel: Any) -> Any:
    """Evaluate a linear spectral coordinate at fractional channel values."""
    np, _, _, _ = _import_analysis_dependencies()
    coordinates = np.asarray(values, dtype=float).reshape(-1)
    requested = np.asarray(channel, dtype=float)
    if coordinates.size < 2:
        return np.full_like(requested, np.nan, dtype=float)
    slope = float(
        (coordinates[-1] - coordinates[0]) / (coordinates.size - 1)
    )
    return coordinates[0] + requested * slope


def _diagnostic_spectral_plot_coordinates(
    product: ConversionProduct,
    diagnostic: IfDiagnosticSeries,
    *,
    full_raw_channel_axis: bool = False,
) -> tuple[Any, str, Any | None, str | None]:
    """Return primary and secondary physical coordinates for a spectrum."""
    np, _, _, _ = _import_analysis_dependencies()
    values = np.asarray(diagnostic.spectral_axis, dtype=float).reshape(-1)
    unit = diagnostic.spectral_axis_unit.strip().lower()
    if full_raw_channel_axis:
        secondary_label = (
            "Frequency [GHz]"
            if unit == "ghz"
            else f"Spectral coordinate [{diagnostic.spectral_axis_unit}]"
        )
        return (
            np.asarray(diagnostic.channel, dtype=float).reshape(-1),
            "Channel",
            values,
            secondary_label,
        )
    rest_frequency_hz = LINE_RESTFREQ_HZ.get(product.line_name)
    if unit == "ghz":
        velocity = diagnostic.velocity_axis_kms
        velocity_label = diagnostic.velocity_axis_label
        if velocity is None and rest_frequency_hz is not None:
            velocity = 299792.458 * (
                1.0 - values * 1.0e9 / float(rest_frequency_hz)
            )
            velocity_label = "Radio velocity (uncorrected) [km/s]"
        return (
            values,
            "Frequency [GHz]",
            velocity,
            velocity_label or "LSRK velocity [km/s]",
        )
    if unit in {"km/s", "kms-1", "km.s-1"}:
        frequency = None
        if rest_frequency_hz is not None:
            frequency = (
                float(rest_frequency_hz)
                * (1.0 - values / 299792.458)
                / 1.0e9
            )
        return values, "LSRK velocity [km/s]", frequency, "Frequency [GHz]"
    return values, f"Spectral coordinate [{diagnostic.spectral_axis_unit}]", None, None


def _add_spectral_secondary_axis(
    axis: Any,
    primary_values: Any,
    secondary_values: Any | None,
    secondary_label: str | None,
    *,
    label_size: float | None = None,
) -> Any | None:
    """Add a linearly aligned physical coordinate above a spectrum."""
    np, _, _, _ = _import_analysis_dependencies()
    if secondary_values is None or not secondary_label:
        return None
    primary = np.asarray(primary_values, dtype=float).reshape(-1)
    secondary = np.asarray(secondary_values, dtype=float).reshape(-1)
    finite = np.isfinite(primary) & np.isfinite(secondary)
    if np.count_nonzero(finite) < 2:
        return None
    p = primary[finite]
    s = secondary[finite]
    primary_span = float(p[-1] - p[0])
    secondary_span = float(s[-1] - s[0])
    if primary_span == 0.0 or secondary_span == 0.0:
        return None
    slope = secondary_span / primary_span
    intercept = float(s[0] - slope * p[0])

    def forward(value: Any) -> Any:
        return intercept + slope * np.asarray(value, dtype=float)

    def inverse(value: Any) -> Any:
        return (np.asarray(value, dtype=float) - intercept) / slope

    secondary_axis = axis.secondary_xaxis(
        "top",
        functions=(forward, inverse),
    )
    secondary_axis.set_xlabel(secondary_label, fontsize=label_size)
    if label_size is not None:
        secondary_axis.tick_params(labelsize=label_size)
    return secondary_axis


def _disable_x_axis_offset(axis: Any) -> None:
    """Keep GHz/velocity tick labels self-contained and easy to compare."""
    formatter = axis.xaxis.get_major_formatter()
    if hasattr(formatter, "set_useOffset"):
        formatter.set_useOffset(False)
    if hasattr(formatter, "set_scientific"):
        formatter.set_scientific(False)


def _set_spectrum_physical_limits(
    axis: Any,
    primary_values: Any,
    requested_channel_range: tuple[float, float] | None,
) -> None:
    """Show the full physical axis or a requested fractional-channel slice."""
    np, _, _, _ = _import_analysis_dependencies()
    values = np.asarray(primary_values, dtype=float).reshape(-1)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return
    if requested_channel_range is None:
        bounds = (float(values[0]), float(values[-1]))
    else:
        converted = _linear_coordinate_at_channel(
            values,
            requested_channel_range,
        )
        bounds = (float(converted[0]), float(converted[1]))
    axis.set_xlim(*bounds)


def _autoscale_spectrum_y_to_channel_range(
    axis: Any,
    diagnostic: IfDiagnosticSeries,
    requested_channel_range: tuple[float, float] | None,
) -> None:
    """Scale a zoomed spectrum from values inside the requested range only."""
    if requested_channel_range is None:
        return
    np, _, _, _ = _import_analysis_dependencies()
    start = max(0, int(math.floor(requested_channel_range[0])))
    stop = min(
        len(diagnostic.channel),
        int(math.ceil(requested_channel_range[1])) + 1,
    )
    values = np.concatenate(
        [
            np.asarray(spectrum, dtype=float).reshape(-1)[start:stop]
            for spectrum in diagnostic.weighted_mean_spectra.values()
        ]
    )
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return
    lower = float(np.min(finite))
    upper = float(np.max(finite))
    span = upper - lower
    padding = 0.06 * span if span > 0.0 else max(abs(lower) * 0.06, 1.0)
    axis.set_ylim(lower - padding, upper + padding)


def total_power_statistics(times: Any, values: Any, bin_seconds: float = 10.0) -> dict[str, Any]:
    """Per-mode, unweighted dump statistics; bins are anchored at observation start."""
    np, _, _, _ = _import_analysis_dependencies()
    if not math.isfinite(bin_seconds) or bin_seconds <= 0:
        raise ValueError("bin_seconds must be finite and positive")
    times, values = np.asarray(times, dtype=float), np.asarray(values, dtype=float)
    keep = np.isfinite(times) & np.isfinite(values)
    times, values = times[keep], values[keep]
    result = {"valid_dumps": int(values.size), "median_counts": None,
              "robust_sigma_percent": None, "bin_seconds": bin_seconds, "bins": []}
    if not values.size:
        return result
    center = float(np.median(values))
    result["median_counts"] = center
    if abs(center) > np.finfo(float).eps * max(1.0, float(np.max(np.abs(values)))):
        result["robust_sigma_percent"] = float(100 * 1.4826 * np.median(np.abs(values - center)) / abs(center))
    ids = np.floor(times / bin_seconds).astype(np.int64)
    for index in np.unique(ids):
        selected = ids == index
        sample = values[selected]
        median = float(np.median(sample))
        result["bins"].append({"time_seconds": float(np.median(times[selected])),
                               "count": int(sample.size), "median_counts": median,
                               "mean_counts": float(np.mean(sample)),
                               "mad_sigma_counts": (float(1.4826 * np.median(np.abs(sample - median)))
                                                    if sample.size > 1 else None)})
    return result


def _raw_total_power_statistics_label(statistic: str) -> str:
    try:
        return RAW_TOTAL_POWER_STATISTICS_LABELS[statistic]
    except KeyError as error:
        raise ValueError(f"未対応のTP統計量です: {statistic!r}") from error


def _plot_raw_total_power(
    axis: Any, diagnostic: IfDiagnosticSeries, *, count_units: bool,
    total_power_statistic: str = "median",
) -> None:
    """Plot 10 s medians or means as points; retain robust scatter in QC."""
    _raw_total_power_statistics_label(total_power_statistic)
    np, _, _, _ = _import_analysis_dependencies()
    if diagnostic.raw_total_counts is None:
        axis.text(0.5, 0.5, "Raw channel-sum counts unavailable", ha="center", transform=axis.transAxes)
    else:
        counts = np.asarray(diagnostic.raw_total_counts, dtype=float)
        for index, mode in enumerate(diagnostic.weighted_mean_spectra):
            selected = (diagnostic.modes == mode) & np.isfinite(diagnostic.elapsed_seconds) & np.isfinite(counts)
            times, values = diagnostic.elapsed_seconds[selected], counts[selected]
            stats = total_power_statistics(times, values)
            if not stats["valid_dumps"]:
                continue
            center, sigma = stats["median_counts"], stats["robust_sigma_percent"]
            if not count_units and sigma is None:
                axis.plot([], [], label=f"{mode}: relative change undefined (zero median)")
                continue
            scale = 1.0 if count_units else 100.0 / abs(center)
            offset = center
            label = f"{mode}: median={center:.3g}; robust sigma=" + (f"{sigma:.2f}%" if sigma is not None else "N/A")
            bins = stats["bins"]
            point_key = f"{total_power_statistic}_counts"
            axis.plot([item["time_seconds"] for item in bins],
                      [(item[point_key] - offset) * scale for item in bins],
                      linestyle="", marker="o", markersize=4,
                      color=f"C{index}", label=label)
    axis.axhline(0.0, color="0.25", linewidth=2.5, linestyle="-", zorder=1.8)
    axis.set_title("Raw", fontsize=18)
    axis.set_xlabel("Seconds from observation start", fontsize=18)
    axis.set_ylabel("Change from each mode median [raw counts]" if count_units else "Change from each mode median [%]", fontsize=18)
    axis.tick_params(labelsize=16)
    axis.yaxis.get_offset_text().set_fontsize(16)
    axis.grid(True, alpha=0.25)
    if axis.get_legend_handles_labels()[0]:
        axis.legend(loc="best", fontsize=12)


def _scale_diagnostic_figure_fonts(figure: Any, factor: float) -> None:
    """Scale all text, including secondary axes and future tick labels."""
    from matplotlib.text import Text

    font_sizes = {text: text.get_fontsize() for text in figure.findobj(match=Text)}
    axes = list(figure.axes)
    for axis in axes:
        axes.extend(axis.child_axes)
        for name, coordinate in (("x", axis.xaxis), ("y", axis.yaxis)):
            major_size = coordinate.get_major_ticks(1)[0].label1.get_fontsize()
            minor_size = coordinate.get_minor_ticks(1)[0].label1.get_fontsize()
            axis.tick_params(axis=name, which="major", labelsize=major_size * factor)
            axis.tick_params(axis=name, which="minor", labelsize=minor_size * factor)
    for text, size in font_sizes.items():
        text.set_fontsize(size * factor)


def create_if_diagnostic_figure(
    product: ConversionProduct,
    diagnostic: IfDiagnosticSeries,
    *,
    normalize_total_power: bool = False,
    stage: str = "processed",
    spectrum_channel_range: tuple[float, float] | None = None,
    display_range_label: str | None = None,
    panel: str = "combined",
    total_power_statistic: str = "median",
) -> Any:
    """Create a combined or single-panel diagnostic figure for one IF."""
    np, _, _, _ = _import_analysis_dependencies()
    try:
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise RuntimeError("SDFITSの作図にmatplotlibが必要です。") from error

    if panel not in {"combined", "spectrum", "total-power", "total-power-count-deviation"}:
        raise ValueError(f"未対応の診断panelです: {panel!r}")
    if panel == "combined":
        figure, (spectrum_axis, time_axis) = plt.subplots(
            2,
            1,
            figsize=(11.69, 8.27),
            constrained_layout=True,
        )
    else:
        figure, single_axis = plt.subplots(
            1,
            1,
            figsize=(11.69, 8.27),
            constrained_layout=True,
        )
        spectrum_axis = single_axis if panel == "spectrum" else None
        time_axis = single_axis if panel.startswith("total-power") else None
    show_spur_annotations = not stage.strip().lower().startswith("raw")
    raw_font_scale = 2.0
    title = (
        f"{product.line_name} / {product.stream_name} | {stage}"
    )
    if show_spur_annotations:
        title += (
            f" | spur candidates={len(diagnostic.spur_candidate_channels)}, "
            f"repaired={len(diagnostic.spur_repaired_channels)}"
        )
    if display_range_label:
        title += f" | {display_range_label}"
    if not show_spur_annotations and panel in RAW_TOTAL_POWER_TITLES:
        title += (f"\n{RAW_TOTAL_POWER_TITLES[panel]} | "
                  f"{_raw_total_power_statistics_label(total_power_statistic)}")
    figure.suptitle(title, fontsize=11.0 * raw_font_scale)

    if spectrum_axis is not None:
        (
            spectral_x,
            spectral_x_label,
            secondary_x,
            secondary_x_label,
        ) = _diagnostic_spectral_plot_coordinates(
            product,
            diagnostic,
            full_raw_channel_axis=(
                not show_spur_annotations and spectrum_channel_range is None
            ),
        )
        for mode, spectrum in diagnostic.weighted_mean_spectra.items():
            spectrum_axis.plot(
                spectral_x,
                spectrum,
                linewidth=1.8 if not show_spur_annotations else 0.9,
                label=mode,
            )
    if (
        spectrum_axis is not None
        and show_spur_annotations
        and diagnostic.spur_candidate_before_values
    ):
        before_channels = [
            channel
            for channel, _ in diagnostic.spur_candidate_before_values
        ]
        before_values = [
            value
            for _, value in diagnostic.spur_candidate_before_values
        ]
        spectrum_axis.scatter(
            _linear_coordinate_at_channel(spectral_x, before_channels),
            before_values,
            marker="x",
            s=34.0,
            linewidths=1.2,
            color="black",
            zorder=5,
            label=(
                "candidate value before repair"
                if diagnostic.spur_processing_mode == "repair"
                else "candidate value at detector input"
            ),
        )
    if spectrum_axis is not None and show_spur_annotations:
        repaired = set(diagnostic.spur_repaired_channels)
        candidate_only = tuple(
            channel
            for channel in diagnostic.spur_candidate_channels
            if channel not in repaired
        )
        for index, (start, stop) in enumerate(
            _contiguous_channel_runs(candidate_only)
        ):
            spectrum_axis.axvspan(
                *_linear_coordinate_at_channel(
                    spectral_x,
                    (start - 0.5, stop + 0.5),
                ),
                color="darkorange",
                alpha=0.28,
                label=(
                    "spur candidate (not interpolated)"
                    if index == 0
                    else None
                ),
            )
        for index, (start, stop) in enumerate(
            _contiguous_channel_runs(diagnostic.spur_repaired_channels)
        ):
            spectrum_axis.axvspan(
                *_linear_coordinate_at_channel(
                    spectral_x,
                    (start - 0.5, stop + 0.5),
                ),
                color="crimson",
                alpha=0.28,
                label="spur repaired" if index == 0 else None,
            )
    if spectrum_axis is not None:
        spectrum_axis.set_xlabel(
            spectral_x_label,
            fontsize=9.0 * raw_font_scale,
        )
        spectrum_axis.set_ylabel(
            f"Exposure-weighted mean [{diagnostic.intensity_unit}]",
            fontsize=9.0 * raw_font_scale,
        )
        spectrum_axis.set_title(
            (
                product.stream_name
                if not show_spur_annotations
                else "Time-integrated spectrum"
            ),
            fontsize=36 if not show_spur_annotations else 10.0 * raw_font_scale,
        )
        spectrum_axis.grid(True, alpha=0.3)
        spectrum_axis.tick_params(labelsize=8.0 * raw_font_scale)
        spectrum_axis.legend(
            loc="best",
            fontsize=8.0 * raw_font_scale,
        )
        _disable_x_axis_offset(spectrum_axis)
        _set_spectrum_physical_limits(
            spectrum_axis,
            spectral_x,
            spectrum_channel_range,
        )
        _autoscale_spectrum_y_to_channel_range(
            spectrum_axis,
            diagnostic,
            spectrum_channel_range,
        )
        secondary_axis = _add_spectral_secondary_axis(
            spectrum_axis,
            spectral_x,
            secondary_x,
            secondary_x_label,
            label_size=9.0 * raw_font_scale,
        )
        if secondary_axis is not None:
            _disable_x_axis_offset(secondary_axis)

    if time_axis is not None and not show_spur_annotations:
        _plot_raw_total_power(time_axis, diagnostic,
                             count_units=panel == "total-power-count-deviation",
                             total_power_statistic=total_power_statistic)
        time_axis.set_title(product.stream_name, fontsize=36)
    if time_axis is not None and show_spur_annotations:
        for mode in diagnostic.weighted_mean_spectra:
            selected = (
                (diagnostic.modes == mode)
                & np.isfinite(diagnostic.elapsed_seconds)
                & np.isfinite(diagnostic.spectral_integrated_intensity)
            )
            if not selected.any():
                continue
            elapsed_values = diagnostic.elapsed_seconds[selected]
            intensity_values = diagnostic.spectral_integrated_intensity[selected]
            if normalize_total_power:
                intensity_values, _, _ = _mode_centered_fractional_variation(
                    intensity_values
                )
            order = np.argsort(elapsed_values)
            time_axis.scatter(
                elapsed_values[order],
                intensity_values[order],
                marker=".",
                s=14.0 if not show_spur_annotations else 7.0,
                label=mode,
            )
        time_axis.set_xlabel(
            "Seconds from observation start",
            fontsize=9.0 * raw_font_scale,
        )
        if normalize_total_power:
            time_axis.set_ylabel(
                "Fractional change from each mode median",
                fontsize=9.0 * raw_font_scale,
            )
            time_axis.set_title(
                "Mode-normalized HOT/ON/OFF total power vs time",
                fontsize=10.0 * raw_font_scale,
            )
        else:
            time_axis.set_ylabel(
                "Spectral-axis-integrated intensity "
                f"[{diagnostic.integrated_intensity_unit}]",
                fontsize=9.0 * raw_font_scale,
            )
            time_axis.set_title(
                f"Integrated time series ({diagnostic.spectral_axis_unit} axis)",
                fontsize=10.0 * raw_font_scale,
            )
        time_axis.grid(True, alpha=0.3)
        time_axis.tick_params(labelsize=8.0 * raw_font_scale)
        time_axis.legend(loc="best", fontsize=8.0 * raw_font_scale)
    if not show_spur_annotations:
        _scale_diagnostic_figure_fonts(figure, RAW_SINGLE_IF_FONT_SCALE)
    return figure


def create_line_diagnostic_summary_figure(
    entries: Sequence[tuple[ConversionProduct, IfDiagnosticSeries]],
    *,
    stage: str,
    spectrum_channel_ranges: Mapping[str, tuple[float, float]] | None = None,
    display_range_label: str | None = None,
    panel: str = "combined",
    total_power_statistic: str = "median",
) -> Any:
    """Build one full-line summary for raw or processed diagnostic plots."""
    np, _, _, _ = _import_analysis_dependencies()
    try:
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise RuntimeError("SDFITSの作図にmatplotlibが必要です。") from error
    if not entries:
        raise ValueError("一覧図に並べるIFがありません。")
    if panel not in {"combined", "spectrum", "total-power", "total-power-count-deviation"}:
        raise ValueError(f"未対応の診断summary panelです: {panel!r}")

    normalize_total_power = stage.strip().lower().startswith("raw")
    columns = min(3, len(entries))
    groups = int(math.ceil(len(entries) / columns))
    rows_per_group = 2 if panel == "combined" else 1
    figure, axes = plt.subplots(
        groups * rows_per_group,
        columns,
        figsize=(
            (max(16.5, 8.5 * columns), max(8.5, 7.0 * groups * rows_per_group))
            if normalize_total_power
            else (max(16.5, 8.5 * columns), max(8.5, 5.85 * groups * rows_per_group))
        ),
        squeeze=False,
        constrained_layout=True,
    )
    line_name = entries[0][0].line_name
    show_spur_annotations = not normalize_total_power
    summary_title = (
        f"{line_name} | {stage} quick-look | {len(entries)} IF product(s)"
    )
    if display_range_label:
        summary_title += ("\n" if normalize_total_power else " | ") + display_range_label
    title_fontsize = 44 if normalize_total_power else 16
    if normalize_total_power and panel in RAW_TOTAL_POWER_TITLES:
        summary_title += (f"\n{RAW_TOTAL_POWER_TITLES[panel]} | "
                          f"{_raw_total_power_statistics_label(total_power_statistic)}")
    title = figure.suptitle(
        summary_title,
        fontsize=title_fontsize,
    )

    for index, (product, diagnostic) in enumerate(entries):
        group, column = divmod(index, columns)
        if panel == "combined":
            spectrum_axis = axes[group * 2, column]
            time_axis = axes[group * 2 + 1, column]
        else:
            single_axis = axes[group, column]
            spectrum_axis = single_axis if panel == "spectrum" else None
            time_axis = single_axis if panel.startswith("total-power") else None

        if spectrum_axis is not None:
            requested_channel_range = (
                None
                if spectrum_channel_ranges is None
                else spectrum_channel_ranges.get(product.stream_name)
            )
            (
                spectral_x,
                spectral_x_label,
                secondary_x,
                secondary_x_label,
            ) = _diagnostic_spectral_plot_coordinates(
                product,
                diagnostic,
                full_raw_channel_axis=(
                    normalize_total_power and requested_channel_range is None
                ),
            )
            for mode, spectrum in diagnostic.weighted_mean_spectra.items():
                spectrum_axis.plot(
                    spectral_x,
                    spectrum,
                    linewidth=1.4 if normalize_total_power else 0.7,
                    label=mode,
                )
        if (
            spectrum_axis is not None
            and show_spur_annotations
            and diagnostic.spur_candidate_before_values
        ):
            spectrum_axis.scatter(
                _linear_coordinate_at_channel(
                    spectral_x,
                    [
                        channel
                        for channel, _ in diagnostic.spur_candidate_before_values
                    ],
                ),
                [
                    value
                    for _, value in diagnostic.spur_candidate_before_values
                ],
                marker="x",
                s=20.0,
                linewidths=1.0,
                color="black",
                zorder=5,
                label=(
                    "before repair"
                    if diagnostic.spur_processing_mode == "repair"
                    else "detector input"
                ),
            )
        if spectrum_axis is not None and show_spur_annotations:
            repaired = set(diagnostic.spur_repaired_channels)
            for start, stop in _contiguous_channel_runs(
                channel
                for channel in diagnostic.spur_candidate_channels
                if channel not in repaired
            ):
                spectrum_axis.axvspan(
                    *_linear_coordinate_at_channel(
                        spectral_x,
                        (start - 0.5, stop + 0.5),
                    ),
                    color="darkorange",
                    alpha=0.28,
                )
            for start, stop in _contiguous_channel_runs(
                diagnostic.spur_repaired_channels
            ):
                spectrum_axis.axvspan(
                    *_linear_coordinate_at_channel(
                        spectral_x,
                        (start - 0.5, stop + 0.5),
                    ),
                    color="crimson",
                    alpha=0.28,
                )
        if spectrum_axis is not None:
            spectrum_title = (
                product.stream_name
                if normalize_total_power
                else f"{product.stream_name}: weighted mean"
            )
            if show_spur_annotations:
                spectrum_title += (
                    f" | spur={len(diagnostic.spur_candidate_channels)}, "
                    f"repaired={len(diagnostic.spur_repaired_channels)}"
                )
            font_factor = 2.0
            spectrum_axis.set_title(
                spectrum_title,
                fontsize=36 if normalize_total_power else 9 * font_factor,
            )
            spectrum_axis.set_xlabel(
                spectral_x_label,
                fontsize=8 * font_factor,
            )
            spectrum_axis.set_ylabel(
                diagnostic.intensity_unit,
                fontsize=8 * font_factor,
            )
            spectrum_axis.grid(True, alpha=0.25)
            spectrum_axis.tick_params(labelsize=7 * font_factor)
            spectrum_axis.legend(loc="best", fontsize=7 * font_factor)
            _disable_x_axis_offset(spectrum_axis)
            _set_spectrum_physical_limits(
                spectrum_axis,
                spectral_x,
                requested_channel_range,
            )
            _autoscale_spectrum_y_to_channel_range(
                spectrum_axis,
                diagnostic,
                requested_channel_range,
            )
            secondary_axis = _add_spectral_secondary_axis(
                spectrum_axis,
                spectral_x,
                secondary_x,
                secondary_x_label,
                label_size=8 * font_factor,
            )
            if secondary_axis is not None:
                _disable_x_axis_offset(secondary_axis)

        if time_axis is not None and normalize_total_power:
            _plot_raw_total_power(time_axis, diagnostic,
                                 count_units=panel == "total-power-count-deviation",
                                 total_power_statistic=total_power_statistic)
            time_axis.set_title(
                product.stream_name,
                fontsize=36,
            )
        if time_axis is not None and not normalize_total_power:
            for mode in diagnostic.weighted_mean_spectra:
                selected = (
                    (diagnostic.modes == mode)
                    & np.isfinite(diagnostic.elapsed_seconds)
                    & np.isfinite(diagnostic.spectral_integrated_intensity)
                )
                if not selected.any():
                    continue
                elapsed_values = diagnostic.elapsed_seconds[selected]
                intensity_values = diagnostic.spectral_integrated_intensity[selected]
                if normalize_total_power:
                    intensity_values, _, _ = _mode_centered_fractional_variation(
                        intensity_values
                    )
                order = np.argsort(elapsed_values)
                time_axis.scatter(
                    elapsed_values[order],
                    intensity_values[order],
                    marker=".",
                    s=8.0 if normalize_total_power else 4.0,
                    label=mode,
                )
            font_factor = 2.0
            time_axis.set_title(
                f"{product.stream_name}: "
                + (
                    "mode-normalized total power"
                    if normalize_total_power
                    else "total power vs time"
                ),
                fontsize=9 * font_factor,
            )
            time_axis.set_xlabel(
                "Seconds from start",
                fontsize=8 * font_factor,
            )
            time_axis.set_ylabel(
                (
                    "fractional change"
                    if normalize_total_power
                    else diagnostic.integrated_intensity_unit
                ),
                fontsize=8 * font_factor,
            )
            time_axis.grid(True, alpha=0.25)
            time_axis.tick_params(labelsize=7 * font_factor)
            time_axis.legend(loc="best", fontsize=7 * font_factor)

        if column > 0:
            for axis in (spectrum_axis, time_axis):
                if axis is not None:
                    axis.set_ylabel("")

    for index in range(len(entries), groups * columns):
        group, column = divmod(index, columns)
        if panel == "combined":
            axes[group * 2, column].set_axis_off()
            axes[group * 2 + 1, column].set_axis_off()
        else:
            axes[group, column].set_axis_off()
    if normalize_total_power and len(entries) == 1:
        _scale_diagnostic_figure_fonts(figure, RAW_SINGLE_IF_FONT_SCALE)
    if normalize_total_power:
        # Keep the header on one line even for a long name on a two-IF page.
        title_width = title.get_window_extent().width
        available_width = figure.bbox.width * 0.96
        if title_width > available_width:
            title.set_fontsize(title.get_fontsize() * available_width / title_width)
    return figure


def create_line_diagnostic_summary_pages(
    entries: Sequence[tuple[ConversionProduct, IfDiagnosticSeries]],
    *,
    stage: str,
    spectrum_channel_ranges: Mapping[str, tuple[float, float]] | None = None,
    display_range_label: str | None = None,
    panel: str = "combined",
    total_power_statistic: str = "median",
) -> Any:
    """Keep every IF, including COMBINED, on one page for each line/panel."""
    if not entries:
        raise ValueError("一覧図に並べるIFがありません。")
    yield create_line_diagnostic_summary_figure(
        entries,
        stage=stage,
        spectrum_channel_ranges=spectrum_channel_ranges,
        display_range_label=display_range_label,
        panel=panel,
        total_power_statistic=total_power_statistic,
    )


def save_diagnostic_pdf_page(pdf: Any, figure: Any) -> None:
    """Rasterize plot data only while saving; keep text and axes as vectors.

    No samples are removed. Restore artist flags even on a failed save so the
    same figure can still be used for PNGs or other exports without side effects.
    """
    artists = [
        artist
        for axis in figure.axes
        for artist in (*axis.lines, *axis.collections, *axis.patches)
    ]
    previous = [artist.get_rasterized() for artist in artists]
    try:
        for artist in artists:
            artist.set_rasterized(True)
        pdf.savefig(figure, dpi=DIAGNOSTIC_PDF_DPI)
    finally:
        for artist, rasterized in zip(artists, previous):
            artist.set_rasterized(rasterized)


def _finite_distribution_statistics(values: Any, np: Any) -> dict[str, Any]:
    """Return JSON-safe factual distribution summaries without pass/fail labels."""
    array = np.asarray(values, dtype=float).reshape(-1)
    finite = array[np.isfinite(array)]
    if finite.size == 0:
        return {
            "finite_count": 0,
            "minimum": None,
            "percentile_05": None,
            "median": None,
            "percentile_95": None,
            "maximum": None,
            "mad_sigma": None,
            "negative_fraction": None,
            "positive_fraction": None,
            "zero_fraction": None,
        }
    median = float(np.median(finite))
    mad_sigma = float(1.4826 * np.median(np.abs(finite - median)))
    return {
        "finite_count": int(finite.size),
        "minimum": float(np.min(finite)),
        "percentile_05": float(np.percentile(finite, 5.0)),
        "median": median,
        "percentile_95": float(np.percentile(finite, 95.0)),
        "maximum": float(np.max(finite)),
        "mad_sigma": mad_sigma,
        "negative_fraction": float(np.count_nonzero(finite < 0.0) / finite.size),
        "positive_fraction": float(np.count_nonzero(finite > 0.0) / finite.size),
        "zero_fraction": float(np.count_nonzero(finite == 0.0) / finite.size),
    }


def _mode_centered_fractional_variation(
    values: Any,
) -> tuple[Any, float | None, float | None]:
    """Normalize one observing mode without letting HOT hide ON/OFF changes."""
    np, _, _, _ = _import_analysis_dependencies()
    array = np.asarray(values, dtype=float)
    normalized = np.full(array.shape, np.nan, dtype=float)
    finite = np.isfinite(array)
    if not bool(np.any(finite)):
        return normalized, None, None
    finite_values = array[finite]
    center = float(np.median(finite_values))
    scale = abs(center)
    scale_floor = np.finfo(float).eps * max(
        1.0,
        float(np.max(np.abs(finite_values))),
    )
    if not np.isfinite(scale) or scale <= scale_floor:
        scale = float(np.median(np.abs(finite_values)))
    if not np.isfinite(scale) or scale <= scale_floor:
        return normalized, center, None
    normalized[finite] = (finite_values - center) / scale
    return normalized, center, scale


def diagnostic_qc_record(
    product: ConversionProduct,
    diagnostic: IfDiagnosticSeries,
) -> dict[str, Any]:
    """Build machine-readable per-IF facts for later anomaly investigation."""
    np, _, _, _ = _import_analysis_dependencies()
    mode_records: dict[str, Any] = {}
    for mode, weighted_spectrum in diagnostic.weighted_mean_spectra.items():
        selected = diagnostic.modes == mode
        elapsed = np.asarray(diagnostic.elapsed_seconds, dtype=float)[selected]
        finite_elapsed = elapsed[np.isfinite(elapsed)]
        integrated = np.asarray(
            diagnostic.spectral_integrated_intensity,
            dtype=float,
        )[selected]
        mode_records[str(mode)] = {
            "row_count": int(np.count_nonzero(selected)),
            "elapsed_seconds": {
                "finite_count": int(finite_elapsed.size),
                "minimum": (
                    None if finite_elapsed.size == 0 else float(np.min(finite_elapsed))
                ),
                "maximum": (
                    None if finite_elapsed.size == 0 else float(np.max(finite_elapsed))
                ),
            },
            "integrated_intensity": _finite_distribution_statistics(
                integrated,
                np,
            ),
            "weighted_mean_spectrum": _finite_distribution_statistics(
                weighted_spectrum,
                np,
            ),
        }
        if diagnostic.raw_total_counts is not None:
            mode_records[str(mode)]["raw_total_power"] = total_power_statistics(
                elapsed, np.asarray(diagnostic.raw_total_counts)[selected]
            )
    row_count = int(diagnostic.row_count)
    channel_count = int(np.asarray(diagnostic.spectral_axis).reshape(-1).size)
    if channel_count <= 0:
        raise RuntimeError(
            f"{product.line_name}/{product.stream_name} の診断channel数が0です。"
        )
    source_path = product.path.expanduser().resolve()
    try:
        source_stat = source_path.stat()
    except OSError as error:
        raise RuntimeError(
            f"診断QCに記録する元SDFITSを検査できません: {source_path}"
        ) from error
    before_by_channel = dict(diagnostic.spur_candidate_before_values)
    raw_provenance = {}
    if diagnostic.raw_source is not None:
        identity = sdfits_input_identity(source_path)
        if int(identity["row_count"]) != row_count:
            raise RuntimeError(f"事前RAW診断と変換後SDFITSの行数が一致しません: {source_path}")
        raw_provenance = {
            "data_source": "necstdb",
            "source_necstdb": dict(diagnostic.raw_source),
            "source_sdfits_channel_count": int(identity["channel_count"]),
        }
    final_on_spectrum = diagnostic.weighted_mean_spectra.get("ON")
    final_on_array = (
        None
        if final_on_spectrum is None
        else np.asarray(final_on_spectrum, dtype=float).reshape(-1)
    )
    repaired_channels = set(diagnostic.spur_repaired_channels)
    spur_before_after = []
    for channel in diagnostic.spur_candidate_channels:
        before = before_by_channel.get(channel)
        after = (
            None
            if (
                final_on_array is None
                or channel < 0
                or channel >= final_on_array.size
                or not np.isfinite(final_on_array[channel])
            )
            else float(final_on_array[channel])
        )
        spur_before_after.append(
            {
                "channel": int(channel),
                "detector_input_weighted_mean": before,
                "final_on_weighted_mean": after,
                "final_minus_detector_input": (
                    None
                    if before is None or after is None
                    else float(after - before)
                ),
                "repaired": channel in repaired_channels,
            }
        )
    return {
        "line_name": product.line_name,
        "stream_name": product.stream_name,
        "source_sdfits": str(source_path),
        "source_size_bytes": int(source_stat.st_size),
        "source_mtime_ns": int(source_stat.st_mtime_ns),
        **raw_provenance,
        "row_count": row_count,
        "channel_count": channel_count,
        "flagged_row_count": int(diagnostic.flagged_row_count),
        "flagged_row_fraction": (
            None
            if row_count <= 0
            else float(diagnostic.flagged_row_count / row_count)
        ),
        "spectral_axis_unit": diagnostic.spectral_axis_unit,
        "intensity_unit": diagnostic.intensity_unit,
        "integrated_intensity_unit": diagnostic.integrated_intensity_unit,
        "spur_candidate_count": len(diagnostic.spur_candidate_channels),
        "spur_candidate_channels": list(diagnostic.spur_candidate_channels),
        "spur_repaired_count": len(diagnostic.spur_repaired_channels),
        "spur_repaired_channels": list(diagnostic.spur_repaired_channels),
        "spur_processing_mode": diagnostic.spur_processing_mode,
        "spur_candidate_before_after": spur_before_after,
        "modes": mode_records,
    }


def _robust_time_structure_metrics(
    values: Any,
    elapsed_seconds: Any,
) -> dict[str, Any]:
    """Quantify abrupt changes and separated levels in one mode's timeline."""
    np, _, _, _ = _import_analysis_dependencies()
    value_array = np.asarray(values, dtype=float).reshape(-1)
    elapsed_array = np.asarray(elapsed_seconds, dtype=float).reshape(-1)
    if value_array.shape != elapsed_array.shape:
        raise ValueError(
            "time-structure values and elapsed times must have equal shape"
        )
    finite = np.isfinite(value_array) & np.isfinite(elapsed_array)
    value_array = value_array[finite]
    elapsed_array = elapsed_array[finite]
    result = {
        "finite_count": int(value_array.size),
        "elapsed_minimum_seconds": None,
        "elapsed_maximum_seconds": None,
        "median_sample_spacing_seconds": None,
        "largest_adjacent_step": None,
        "largest_adjacent_step_elapsed_seconds": None,
        "adjacent_step_mad_sigma": None,
        "adjacent_step_robust_sigma": None,
        "adjacent_step_with_zero_scatter": False,
        "two_group_median_gap": None,
        "two_group_lower_median": None,
        "two_group_upper_median": None,
        "two_group_lower_count": None,
        "two_group_upper_count": None,
        "two_group_within_sigma": None,
        "two_group_gap_robust_sigma": None,
        "two_group_gap_with_zero_within_scatter": False,
    }
    if value_array.size == 0:
        return result
    unique_elapsed = np.unique(elapsed_array)
    positive_spacing = np.diff(unique_elapsed)
    positive_spacing = positive_spacing[positive_spacing > 0.0]
    result.update(
        {
            "elapsed_minimum_seconds": float(np.min(elapsed_array)),
            "elapsed_maximum_seconds": float(np.max(elapsed_array)),
            "median_sample_spacing_seconds": (
                None
                if positive_spacing.size == 0
                else float(np.median(positive_spacing))
            ),
        }
    )
    numerical_floor = float(
        32.0
        * np.finfo(float).eps
        * max(1.0, float(np.max(np.abs(value_array))))
    )
    if value_array.size >= 2:
        order = np.argsort(elapsed_array)
        ordered_values = value_array[order]
        ordered_elapsed = elapsed_array[order]
        differences = np.diff(ordered_values)
        difference_center = float(np.median(differences))
        centered_differences = differences - difference_center
        difference_sigma = float(
            1.4826
            * np.median(np.abs(centered_differences))
        )
        if difference_sigma <= numerical_floor:
            nonzero_difference_count = int(
                np.count_nonzero(
                    np.abs(centered_differences) > numerical_floor
                )
            )
            if nonzero_difference_count > 1:
                difference_sigma = float(np.std(centered_differences))
        peak_index = int(np.argmax(np.abs(centered_differences)))
        peak_step = float(abs(centered_differences[peak_index]))
        zero_scatter = difference_sigma <= numerical_floor
        result.update(
            {
                "largest_adjacent_step": peak_step,
                "largest_adjacent_step_elapsed_seconds": float(
                    ordered_elapsed[peak_index + 1]
                ),
                "adjacent_step_mad_sigma": difference_sigma,
                "adjacent_step_robust_sigma": (
                    None
                    if zero_scatter
                    else float(peak_step / difference_sigma)
                ),
                "adjacent_step_with_zero_scatter": bool(
                    zero_scatter and peak_step > numerical_floor
                ),
            }
        )

    minimum_group = CROSS_IF_REFERENCE_MODE_MIN_GROUP_SIZE
    if value_array.size >= 2 * minimum_group:
        sorted_values = np.sort(value_array)
        candidate_split_indices = range(
            minimum_group - 1,
            value_array.size - minimum_group,
        )
        split_index = max(
            candidate_split_indices,
            key=lambda index: float(
                sorted_values[index + 1] - sorted_values[index]
            ),
        )
        lower = sorted_values[:split_index + 1]
        upper = sorted_values[split_index + 1:]
        lower_median = float(np.median(lower))
        upper_median = float(np.median(upper))
        median_gap = float(upper_median - lower_median)
        within_residuals = np.concatenate(
            (lower - lower_median, upper - upper_median)
        )
        within_sigma = float(
            1.4826 * np.median(np.abs(within_residuals))
        )
        if within_sigma <= numerical_floor:
            within_sigma = float(np.std(within_residuals))
        zero_within_scatter = within_sigma <= numerical_floor
        result.update(
            {
                "two_group_median_gap": median_gap,
                "two_group_lower_median": lower_median,
                "two_group_upper_median": upper_median,
                "two_group_lower_count": int(lower.size),
                "two_group_upper_count": int(upper.size),
                "two_group_within_sigma": within_sigma,
                "two_group_gap_robust_sigma": (
                    None
                    if zero_within_scatter
                    else float(median_gap / within_sigma)
                ),
                "two_group_gap_with_zero_within_scatter": bool(
                    zero_within_scatter and median_gap > numerical_floor
                ),
            }
        )
    return result


def _mode_time_variability(
    diagnostic: IfDiagnosticSeries,
    mode: str,
) -> dict[str, Any]:
    """Measure robust relative total-power variation for one observing mode."""
    np, _, _, _ = _import_analysis_dependencies()
    selected = np.asarray(diagnostic.modes) == mode
    values = np.asarray(
        diagnostic.spectral_integrated_intensity,
        dtype=float,
    )[selected]
    elapsed = np.asarray(
        diagnostic.elapsed_seconds,
        dtype=float,
    )[selected]
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return {
            "finite_count": 0,
            "median": None,
            "median_absolute_level": None,
            "mad_sigma": None,
            "mad_fraction_of_median_absolute_level": None,
            "time_structure": _robust_time_structure_metrics(
                values,
                elapsed,
            ),
        }
    median = float(np.median(finite))
    absolute_level = float(np.median(np.abs(finite)))
    mad_sigma = float(1.4826 * np.median(np.abs(finite - median)))
    variability_fraction = (
        None
        if absolute_level <= np.finfo(float).eps
        else float(mad_sigma / absolute_level)
    )
    return {
        "finite_count": int(finite.size),
        "median": median,
        "median_absolute_level": absolute_level,
        "mad_sigma": mad_sigma,
        "mad_fraction_of_median_absolute_level": variability_fraction,
        "time_structure": _robust_time_structure_metrics(
            values,
            elapsed,
        ),
    }


def _interpolate_spectrum_onto_axis(
    target_axis: Any,
    source_axis: Any,
    source_spectrum: Any,
) -> Any:
    """Interpolate one peer spectrum using physical spectral coordinates."""
    np, _, _, _ = _import_analysis_dependencies()
    target = np.asarray(target_axis, dtype=float).reshape(-1)
    source_x = np.asarray(source_axis, dtype=float).reshape(-1)
    source_y = np.asarray(source_spectrum, dtype=float).reshape(-1)
    if source_x.size != source_y.size:
        raise ValueError(
            "peer spectral axis and spectrum lengths do not match: "
            f"axis={source_x.size}, spectrum={source_y.size}"
        )
    finite_source = np.isfinite(source_x) & np.isfinite(source_y)
    if int(np.count_nonzero(finite_source)) < 2:
        raise ValueError("peer spectrum has fewer than two finite samples")
    source_x = source_x[finite_source]
    source_y = source_y[finite_source]
    order = np.argsort(source_x)
    source_x = source_x[order]
    source_y = source_y[order]
    if bool(np.any(np.diff(source_x) <= 0.0)):
        raise ValueError("peer spectral axis is not one-to-one")
    aligned = np.full(target.shape, np.nan, dtype=float)
    finite_target = np.isfinite(target)
    aligned[finite_target] = np.interp(
        target[finite_target],
        source_x,
        source_y,
        left=np.nan,
        right=np.nan,
    )
    return aligned


def _divide_by_median_absolute_spectral_level(
    spectrum: Any,
) -> tuple[Any, float | None]:
    """Remove an IF's raw gain level while retaining its spectral shape."""
    np, _, _, _ = _import_analysis_dependencies()
    values = np.asarray(spectrum, dtype=float).reshape(-1)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return values.copy(), None
    scale = float(np.median(np.abs(finite)))
    floor = float(
        np.finfo(float).eps
        * max(1.0, float(np.max(np.abs(finite))))
    )
    if not np.isfinite(scale) or scale <= floor:
        return values.copy(), None
    return values / scale, scale


def _peer_spectrum_residual_metrics(
    *,
    diagnostic: IfDiagnosticSeries,
    mode: str,
    peer_spectra: Sequence[tuple[Any, Any]],
    normalize_spectral_level: bool = False,
) -> dict[str, Any]:
    """Compare one IF with peer spectra aligned in physical coordinates."""
    np, _, _, _ = _import_analysis_dependencies()
    spectrum = np.asarray(
        diagnostic.weighted_mean_spectra[mode],
        dtype=float,
    ).reshape(-1)
    target_spectral_level = None
    if normalize_spectral_level:
        spectrum, target_spectral_level = (
            _divide_by_median_absolute_spectral_level(spectrum)
        )
        if target_spectral_level is None:
            return {
                "status": "target_spectral_level_not_normalizable",
            }
    target_axis = np.asarray(diagnostic.spectral_axis, dtype=float).reshape(-1)
    if target_axis.size != spectrum.size:
        return {
            "status": "target_axis_shape_mismatch",
            "target_axis_length": int(target_axis.size),
            "target_spectrum_length": int(spectrum.size),
        }
    aligned_peers = []
    peer_spectral_levels = []
    rejected_peer_count = 0
    for peer_axis, peer_spectrum in peer_spectra:
        try:
            peer_values = np.asarray(peer_spectrum, dtype=float).reshape(-1)
            peer_level = None
            if normalize_spectral_level:
                peer_values, peer_level = (
                    _divide_by_median_absolute_spectral_level(peer_values)
                )
                if peer_level is None:
                    raise ValueError(
                        "peer spectral level is not normalizable"
                    )
            aligned_peers.append(
                _interpolate_spectrum_onto_axis(
                    target_axis,
                    peer_axis,
                    peer_values,
                )
            )
            peer_spectral_levels.append(peer_level)
        except ValueError:
            rejected_peer_count += 1
    minimum_peer_spectra_per_channel = max(
        CROSS_IF_MIN_PRODUCTS - 1,
        int(math.ceil(len(peer_spectra) / 2.0)),
    )
    if len(aligned_peers) < minimum_peer_spectra_per_channel:
        return {
            "status": "insufficient_aligned_peer_spectra",
            "available_peer_count": len(peer_spectra),
            "aligned_peer_count": len(aligned_peers),
            "rejected_peer_count": rejected_peer_count,
            "minimum_peer_spectra_per_channel": (
                minimum_peer_spectra_per_channel
            ),
        }
    peer_stack = np.stack(aligned_peers, axis=0)
    peer_finite_count = np.count_nonzero(np.isfinite(peer_stack), axis=0)
    peer_median = np.ma.median(
        np.ma.masked_invalid(peer_stack),
        axis=0,
    ).filled(np.nan)
    residual = spectrum - peer_median
    finite = (
        np.isfinite(target_axis)
        & np.isfinite(residual)
        & np.isfinite(peer_median)
        & (peer_finite_count >= minimum_peer_spectra_per_channel)
    )
    if not np.any(finite):
        return {
            "status": "no_finite_overlap",
            "finite_channel_count": 0,
            "available_peer_count": len(peer_spectra),
            "aligned_peer_count": len(aligned_peers),
            "rejected_peer_count": rejected_peer_count,
            "minimum_peer_spectra_per_channel": (
                minimum_peer_spectra_per_channel
            ),
        }
    residual_finite = residual[finite]
    peer_finite = peer_median[finite]
    residual_center = float(np.median(residual_finite))
    centered = residual_finite - residual_center
    residual_mad_sigma = float(
        1.4826 * np.median(np.abs(centered))
    )
    residual_rms = float(np.sqrt(np.mean(np.square(residual_finite))))
    peer_rms = float(np.sqrt(np.mean(np.square(peer_finite))))
    residual_numerical_floor = float(
        32.0
        * np.finfo(float).eps
        * max(1.0, peer_rms, abs(residual_center))
    )
    normalized_rms = (
        None
        if peer_rms <= np.finfo(float).eps
        else float(residual_rms / peer_rms)
    )
    finite_indices = np.flatnonzero(finite)
    peak_local_index = int(np.argmax(np.abs(centered)))
    peak_index = int(finite_indices[peak_local_index])
    peak_centered_residual = float(centered[peak_local_index])
    peak_robust_sigma = (
        None
        if residual_mad_sigma <= residual_numerical_floor
        else float(abs(peak_centered_residual) / residual_mad_sigma)
    )
    channel_values = np.asarray(diagnostic.channel).reshape(-1)
    peak_channel = (
        peak_index
        if channel_values.size != spectrum.size
        else int(channel_values[peak_index])
    )
    spectral_values = np.asarray(diagnostic.spectral_axis).reshape(-1)
    peak_spectral_coordinate = (
        None
        if (
            spectral_values.size != spectrum.size
            or not np.isfinite(spectral_values[peak_index])
        )
        else float(spectral_values[peak_index])
    )
    return {
        "status": "compared",
        "peer_count": int(peer_stack.shape[0]),
        "available_peer_count": len(peer_spectra),
        "aligned_peer_count": len(aligned_peers),
        "rejected_peer_count": rejected_peer_count,
        "minimum_peer_spectra_per_channel": (
            minimum_peer_spectra_per_channel
        ),
        "axis_alignment": "linear_interpolation_in_spectral_coordinate",
        "spectral_level_normalization": (
            "median_absolute_spectral_level_per_if"
            if normalize_spectral_level
            else "none"
        ),
        "target_spectral_level": target_spectral_level,
        "peer_spectral_levels": peer_spectral_levels,
        "finite_channel_count": int(np.count_nonzero(finite)),
        "residual_center": residual_center,
        "residual_mad_sigma": residual_mad_sigma,
        "residual_numerical_floor": residual_numerical_floor,
        "residual_rms": residual_rms,
        "peer_spectrum_rms": peer_rms,
        "residual_rms_fraction_of_peer_rms": normalized_rms,
        "peak_abs_centered_residual": abs(peak_centered_residual),
        "peak_centered_residual": peak_centered_residual,
        "peak_channel": peak_channel,
        "peak_spectral_coordinate": peak_spectral_coordinate,
        "peak_spectral_axis_unit": diagnostic.spectral_axis_unit,
        "peak_robust_sigma": peak_robust_sigma,
    }


def _reference_step_candidate_interval(
    candidate: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return one finite HOT/OFF abrupt-step interval, if available."""
    reasons = set(candidate.get("candidate_reasons") or ())
    mode = str(candidate.get("mode", ""))
    if (
        "reference_mode_abrupt_step" not in reasons
        or mode not in {"HOT", "OFF"}
    ):
        return None
    try:
        elapsed = float(candidate.get("time_step_elapsed_seconds"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(elapsed):
        return None
    raw_spacing = candidate.get("time_median_sample_spacing_seconds")
    try:
        spacing = float(raw_spacing)
    except (TypeError, ValueError):
        spacing = 0.0
    if not math.isfinite(spacing) or spacing <= 0.0:
        spacing = 0.0
    tolerance = max(
        1.0e-6,
        CROSS_IF_STEP_COINCIDENCE_SPACING_FACTOR * spacing,
    )
    return {
        "line_name": str(candidate.get("line_name", "")),
        "stream_name": str(candidate.get("stream_name", "")),
        "mode": mode,
        "elapsed_seconds": elapsed,
        "median_sample_spacing_seconds": None if spacing == 0.0 else spacing,
        "matching_tolerance_seconds": tolerance,
        "interval_minimum_seconds": elapsed - tolerance,
        "interval_maximum_seconds": elapsed + tolerance,
        "step_robust_sigma": candidate.get("time_step_robust_sigma"),
    }


def stream_topology(stream_name: str) -> dict[str, Any] | None:
    """Parse ``<beam><polarization><sideband>`` from one NANTEN2 IF name."""
    match = re.fullmatch(r"(\d+)([LR])([UL])", str(stream_name).strip().upper())
    if match is None:
        return None
    return {
        "beam_id": int(match.group(1)),
        "polarization": match.group(2),
        "sideband": match.group(3),
    }


def build_cross_if_reference_step_coincidences(
    candidate_records: Sequence[Mapping[str, Any]],
    *,
    available_streams_by_line_mode: Mapping[
        tuple[str, str], Sequence[str]
    ] | None = None,
) -> list[dict[str, Any]]:
    """Cluster HOT/OFF step candidates that occur within dump resolution."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for candidate in candidate_records:
        record = _reference_step_candidate_interval(candidate)
        if record is None:
            continue
        key = (str(record["line_name"]), str(record["mode"]))
        grouped.setdefault(key, []).append(record)

    events: list[dict[str, Any]] = []
    for (line_name, mode), records in sorted(grouped.items()):
        ordered = sorted(records, key=lambda item: item["elapsed_seconds"])
        clusters: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        current_left = -math.inf
        current_right = math.inf
        for record in ordered:
            left = float(record["interval_minimum_seconds"])
            right = float(record["interval_maximum_seconds"])
            if current and (left > current_right or right < current_left):
                clusters.append(current)
                current = []
                current_left = -math.inf
                current_right = math.inf
            current.append(record)
            current_left = max(current_left, left)
            current_right = min(current_right, right)
        if current:
            clusters.append(current)

        event_index = 0
        for cluster in clusters:
            by_stream = {
                str(record["stream_name"]): record
                for record in cluster
                if str(record["stream_name"])
            }
            if len(by_stream) < 2:
                continue
            event_index += 1
            streams = sorted(by_stream)
            available_streams = sorted(
                {
                    str(stream)
                    for stream in (
                        ()
                        if available_streams_by_line_mode is None
                        else available_streams_by_line_mode.get(
                            (line_name, mode),
                            (),
                        )
                    )
                    if str(stream)
                }
            )
            if not available_streams:
                available_streams = list(streams)
            unexpected_streams = sorted(set(streams) - set(available_streams))
            if unexpected_streams:
                raise RuntimeError(
                    "同時段差候補IFが解析対象IF一覧にありません: "
                    + ", ".join(unexpected_streams)
                )
            topology_by_stream = {
                stream: stream_topology(stream) for stream in streams
            }
            parsed_topologies = [
                topology
                for topology in topology_by_stream.values()
                if topology is not None
            ]
            beam_ids = sorted(
                {int(topology["beam_id"]) for topology in parsed_topologies}
            )
            polarizations = sorted(
                {
                    str(topology["polarization"])
                    for topology in parsed_topologies
                }
            )
            sidebands = sorted(
                {str(topology["sideband"]) for topology in parsed_topologies}
            )
            if len(beam_ids) >= 2 and len(polarizations) >= 2:
                topology_scope = "multi_beam_dual_polarization"
            elif len(beam_ids) >= 2 and len(polarizations) == 1:
                topology_scope = "multi_beam_single_polarization"
            elif len(beam_ids) == 1 and len(polarizations) >= 2:
                topology_scope = "single_beam_dual_polarization"
            else:
                topology_scope = "limited_or_unparsed_topology"
            step_times = [
                float(by_stream[stream]["elapsed_seconds"])
                for stream in streams
            ]
            sorted_times = sorted(step_times)
            median_index = len(sorted_times) // 2
            if len(sorted_times) % 2:
                median_time = sorted_times[median_index]
            else:
                median_time = 0.5 * (
                    sorted_times[median_index - 1]
                    + sorted_times[median_index]
                )
            events.append(
                {
                    "event_id": f"{line_name}:{mode}:{event_index}",
                    "line_name": line_name,
                    "mode": mode,
                    "stream_count": len(streams),
                    "stream_names": streams,
                    "available_stream_count": len(available_streams),
                    "available_stream_names": available_streams,
                    "stream_coverage_fraction": (
                        len(streams) / len(available_streams)
                    ),
                    "stream_topology": topology_by_stream,
                    "beam_ids": beam_ids,
                    "polarizations": polarizations,
                    "sidebands": sidebands,
                    "topology_scope": topology_scope,
                    "median_elapsed_seconds": median_time,
                    "minimum_elapsed_seconds": min(step_times),
                    "maximum_elapsed_seconds": max(step_times),
                    "elapsed_spread_seconds": max(step_times) - min(step_times),
                    "matching_spacing_factor": (
                        CROSS_IF_STEP_COINCIDENCE_SPACING_FACTOR
                    ),
                    "maximum_matching_tolerance_seconds": max(
                        float(record["matching_tolerance_seconds"])
                        for record in by_stream.values()
                    ),
                    "step_elapsed_seconds_by_stream": {
                        stream: float(by_stream[stream]["elapsed_seconds"])
                        for stream in streams
                    },
                    "median_sample_spacing_seconds_by_stream": {
                        stream: by_stream[stream][
                            "median_sample_spacing_seconds"
                        ]
                        for stream in streams
                    },
                    "step_robust_sigma_by_stream": {
                        stream: by_stream[stream]["step_robust_sigma"]
                        for stream in streams
                    },
                }
            )
    return events


def build_cross_mode_reference_step_coincidences(
    candidate_records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Match HOT and OFF abrupt steps within each individual IF."""
    grouped: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for candidate in candidate_records:
        record = _reference_step_candidate_interval(candidate)
        if record is None or not str(record["stream_name"]):
            continue
        key = (str(record["line_name"]), str(record["stream_name"]))
        grouped.setdefault(key, {})[str(record["mode"])] = record

    events: list[dict[str, Any]] = []
    for (line_name, stream_name), by_mode in sorted(grouped.items()):
        if set(by_mode) != {"HOT", "OFF"}:
            continue
        hot = by_mode["HOT"]
        off = by_mode["OFF"]
        common_minimum = max(
            float(hot["interval_minimum_seconds"]),
            float(off["interval_minimum_seconds"]),
        )
        common_maximum = min(
            float(hot["interval_maximum_seconds"]),
            float(off["interval_maximum_seconds"]),
        )
        if common_minimum > common_maximum:
            continue
        hot_time = float(hot["elapsed_seconds"])
        off_time = float(off["elapsed_seconds"])
        events.append(
            {
                "event_id": f"{line_name}:{stream_name}:HOT-OFF",
                "line_name": line_name,
                "stream_name": stream_name,
                "modes": ["HOT", "OFF"],
                "median_elapsed_seconds": 0.5 * (hot_time + off_time),
                "minimum_elapsed_seconds": min(hot_time, off_time),
                "maximum_elapsed_seconds": max(hot_time, off_time),
                "elapsed_spread_seconds": abs(hot_time - off_time),
                "common_interval_minimum_seconds": common_minimum,
                "common_interval_maximum_seconds": common_maximum,
                "common_interval_width_seconds": (
                    common_maximum - common_minimum
                ),
                "matching_spacing_factor": (
                    CROSS_IF_STEP_COINCIDENCE_SPACING_FACTOR
                ),
                "maximum_matching_tolerance_seconds": max(
                    float(hot["matching_tolerance_seconds"]),
                    float(off["matching_tolerance_seconds"]),
                ),
                "step_elapsed_seconds_by_mode": {
                    "HOT": hot_time,
                    "OFF": off_time,
                },
                "median_sample_spacing_seconds_by_mode": {
                    "HOT": hot["median_sample_spacing_seconds"],
                    "OFF": off["median_sample_spacing_seconds"],
                },
                "step_robust_sigma_by_mode": {
                    "HOT": hot["step_robust_sigma"],
                    "OFF": off["step_robust_sigma"],
                },
            }
        )
    return events


def build_cross_if_cause_hint_summaries(
    candidate_records: Sequence[Mapping[str, Any]],
    *,
    reference_step_coincidences: Sequence[Mapping[str, Any]] = (),
    cross_mode_step_coincidences: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Convert screening evidence into conservative review guidance.

    These records deliberately do not assign a physical cause. They preserve
    which observing modes and channels triggered each hint and state the next
    comparison needed to distinguish instrumental, reference, weather, and
    sky-signal possibilities.
    """
    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for candidate in candidate_records:
        key = (
            str(candidate.get("line_name", "")),
            str(candidate.get("stream_name", "")),
        )
        grouped.setdefault(key, []).append(candidate)

    mode_order = {"ON": 0, "HOT": 1, "OFF": 2}

    def ordered_modes(values: set[str]) -> list[str]:
        return sorted(
            values,
            key=lambda mode: (mode_order.get(mode, len(mode_order)), mode),
        )

    summaries: list[dict[str, Any]] = []
    for (line_name, stream_name), records in sorted(grouped.items()):
        candidate_modes = {
            str(record.get("mode", "")) for record in records
        }
        spectral_records = [
            record
            for record in records
            if set(record.get("candidate_reasons") or ())
            & CROSS_IF_SPECTRAL_REASON_CODES
        ]
        reference_time_records = [
            record
            for record in records
            if str(record.get("mode", "")) in {"HOT", "OFF"}
            and set(record.get("candidate_reasons") or ())
            & CROSS_IF_REFERENCE_TIME_REASON_CODES
        ]
        spectral_modes = {
            str(record.get("mode", "")) for record in spectral_records
        }
        reference_time_modes = {
            str(record.get("mode", ""))
            for record in reference_time_records
        }
        relevant_step_events = [
            dict(event)
            for event in reference_step_coincidences
            if str(event.get("line_name", "")) == line_name
            and stream_name in set(event.get("stream_names") or ())
        ]
        relevant_cross_mode_events = [
            dict(event)
            for event in cross_mode_step_coincidences
            if str(event.get("line_name", "")) == line_name
            and str(event.get("stream_name", "")) == stream_name
        ]
        timed_step_modes = {
            str(record.get("mode", ""))
            for record in reference_time_records
            if "reference_mode_abrupt_step"
            in set(record.get("candidate_reasons") or ())
            and record.get("time_step_elapsed_seconds") is not None
        }
        has_timed_step_candidate = any(
            "reference_mode_abrupt_step"
            in set(record.get("candidate_reasons") or ())
            and record.get("time_step_elapsed_seconds") is not None
            for record in reference_time_records
        )
        peak_channels_by_mode: dict[str, set[int]] = {}
        channel_modes: dict[int, set[str]] = {}
        for record in spectral_records:
            channel = record.get("peak_channel")
            if channel is None:
                continue
            mode = str(record.get("mode", ""))
            channel_number = int(channel)
            peak_channels_by_mode.setdefault(mode, set()).add(channel_number)
            channel_modes.setdefault(channel_number, set()).add(mode)
        persistent_channels = sorted(
            channel
            for channel, modes in channel_modes.items()
            if len(modes) >= 2
        )
        hints: list[dict[str, Any]] = []

        def add_hint(
            code: str,
            interpretation: str,
            evidence: str,
            next_check: str,
        ) -> None:
            hints.append(
                {
                    "code": code,
                    "interpretation": interpretation,
                    "evidence": evidence,
                    "next_check": next_check,
                }
            )

        if spectral_records and reference_time_records:
            add_hint(
                "coupled_spectral_and_total_power_anomaly",
                (
                    "同じIFに局所スペクトル差とHOT/OFFトータルパワー"
                    "変動候補が共存しています。"
                ),
                (
                    f"spectral modes={ordered_modes(spectral_modes)}; "
                    f"reference time modes={ordered_modes(reference_time_modes)}"
                ),
                (
                    "候補チャンネル時系列とHOT/OFF段差時刻を比較し、"
                    "局所スプリアと全体利得変動のどちらが先か確認してください。"
                ),
            )
        if relevant_step_events:
            event_evidence = "; ".join(
                (
                    f"{event.get('mode')}@"
                    f"{float(event.get('median_elapsed_seconds')):.6g}s "
                    f"IFs={list(event.get('stream_names') or ())}"
                )
                for event in relevant_step_events
            )
            add_hint(
                "simultaneous_reference_step_across_ifs",
                (
                    "同じHOT/OFF段差が複数IFでdump時間分解能内に一致し、"
                    "単一IF固有より共通受信機・時刻依存要因を優先して"
                    "確認すべき候補です。"
                ),
                event_evidence,
                (
                    "同時刻の全IFと観測ログを照合し、両偏波・別輝線にも"
                    "共通なら受信機全体または環境、片偏波だけなら共通IF"
                    "経路を確認してください。"
                ),
            )
            topology_groups = {
                "receiver_wide": [
                    event
                    for event in relevant_step_events
                    if event.get("topology_scope")
                    == "multi_beam_dual_polarization"
                    and float(event.get("stream_coverage_fraction", 0.0))
                    >= CROSS_IF_RECEIVER_WIDE_COVERAGE_FRACTION
                ],
                "single_polarization": [
                    event
                    for event in relevant_step_events
                    if event.get("topology_scope")
                    == "multi_beam_single_polarization"
                ],
                "single_beam": [
                    event
                    for event in relevant_step_events
                    if event.get("topology_scope")
                    == "single_beam_dual_polarization"
                ],
            }
            classified_event_ids = {
                str(event.get("event_id"))
                for events in topology_groups.values()
                for event in events
            }
            topology_groups["partial"] = [
                event
                for event in relevant_step_events
                if str(event.get("event_id")) not in classified_event_ids
            ]

            def topology_evidence(events: Sequence[Mapping[str, Any]]) -> str:
                return "; ".join(
                    (
                        f"{event.get('event_id')} coverage="
                        f"{float(event.get('stream_coverage_fraction', 0.0)):.3g} "
                        f"beams={list(event.get('beam_ids') or ())} "
                        f"pol={list(event.get('polarizations') or ())}"
                    )
                    for event in events
                )

            if topology_groups["receiver_wide"]:
                add_hint(
                    "receiver_wide_reference_step_candidate",
                    (
                        "解析対象IFの75%以上かつ複数beam・両偏波で段差が"
                        "一致し、受信機全体または環境要因を優先すべき候補です。"
                    ),
                    topology_evidence(topology_groups["receiver_wide"]),
                    (
                        "観測ログ、天候、共通電源・LO・データ取得系を確認し、"
                        "別輝線・別sidebandにも同時変化があるか照合してください。"
                    ),
                )
            if topology_groups["single_polarization"]:
                add_hint(
                    "single_polarization_multi_beam_step_candidate",
                    (
                        "複数beamに広がる一方で片偏波だけに段差が一致し、"
                        "偏波共通経路を優先すべき候補です。"
                    ),
                    topology_evidence(topology_groups["single_polarization"]),
                    (
                        "反対偏波の同時刻raw値と、当該偏波に共通する受信・"
                        "IF・LO経路を確認してください。"
                    ),
                )
            if topology_groups["single_beam"]:
                add_hint(
                    "single_beam_dual_polarization_step_candidate",
                    (
                        "同一beamの両偏波だけに段差が一致し、そのbeam固有の"
                        "前段・指向・環境影響を優先すべき候補です。"
                    ),
                    topology_evidence(topology_groups["single_beam"]),
                    (
                        "他beamの同時刻raw値、当該beamの光学・受信前段、"
                        "指向位置を確認してください。"
                    ),
                )
            if topology_groups["partial"]:
                add_hint(
                    "partial_topology_reference_step_candidate",
                    (
                        "複数IFで段差が一致しますが、解析対象IFの広がりから"
                        "受信機全体・偏波系・beam系のいずれとも断定できません。"
                    ),
                    topology_evidence(topology_groups["partial"]),
                    (
                        "未検出IFの同時刻raw値も確認し、閾値未満の共通変動を"
                        "含めたトポロジーを再評価してください。"
                    ),
                )
        elif has_timed_step_candidate:
            add_hint(
                "if_local_reference_step_candidate",
                (
                    "現行閾値では同時刻のpeer IF段差が見つからず、"
                    "当該IF固有経路を優先して確認すべき候補です。"
                ),
                "no peer reference step matched within dump-time resolution",
                (
                    "peer IFの同時刻raw値も直接確認し、閾値未満の共通変動を"
                    "見落としていないことを確かめてからIF固有と判断して"
                    "ください。"
                ),
            )
        if reference_time_modes == {"HOT", "OFF"}:
            if relevant_cross_mode_events:
                event = relevant_cross_mode_events[0]
                add_hint(
                    "coincident_hot_off_reference_step",
                    (
                        "同じIFのHOTとOFF段差がdump時間分解能内で一致し、"
                        "共通利得・受信機出力または時刻依存環境変動を"
                        "優先して確認すべき候補です。"
                    ),
                    (
                        f"HOT/OFF step median="
                        f"{float(event.get('median_elapsed_seconds')):.6g}s; "
                        f"spread="
                        f"{float(event.get('elapsed_spread_seconds')):.6g}s"
                    ),
                    (
                        "同時刻のONとpeer IFを照合し、全IF共通なら受信機全体"
                        "または環境、当該IFだけならそのIFの共通HOT/OFF経路を"
                        "確認してください。"
                    ),
                )
            elif timed_step_modes == {"HOT", "OFF"}:
                add_hint(
                    "hot_off_reference_steps_at_different_times",
                    (
                        "HOTとOFFの両方に段差候補がありますが、dump時間"
                        "分解能内では時刻が一致せず、単一の共通変動とは"
                        "扱えません。"
                    ),
                    "HOT and OFF step intervals do not overlap",
                    (
                        "各段差時刻を別イベントとして観測ログとpeer IFへ"
                        "照合し、HOT経路とOFF・大気系を個別に調べてください。"
                    ),
                )
            else:
                add_hint(
                    "shared_hot_off_total_power_variation",
                    (
                        "HOTとOFFの両方にトータルパワー時間構造候補があり、"
                        "共通利得・受信機出力または共通環境変動の可能性があります。"
                    ),
                    "reference time modes=['HOT', 'OFF']",
                    (
                        "段差以外の変動形状と発生時刻を照合し、他IFでも"
                        "同時なら受信機全体または環境、当該IFだけならIF"
                        "経路を優先して調べてください。"
                    ),
                )
        elif reference_time_modes == {"OFF"}:
            add_hint(
                "off_reference_or_atmosphere_variation",
                (
                    "OFFだけにトータルパワー時間構造候補があり、"
                    "OFF参照経路・参照位置・大気変動の確認が必要です。"
                ),
                "reference time modes=['OFF']",
                (
                    "OFFの時刻・指向位置・周辺IF・天候ログを照合し、"
                    "ON較正値へ同時に段差が伝播しているか確認してください。"
                ),
            )
        elif reference_time_modes == {"HOT"}:
            add_hint(
                "hot_load_or_hot_path_variation",
                (
                    "HOTだけにトータルパワー時間構造候補があり、"
                    "HOTロードまたはHOT取得経路の確認が必要です。"
                ),
                "reference time modes=['HOT']",
                (
                    "HOT取得時刻、ロード温度・機構状態、他IFのHOTを照合し、"
                    "較正係数へ変化が伝播しているか確認してください。"
                ),
            )
        if persistent_channels:
            add_hint(
                "persistent_channel_feature_across_modes",
                (
                    "同じ検出器チャンネルが複数modeでIF間差のピークに"
                    "なっており、天体輝線だけでは説明しにくい候補です。"
                ),
                f"shared peak channels={persistent_channels}",
                (
                    "該当チャンネルのHOT/ON/OFF 1dump時系列を比較し、"
                    "常在スプリア、飽和、隣接チャンネルへの影響を確認して"
                    "ください。"
                ),
            )
        elif spectral_modes == {"ON"}:
            add_hint(
                "on_only_spectral_outlier",
                (
                    "ONだけに局所スペクトル差があり、天体輝線・位置依存"
                    "信号またはON固有の異常が候補です。"
                ),
                "spectral modes=['ON']",
                (
                    "候補チャンネルを指向位置と時刻で確認し、他IFの同一"
                    "物理周波数にも天体信号があるか照合してください。"
                ),
            )
        elif spectral_records:
            add_hint(
                "localized_spectral_shape_outlier",
                "当該IFのスペクトル形状がpeer IFから局所的に外れています。",
                f"spectral modes={ordered_modes(spectral_modes)}",
                (
                    "候補チャンネル時系列、HOT/OFFスペクトル、隣接"
                    "チャンネルを確認し、局所スプリアか広帯域変形かを"
                    "切り分けてください。"
                ),
            )
        if not hints:
            add_hint(
                "unclassified_screening_candidate",
                "設定閾値を超えた候補ですが、現行規則では原因系統を絞れません。",
                "candidate reasons are retained in QC JSON",
                "候補modeの元スペクトルと1dump時系列を直接確認してください。",
            )

        summaries.append(
            {
                "line_name": line_name,
                "stream_name": stream_name,
                "candidate_modes": ordered_modes(candidate_modes),
                "spectral_candidate_modes": ordered_modes(spectral_modes),
                "reference_time_candidate_modes": ordered_modes(
                    reference_time_modes
                ),
                "peak_channels_by_mode": {
                    mode: sorted(channels)
                    for mode, channels in sorted(
                        peak_channels_by_mode.items(),
                        key=lambda item: (
                            mode_order.get(item[0], len(mode_order)),
                            item[0],
                        ),
                    )
                },
                "candidate_reasons": sorted(
                    {
                        str(reason)
                        for record in records
                        for reason in record.get("candidate_reasons") or ()
                    }
                ),
                "reference_step_coincidences": relevant_step_events,
                "cross_mode_step_coincidences": (
                    relevant_cross_mode_events
                ),
                "hint_count": len(hints),
                "hints": hints,
            }
        )
    return summaries


def build_cross_if_diagnostic_comparison(
    entries_by_line: dict[
        str,
        list[tuple[ConversionProduct, IfDiagnosticSeries]],
    ],
    *,
    stage: str = "processed",
) -> dict[str, Any]:
    """Rank review candidates using peer IF spectra and HOT/OFF stability."""
    np, _, _, _ = _import_analysis_dependencies()
    normalize_spectral_level = stage.strip().lower().startswith("raw")
    line_records: list[dict[str, Any]] = []
    candidate_records: list[dict[str, Any]] = []
    for line_name, all_entries in entries_by_line.items():
        entries = [
            (product, diagnostic)
            for product, diagnostic in all_entries
            if product.stream_name != "COMBINED"
        ]
        mode_names = sorted(
            {
                str(mode)
                for _, diagnostic in entries
                for mode in diagnostic.weighted_mean_spectra
            }
        )
        modes_record: dict[str, Any] = {}
        for mode in mode_names:
            mode_entries = [
                (product, diagnostic)
                for product, diagnostic in entries
                if mode in diagnostic.weighted_mean_spectra
            ]
            shapes = [
                tuple(
                    np.asarray(
                        diagnostic.weighted_mean_spectra[mode]
                    ).shape
                )
                for _, diagnostic in mode_entries
            ]
            spectral_axis_units = sorted(
                {
                    str(diagnostic.spectral_axis_unit)
                    for _, diagnostic in mode_entries
                }
            )
            comparable = (
                len(mode_entries) >= CROSS_IF_MIN_PRODUCTS
                and len(spectral_axis_units) == 1
            )
            products_record: list[dict[str, Any]] = []
            for index, (product, diagnostic) in enumerate(mode_entries):
                time_variability = _mode_time_variability(diagnostic, mode)
                if comparable:
                    peer_spectra = [
                        (
                            peer_diagnostic.spectral_axis,
                            peer_diagnostic.weighted_mean_spectra[mode],
                        )
                        for peer_index, (_, peer_diagnostic) in enumerate(
                            mode_entries
                        )
                        if peer_index != index
                    ]
                    spectral = _peer_spectrum_residual_metrics(
                        diagnostic=diagnostic,
                        mode=mode,
                        peer_spectra=peer_spectra,
                        normalize_spectral_level=normalize_spectral_level,
                    )
                else:
                    spectral = {
                        "status": (
                            "insufficient_if_count"
                            if len(mode_entries) < CROSS_IF_MIN_PRODUCTS
                            else "spectral_axis_unit_mismatch"
                        ),
                        "available_if_count": len(mode_entries),
                        "spectrum_shapes": [list(shape) for shape in shapes],
                        "spectral_axis_units": spectral_axis_units,
                    }
                reasons: list[str] = []
                normalized_rms = spectral.get(
                    "residual_rms_fraction_of_peer_rms"
                )
                if (
                    normalized_rms is not None
                    and normalized_rms >= CROSS_IF_SPECTRAL_NORMALIZED_RMS
                ):
                    reasons.append("large_peer_normalized_spectral_residual")
                peak_sigma = spectral.get("peak_robust_sigma")
                if (
                    peak_sigma is not None
                    and peak_sigma >= CROSS_IF_SPECTRAL_PEAK_NSIGMA
                ):
                    reasons.append("localized_peer_spectral_residual")
                if (
                    spectral.get("status") == "compared"
                    and spectral.get("residual_mad_sigma", float("inf"))
                    <= spectral.get("residual_numerical_floor", 0.0)
                    and spectral.get("peak_abs_centered_residual", 0.0)
                    > spectral.get("residual_numerical_floor", 0.0)
                ):
                    reasons.append("localized_residual_with_zero_peer_mad")
                variability_fraction = time_variability.get(
                    "mad_fraction_of_median_absolute_level"
                )
                time_structure = time_variability.get("time_structure", {})
                if (
                    mode in {"HOT", "OFF"}
                    and variability_fraction is not None
                    and variability_fraction
                    >= CROSS_IF_REFERENCE_MODE_VARIABILITY_FRACTION
                ):
                    reasons.append("large_reference_mode_time_variability")
                adjacent_step_sigma = time_structure.get(
                    "adjacent_step_robust_sigma"
                )
                if (
                    mode in {"HOT", "OFF"}
                    and (
                        (
                            adjacent_step_sigma is not None
                            and adjacent_step_sigma
                            >= CROSS_IF_REFERENCE_MODE_STEP_NSIGMA
                        )
                        or time_structure.get(
                            "adjacent_step_with_zero_scatter",
                            False,
                        )
                    )
                ):
                    reasons.append("reference_mode_abrupt_step")
                group_gap_sigma = time_structure.get(
                    "two_group_gap_robust_sigma"
                )
                if (
                    mode in {"HOT", "OFF"}
                    and (
                        (
                            group_gap_sigma is not None
                            and group_gap_sigma
                            >= CROSS_IF_REFERENCE_MODE_GROUP_GAP_NSIGMA
                        )
                        or time_structure.get(
                            "two_group_gap_with_zero_within_scatter",
                            False,
                        )
                    )
                ):
                    reasons.append("reference_mode_two_group_separation")
                record = {
                    "stream_name": product.stream_name,
                    "time_variability": time_variability,
                    "peer_spectrum_residual": spectral,
                    "review_candidate": bool(reasons),
                    "candidate_reasons": reasons,
                }
                products_record.append(record)
                if reasons:
                    candidate_records.append(
                        {
                            "line_name": line_name,
                            "stream_name": product.stream_name,
                            "mode": mode,
                            "candidate_reasons": list(reasons),
                            "peak_channel": spectral.get("peak_channel"),
                            "peak_spectral_coordinate": spectral.get(
                                "peak_spectral_coordinate"
                            ),
                            "peak_spectral_axis_unit": spectral.get(
                                "peak_spectral_axis_unit"
                            ),
                            "peak_robust_sigma": peak_sigma,
                            "spectral_residual_rms_fraction": normalized_rms,
                            "time_variability_fraction": variability_fraction,
                            "time_step_robust_sigma": adjacent_step_sigma,
                            "time_group_gap_robust_sigma": group_gap_sigma,
                            "time_step_elapsed_seconds": time_structure.get(
                                "largest_adjacent_step_elapsed_seconds"
                            ),
                            "time_median_sample_spacing_seconds": (
                                time_structure.get(
                                    "median_sample_spacing_seconds"
                                )
                            ),
                            "time_group_lower_median": time_structure.get(
                                "two_group_lower_median"
                            ),
                            "time_group_upper_median": time_structure.get(
                                "two_group_upper_median"
                            ),
                            "time_group_lower_count": time_structure.get(
                                "two_group_lower_count"
                            ),
                            "time_group_upper_count": time_structure.get(
                                "two_group_upper_count"
                            ),
                        }
                    )
            modes_record[mode] = {
                "available_if_count": len(mode_entries),
                "comparison_status": (
                    "compared"
                    if comparable
                    else (
                        "insufficient_if_count"
                        if len(mode_entries) < CROSS_IF_MIN_PRODUCTS
                        else "spectral_axis_unit_mismatch"
                    )
                ),
                "spectral_axis_units": spectral_axis_units,
                "products": products_record,
            }
        line_records.append(
            {
                "line_name": line_name,
                "individual_if_count": len(entries),
                "modes": modes_record,
            }
        )
    candidate_records.sort(
        key=lambda item: (
            str(item["line_name"]),
            str(item["mode"]),
            str(item["stream_name"]),
        )
    )
    available_streams_by_line_mode: dict[
        tuple[str, str], list[str]
    ] = {}
    for line_name, all_entries in entries_by_line.items():
        for product, diagnostic in all_entries:
            if product.stream_name == "COMBINED":
                continue
            for mode in diagnostic.weighted_mean_spectra:
                available_streams_by_line_mode.setdefault(
                    (line_name, str(mode)),
                    [],
                ).append(product.stream_name)
    available_streams_by_line_mode = {
        key: sorted(set(stream_names))
        for key, stream_names in available_streams_by_line_mode.items()
    }
    reference_step_coincidences = (
        build_cross_if_reference_step_coincidences(
            candidate_records,
            available_streams_by_line_mode=available_streams_by_line_mode,
        )
    )
    cross_mode_step_coincidences = (
        build_cross_mode_reference_step_coincidences(candidate_records)
    )
    cause_hint_summaries = build_cross_if_cause_hint_summaries(
        candidate_records,
        reference_step_coincidences=reference_step_coincidences,
        cross_mode_step_coincidences=cross_mode_step_coincidences,
    )
    return {
        "purpose": (
            "screening only; review candidates are not automatic pass/fail "
            "decisions"
        ),
        "spectral_alignment": (
            "peer spectra are linearly interpolated onto each target IF's "
            "physical spectral axis before residual calculation"
        ),
        "spectral_level_normalization": (
            "median_absolute_spectral_level_per_if"
            if normalize_spectral_level
            else "none"
        ),
        "minimum_if_count": CROSS_IF_MIN_PRODUCTS,
        "thresholds": {
            "spectral_peak_robust_sigma": CROSS_IF_SPECTRAL_PEAK_NSIGMA,
            "spectral_residual_rms_fraction": (
                CROSS_IF_SPECTRAL_NORMALIZED_RMS
            ),
            "hot_off_time_variability_fraction": (
                CROSS_IF_REFERENCE_MODE_VARIABILITY_FRACTION
            ),
            "hot_off_adjacent_step_robust_sigma": (
                CROSS_IF_REFERENCE_MODE_STEP_NSIGMA
            ),
            "hot_off_two_group_gap_robust_sigma": (
                CROSS_IF_REFERENCE_MODE_GROUP_GAP_NSIGMA
            ),
            "hot_off_two_group_minimum_size": (
                CROSS_IF_REFERENCE_MODE_MIN_GROUP_SIZE
            ),
            "receiver_wide_stream_coverage_fraction": (
                CROSS_IF_RECEIVER_WIDE_COVERAGE_FRACTION
            ),
        },
        "candidate_count": len(candidate_records),
        "candidates": candidate_records,
        "reference_step_coincidence_policy": (
            "HOT/OFF abrupt-step candidate intervals use plus/minus "
            f"{CROSS_IF_STEP_COINCIDENCE_SPACING_FACTOR:g} times each "
            "mode's median positive sample spacing; overlapping intervals "
            "from at least two IFs form one review event"
        ),
        "reference_step_topology_policy": (
            "scope is evaluated only within analyzed available IFs; "
            "receiver-wide requires at least two beams, both polarizations, "
            f"and coverage >= {CROSS_IF_RECEIVER_WIDE_COVERAGE_FRACTION:g}"
        ),
        "reference_step_coincidence_count": len(
            reference_step_coincidences
        ),
        "reference_step_coincidences": reference_step_coincidences,
        "cross_mode_step_coincidence_policy": (
            "within each IF, HOT and OFF abrupt-step candidate intervals "
            "use the same median-sample-spacing tolerance as cross-IF "
            "events and must overlap to form one review event"
        ),
        "cross_mode_step_coincidence_count": len(
            cross_mode_step_coincidences
        ),
        "cross_mode_step_coincidences": cross_mode_step_coincidences,
        "cause_hint_purpose": (
            "review guidance only; hints preserve screening evidence and do "
            "not assign a physical cause or automatic pass/fail status"
        ),
        "cause_hint_summary_count": len(cause_hint_summaries),
        "cause_hint_summaries": cause_hint_summaries,
        "lines": line_records,
    }


def create_cross_if_cause_hint_summary_figures(
    comparison: dict[str, Any],
    *,
    stage: str,
    plt: Any | None = None,
) -> list[Any]:
    """Render per-IF review guidance before detailed candidate tables."""
    if plt is None:
        try:
            import matplotlib.pyplot as plt
        except ImportError as error:
            raise RuntimeError(
                "IF異常原因ヒント一覧の作図にmatplotlibが必要です。"
            ) from error
    summaries = list(comparison.get("cause_hint_summaries") or ())
    if not summaries:
        comparison["cause_hint_summary_page_count"] = 0
        return []
    rows_per_page = 20
    pages = int(math.ceil(len(summaries) / rows_per_page))
    short_labels = {
        "coupled_spectral_and_total_power_anomaly": "spectral+power",
        "shared_hot_off_total_power_variation": "HOT+OFF power",
        "coincident_hot_off_reference_step": "HOT/OFF same-time",
        "hot_off_reference_steps_at_different_times": "HOT/OFF separate",
        "off_reference_or_atmosphere_variation": "OFF/atmosphere",
        "hot_load_or_hot_path_variation": "HOT path",
        "simultaneous_reference_step_across_ifs": "shared-IF step",
        "if_local_reference_step_candidate": "IF-local step",
        "receiver_wide_reference_step_candidate": "receiver-wide",
        "single_polarization_multi_beam_step_candidate": "one-pol multi-beam",
        "single_beam_dual_polarization_step_candidate": "one-beam dual-pol",
        "partial_topology_reference_step_candidate": "partial topology",
        "persistent_channel_feature_across_modes": "same-channel multi-mode",
        "on_only_spectral_outlier": "ON-only spectrum",
        "localized_spectral_shape_outlier": "spectral shape",
        "unclassified_screening_candidate": "manual review",
    }
    figures = []
    for page_index in range(pages):
        start = page_index * rows_per_page
        stop = min(len(summaries), start + rows_per_page)
        page_summaries = summaries[start:stop]
        figure, axis = plt.subplots(figsize=(16.5, 8.5))
        axis.set_axis_off()
        figure.suptitle(
            f"{stage} | per-IF cause-screening guidance | "
            f"page {page_index + 1}/{pages}",
            fontsize=15,
        )
        header = (
            f"{'line':<13} {'IF':<8} {'modes':<13} "
            f"{'spectral':<13} {'ref-time':<10} review hints"
        )
        lines = [
            (
                "Hints are review guidance only; they do not assign a "
                "physical cause or pass/fail status."
            ),
            "Use the following candidate and trace pages to test each hint.",
            "",
            header,
            "-" * len(header),
        ]
        for summary in page_summaries:
            hint_labels = ",".join(
                short_labels.get(
                    str(hint.get("code")),
                    str(hint.get("code")),
                )
                for hint in summary.get("hints") or ()
                if isinstance(hint, Mapping)
            )
            lines.append(
                f"{str(summary.get('line_name', '')):<13.13} "
                f"{str(summary.get('stream_name', '')):<8.8} "
                f"{','.join(summary.get('candidate_modes') or ()):<13.13} "
                f"{','.join(summary.get('spectral_candidate_modes') or ()):<13.13} "
                f"{','.join(summary.get('reference_time_candidate_modes') or ()):<10.10} "
                f"{hint_labels}"
            )
        axis.text(
            0.02,
            0.96,
            "\n".join(lines),
            transform=axis.transAxes,
            va="top",
            ha="left",
            family="monospace",
            fontsize=8,
        )
        figures.append(figure)
    comparison["cause_hint_summary_page_count"] = len(figures)
    return figures


def create_cross_if_reference_step_event_figures(
    comparison: dict[str, Any],
    *,
    stage: str,
    plt: Any | None = None,
) -> list[Any]:
    """Render reference-mode steps that coincide across multiple IFs."""
    if plt is None:
        try:
            import matplotlib.pyplot as plt
        except ImportError as error:
            raise RuntimeError(
                "IF間同時段差一覧の作図にmatplotlibが必要です。"
            ) from error
    events = list(comparison.get("reference_step_coincidences") or ())
    if not events:
        comparison["reference_step_event_page_count"] = 0
        return []
    rows_per_page = 26
    pages = int(math.ceil(len(events) / rows_per_page))
    figures = []
    for page_index in range(pages):
        start = page_index * rows_per_page
        stop = min(len(events), start + rows_per_page)
        page_events = events[start:stop]
        figure, axis = plt.subplots(figsize=(16.5, 8.5))
        axis.set_axis_off()
        figure.suptitle(
            f"{stage} | coincident HOT/OFF steps across IFs | "
            f"page {page_index + 1}/{pages}",
            fontsize=15,
        )
        header = (
            f"{'line':<13} {'mode':<5} {'time_s':>12} {'spread_s':>10} "
            f"{'max_tol':>9} {'cover':>7} {'topology':<32} "
            f"{'beams':<9} {'pol':<5} IFs"
        )
        lines = [
            (
                "Events require a common overlap among every IF's step-time "
                "interval; this is screening evidence, not a cause assignment."
            ),
            "",
            header,
            "-" * len(header),
        ]
        for event in page_events:
            lines.append(
                f"{str(event.get('line_name', '')):<13.13} "
                f"{str(event.get('mode', '')):<5.5} "
                f"{float(event.get('median_elapsed_seconds')):>12.6g} "
                f"{float(event.get('elapsed_spread_seconds')):>10.4g} "
                f"{float(event.get('maximum_matching_tolerance_seconds', 0.0)):>9.4g} "
                f"{float(event.get('stream_coverage_fraction', 0.0)):>7.1%} "
                f"{str(event.get('topology_scope', 'unknown')):<32.32} "
                f"{','.join(map(str, event.get('beam_ids') or ())):<9.9} "
                f"{','.join(event.get('polarizations') or ()):<5.5} "
                f"{','.join(event.get('stream_names') or ())}"
            )
        axis.text(
            0.02,
            0.96,
            "\n".join(lines),
            transform=axis.transAxes,
            va="top",
            ha="left",
            family="monospace",
            fontsize=8,
        )
        figures.append(figure)
    comparison["reference_step_event_page_count"] = len(figures)
    return figures


def create_cross_mode_reference_step_event_figures(
    comparison: dict[str, Any],
    *,
    stage: str,
    plt: Any | None = None,
) -> list[Any]:
    """Render HOT/OFF step coincidences found within individual IFs."""
    if plt is None:
        try:
            import matplotlib.pyplot as plt
        except ImportError as error:
            raise RuntimeError(
                "HOT/OFF同時段差一覧の作図にmatplotlibが必要です。"
            ) from error
    events = list(comparison.get("cross_mode_step_coincidences") or ())
    if not events:
        comparison["cross_mode_step_event_page_count"] = 0
        return []
    rows_per_page = 26
    pages = int(math.ceil(len(events) / rows_per_page))
    figures = []
    for page_index in range(pages):
        start = page_index * rows_per_page
        stop = min(len(events), start + rows_per_page)
        page_events = events[start:stop]
        figure, axis = plt.subplots(figsize=(16.5, 8.5))
        axis.set_axis_off()
        figure.suptitle(
            f"{stage} | coincident HOT/OFF steps within IF | "
            f"page {page_index + 1}/{pages}",
            fontsize=15,
        )
        header = (
            f"{'line':<13} {'IF':<8} {'time_s':>12} {'spread_s':>10} "
            f"{'overlap_s':>10} {'HOT_s':>12} {'OFF_s':>12}"
        )
        lines = [
            (
                "HOT and OFF step-time intervals overlap within their dump "
                "resolution; this is screening evidence, not a cause assignment."
            ),
            "",
            header,
            "-" * len(header),
        ]
        for event in page_events:
            by_mode = event.get("step_elapsed_seconds_by_mode") or {}
            lines.append(
                f"{str(event.get('line_name', '')):<13.13} "
                f"{str(event.get('stream_name', '')):<8.8} "
                f"{float(event.get('median_elapsed_seconds')):>12.6g} "
                f"{float(event.get('elapsed_spread_seconds')):>10.4g} "
                f"{float(event.get('common_interval_width_seconds')):>10.4g} "
                f"{float(by_mode.get('HOT')):>12.6g} "
                f"{float(by_mode.get('OFF')):>12.6g}"
            )
        axis.text(
            0.02,
            0.96,
            "\n".join(lines),
            transform=axis.transAxes,
            va="top",
            ha="left",
            family="monospace",
            fontsize=8,
        )
        figures.append(figure)
    comparison["cross_mode_step_event_page_count"] = len(figures)
    return figures


def create_cross_if_candidate_summary_figures(
    comparison: dict[str, Any],
    *,
    stage: str,
    plt: Any | None = None,
) -> list[Any]:
    """Render compact review-candidate tables at the front of a QC PDF."""
    if plt is None:
        try:
            import matplotlib.pyplot as plt
        except ImportError as error:
            raise RuntimeError(
                "IF比較候補一覧の作図にmatplotlibが必要です。"
            ) from error
    candidates = list(comparison.get("candidates") or ())
    rows_per_page = 26
    pages = max(1, int(math.ceil(len(candidates) / rows_per_page)))
    reason_labels = {
        "large_peer_normalized_spectral_residual": "spec_rms",
        "localized_peer_spectral_residual": "peak_sigma",
        "localized_residual_with_zero_peer_mad": "peak_zero_mad",
        "large_reference_mode_time_variability": "time_var",
        "reference_mode_abrupt_step": "time_step",
        "reference_mode_two_group_separation": "two_groups",
    }

    def formatted(value: Any, width: int = 8) -> str:
        if value is None:
            return "-".rjust(width)
        if isinstance(value, int):
            return str(value).rjust(width)
        return f"{float(value):.3g}".rjust(width)

    figures = []
    for page_index in range(pages):
        start = page_index * rows_per_page
        stop = min(len(candidates), start + rows_per_page)
        page_candidates = candidates[start:stop]
        figure, axis = plt.subplots(figsize=(16.5, 8.5))
        axis.set_axis_off()
        figure.suptitle(
            f"{stage} | cross-IF screening candidates | "
            f"{len(candidates)} candidate mode(s) | "
            f"page {page_index + 1}/{pages}",
            fontsize=15,
        )
        header = (
            f"{'line':<13} {'IF':<8} {'mode':<5} {'channel':>8} "
            f"{'coordinate':>12} {'peak_sigma':>10} "
            f"{'spec_frac':>9} {'time_frac':>9} reasons"
        )
        lines = [
            "Screening only; entries are not automatic pass/fail decisions.",
            (
                "spec_frac=peer-normalized spectral residual RMS; "
                "time_frac=HOT/OFF robust time variation"
            ),
            "",
            header,
            "-" * len(header),
        ]
        if not page_candidates:
            lines.append("No candidate exceeded the configured screening thresholds.")
        for candidate in page_candidates:
            reasons = ",".join(
                reason_labels.get(reason, str(reason))
                for reason in candidate.get("candidate_reasons", ())
            )
            lines.append(
                f"{str(candidate.get('line_name', '')):<13.13} "
                f"{str(candidate.get('stream_name', '')):<8.8} "
                f"{str(candidate.get('mode', '')):<5.5} "
                f"{formatted(candidate.get('peak_channel'))} "
                f"{formatted(candidate.get('peak_spectral_coordinate'), 12)} "
                f"{formatted(candidate.get('peak_robust_sigma'), 10)} "
                f"{formatted(candidate.get('spectral_residual_rms_fraction'), 9)} "
                f"{formatted(candidate.get('time_variability_fraction'), 9)} "
                f"{reasons}"
            )
        axis.text(
            0.02,
            0.96,
            "\n".join(lines),
            transform=axis.transAxes,
            va="top",
            ha="left",
            family="monospace",
            fontsize=8,
        )
        figures.append(figure)
    return figures


def create_cross_if_reference_time_figures(
    comparison: dict[str, Any],
    entries_by_line: dict[
        str,
        list[tuple[ConversionProduct, IfDiagnosticSeries]],
    ],
    *,
    stage: str,
    plt: Any,
) -> list[Any]:
    """Render focused HOT/OFF timelines for reference-mode candidates."""
    np, _, _, _ = _import_analysis_dependencies()
    time_reasons = CROSS_IF_REFERENCE_TIME_REASON_CODES
    diagnostics = {
        (product.line_name, product.stream_name): diagnostic
        for entries in entries_by_line.values()
        for product, diagnostic in entries
        if product.stream_name != "COMBINED"
    }
    candidates = []
    seen: set[tuple[str, str, str]] = set()
    for candidate in comparison.get("candidates") or ():
        reasons = set(candidate.get("candidate_reasons") or ())
        if not reasons & time_reasons:
            continue
        key = (
            str(candidate.get("line_name")),
            str(candidate.get("stream_name")),
            str(candidate.get("mode")),
        )
        if key in seen:
            continue
        seen.add(key)
        try:
            diagnostic = diagnostics[key[:2]]
        except KeyError as error:
            raise RuntimeError(
                f"reference-mode候補の診断配列がありません: {key}"
            ) from error
        candidates.append((key, reasons, diagnostic))

    comparison["reference_time_trace_count"] = len(candidates)
    if not candidates:
        return []
    normalize = stage.strip().lower().startswith("raw")
    panels_per_page = 6
    figures = []
    for page_start in range(0, len(candidates), panels_per_page):
        page_candidates = candidates[
            page_start:page_start + panels_per_page
        ]
        figure, axes = plt.subplots(
            3,
            2,
            figsize=(16.5, 11.7),
            squeeze=False,
            constrained_layout=True,
        )
        figure.suptitle(
            f"{stage} | HOT/OFF reference-mode review | "
            f"{page_start // panels_per_page + 1}/"
            f"{math.ceil(len(candidates) / panels_per_page)}",
            fontsize=15,
        )
        flat_axes = axes.reshape(-1)
        for axis, (key, reasons, diagnostic) in zip(
            flat_axes,
            page_candidates,
        ):
            line_name, stream_name, mode = key
            selected = (
                (np.asarray(diagnostic.modes) == mode)
                & np.isfinite(diagnostic.elapsed_seconds)
                & np.isfinite(diagnostic.spectral_integrated_intensity)
            )
            elapsed = np.asarray(
                diagnostic.elapsed_seconds,
                dtype=float,
            )[selected]
            values = np.asarray(
                diagnostic.spectral_integrated_intensity,
                dtype=float,
            )[selected]
            if normalize:
                values, _, _ = _mode_centered_fractional_variation(values)
            structure = _robust_time_structure_metrics(values, elapsed)
            order = np.argsort(elapsed)
            axis.scatter(
                elapsed[order],
                values[order],
                marker=".",
                s=12.0,
                color="C1" if mode == "HOT" else "C2",
                label=mode,
            )
            step_sigma = structure.get("adjacent_step_robust_sigma")
            step_candidate = bool(
                structure.get("adjacent_step_with_zero_scatter")
                or (
                    step_sigma is not None
                    and step_sigma >= CROSS_IF_REFERENCE_MODE_STEP_NSIGMA
                )
            )
            step_time = structure.get(
                "largest_adjacent_step_elapsed_seconds"
            )
            if step_candidate and step_time is not None:
                axis.axvline(
                    float(step_time),
                    color="black",
                    linestyle="--",
                    linewidth=1.0,
                    label="detected step",
                )
            group_sigma = structure.get("two_group_gap_robust_sigma")
            group_candidate = bool(
                structure.get("two_group_gap_with_zero_within_scatter")
                or (
                    group_sigma is not None
                    and group_sigma
                    >= CROSS_IF_REFERENCE_MODE_GROUP_GAP_NSIGMA
                )
            )
            if group_candidate:
                for index, field in enumerate(
                    ("two_group_lower_median", "two_group_upper_median")
                ):
                    level = structure.get(field)
                    if level is not None:
                        axis.axhline(
                            float(level),
                            color="crimson",
                            linestyle=":" if index == 0 else "-.",
                            linewidth=1.0,
                            label=(
                                "two-group medians"
                                if index == 0
                                else None
                            ),
                        )
            reason_text = ", ".join(
                sorted(
                    reason.removeprefix("reference_mode_")
                    .removeprefix("large_reference_mode_")
                    for reason in reasons & time_reasons
                )
            )
            axis.set_title(
                f"{line_name}/{stream_name} {mode} | {reason_text}",
                fontsize=9,
            )
            axis.set_xlabel("Seconds from start", fontsize=8)
            axis.set_ylabel(
                (
                    "fractional change from mode median"
                    if normalize
                    else diagnostic.integrated_intensity_unit
                ),
                fontsize=8,
            )
            axis.grid(True, alpha=0.25)
            axis.tick_params(labelsize=7)
            axis.legend(loc="best", fontsize=7)
        for axis in flat_axes[len(page_candidates):]:
            axis.set_axis_off()
        figures.append(figure)
    return figures


def extract_candidate_channel_trace(
    scantable: Any,
    channel: int,
) -> CandidateChannelTrace:
    """Extract one channel over time without retaining the full data cube."""
    np, _, _, _ = _import_analysis_dependencies()
    spectra = rectangular_spectral_data(scantable.data)
    channel_index = int(channel)
    if not 0 <= channel_index < spectra.shape[1]:
        raise RuntimeError(
            "IF比較候補チャンネルがSDFITS範囲外です: "
            f"channel={channel_index}, NCHAN={spectra.shape[1]}"
        )
    if len(scantable.table) != spectra.shape[0]:
        raise RuntimeError(
            "IF比較候補の時系列作成時にtableとDATAの"
            "行数が一致しません。"
        )
    return CandidateChannelTrace(
        elapsed_seconds=elapsed_seconds_from_table(scantable.table),
        modes=observation_modes(scantable.table),
        values=np.asarray(spectra[:, channel_index], dtype=float),
        flagged_rows=_flagged_rows(scantable.table),
        intensity_unit=_intensity_unit(scantable),
    )


def create_cross_if_candidate_channel_figures(
    comparison: dict[str, Any],
    entries_by_line: dict[
        str,
        list[tuple[ConversionProduct, IfDiagnosticSeries]],
    ],
    *,
    stage: str,
    plt: Any,
) -> list[Any]:
    """Plot per-dump traces for channels selected by cross-IF screening."""
    np, _, _, _ = _import_analysis_dependencies()
    spectral_reasons = CROSS_IF_SPECTRAL_REASON_CODES
    products = {
        (product.line_name, product.stream_name): product
        for entries in entries_by_line.values()
        for product, _ in entries
        if product.stream_name != "COMBINED"
    }
    diagnostics = {(p.line_name, p.stream_name): diagnostic
                   for entries in entries_by_line.values() for p, diagnostic in entries}
    grouped: dict[tuple[str, str, int], dict[str, Any]] = {}
    for candidate in comparison.get("candidates") or ():
        reasons = set(candidate.get("candidate_reasons") or ())
        channel = candidate.get("peak_channel")
        if not (reasons & spectral_reasons) or channel is None:
            continue
        key = (
            str(candidate.get("line_name")),
            str(candidate.get("stream_name")),
            int(channel),
        )
        record = grouped.setdefault(
            key,
            {
                "trigger_modes": set(),
                "coordinate": candidate.get("peak_spectral_coordinate"),
                "coordinate_unit": candidate.get("peak_spectral_axis_unit"),
            },
        )
        record["trigger_modes"].add(str(candidate.get("mode")))

    traces: list[tuple[tuple[str, str, int], dict[str, Any], CandidateChannelTrace]] = []
    keys_by_product: dict[tuple[str, str], list[tuple[str, str, int]]] = {}
    for key in grouped:
        keys_by_product.setdefault(key[:2], []).append(key)
    for product_key, keys in keys_by_product.items():
        try:
            product = products[product_key]
        except KeyError as error:
            raise RuntimeError(
                f"IF比較候補の入力SDFITSを再取得できません: {product_key}"
            ) from error
        scantable = read_diagnostic_scantable(product.path)
        diagnostic = diagnostics[product_key]
        if (diagnostic.raw_source is not None
                and len(diagnostic.channel) != scantable.data.shape[1]):
            comparison.setdefault("candidate_channel_trace_omissions", []).append({
                "line_name": product.line_name, "stream_name": product.stream_name,
                "reason": "full-band raw channel traces unavailable in reduced-band SDFITS",
            })
            continue
        for key in sorted(keys, key=lambda item: item[2]):
            traces.append(
                (
                    key,
                    grouped[key],
                    extract_candidate_channel_trace(scantable, key[2]),
                )
            )

    comparison["candidate_channel_trace_count"] = len(traces)
    if not traces:
        return []
    normalized_stage = stage.strip().lower()
    normalize = normalized_stage.startswith("raw")
    panels_per_page = 6
    figures = []
    for page_start in range(0, len(traces), panels_per_page):
        page_traces = traces[page_start:page_start + panels_per_page]
        figure, axes = plt.subplots(
            3,
            2,
            figsize=(16.5, 11.7),
            squeeze=False,
            constrained_layout=True,
        )
        figure.suptitle(
            f"{stage} | cross-IF candidate channel traces | "
            f"{page_start // panels_per_page + 1}/"
            f"{math.ceil(len(traces) / panels_per_page)}",
            fontsize=15,
        )
        flat_axes = axes.reshape(-1)
        for axis, (key, record, trace) in zip(flat_axes, page_traces):
            line_name, stream_name, channel = key
            valid_rows = ~np.asarray(trace.flagged_rows, dtype=bool)
            modes = _ordered_modes(trace.modes, valid_rows)
            for mode in modes:
                selected = (
                    valid_rows
                    & (np.asarray(trace.modes) == mode)
                    & np.isfinite(trace.elapsed_seconds)
                    & np.isfinite(trace.values)
                )
                if not bool(np.any(selected)):
                    continue
                elapsed_values = np.asarray(trace.elapsed_seconds)[selected]
                channel_values = np.asarray(trace.values)[selected]
                if normalize:
                    channel_values, _, _ = _mode_centered_fractional_variation(
                        channel_values
                    )
                order = np.argsort(elapsed_values)
                axis.scatter(
                    elapsed_values[order],
                    channel_values[order],
                    marker=".",
                    s=8.0,
                    label=mode,
                )
            coordinate = record.get("coordinate")
            coordinate_text = (
                ""
                if coordinate is None
                else f", {float(coordinate):.7g} "
                f"{record.get('coordinate_unit') or ''}"
            )
            trigger_modes = ",".join(sorted(record["trigger_modes"]))
            axis.set_title(
                f"{line_name}/{stream_name} ch {channel}{coordinate_text} | "
                f"trigger={trigger_modes}",
                fontsize=9,
            )
            axis.set_xlabel("Seconds from start", fontsize=8)
            axis.set_ylabel(
                "fractional change" if normalize else trace.intensity_unit,
                fontsize=8,
            )
            axis.grid(True, alpha=0.25)
            axis.tick_params(labelsize=7)
            axis.legend(loc="best", fontsize=7)
        for axis in flat_axes[len(page_traces):]:
            axis.set_axis_off()
        figures.append(figure)
    return figures


def write_diagnostic_qc_json(
    *,
    entries_by_line: dict[
        str,
        list[tuple[ConversionProduct, IfDiagnosticSeries]],
    ],
    output_directory: Path,
    observation_name: str,
    normalized_stage: str,
    cross_if_comparison: dict[str, Any] | None = None,
    raw_plot_groups: Mapping[str, Sequence[tuple[ConversionProduct, IfDiagnosticSeries]]] | None = None,
) -> Path:
    """Atomically save all quantitative facts shown by a diagnostic run."""
    records = [
        diagnostic_qc_record(product, diagnostic)
        for entries in entries_by_line.values()
        for product, diagnostic in entries
    ]
    if not records:
        raise RuntimeError("診断QC JSONに記録するIFがありません。")
    document = {
        "status": "diagnostics_complete",
        "pipeline_revision": PIPELINE_REVISION,
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "observation_name": observation_name,
        "stage": normalized_stage,
        "product_count": len(records),
        "products": records,
        "cross_if_comparison": (
            build_cross_if_diagnostic_comparison(
                entries_by_line,
                stage=normalized_stage,
            )
            if cross_if_comparison is None
            else cross_if_comparison
        ),
    }
    if normalized_stage.startswith("raw"):
        if raw_plot_groups is not None:
            document["raw_plot_groups"] = [
                {
                    "label": label,
                    "source_lines": (list(RAW_SHARED_LOWER_LINES)
                                     if label == RAW_SHARED_LOWER_LINE_NAME else [label]),
                    "streams": [product.stream_name for product, _ in entries],
                }
                for label, entries in raw_plot_groups.items()
            ]
        document["raw_total_power_display"] = {
            "bin_seconds": 10.0,
            "point_statistics": list(RAW_TOTAL_POWER_STATISTICS_LABELS),
            "mean_weighting": "equal weight per valid dump",
            "zero_reference": "observation-wide median for each mode",
            "bin_time_coordinate": "median sample time",
            "scatter": "1.4826 * within-bin MAD about the bin median (not SEM)",
            "scatter_bars_shown": False,
            "singleton_policy": "show point",
            "all_dump_scatter_shown": False,
        }
    output_path = output_directory / (
        f"{observation_name}-{normalized_stage}-diagnostic-qc.json"
    )
    staging = output_path.with_name(
        f".{output_path.name}.staging-{os.getpid()}"
    )
    staging.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    staging.replace(output_path)
    print(f"Saved: {output_path}")
    return output_path


def reference_time_auxiliary_path(pdf_path: Path) -> Path:
    """Name the separate review PDF for raw or processed diagnostics."""
    stem = re.sub(r"-10s-(?:median|mean)$", "", pdf_path.stem)
    return pdf_path.with_name(f"{stem}-aux-review.pdf")


def total_power_statistic_pdf_path(pdf_path: Path, statistic: str) -> Path:
    """Name paired raw PDFs independently of which member is supplied."""
    _raw_total_power_statistics_label(statistic)
    stem = re.sub(r"-10s-(?:median|mean)$", "", pdf_path.stem)
    return pdf_path.with_name(f"{stem}-10s-{statistic}.pdf")


def write_diagnostic_review_pages(
    pdf: Any, comparison: dict[str, Any], entries_by_line: dict,
    *, stage: str, plt: Any,
) -> None:
    """Write review tables and optional raw candidate timelines to one PDF."""
    factories = [
        create_cross_if_cause_hint_summary_figures,
        create_cross_if_reference_step_event_figures,
        create_cross_mode_reference_step_event_figures,
        create_cross_if_candidate_summary_figures,
    ]
    for factory in factories:
        for figure in factory(comparison, stage=stage, plt=plt):
            try:
                save_diagnostic_pdf_page(pdf, figure)
            finally:
                plt.close(figure)
    if stage.startswith("raw"):
        for factory in (create_cross_if_reference_time_figures,
                        create_cross_if_candidate_channel_figures):
            for figure in factory(comparison, entries_by_line, stage=stage, plt=plt):
                try:
                    save_diagnostic_pdf_page(pdf, figure)
                finally:
                    plt.close(figure)


def group_raw_diagnostic_plots(
    entries_by_line: Mapping[str, Sequence[tuple[ConversionProduct, IfDiagnosticSeries]]],
) -> dict[str, list[tuple[ConversionProduct, IfDiagnosticSeries]]]:
    """Share identical lower-sideband raw plots without changing QC identities.

    Ignore line-dependent velocity metadata: these full-band plots use channel
    and frequency. Keep separate groups if the actual plotted values differ.
    """
    groups = {line: list(entries) for line, entries in entries_by_line.items()}
    if not all(groups.get(line) for line in RAW_SHARED_LOWER_LINES):
        return groups
    np, _, _, _ = _import_analysis_dependencies()
    by_line = {
        line: {product.stream_name: (product, diagnostic) for product, diagnostic in groups[line]}
        for line in RAW_SHARED_LOWER_LINES
    }
    first, second = (by_line[line] for line in RAW_SHARED_LOWER_LINES)

    def same_plot(left: IfDiagnosticSeries, right: IfDiagnosticSeries) -> bool:
        if (left.spectral_axis_unit != right.spectral_axis_unit
                or left.intensity_unit != right.intensity_unit
                or left.row_count != right.row_count
                or left.flagged_row_count != right.flagged_row_count
                or set(left.weighted_mean_spectra) != set(right.weighted_mean_spectra)
                or not np.array_equal(left.modes, right.modes)):
            return False
        for field in ("channel", "spectral_axis", "elapsed_seconds", "raw_total_counts"):
            left_values, right_values = getattr(left, field), getattr(right, field)
            if left_values is None or right_values is None:
                if left_values is not right_values:
                    return False
            elif not np.array_equal(left_values, right_values, equal_nan=True):
                return False
        return all(np.array_equal(spectrum, right.weighted_mean_spectra[mode], equal_nan=True)
                   for mode, spectrum in left.weighted_mean_spectra.items())

    for stream in first.keys() & second.keys():
        if not same_plot(first[stream][1], second[stream][1]):
            print(f"Raw 13CO/C18O plot inputs differ for {stream}; saving separate line plots.",
                  flush=True)
            return groups
    streams = dict.fromkeys((*first, *second))
    stream_order = {stream: index for index, stream in enumerate(LOWER_IF_NAMES)}
    shared = []
    for stream in sorted(streams, key=lambda stream: stream_order.get(stream, len(stream_order))):
        product, diagnostic = first[stream] if stream in first else second[stream]
        shared.append((replace(product, line_name=RAW_SHARED_LOWER_LINE_NAME), diagnostic))
    result = {}
    for line, entries in groups.items():
        if line in RAW_SHARED_LOWER_LINES:
            result.setdefault(RAW_SHARED_LOWER_LINE_NAME, shared)
        else:
            result[line] = entries
    return result


def save_if_diagnostic_plots(
    products: Sequence[ConversionProduct],
    output_directory: Path,
    observation_name: str,
    *,
    stage: str = "processed",
    precomputed_diagnostics: Mapping[tuple[str, str], IfDiagnosticSeries] | None = None,
    main_plots_only: bool = False,
    reuse_main_plots: bool = False,
) -> tuple[Path, list[Path], Path]:
    """Save per-IF PNGs, plot PDFs, a review companion, and QC JSON.

    Return the median PDF for raw stages; its mean companion has a fixed name
    from total_power_statistic_pdf_path. Both stages move tables to the
    separate PDF named by reference_time_auxiliary_path. Precomputed raw
    statistics bypass the SDFITS reader. main_plots_only runs before conversion;
    reuse_main_plots completes QC and auxiliary review without redrawing them.
    """
    try:
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError as error:
        raise RuntimeError("SDFITSの作図にmatplotlibが必要です。") from error

    if not products:
        raise RuntimeError("診断図を作れるSDFITSがありません。")
    output_directory.mkdir(parents=True, exist_ok=True)
    normalized_stage = re.sub(r"[^A-Za-z0-9_-]+", "-", stage).strip("-")
    if not normalized_stage:
        raise ValueError("診断図のstage名が空です。")
    pdf_path = output_directory / (
        f"{observation_name}-{normalized_stage}-if-diagnostics.pdf"
    )
    is_raw_stage = normalized_stage.startswith("raw")
    if is_raw_stage:
        pdf_path = total_power_statistic_pdf_path(pdf_path, "median")
    png_paths: list[Path] = []
    entries_by_line: dict[
        str,
        list[tuple[ConversionProduct, IfDiagnosticSeries]],
    ] = {}

    if (main_plots_only or reuse_main_plots) and precomputed_diagnostics is None:
        raise ValueError("事前描画・再利用にはRAW集計値が必要です。")
    for product in products:
        if precomputed_diagnostics is not None:
            key = (product.line_name, product.stream_name)
            if key not in precomputed_diagnostics:
                raise RuntimeError(f"事前RAW診断の集計値がありません: {key}")
            entries_by_line.setdefault(product.line_name, []).append(
                (product, precomputed_diagnostics[key])
            )
            continue
        print(
            f"Plotting {stage} {product.stream_name} "
            f"[{product.line_name}] ...",
            flush=True,
        )
        scantable = read_diagnostic_scantable(product.path)
        diagnostic = calculate_if_diagnostics(
            scantable,
            raw_detector_values=normalized_stage.startswith("raw"),
        )
        if is_raw_stage:
            try:
                raw_velocity_axis = raw_diagnostic_lsrk_axis_kms(scantable)
            except RuntimeError as error:
                raw_velocity_axis = None
                print(
                    "Warning: raw診断のLSRK速度軸を作れないため、"
                    "静止周波数基準の未補正radio velocityを表示します: "
                    f"{product.line_name}/{product.stream_name}: {error}",
                    file=sys.stderr,
                    flush=True,
                )
            diagnostic = replace(
                diagnostic,
                velocity_axis_kms=raw_velocity_axis,
                velocity_axis_label=(
                    None
                    if raw_velocity_axis is None
                    else "LSRK velocity [km/s]"
                ),
            )
        entries_by_line.setdefault(product.line_name, []).append(
            (product, diagnostic)
        )

    plot_groups = group_raw_diagnostic_plots(entries_by_line) if is_raw_stage else entries_by_line
    for entries in plot_groups.values():
        for product, diagnostic in entries:
            config = LINE_REDUCTION_CONFIG_BY_NAME.get(product.line_name)
            line_label = (
                RAW_SHARED_LOWER_OUTPUT_LABEL if product.line_name == RAW_SHARED_LOWER_LINE_NAME
                else config.output_label if config is not None
                else product.line_name.replace("(", "_").replace(")", "").replace("/", "-")
            )
            panels = (
                (("spectrum", "bandpass", "median"),) + tuple(
                    (panel, f"{panel}-10s-{statistic}", statistic)
                    for statistic in RAW_TOTAL_POWER_STATISTICS_LABELS
                    for panel in RAW_TOTAL_POWER_TITLES
                )
                if is_raw_stage
                else (("combined", "diagnostics", "median"),)
            )
            for panel, suffix, statistic in panels:
                png_path = output_directory / (
                    f"{observation_name}-{normalized_stage}-{line_label}-"
                    f"{product.stream_name}-{suffix}.png"
                )
                if reuse_main_plots:
                    if not png_path.is_file():
                        raise FileNotFoundError(f"事前RAW診断PNGがありません: {png_path}")
                else:
                    figure = create_if_diagnostic_figure(
                        product, diagnostic, normalize_total_power=is_raw_stage,
                        stage=normalized_stage, panel=panel, total_power_statistic=statistic,
                    )
                    try:
                        figure.savefig(png_path, dpi=160)
                    finally:
                        plt.close(figure)
                png_paths.append(png_path)
                print(f"{'Reusing' if reuse_main_plots else 'Saved'}: {png_path}")

    statistics = tuple(RAW_TOTAL_POWER_STATISTICS_LABELS) if is_raw_stage else ("median",)
    for statistic in statistics:
        statistic_pdf = (total_power_statistic_pdf_path(pdf_path, statistic)
                         if is_raw_stage else pdf_path)
        if reuse_main_plots:
            if not statistic_pdf.is_file():
                raise FileNotFoundError(f"事前RAW診断PDFがありません: {statistic_pdf}")
            continue
        with PdfPages(statistic_pdf) as pdf:
            for entries in plot_groups.values():
                panels = (
                    ("spectrum", "total-power", "total-power-count-deviation")
                    if is_raw_stage
                    else ("combined",)
                )
                for panel in panels:
                    for summary in create_line_diagnostic_summary_pages(
                        entries,
                        stage=stage,
                        panel=panel,
                        total_power_statistic=statistic,
                    ):
                        try:
                            save_diagnostic_pdf_page(pdf, summary)
                        finally:
                            plt.close(summary)
        print(f"Saved: {statistic_pdf}")

    if main_plots_only:
        return pdf_path, png_paths, output_directory / (
            f"{observation_name}-{normalized_stage}-diagnostic-qc.json"
        )

    cross_if_comparison = build_cross_if_diagnostic_comparison(
        entries_by_line,
        stage=normalized_stage,
    )
    auxiliary_path = reference_time_auxiliary_path(pdf_path)
    with PdfPages(auxiliary_path) as auxiliary_pdf:
        write_diagnostic_review_pages(
            auxiliary_pdf, cross_if_comparison, entries_by_line,
            stage=normalized_stage, plt=plt,
        )
    print(f"Saved auxiliary diagnostic: {auxiliary_path}")
    qc_json_path = write_diagnostic_qc_json(
        entries_by_line=entries_by_line,
        output_directory=output_directory,
        observation_name=observation_name,
        normalized_stage=normalized_stage,
        cross_if_comparison=cross_if_comparison,
        raw_plot_groups=plot_groups if is_raw_stage else None,
    )

    return pdf_path, png_paths, qc_json_path


def raw_diagnostic_lsrk_axis_kms(scantable: Any) -> Any:
    """Build a representative raw-channel LSRK axis without calibrating DATA."""
    np, _, _, _ = _import_analysis_dependencies()
    calibrate, regrid_vlsrk, _, _, _ = _import_reduction_dependencies()
    prepared = ensure_vframe_for_velocity_preflight(
        scantable,
        calibrate_module=calibrate,
        vcorr_chunk_sec=10.0,
    )
    flagged = _flagged_rows(prepared.table)
    usable = ~flagged
    if "OBSMODE" in prepared.table.columns:
        on_rows = usable & (observation_modes(prepared.table) == "ON")
        if bool(np.any(on_rows)):
            usable = on_rows
    indices = np.flatnonzero(usable)
    if indices.size == 0:
        raise RuntimeError(
            "rawバンキャラのLSRK速度軸に使える非FLAGROW行がありません。"
        )
    row_index = int(indices[0])
    metadata = row_spectral_wcs(prepared, row_index=row_index)
    spectra = rectangular_spectral_data(prepared.data)
    specsys = str(
        metadata.get("SPECSYS", metadata.get("SSYSOBS", ""))
    ).strip().upper()
    v_corr_kms = 0.0
    if "TOPO" in specsys:
        row = prepared.table.iloc[row_index]
        for key, scale in (
            ("VFRAME", 1.0e-3),
            ("VELOSYS", 1.0e-3),
            ("V_CORR_KMS", 1.0),
        ):
            if key not in prepared.table.columns:
                continue
            try:
                candidate = float(row[key]) * scale
            except (TypeError, ValueError):
                continue
            if math.isfinite(candidate):
                v_corr_kms = candidate
                break
        else:
            raise RuntimeError(
                "TOPOCENT raw SDFITSに有効な行VFRAMEがありません。"
            )
    return np.asarray(
        regrid_vlsrk.vlsrk_axis_for_spectrum(
            metadata,
            v_corr_kms=v_corr_kms,
            nchan=spectra.shape[1],
        ),
        dtype=float,
    )


def requested_axis_channel_range(
    axis_values: Any,
    requested_range: tuple[float, float],
) -> tuple[float, float] | None:
    """Return plot limits covering requested physical-axis values."""
    np, _, _, _ = _import_analysis_dependencies()
    values = np.asarray(axis_values, dtype=float).reshape(-1)
    lower, upper = requested_range
    selected = np.isfinite(values) & (values >= lower) & (values <= upper)
    indices = np.flatnonzero(selected)
    if indices.size == 0:
        return None
    return (
        max(0.0, float(indices[0]) - 0.5),
        min(float(values.size - 1), float(indices[-1]) + 0.5),
    )


def save_raw_diagnostic_range_plots(
    products: Sequence[ConversionProduct],
    output_directory: Path,
    observation_name: str,
    *,
    velocity_range_kms: tuple[float, float] | None = None,
    frequency_range_ghz: tuple[float, float] | None = None,
) -> tuple[Path, list[Path]]:
    """Save a separate requested-range raw bandpass PDF and per-IF PNGs."""
    try:
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError as error:
        raise RuntimeError("SDFITSの作図にmatplotlibが必要です。") from error
    if (velocity_range_kms is None) == (frequency_range_ghz is None):
        raise ValueError(
            "rawバンキャラの追加図には速度または周波数範囲の"
            "どちらか一方が必要です。"
        )
    if not products:
        raise RuntimeError("rawバンキャラの追加図を作れるSDFITSがありません。")

    if velocity_range_kms is not None:
        requested_range = velocity_range_kms
        range_kind = "velocity-range"
        display_range_label = (
            f"requested LSRK {requested_range[0]:g}.."
            f"{requested_range[1]:g} km/s"
        )
    else:
        requested_range = frequency_range_ghz
        range_kind = "frequency-range"
        display_range_label = (
            f"requested frequency {requested_range[0]:g}.."
            f"{requested_range[1]:g} GHz"
        )

    output_directory.mkdir(parents=True, exist_ok=True)
    stage = f"raw-precalibration-{range_kind}"
    pdf_path = output_directory / (
        f"{observation_name}-{stage}-if-diagnostics.pdf"
    )
    png_paths: list[Path] = []
    entries_by_line: dict[
        str,
        list[tuple[ConversionProduct, IfDiagnosticSeries]],
    ] = {}
    channel_ranges_by_line: dict[str, dict[str, tuple[float, float]]] = {}

    for product in products:
        scantable = read_diagnostic_scantable(product.path)
        diagnostic = calculate_if_diagnostics(
            scantable,
            raw_detector_values=True,
        )
        try:
            velocity_axis_kms = raw_diagnostic_lsrk_axis_kms(scantable)
        except RuntimeError:
            if velocity_range_kms is not None:
                raise
            velocity_axis_kms = None
        diagnostic = replace(
            diagnostic,
            velocity_axis_kms=velocity_axis_kms,
            velocity_axis_label=(
                None
                if velocity_axis_kms is None
                else "LSRK velocity [km/s]"
            ),
        )
        if velocity_range_kms is not None:
            physical_axis = velocity_axis_kms
        else:
            if diagnostic.spectral_axis_unit.strip().lower() != "ghz":
                raise RuntimeError(
                    f"{product.line_name}/{product.stream_name} のraw軸が"
                    "周波数[GHz]ではないため周波数範囲図を作れません。"
                )
            physical_axis = diagnostic.spectral_axis
        channel_range = requested_axis_channel_range(
            physical_axis,
            requested_range,
        )
        if channel_range is None:
            print(
                f"Skipping requested raw diagnostic range for "
                f"{product.line_name}/{product.stream_name}: "
                f"{display_range_label} is outside its band.",
                flush=True,
            )
            continue

        figure = create_if_diagnostic_figure(
            product,
            diagnostic,
            normalize_total_power=True,
            stage=stage,
            spectrum_channel_range=channel_range,
            display_range_label=display_range_label,
            panel="spectrum",
        )
        config = LINE_REDUCTION_CONFIG_BY_NAME.get(product.line_name)
        line_label = (
            config.output_label
            if config is not None
            else product.line_name.replace("(", "_").replace(")", "").replace("/", "-")
        )
        png_path = output_directory / (
            f"{observation_name}-{stage}-{line_label}-"
            f"{product.stream_name}-bandpass.png"
        )
        figure.savefig(png_path, dpi=160)
        plt.close(figure)
        png_paths.append(png_path)
        entries_by_line.setdefault(product.line_name, []).append(
            (product, diagnostic)
        )
        channel_ranges_by_line.setdefault(product.line_name, {})[
            product.stream_name
        ] = channel_range
        print(f"Saved: {png_path}")

    if not entries_by_line:
        raise RuntimeError(
            f"指定したrawバンキャラ範囲が選択IFの帯域外です: "
            f"{display_range_label}"
        )
    with PdfPages(pdf_path) as pdf:
        for line_name, entries in entries_by_line.items():
            for summary in create_line_diagnostic_summary_pages(
                entries,
                stage=stage,
                spectrum_channel_ranges=channel_ranges_by_line[line_name],
                display_range_label=display_range_label,
                panel="spectrum",
            ):
                try:
                    save_diagnostic_pdf_page(pdf, summary)
                finally:
                    plt.close(summary)
    print(f"Saved: {pdf_path}")
    return pdf_path, png_paths


def diagnostic_products_from_reduced_lines(
    line_products: Sequence[ReducedLineProduct],
) -> list[ConversionProduct]:
    """個別IFと合成IFの処理済みSDFITSを診断図の順序に並べる。"""
    products: list[ConversionProduct] = []
    for line_product in line_products:
        products.extend(
            ConversionProduct(
                line_name=item.line_name,
                stream_name=item.stream_name,
                path=item.path,
            )
            for item in line_product.individual_ifs
        )
        if line_product.combined_path is not None:
            products.append(
                ConversionProduct(
                    line_name=line_product.config.line_name,
                    stream_name="COMBINED",
                    path=line_product.combined_path,
                )
            )
    return products


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "実行ディレクトリのdata_test/fits_dataにある変換済みNANTEN2 "
            "SDFITSを読み、Ta*校正、IF合成、診断図、OTFキューブと"
            "積分強度図まで作成します。raw→SDFITS変換は実行しません。"
        )
    )
    parser.add_argument(
        "data_dir",
        type=Path,
        help="rawデータが格納されているディレクトリ",
    )
    parser.add_argument(
        "--coordinate-qc-only",
        action="store_true",
        help=(
            "観測指示書の中心とSDFITSのRA/Decを検査して終了します。"
            "校正、グリッド、図作成は実行しません。"
        ),
    )
    parser.add_argument(
        "--stream",
        dest="stream_names",
        action="append",
        default=None,
        help=(
            "解析するIF名（例: --stream 1LU）。複数回指定可能。"
            "lower-sideband IFは同じIF名の13CO/C18Oを両方選びます。"
            "省略時は利用可能な全SDFITSを解析します。"
        ),
    )
    parser.add_argument(
        "--input-sdfits",
        dest="input_sdfits_paths",
        action="append",
        type=Path,
        default=None,
        help=(
            "解析対象とする変換済みSDFITSの正確なパス。複数回指定可能。"
            "指定時はdata_test/fits_dataの他ファイルを無視します。"
        ),
    )
    parser.add_argument(
        "--provenance-artifact",
        dest="provenance_artifact_paths",
        action="append",
        type=Path,
        default=None,
        help=(
            "完成版reports/provenanceへ原本を保存する小さな入力来歴"
            "ファイル。複数回指定可能。統合入口が変換manifestとconfigを"
            "渡します。"
        ),
    )
    parser.add_argument(
        "--velocity-range",
        nargs=2,
        type=float,
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help=(
            "解析するLSRK速度範囲[km/s]。省略時はSDFITSの共通帯域から"
            "天体輝線を自動検出します。"
        ),
    )
    raw_diagnostic_range_group = parser.add_mutually_exclusive_group()
    raw_diagnostic_range_group.add_argument(
        "--raw-diagnostic-velocity-range",
        nargs=2,
        type=float,
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help=(
            "raw-precalibrationバンキャラの全チャンネル図に加えて、"
            "指定LSRK速度範囲[km/s]の拡大PNG/PDFを別ファイルで作ります。"
            "解析速度範囲や自動emission検出には影響しません。"
        ),
    )
    raw_diagnostic_range_group.add_argument(
        "--raw-diagnostic-frequency-range",
        nargs=2,
        type=float,
        metavar=("MIN_GHZ", "MAX_GHZ"),
        default=None,
        help=(
            "raw-precalibrationバンキャラの全チャンネル図に加えて、"
            "指定周波数範囲[GHz]の拡大PNG/PDFを別ファイルで作ります。"
            "解析速度範囲や自動emission検出には影響しません。"
        ),
    )
    parser.add_argument(
        "--line-free-range",
        dest="linefree_ranges",
        nargs=2,
        type=float,
        action="append",
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help=(
            "ベースラインに使うline-free速度範囲[km/s]。"
            "複数回指定可能。省略時は自動検出します。"
        ),
    )
    parser.add_argument(
        "--spur-mode",
        choices=("off", "flag", "repair"),
        default="flag",
        help=(
            "スプリア処理方針。off=自動除外と補間を行わない、"
            "flag=異常行をフラグし検出チャンネルは保存するが補間しない"
            "、repair=flagに加え既知1LU狭帯域ディップを補間する"
            "（既定: flag）。"
        ),
    )
    parser.add_argument(
        "--beam-scale-config",
        type=Path,
        default=None,
        help=(
            "beam 2を基準とするL/R・beam 2--5の相対応答比JSON。"
            "省略時は2026年3月Orion KL由来の内蔵値を使います。"
        ),
    )
    parser.add_argument(
        "--final-fits-dir",
        "--final-output-dir",
        dest="final_fits_dir",
        type=Path,
        default=None,
        help=(
            "解析成功後に完成版SDFITS・診断・マップを公開する"
            "ディレクトリ。"
            "相対パスは実行ディレクトリ基準です。省略時は"
            "data_test/final_sdfits/<観測ディレクトリ名>を使います。"
        ),
    )
    parser.add_argument(
        "--overwrite-final-fits",
        action="store_true",
        help=(
            "完成版ディレクトリが既に存在する場合、解析成功後に"
            "既存版をpreviousディレクトリへ退避して新しい版を公開します。"
        ),
    )
    return parser.parse_args(argv)


def _is_sdfits_data_table_header(header: Any) -> bool:
    """Return whether a FITS header describes a DATA-bearing binary table."""
    if str(header.get("XTENSION", "")).strip().upper() != "BINTABLE":
        return False
    try:
        field_count = int(header.get("TFIELDS", 0))
    except (TypeError, ValueError):
        return False
    return any(
        str(header.get(f"TTYPE{index}", "")).strip().upper() == "DATA"
        for index in range(1, field_count + 1)
    )


def _sdfits_rest_frequency_hz(
    *,
    primary_header: Any,
    table_hdu: Any,
    path: Path,
) -> float:
    """Read one finite positive RESTFREQ/RESTFRQ value from an SDFITS."""
    import math

    for header in (table_hdu.header, primary_header):
        for key in ("RESTFREQ", "RESTFRQ"):
            try:
                value = float(header.get(key))
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0.0:
                return value

    names = {
        str(name).strip().upper(): str(name)
        for name in (getattr(table_hdu.columns, "names", None) or ())
    }
    for key in ("RESTFREQ", "RESTFRQ"):
        actual_name = names.get(key)
        if actual_name is None or table_hdu.data is None:
            continue
        try:
            values = table_hdu.data[actual_name]
        except (KeyError, TypeError, ValueError):
            continue
        for raw_value in values:
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0.0:
                return value

    raise RuntimeError(
        "SDFITSの静止周波数RESTFREQ/RESTFRQを確認できません: "
        f"{path}"
    )


def _validate_sdfits_line_identity(
    *,
    primary_header: Any,
    table_hdu: Any,
    path: Path,
    expected_line_name: str,
) -> float:
    """Reject a declared line whose expected and recorded rest frequencies differ."""
    if expected_line_name not in LINE_RESTFREQ_HZ:
        raise ValueError(f"静止周波数が未定義の輝線です: {expected_line_name!r}")
    actual_hz = _sdfits_rest_frequency_hz(
        primary_header=primary_header,
        table_hdu=table_hdu,
        path=path,
    )
    expected_hz = float(LINE_RESTFREQ_HZ[expected_line_name])
    difference_hz = abs(actual_hz - expected_hz)
    if difference_hz > SDFITS_RESTFREQ_TOLERANCE_HZ:
        raise RuntimeError(
            "SDFITSの静止周波数が指定輝線と一致しません: "
            f"{path}: line={expected_line_name}, "
            f"expected={expected_hz / 1.0e9:.9g} GHz, "
            f"actual={actual_hz / 1.0e9:.9g} GHz, "
            f"difference={difference_hz / 1.0e6:.6g} MHz, "
            f"tolerance={SDFITS_RESTFREQ_TOLERANCE_HZ / 1.0e6:g} MHz"
        )
    return actual_hz


def _sdfits_single_column_value(
    *,
    table_hdu: Any,
    column_name: str,
    path: Path,
    value_kind: str,
) -> int | str:
    """Return one uniform identity value from a required SDFITS column."""
    names = {
        str(name).strip().upper(): str(name)
        for name in (getattr(table_hdu.columns, "names", None) or ())
    }
    actual_name = names.get(column_name)
    if actual_name is None or table_hdu.data is None:
        raise RuntimeError(
            f"SDFITSのstream識別列{column_name}がありません: {path}"
        )
    values: set[int | str] = set()
    for raw_value in table_hdu.data[actual_name]:
        if value_kind == "int":
            try:
                value = int(raw_value)
            except (TypeError, ValueError, OverflowError) as error:
                raise RuntimeError(
                    f"SDFITSの{column_name}を整数として解釈できません: "
                    f"{path}: {raw_value!r}"
                ) from error
        else:
            value = (
                raw_value.decode(errors="replace")
                if isinstance(raw_value, (bytes, bytearray))
                else str(raw_value)
            ).strip().upper()
            if not value:
                raise RuntimeError(
                    f"SDFITSの{column_name}が空です: {path}"
                )
        values.add(value)
        if len(values) > 1:
            raise RuntimeError(
                "1つのSDFITSに複数のstream識別値が混在しています: "
                f"{path}: {column_name}={sorted(values, key=str)}"
            )
    if not values:
        raise RuntimeError(f"SDFITSの{column_name}が空です: {path}")
    return next(iter(values))


def _validate_sdfits_stream_identity(
    *,
    table_hdu: Any,
    path: Path,
    expected_stream_name: str,
) -> dict[str, int | str]:
    """Validate modern NANTEN2 stream metadata or identify legacy 0/0/0/XX."""
    topology = stream_topology(expected_stream_name)
    if topology is None:
        raise ValueError(
            f"stream識別metadataと照合できないIF名です: {expected_stream_name!r}"
        )
    actual = {
        "FDNUM": _sdfits_single_column_value(
            table_hdu=table_hdu,
            column_name="FDNUM",
            path=path,
            value_kind="int",
        ),
        "IFNUM": _sdfits_single_column_value(
            table_hdu=table_hdu,
            column_name="IFNUM",
            path=path,
            value_kind="int",
        ),
        "PLNUM": _sdfits_single_column_value(
            table_hdu=table_hdu,
            column_name="PLNUM",
            path=path,
            value_kind="int",
        ),
        "POLARIZA": _sdfits_single_column_value(
            table_hdu=table_hdu,
            column_name="POLARIZA",
            path=path,
            value_kind="text",
        ),
    }
    if actual == {
        "FDNUM": 0,
        "IFNUM": 0,
        "PLNUM": 0,
        "POLARIZA": "XX",
    }:
        status = "legacy_unverified_zero_metadata"
        return {
            "stream_identity_status": status,
            "fdnum": int(actual["FDNUM"]),
            "ifnum": int(actual["IFNUM"]),
            "plnum": int(actual["PLNUM"]),
            "polariza": str(actual["POLARIZA"]),
        }

    polarization = str(topology["polarization"])
    sideband = str(topology["sideband"])
    expected = {
        "FDNUM": int(topology["beam_id"]),
        "IFNUM": 0 if sideband == "U" else 1,
        "PLNUM": 1 if polarization == "L" else 0,
        "POLARIZA": "LL" if polarization == "L" else "RR",
    }
    mismatches = [
        f"{key}: expected={expected[key]!r}, actual={actual[key]!r}"
        for key in expected
        if actual[key] != expected[key]
    ]
    if mismatches:
        raise RuntimeError(
            "SDFITSのstream識別metadataが指定IFと一致しません: "
            f"{path}: stream={expected_stream_name}; "
            + "; ".join(mismatches)
        )
    return {
        "stream_identity_status": "verified",
        "fdnum": int(actual["FDNUM"]),
        "ifnum": int(actual["IFNUM"]),
        "plnum": int(actual["PLNUM"]),
        "polariza": str(actual["POLARIZA"]),
    }


def sdfits_input_identity(
    path: Path,
    *,
    expected_line_name: str | None = None,
    expected_stream_name: str | None = None,
) -> dict[str, object]:
    """Inspect and validate the physical identity of one SDFITS input."""
    try:
        from astropy.io import fits
    except ImportError as error:
        raise RuntimeError(
            "既存SDFITSの検査にAstropyが必要です。"
        ) from error

    try:
        with fits.open(
            path,
            mode="readonly",
            memmap=True,
            lazy_load_hdus=True,
        ) as hdul:
            binary_table_found = False
            for hdu in hdul:
                if str(hdu.header.get("XTENSION", "")).strip().upper() != "BINTABLE":
                    continue
                binary_table_found = True
                if not _is_sdfits_data_table_header(hdu.header):
                    continue
                try:
                    row_count = int(hdu.header.get("NAXIS2", 0))
                except (TypeError, ValueError) as error:
                    raise RuntimeError(
                        f"SDFITSの行数を解釈できません: {path}"
                    ) from error
                names = {
                    str(name).strip().upper(): str(name)
                    for name in (getattr(hdu.columns, "names", None) or ())
                }
                data_column_name = names.get("DATA")
                if data_column_name is None or hdu.data is None:
                    raise RuntimeError(
                        f"SDFITSのDATA列を読めません: {path}"
                    )
                spectral_data = hdu.data[data_column_name]
                if getattr(spectral_data, "ndim", 0) != 2:
                    raise RuntimeError(
                        "SDFITSのDATA列が固定channel数の2次元配列では"
                        f"ありません: {path}; "
                        f"shape={getattr(spectral_data, 'shape', None)!r}"
                    )
                if int(spectral_data.shape[0]) != row_count:
                    raise RuntimeError(
                        "SDFITSのDATA行数とNAXIS2が一致しません: "
                        f"{path}; DATA={spectral_data.shape[0]}, "
                        f"NAXIS2={row_count}"
                    )
                channel_count = int(spectral_data.shape[1])
                if channel_count <= 0:
                    raise RuntimeError(
                        f"SDFITSのDATA channel数が0です: {path}"
                    )
                rest_frequency_hz = None
                if expected_line_name is not None:
                    rest_frequency_hz = _validate_sdfits_line_identity(
                        primary_header=hdul[0].header,
                        table_hdu=hdu,
                        path=path,
                        expected_line_name=expected_line_name,
                    )
                stream_identity: dict[str, int | str] = {}
                if expected_stream_name is not None:
                    stream_identity = _validate_sdfits_stream_identity(
                        table_hdu=hdu,
                        path=path,
                        expected_stream_name=expected_stream_name,
                    )
                return {
                    "row_count": row_count,
                    "channel_count": channel_count,
                    "rest_frequency_hz": rest_frequency_hz,
                    **stream_identity,
                }
    except OSError as error:
        raise RuntimeError(f"SDFITSを開けません: {path}") from error
    if binary_table_found:
        raise RuntimeError(
            "SDFITSのDATA列を持つbinary tableがありません: "
            f"{path} (画像キューブまたは解析成果物の可能性があります)"
        )
    raise RuntimeError(f"SDFITSにbinary tableがありません: {path}")


def sdfits_table_row_count(
    path: Path,
    *,
    expected_line_name: str | None = None,
    expected_stream_name: str | None = None,
) -> int:
    """Return the DATA table row count after optional line/stream identity QC."""
    identity = sdfits_input_identity(
        path,
        expected_line_name=expected_line_name,
        expected_stream_name=expected_stream_name,
    )
    return int(identity["row_count"])


def _finite_header_float(
    headers: Sequence[Any],
    keys: Sequence[str],
) -> float | None:
    """Return the first finite numeric FITS-header value for the given keys."""
    import math

    for header in headers:
        for key in keys:
            value = header.get(key)
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                return number
    return None


def _fits_text(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode(errors="replace").strip()
    return str(value).strip()


def _history_from_hdul(hdul: object) -> dict[str, str]:
    """Read the converter's dedicated KEY/VALUE HISTORY table."""
    history_hdu = next(
        (
            hdu
            for hdu in hdul  # type: ignore[union-attr]
            if str(getattr(hdu, "name", "")).strip().upper() == "HISTORY"
        ),
        None,
    )
    if history_hdu is None or history_hdu.data is None:
        return {}
    names = set(history_hdu.data.dtype.names or ())
    if not {"KEY", "VALUE"}.issubset(names):
        return {}
    return {
        _fits_text(key): _fits_text(value)
        for key, value in zip(
            history_hdu.data["KEY"],
            history_hdu.data["VALUE"],
        )
        if _fits_text(key)
    }


def _site_sources_from_history(
    history: dict[str, str],
) -> tuple[str, str, str] | None:
    value = history.get("site_source", "")
    match = re.search(
        r"lat=([A-Za-z0-9_-]+)\s*;\s*"
        r"lon=([A-Za-z0-9_-]+)\s*;\s*"
        r"elev=([A-Za-z0-9_-]+)",
        value,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    lat_source, lon_source, elev_source = match.groups()
    return (
        lat_source.lower(),
        lon_source.lower(),
        elev_source.lower(),
    )


def validate_sdfits_pointing(
    products: Sequence[ConversionProduct],
    observation_center: ObservationCenter,
) -> None:
    """Reject SDFITS whose ON-source coordinates are implausible.

    The site headers are reported for provenance only.  They are not compared
    with hard-coded coordinates because the converter must obtain the site
    from the raw data/config.  This check intentionally runs before
    calibration: a wrong coordinate frame can otherwise create a very large
    OTF grid whose moment map merely traces the accepted scan path.
    """
    try:
        import numpy as np
        from astropy.coordinates import SkyCoord
        from astropy.io import fits
        import astropy.units as u
    except ImportError as error:
        raise RuntimeError(
            "SDFITS座標検査にAstropyとNumPyが必要です。"
        ) from error

    reference = observation_center.coordinate.icrs
    for product in products:
        try:
            with fits.open(
                product.path,
                mode="readonly",
                memmap=True,
                lazy_load_hdus=True,
            ) as hdul:
                table_hdu = next(
                    (
                        hdu
                        for hdu in hdul
                        if _is_sdfits_data_table_header(hdu.header)
                    ),
                    None,
                )
                if table_hdu is None or table_hdu.data is None:
                    raise RuntimeError(
                        "SDFITSのDATA列を持つbinary tableがありません: "
                        f"{product.path}"
                    )
                names = set(table_hdu.data.dtype.names or ())
                missing = {"RA", "DEC"} - names
                if missing:
                    raise RuntimeError(
                        f"SDFITSの座標列がありません: {product.path}: "
                        + ", ".join(sorted(missing))
                    )

                headers = (hdul[0].header, table_hdu.header)
                site_lat = _finite_header_float(
                    headers,
                    ("SITELAT", "SITE_LAT"),
                )
                site_lon = _finite_header_float(
                    headers,
                    ("SITELON", "SITELONG", "SITE_LON"),
                )
                site_elev = _finite_header_float(
                    headers,
                    ("SITEELEV", "SITE_ELEV"),
                )
                history = _history_from_hdul(hdul)

                ra = np.asarray(table_hdu.data["RA"], dtype=float)
                dec = np.asarray(table_hdu.data["DEC"], dtype=float)
                use = np.isfinite(ra) & np.isfinite(dec)
                if "OBSMODE" in names:
                    raw_modes = np.asarray(table_hdu.data["OBSMODE"])
                    modes = np.asarray(
                        [
                            (
                                value.decode(errors="replace")
                                if isinstance(value, (bytes, bytearray))
                                else str(value)
                            )
                            .strip()
                            .upper()
                            for value in raw_modes
                        ],
                        dtype=object,
                    )
                    use &= modes == "ON"
                if "FLAGROW" in names:
                    use &= ~np.asarray(
                        table_hdu.data["FLAGROW"],
                        dtype=bool,
                    )
                valid_indices = np.flatnonzero(use)
                if valid_indices.size == 0:
                    raise RuntimeError(
                        f"SDFITSに有限なONのRA/DECがありません: {product.path}"
                    )
                # The median and extrema do not require every row for very
                # large observations.  A uniform row-order sample is enough
                # to catch a many-degree coordinate-frame/site mismatch.
                if valid_indices.size > 20_000:
                    sample_at = np.linspace(
                        0,
                        valid_indices.size - 1,
                        20_000,
                        dtype=int,
                    )
                    valid_indices = valid_indices[sample_at]
                positions = SkyCoord(
                    ra=ra[valid_indices] * u.deg,
                    dec=dec[valid_indices] * u.deg,
                    frame="icrs",
                )
                separation_deg = positions.separation(reference).to_value(
                    u.deg
                )
                median_separation = float(np.nanmedian(separation_deg))
                max_separation = float(np.nanmax(separation_deg))
                median_ra = float(np.nanmedian(ra[valid_indices]))
                median_dec = float(np.nanmedian(dec[valid_indices]))
                horizontal_match_summary = None
                if {"AZIMUTH", "ELEVATIO"}.issubset(names):
                    azimuth = np.asarray(
                        table_hdu.data["AZIMUTH"],
                        dtype=float,
                    )[valid_indices]
                    elevation = np.asarray(
                        table_hdu.data["ELEVATIO"],
                        dtype=float,
                    )[valid_indices]
                    horizontal_use = (
                        np.isfinite(azimuth)
                        & np.isfinite(elevation)
                    )
                    if np.count_nonzero(horizontal_use) >= 10:
                        ra_az_difference = np.abs(
                            (
                                (
                                    ra[valid_indices][horizontal_use]
                                    - azimuth[horizontal_use]
                                    + 180.0
                                )
                                % 360.0
                            )
                            - 180.0
                        )
                        dec_el_difference = np.abs(
                            dec[valid_indices][horizontal_use]
                            - elevation[horizontal_use]
                        )
                        horizontal_match_summary = (
                            float(np.median(ra_az_difference)),
                            float(np.percentile(ra_az_difference, 95.0)),
                            float(np.median(dec_el_difference)),
                            float(np.percentile(dec_el_difference, 95.0)),
                        )
        except OSError as error:
            raise RuntimeError(
                f"SDFITSの座標を検査できません: {product.path}"
            ) from error

        site_text = (
            f"lat={site_lat}, lon={site_lon}, elev={site_elev}"
        )
        print(
            f"Pointing QC [{product.line_name}/{product.stream_name}]: "
            f"site=({site_text}), "
            f"ON median RA/Dec=({median_ra:.6f}, {median_dec:.6f}) deg, "
            f"center separation median/max="
            f"{median_separation:.3f}/{max_separation:.3f} deg",
            flush=True,
        )
        provenance_keys = (
            "config_source_kind",
            "config_source_path",
            "site_source",
            "site_config_path",
            "radec_method",
            "radec_azel_source",
            "azel_correction_apply",
        )
        provenance = [
            f"{key}={history[key]}"
            for key in provenance_keys
            if key in history and history[key]
        ]
        if provenance:
            print(
                f"Pointing provenance [{product.line_name}/"
                f"{product.stream_name}]: "
                + "; ".join(provenance),
                flush=True,
            )
        else:
            print(
                f"Warning: {product.path.name} に変換条件のHISTORYが"
                "ありません。",
                file=sys.stderr,
                flush=True,
            )
        if horizontal_match_summary is not None:
            print(
                f"Coordinate-frame QC [{product.line_name}/"
                f"{product.stream_name}]: "
                "|RA-AZ| circular median/p95="
                f"{horizontal_match_summary[0]:.8g}/"
                f"{horizontal_match_summary[1]:.8g} deg; "
                "|Dec-El| median/p95="
                f"{horizontal_match_summary[2]:.8g}/"
                f"{horizontal_match_summary[3]:.8g} deg",
                flush=True,
            )
            if (
                horizontal_match_summary[1] < 1.0e-6
                and horizontal_match_summary[3] < 1.0e-6
            ):
                raise RuntimeError(
                    "SDFITSのRA/DECがAZIMUTH/ELEVATIOと実質的に"
                    "同一です。水平座標が天球座標として保存された可能性が"
                    f"あります: {product.path.name}"
                )

        site_sources = _site_sources_from_history(history)
        if site_sources is not None and "default" in site_sources:
            raise RuntimeError(
                "SDFITSは変換器の内蔵default観測地点を使用しています: "
                f"{product.path.name}: "
                f"lat/lon/elev source={site_sources}。"
                "raw/configから観測地点を取得できる状態で再変換してください。"
            )
        if (
            not np.isfinite(median_separation)
            or median_separation > MAX_POINTING_CENTER_SEPARATION_DEG
        ):
            raise RuntimeError(
                "SDFITSのON座標が観測指示書の中心から離れすぎています: "
                f"{product.path.name}: median={median_separation:.3f} deg, "
                f"max={max_separation:.3f} deg。"
                "RA/Decと走査領域を混同してマップ化しないため停止しました。"
                "変換ログに表示される観測地点の取得元とRA/Dec生成方法を"
                "確認してください。"
            )


def load_existing_sdfits_products(
    data_dir: Path,
    working_directory: Path,
    selected_stream_names: Sequence[str] | None = None,
    allowed_input_paths: Sequence[Path] | None = None,
) -> list[ConversionProduct]:
    """Find available converter outputs without running the converter again."""
    data_dir = data_dir.expanduser().resolve()
    working_directory = working_directory.resolve()
    input_directory = working_directory / OUTPUT_DIRECTORY
    if not data_dir.is_dir():
        raise NotADirectoryError(
            f"rawデータのパスがディレクトリではありません: {data_dir}"
        )
    if not input_directory.is_dir():
        raise NotADirectoryError(
            "変換済みSDFITSディレクトリがありません: "
            f"{input_directory}"
        )

    base_name = data_dir.name
    known_streams = {
        stream_name
        for group in CONVERSION_GROUPS
        for stream_name in group.stream_names
    }
    selected_streams = (
        None
        if not selected_stream_names
        else {
            str(stream_name).strip().upper()
            for stream_name in selected_stream_names
            if str(stream_name).strip()
        }
    )
    if selected_streams is not None:
        unknown_streams = sorted(selected_streams - known_streams)
        if unknown_streams:
            raise ValueError(
                "未定義の --stream です: " + ", ".join(unknown_streams)
            )

    allowed_paths = (
        None
        if not allowed_input_paths
        else {
            (
                path.expanduser()
                if path.expanduser().is_absolute()
                else working_directory / path.expanduser()
            ).resolve()
            for path in allowed_input_paths
        }
    )
    if allowed_input_paths and len(allowed_paths or ()) != len(allowed_input_paths):
        raise ValueError("--input-sdfits に同じパスが重複しています。")

    products: list[ConversionProduct] = []
    skipped: list[str] = []
    expected_paths: set[Path] = set()
    print(f"Existing SDFITS input: {input_directory}")
    if selected_streams is not None:
        print(
            "Selected analysis IFs: "
            + ", ".join(sorted(selected_streams)),
            flush=True,
        )
    for group in CONVERSION_GROUPS:
        for stream_name in group.stream_names:
            if (
                selected_streams is not None
                and stream_name not in selected_streams
            ):
                continue
            path = input_directory / (
                f"{base_name}-{stream_name}{group.output_suffix}.fits"
            )
            resolved_path = path.resolve()
            expected_paths.add(resolved_path)
            if allowed_paths is not None and resolved_path not in allowed_paths:
                skipped.append(
                    f"{stream_name} [{group.line_name}]: not produced in this run"
                )
                continue
            if not path.is_file():
                skipped.append(f"{stream_name} [{group.line_name}]: file not found")
                continue
            nrow = sdfits_table_row_count(
                path,
                expected_line_name=group.line_name,
                expected_stream_name=stream_name,
            )
            if nrow <= 0:
                skipped.append(f"{stream_name} [{group.line_name}]: 0 rows")
                continue
            products.append(
                ConversionProduct(
                    line_name=group.line_name,
                    stream_name=stream_name,
                    path=path,
                )
            )
            print(
                f"Using {path.name} [{group.line_name}], rows={nrow}",
                flush=True,
            )

    if allowed_paths is not None:
        unexpected_paths = sorted(
            allowed_paths - expected_paths,
            key=str,
        )
        if unexpected_paths:
            raise ValueError(
                "--input-sdfits に観測名・IF構成と一致しないパスがあります:\n  - "
                + "\n  - ".join(str(path) for path in unexpected_paths)
            )

    for message in skipped:
        print(f"Skipping {message}")
    if not products:
        raise RuntimeError(
            "解析対象のSDFITSが一つも見つかりません。ファイル名は "
            f"{base_name}-<IF>.fits（C18Oは<IF>_C18O.fits）を期待します。"
        )
    print(f"Found {len(products)} usable existing SDFITS files.")
    return products


def resolve_final_sdfits_directory(
    requested: Path | None,
    *,
    working_directory: Path,
    observation_name: str,
) -> Path:
    """Resolve the exact directory used for successfully completed SDFITS."""
    if requested is None:
        destination = (
            working_directory / FINAL_SDFITS_ROOT / observation_name
        )
    else:
        destination = requested.expanduser()
        if not destination.is_absolute():
            destination = working_directory / destination
    return destination.resolve()


def validate_final_sdfits_target(
    destination: Path,
    *,
    working_directory: Path,
    overwrite: bool,
) -> None:
    """Fail before the long reduction if the completion target is unsafe."""
    reserved_directories = {
        "converter input": (working_directory / OUTPUT_DIRECTORY).resolve(),
        "processing work": (
            working_directory / PROCESSED_DIRECTORY
        ).resolve(),
        "diagnostics": (
            working_directory / DIAGNOSTIC_DIRECTORY
        ).resolve(),
        "maps": (working_directory / MAP_DIRECTORY).resolve(),
    }
    for label, reserved in reserved_directories.items():
        if (
            destination == reserved
            or destination.is_relative_to(reserved)
            or reserved.is_relative_to(destination)
        ):
            raise ValueError(
                "完成版SDFITSディレクトリは既存の入出力"
                "ディレクトリと分離してください: "
                f"final={destination}, conflict={label}:{reserved}"
            )
    if destination.exists():
        if not destination.is_dir():
            raise ValueError(
                "完成版SDFITSの保存先がディレクトリではありません: "
                f"{destination}"
            )
        if not overwrite:
            raise ValueError(
                "完成版SDFITSディレクトリが既に存在します: "
                f"{destination}。置き換える場合は"
                "--overwrite-final-fitsを指定してください。"
            )


def load_completed_diagnostic_qc(
    path: Path,
    *,
    observation_name: str,
    expected_stage: str,
) -> dict[str, Any]:
    """Load one current-run diagnostic QC document for final summarizing."""
    resolved = path.expanduser().resolve()
    try:
        document = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"観測QC要約に使う診断QC JSONを読めません: {resolved}"
        ) from error
    if not isinstance(document, dict):
        raise RuntimeError(
            f"診断QC JSONの最上位がobjectではありません: {resolved}"
        )
    expected_fields = {
        "status": "diagnostics_complete",
        "pipeline_revision": PIPELINE_REVISION,
        "observation_name": observation_name,
        "stage": expected_stage,
    }
    mismatches = {
        key: {"expected": expected, "actual": document.get(key)}
        for key, expected in expected_fields.items()
        if document.get(key) != expected
    }
    if mismatches:
        raise RuntimeError(
            "診断QC JSONが今回の観測・stage・解析版と"
            f"一致しません: {resolved}; {mismatches}"
        )
    products = document.get("products")
    if not isinstance(products, list) or not products:
        raise RuntimeError(f"診断QC JSONにproductsがありません: {resolved}")
    if document.get("product_count") != len(products):
        raise RuntimeError(
            f"診断QC JSONのproduct_countが一致しません: {resolved}"
        )
    comparison = document.get("cross_if_comparison")
    if not isinstance(comparison, dict):
        raise RuntimeError(
            f"診断QC JSONにcross_if_comparisonがありません: {resolved}"
        )
    for count_key, records_key in (
        ("candidate_count", "candidates"),
        ("reference_step_coincidence_count", "reference_step_coincidences"),
        ("cross_mode_step_coincidence_count", "cross_mode_step_coincidences"),
        ("cause_hint_summary_count", "cause_hint_summaries"),
    ):
        records = comparison.get(records_key)
        if not isinstance(records, list):
            raise RuntimeError(
                f"診断QC JSONの{records_key}が配列ではありません: "
                f"{resolved}"
            )
        if comparison.get(count_key) != len(records):
            raise RuntimeError(
                f"診断QC JSONの{count_key}と{records_key}数が"
                f"一致しません: {resolved}"
            )
    return document


def validate_diagnostic_qc_product_provenance(
    *,
    document: Mapping[str, Any],
    expected_products: Sequence[ConversionProduct],
    label: str,
) -> dict[tuple[str, str, Path], dict[str, object]]:
    """Bind one diagnostic QC document to the exact current SDFITS set."""
    if not expected_products:
        raise RuntimeError(f"{label}の照合対象SDFITSがありません。")

    expected: dict[tuple[str, str, Path], dict[str, object]] = {}
    expected_paths: set[Path] = set()
    for index, product in enumerate(expected_products):
        source_path = product.path.expanduser().resolve()
        key = (product.line_name, product.stream_name.upper(), source_path)
        if key in expected or source_path in expected_paths:
            raise RuntimeError(
                f"{label}の期待SDFITS[{index}]が重複しています: "
                f"{product.line_name}/{product.stream_name}: {source_path}"
            )
        if not source_path.is_file():
            raise FileNotFoundError(
                f"{label}の期待SDFITSがありません: {source_path}"
            )
        expected_stream_name = (
            product.stream_name
            if stream_topology(product.stream_name) is not None
            else None
        )
        current_stat = source_path.stat()
        identity = sdfits_input_identity(
            source_path,
            expected_line_name=product.line_name,
            expected_stream_name=expected_stream_name,
        )
        try:
            row_count = int(identity["row_count"])
            channel_count = int(identity["channel_count"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"{label}のSDFITS identityが不正です: {source_path}"
            ) from error
        if row_count <= 0 or channel_count <= 0:
            raise RuntimeError(
                f"{label}のSDFITS行数またはchannel数が0以下です: "
                f"{source_path}; rows={row_count}, channels={channel_count}"
            )
        expected[key] = {
            "line_name": product.line_name,
            "stream_name": product.stream_name.upper(),
            "path": str(source_path),
            "size_bytes": int(current_stat.st_size),
            "mtime_ns": int(current_stat.st_mtime_ns),
            "row_count": row_count,
            "channel_count": channel_count,
            "rest_frequency_hz": identity.get("rest_frequency_hz"),
            "stream_identity_status": identity.get(
                "stream_identity_status"
            ),
            "fdnum": identity.get("fdnum"),
            "ifnum": identity.get("ifnum"),
            "plnum": identity.get("plnum"),
            "polariza": identity.get("polariza"),
        }
        expected_paths.add(source_path)

    records = document.get("products")
    if not isinstance(records, list) or not records:
        raise RuntimeError(f"{label}の診断QCにproductsがありません。")
    recorded: dict[tuple[str, str, Path], tuple[int, int, int, int]] = {}
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            raise RuntimeError(
                f"{label}の診断QC products[{index}]がobjectではありません。"
            )
        try:
            line_name = str(record["line_name"]).strip()
            stream_name = str(record["stream_name"]).strip().upper()
            source_path = Path(str(record["source_sdfits"]))
            source_size_bytes = int(record["source_size_bytes"])
            source_mtime_ns = int(record["source_mtime_ns"])
            row_count = int(record["row_count"])
            channel_count = int(record["channel_count"])
            if record.get("data_source") == "necstdb":
                import nanten2_sdfits_converter as raw_converter

                source = record["source_necstdb"]
                raw_path = Path(source["raw_data_directory"])
                config = source["converter_config"]
                if (raw_converter.raw_dataset_inventory(raw_path) != source["raw_dataset_inventory"]
                        or raw_converter.converter_config_fingerprint(Path(config["path"])) != config):
                    raise RuntimeError("事前RAW診断後にrawまたはconfigが変更されました。")
                linked_channels = int(record["source_sdfits_channel_count"])
                if not 0 < linked_channels <= channel_count:
                    raise RuntimeError("事前RAW診断とSDFITSのchannel数が不正です。")
                channel_count = linked_channels
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"{label}の診断QC products[{index}]のprovenanceが"
                "不正です。"
            ) from error
        if not line_name or not stream_name or not source_path.is_absolute():
            raise RuntimeError(
                f"{label}の診断QC products[{index}]の輝線・IF・"
                "source_sdfitsが不正です。"
            )
        source_path = source_path.expanduser().resolve()
        key = (line_name, stream_name, source_path)
        if key in recorded:
            raise RuntimeError(
                f"{label}の診断QCに同じSDFITSが重複しています: "
                f"{line_name}/{stream_name}: {source_path}"
            )
        if (
            source_size_bytes < 0
            or source_mtime_ns < 0
            or row_count <= 0
            or channel_count <= 0
        ):
            raise RuntimeError(
                f"{label}の診断QCファイルmetadata・行数・channel数が"
                f"不正です: {source_path}; size={source_size_bytes}, "
                f"mtime_ns={source_mtime_ns}, rows={row_count}, "
                f"channels={channel_count}"
            )
        recorded[key] = (
            source_size_bytes,
            source_mtime_ns,
            row_count,
            channel_count,
        )

    if set(recorded) != set(expected):
        missing = sorted(
            f"{line}/{stream}:{path}"
            for line, stream, path in set(expected) - set(recorded)
        )
        unexpected = sorted(
            f"{line}/{stream}:{path}"
            for line, stream, path in set(recorded) - set(expected)
        )
        raise RuntimeError(
            f"{label}の診断QCと今回のSDFITS集合が一致しません: "
            f"missing={missing}, unexpected={unexpected}"
        )
    for key, (
        recorded_size,
        recorded_mtime_ns,
        recorded_rows,
        recorded_channels,
    ) in recorded.items():
        current = expected[key]
        if (
            recorded_size != current["size_bytes"]
            or recorded_mtime_ns != current["mtime_ns"]
        ):
            raise RuntimeError(
                f"{label}の診断QC作成後にSDFITSのファイルmetadataが"
                f"変わっています: {key[2]}; "
                f"QC=size:{recorded_size},mtime_ns:{recorded_mtime_ns}; "
                f"current=size:{current['size_bytes']},"
                f"mtime_ns:{current['mtime_ns']}"
            )
        if recorded_rows != current["row_count"]:
            raise RuntimeError(
                f"{label}の診断QCと現在のSDFITS行数が一致しません: "
                f"{key[2]}; QC={recorded_rows}, "
                f"current={current['row_count']}"
            )
        if recorded_channels != current["channel_count"]:
            raise RuntimeError(
                f"{label}の診断QCと現在のSDFITS DATA channel数が"
                f"一致しません: {key[2]}; QC={recorded_channels}, "
                f"current={current['channel_count']}"
            )
    return expected


def _increment_review_count(counts: dict[str, int], value: object) -> None:
    """Increment a non-empty text key used in compact review summaries."""
    key = str(value).strip()
    if key:
        counts[key] = counts.get(key, 0) + 1


def sha256_file(path: Path) -> str:
    """Hash one file without loading its full contents into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def summarize_diagnostic_qc_stage(document: Mapping[str, Any]) -> dict[str, Any]:
    """Collapse one detailed diagnostic QC document into review-index facts."""
    products = document.get("products")
    comparison = document.get("cross_if_comparison")
    if (
        not isinstance(products, list)
        or not products
        or not isinstance(comparison, Mapping)
    ):
        raise RuntimeError("観測QC要約の入力診断JSONが不正です。")

    affected: dict[tuple[str, str], set[str]] = {}
    total_rows = 0
    total_flagged_rows = 0
    total_spur_candidates = 0
    total_spur_repaired = 0
    individual_if_count = 0
    combined_count = 0
    channel_counts: list[int] = []
    product_channel_counts: list[dict[str, Any]] = []
    for index, record in enumerate(products):
        if not isinstance(record, Mapping):
            raise RuntimeError(f"診断QC products[{index}]がobjectではありません。")
        line_name = str(record.get("line_name", "")).strip()
        stream_name = str(record.get("stream_name", "")).strip().upper()
        if not line_name or not stream_name:
            raise RuntimeError(
                f"診断QC products[{index}]の輝線・IFが空です。"
            )
        try:
            row_count = int(record["row_count"])
            channel_count = int(record["channel_count"])
            flagged_rows = int(record["flagged_row_count"])
            spur_candidates = int(record["spur_candidate_count"])
            spur_repaired = int(record["spur_repaired_count"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"診断QC products[{index}]の行・channel・スプリア数が"
                "不正です。"
            ) from error
        if (
            row_count < 0
            or channel_count <= 0
            or not 0 <= flagged_rows <= row_count
            or spur_candidates < 0
            or not 0 <= spur_repaired <= spur_candidates
        ):
            raise RuntimeError(
                f"診断QC products[{index}]の行・channel・スプリア数が"
                "範囲外です。"
            )
        key = (line_name, stream_name)
        reasons = affected.setdefault(key, set())
        if flagged_rows:
            reasons.add("flagged_rows")
        if spur_candidates:
            reasons.add("spur_candidates")
        if stream_name == "COMBINED":
            combined_count += 1
        else:
            individual_if_count += 1
        total_rows += row_count
        total_flagged_rows += flagged_rows
        total_spur_candidates += spur_candidates
        total_spur_repaired += spur_repaired
        channel_counts.append(channel_count)
        product_channel_counts.append(
            {
                "line_name": line_name,
                "stream_name": stream_name,
                "channel_count": channel_count,
            }
        )

    candidate_reason_counts: dict[str, int] = {}
    candidates = comparison.get("candidates") or []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, Mapping):
            raise RuntimeError(
                f"診断QC candidates[{index}]がobjectではありません。"
            )
        key = (
            str(candidate.get("line_name", "")).strip(),
            str(candidate.get("stream_name", "")).strip().upper(),
        )
        if not all(key):
            raise RuntimeError(
                f"診断QC candidates[{index}]の輝線・IFが空です。"
            )
        affected.setdefault(key, set()).add("cross_if_screening_candidate")
        for reason in candidate.get("candidate_reasons") or ():
            _increment_review_count(candidate_reason_counts, reason)

    hint_code_counts: dict[str, int] = {}
    cause_summaries = comparison.get("cause_hint_summaries") or []
    for index, summary in enumerate(cause_summaries):
        if not isinstance(summary, Mapping):
            raise RuntimeError(
                f"診断QC cause_hint_summaries[{index}]がobjectではありません。"
            )
        key = (
            str(summary.get("line_name", "")).strip(),
            str(summary.get("stream_name", "")).strip().upper(),
        )
        if not all(key):
            raise RuntimeError(
                f"診断QC cause_hint_summaries[{index}]の輝線・IFが"
                "空です。"
            )
        affected.setdefault(key, set()).add("cause_screening_hint")
        for hint in summary.get("hints") or ():
            if isinstance(hint, Mapping):
                _increment_review_count(hint_code_counts, hint.get("code"))

    affected_records = [
        {
            "line_name": line_name,
            "stream_name": stream_name,
            "review_reasons": sorted(reasons),
        }
        for (line_name, stream_name), reasons in sorted(affected.items())
        if reasons
    ]
    return {
        "stage": str(document.get("stage")),
        "product_count": len(products),
        "individual_if_product_count": individual_if_count,
        "combined_product_count": combined_count,
        "row_count": total_rows,
        "channel_count_min": min(channel_counts),
        "channel_count_max": max(channel_counts),
        "channel_count_uniform": len(set(channel_counts)) == 1,
        "product_channel_counts": sorted(
            product_channel_counts,
            key=lambda record: (
                str(record["line_name"]),
                str(record["stream_name"]),
            ),
        ),
        "flagged_row_count": total_flagged_rows,
        "flagged_row_fraction": (
            None if total_rows == 0 else total_flagged_rows / total_rows
        ),
        "spur_candidate_count": total_spur_candidates,
        "spur_repaired_count": total_spur_repaired,
        "cross_if_candidate_mode_count": len(candidates),
        "reference_step_coincidence_count": int(
            comparison.get("reference_step_coincidence_count", 0)
        ),
        "cross_mode_step_coincidence_count": int(
            comparison.get("cross_mode_step_coincidence_count", 0)
        ),
        "cause_hint_product_count": len(cause_summaries),
        "candidate_reason_counts": dict(sorted(candidate_reason_counts.items())),
        "cause_hint_code_counts": dict(sorted(hint_code_counts.items())),
        "affected_product_count": len(affected_records),
        "affected_products": affected_records,
    }


def build_observation_review_summary(
    *,
    observation_name: str,
    raw_qc_document: Mapping[str, Any],
    processed_qc_document: Mapping[str, Any],
    map_products: Sequence[OtfMapProduct],
    map_summary_count: int,
) -> dict[str, Any]:
    """Build one cross-stage index without turning screening into pass/fail."""
    raw_summary = summarize_diagnostic_qc_stage(raw_qc_document)
    processed_summary = summarize_diagnostic_qc_stage(processed_qc_document)

    def affected_keys(summary: Mapping[str, Any]) -> set[tuple[str, str]]:
        return {
            (str(record["line_name"]), str(record["stream_name"]))
            for record in summary.get("affected_products") or ()
            if isinstance(record, Mapping)
        }

    raw_keys = affected_keys(raw_summary)
    processed_keys = affected_keys(processed_summary)

    def key_records(keys: set[tuple[str, str]]) -> list[dict[str, str]]:
        return [
            {"line_name": line_name, "stream_name": stream_name}
            for line_name, stream_name in sorted(keys)
        ]

    rms_map_count = sum(
        product.rms_png_path is not None for product in map_products
    )
    scan_region_map_count = sum(
        product.scan_png_path is not None for product in map_products
    )
    missing_rms_keys = {
        (product.line_name, product.stream_name)
        for product in map_products
        if product.rms_png_path is None
    }
    all_affected = raw_keys | processed_keys | missing_rms_keys
    review_recommended = bool(all_affected or map_summary_count <= 0)
    return {
        "schema_version": OBSERVATION_REVIEW_SUMMARY_SCHEMA_VERSION,
        "status": (
            "review_candidates_present"
            if review_recommended
            else "no_screening_candidate_detected"
        ),
        "review_recommended": review_recommended,
        "interpretation": (
            "Automatic quick-look screening index only; this is not a data "
            "quality pass/fail decision and no physical cause is assigned."
        ),
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "pipeline_revision": PIPELINE_REVISION,
        "observation_name": observation_name,
        "stages": {
            "raw-precalibration": raw_summary,
            "processed": processed_summary,
        },
        "cross_stage": {
            "affected_product_count": len(all_affected),
            "affected_products": key_records(all_affected),
            "raw_only_products": key_records(raw_keys - processed_keys),
            "persisting_products": key_records(raw_keys & processed_keys),
            "processed_only_products": key_records(processed_keys - raw_keys),
        },
        "maps": {
            "product_count": len(map_products),
            "individual_if_count": sum(
                product.stream_name != "COMBINED" for product in map_products
            ),
            "combined_count": sum(
                product.stream_name == "COMBINED" for product in map_products
            ),
            "rms_map_count": rms_map_count,
            "rms_complete": rms_map_count == len(map_products),
            "missing_rms_products": key_records(missing_rms_keys),
            "scan_region_map_count": scan_region_map_count,
            "all_if_summary_figure_count": int(map_summary_count),
        },
    }


def observation_review_summary_text(document: Mapping[str, Any]) -> str:
    """Render the compact human-readable companion to the JSON summary."""
    stages = document.get("stages") or {}
    raw = stages.get("raw-precalibration") or {}
    processed = stages.get("processed") or {}
    maps = document.get("maps") or {}
    cross_stage = document.get("cross_stage") or {}
    artifacts = document.get("review_artifacts") or {}
    affected_lines = [
        f"  - {record.get('line_name')}/{record.get('stream_name')}"
        for record in cross_stage.get("affected_products") or ()
        if isinstance(record, Mapping)
    ]
    if not affected_lines:
        affected_lines = ["  - none above the configured screening thresholds"]

    def channel_range_text(summary: Mapping[str, Any]) -> str:
        minimum = summary.get("channel_count_min")
        maximum = summary.get("channel_count_max")
        if minimum is None or maximum is None:
            return "unavailable"
        if minimum == maximum:
            return str(minimum)
        return f"{minimum}..{maximum}"

    def channel_product_lines(
        label: str,
        summary: Mapping[str, Any],
    ) -> list[str]:
        records = summary.get("product_channel_counts") or ()
        lines = [f"  {label}:"]
        lines.extend(
            f"    - {record.get('line_name')}/{record.get('stream_name')}: "
            f"{record.get('channel_count')} channels"
            for record in records
            if isinstance(record, Mapping)
        )
        if len(lines) == 1:
            lines.append("    - unavailable")
        return lines

    return "\n".join(
        [
            "NANTEN2 observation quick-look review summary",
            f"Observation: {document.get('observation_name')}",
            f"Screening status: {document.get('status')}",
            "This is a review index, not a data-quality pass/fail decision.",
            "",
            "Raw pre-calibration:",
            f"  products={raw.get('product_count', 0)}, "
            f"channels={channel_range_text(raw)}, "
            f"candidates={raw.get('cross_if_candidate_mode_count', 0)}, "
            f"flags={raw.get('flagged_row_count', 0)}, "
            f"spur candidates={raw.get('spur_candidate_count', 0)}",
            "Processed:",
            f"  products={processed.get('product_count', 0)}, "
            f"channels={channel_range_text(processed)}, "
            f"candidates={processed.get('cross_if_candidate_mode_count', 0)}, "
            f"flags={processed.get('flagged_row_count', 0)}, "
            f"spur candidates={processed.get('spur_candidate_count', 0)}, "
            f"repaired={processed.get('spur_repaired_count', 0)}",
            "Maps:",
            f"  products={maps.get('product_count', 0)}, "
            f"RMS={maps.get('rms_map_count', 0)}, "
            f"all-IF summaries={maps.get('all_if_summary_figure_count', 0)}",
            "",
            "Channel counts by product:",
            *channel_product_lines("Raw pre-calibration", raw),
            *channel_product_lines("Processed", processed),
            (
                "Channel-count differences between these stages may be "
                "expected after velocity regridding;"
            ),
            "inspect them as provenance, not pass/fail.",
            "",
            "Products requiring review:",
            *affected_lines,
            "",
            "Recommended review order:",
            f"  1. raw HOT/ON/OFF: {artifacts.get('raw_diagnostic_pdf', '-')}",
            f"     raw TP mean: {artifacts.get('raw_diagnostic_mean_pdf', '-')}",
            f"  2. processed diagnostics: {artifacts.get('processed_diagnostic_pdf', '-')}",
            f"     processed review tables: {artifacts.get('processed_diagnostic_auxiliary_pdf', '-')}",
            f"  3. moment-0/RMS summary: {artifacts.get('map_summary_pdf', '-')}",
            f"  4. moment-0/RMS details: {artifacts.get('map_diagnostics_pdf', '-')}",
            f"     all-IF summary PNGs: {artifacts.get('map_summary_directory', '-')}",
            "",
        ]
    )


def publish_completed_sdfits(
    products: Sequence[ConversionProduct],
    *,
    input_products: Sequence[ConversionProduct],
    map_products: Sequence[OtfMapProduct],
    raw_diagnostic_png_paths: Sequence[Path],
    processed_diagnostic_png_paths: Sequence[Path],
    destination: Path,
    data_dir: Path,
    diagnostic_pdf: Path,
    processed_diagnostic_qc_json: Path,
    raw_diagnostic_pdf: Path,
    raw_diagnostic_qc_json: Path,
    moment0_pdf: Path,
    overwrite: bool,
    run_options: PipelineRunOptions,
    map_summary_png_paths: Sequence[Path] = (),
    map_summary_pdf: Path | None = None,
    raw_diagnostic_range_pdf: Path | None = None,
) -> tuple[Path, Path | None]:
    """Atomically publish SDFITS, reports, diagnostic images, and OTF maps."""
    if not products:
        raise RuntimeError("完成版として公開するSDFITSがありません。")
    if not input_products:
        raise RuntimeError("完成manifestに記録する入力SDFITSがありません。")
    if not map_products:
        raise RuntimeError("完成版として公開するOTFマップがありません。")
    if not GRID_DEBUG_ONLY and not map_summary_png_paths:
        raise RuntimeError("完成版として公開する全IFマップ一覧がありません。")
    if not GRID_DEBUG_ONLY and map_summary_pdf is None:
        raise RuntimeError("完成版として公開する全IFマップ一覧PDFがありません。")
    if not raw_diagnostic_png_paths or not processed_diagnostic_png_paths:
        raise RuntimeError("完成版として公開する個別IF診断PNGがありません。")
    processed_auxiliary_pdf = reference_time_auxiliary_path(diagnostic_pdf)
    required_artifacts = {
        "processed diagnostic PDF": diagnostic_pdf,
        "processed diagnostic QC JSON": processed_diagnostic_qc_json,
        "raw diagnostic PDF": raw_diagnostic_pdf,
        "raw diagnostic QC JSON": raw_diagnostic_qc_json,
        "map diagnostic PDF": moment0_pdf,
    }
    if map_summary_pdf is not None:
        if map_summary_pdf.resolve() == moment0_pdf.resolve():
            raise ValueError("マップ一覧PDFと詳細PDFには別のファイルが必要です。")
        required_artifacts["map summary PDF"] = map_summary_pdf
    required_artifacts["processed diagnostic auxiliary PDF"] = processed_auxiliary_pdf
    raw_mean_pdf = total_power_statistic_pdf_path(raw_diagnostic_pdf, "mean")
    if raw_diagnostic_pdf.stem.endswith("-10s-median") or raw_mean_pdf.is_file():
        required_artifacts["raw mean diagnostic PDF"] = raw_mean_pdf
    reference_auxiliary_pdf = reference_time_auxiliary_path(raw_diagnostic_pdf)
    if reference_auxiliary_pdf.is_file():
        required_artifacts["raw reference-time auxiliary PDF"] = reference_auxiliary_pdf
    if raw_diagnostic_range_pdf is not None:
        required_artifacts["requested-range raw diagnostic PDF"] = (
            raw_diagnostic_range_pdf
        )
    for label, artifact_path in required_artifacts.items():
        if not artifact_path.expanduser().resolve().is_file():
            raise FileNotFoundError(
                f"完成manifestに記録する{label}がありません: "
                f"{artifact_path}"
            )
    raw_qc_document = load_completed_diagnostic_qc(
        raw_diagnostic_qc_json,
        observation_name=data_dir.name,
        expected_stage="raw-precalibration",
    )
    processed_qc_document = load_completed_diagnostic_qc(
        processed_diagnostic_qc_json,
        observation_name=data_dir.name,
        expected_stage="processed",
    )
    raw_product_identities = validate_diagnostic_qc_product_provenance(
        document=raw_qc_document,
        expected_products=input_products,
        label="raw-precalibration",
    )
    processed_product_identities = validate_diagnostic_qc_product_provenance(
        document=processed_qc_document,
        expected_products=products,
        label="processed",
    )
    observation_review_summary = build_observation_review_summary(
        observation_name=data_dir.name,
        raw_qc_document=raw_qc_document,
        processed_qc_document=processed_qc_document,
        map_products=map_products,
        map_summary_count=len(map_summary_png_paths),
    )

    publication_sources = [
        *(product.path for product in products),
        *required_artifacts.values(),
        *raw_diagnostic_png_paths,
        *processed_diagnostic_png_paths,
        *map_summary_png_paths,
    ]
    if run_options.beam_scale_config_path is not None:
        if not run_options.beam_scale_config_sha256:
            raise ValueError(
                "外部ビーム相対応答設定に読込時SHA-256がありません。"
            )
        current_config_sha256 = hashlib.sha256(
            run_options.beam_scale_config_path.expanduser().resolve().read_bytes()
        ).hexdigest()
        if current_config_sha256 != run_options.beam_scale_config_sha256:
            raise RuntimeError(
                "ビーム相対応答設定JSONが解析開始後に変更されました: "
                f"{run_options.beam_scale_config_path}"
            )
        publication_sources.append(run_options.beam_scale_config_path)
    for provenance_artifact in run_options.provenance_artifacts:
        current_sha256 = hashlib.sha256(
            provenance_artifact.path.read_bytes()
        ).hexdigest()
        if current_sha256 != provenance_artifact.sha256:
            raise RuntimeError(
                "入力来歴ファイルが解析開始後に変更されました: "
                f"{provenance_artifact.path}"
            )
        publication_sources.append(provenance_artifact.path)
    for map_product in map_products:
        publication_sources.extend(
            [map_product.fits_path, map_product.png_path]
        )
        if map_product.rms_png_path is not None:
            publication_sources.append(map_product.rms_png_path)
        if map_product.scan_png_path is not None:
            publication_sources.append(map_product.scan_png_path)
    unique_publication_sources = {
        path.expanduser().resolve() for path in publication_sources
    }
    missing_publication_sources = sorted(
        (
            path
            for path in unique_publication_sources
            if not path.is_file()
        ),
        key=str,
    )
    if missing_publication_sources:
        raise FileNotFoundError(
            "完成版公開に必要な成果物がありません:\n  - "
            + "\n  - ".join(str(path) for path in missing_publication_sources)
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    publication_bytes = sum(
        int(path.stat().st_size) for path in unique_publication_sources
    )
    safety_margin_bytes = max(
        1 << 30,
        int(math.ceil(publication_bytes * 0.05)),
    )
    free_bytes = int(shutil.disk_usage(destination.parent).free)
    required_bytes = publication_bytes + safety_margin_bytes
    print(
        "Final publication disk preflight: "
        f"artifacts={len(unique_publication_sources)}, "
        f"copy={publication_bytes / (1 << 30):.3f} GiB, "
        f"margin={safety_margin_bytes / (1 << 30):.3f} GiB, "
        f"free={free_bytes / (1 << 30):.3f} GiB",
        flush=True,
    )
    if free_bytes < required_bytes:
        raise RuntimeError(
            "完成版の原子公開に必要な空き容量が不足しています: "
            f"required={required_bytes / (1 << 30):.3f} GiB, "
            f"free={free_bytes / (1 << 30):.3f} GiB, "
            f"destination_parent={destination.parent}"
        )
    stamp = dt.datetime.now(dt.timezone.utc)
    tag = stamp.strftime("%Y%m%dT%H%M%S.%fZ")
    staging = destination.with_name(
        f".{destination.name}.staging-{os.getpid()}-{tag}"
    )
    if staging.exists():
        raise RuntimeError(
            f"完成版SDFITSの一時ディレクトリが既に存在します: {staging}"
        )
    staging.mkdir()

    product_records: list[dict[str, Any]] = []
    input_product_records: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    published_paths: set[str] = set()
    backup: Path | None = None
    try:
        def publish_artifact(
            source_path: Path,
            relative_directory: Path,
        ) -> dict[str, Any]:
            source = source_path.expanduser().resolve()
            if not source.is_file():
                raise FileNotFoundError(
                    f"完成版として公開する成果物がありません: {source}"
                )
            relative_path = relative_directory / source.name
            relative_text = relative_path.as_posix()
            if relative_text in published_paths:
                raise RuntimeError(
                    f"完成版の成果物名が重複しています: {relative_text}"
                )
            published_paths.add(relative_text)
            target = staging / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            print(
                f"Publishing artifact: {relative_text} "
                f"({source.stat().st_size / (1 << 20):.1f} MiB) ...",
                flush=True,
            )
            shutil.copy2(source, target)
            print(f"Published: {relative_text}", flush=True)
            return {
                "path": relative_text,
                "size_bytes": int(target.stat().st_size),
                "source_path": str(source),
            }

        for input_product in input_products:
            input_path = input_product.path.expanduser().resolve()
            if not input_path.is_file():
                raise FileNotFoundError(
                    f"完了manifestに記録する入力SDFITSがありません: "
                    f"{input_path}"
                )
            identity = raw_product_identities[
                (
                    input_product.line_name,
                    input_product.stream_name.upper(),
                    input_path,
                )
            ]
            input_product_records.append(
                {
                    **identity,
                }
            )
        for product in products:
            source = product.path.expanduser().resolve()
            if not source.is_file():
                raise FileNotFoundError(
                    f"完成版として保存する処理済みSDFITSがありません: {source}"
                )
            if source.name in seen_names:
                raise RuntimeError(
                    "完成版SDFITSのファイル名が重複しています: "
                    f"{source.name}"
                )
            seen_names.add(source.name)
            target = staging / source.name
            print(
                f"Publishing processed SDFITS: {target.name} "
                f"({source.stat().st_size / (1 << 20):.1f} MiB) ...",
                flush=True,
            )
            shutil.copy2(source, target)
            print(f"Published: {target.name}", flush=True)
            published_paths.add(target.name)
            product_records.append(
                {
                    "line_name": product.line_name,
                    "stream_name": product.stream_name,
                    "product_kind": (
                        "combined"
                        if product.stream_name == "COMBINED"
                        else "individual_if"
                    ),
                    "filename": target.name,
                    "source_path": str(source),
                    "row_count": int(
                        processed_product_identities[
                            (
                                product.line_name,
                                product.stream_name.upper(),
                                source,
                            )
                        ]["row_count"]
                    ),
                    "channel_count": int(
                        processed_product_identities[
                            (
                                product.line_name,
                                product.stream_name.upper(),
                                source,
                            )
                        ]["channel_count"]
                    ),
                    "size_bytes": int(target.stat().st_size),
                    "mtime_ns": int(target.stat().st_mtime_ns),
                }
            )

        report_sources = {
            "processed_diagnostic_pdf": diagnostic_pdf,
            "processed_diagnostic_auxiliary_pdf": processed_auxiliary_pdf,
            "processed_diagnostic_qc_json": processed_diagnostic_qc_json,
            "raw_diagnostic_pdf": raw_diagnostic_pdf,
            "raw_diagnostic_qc_json": raw_diagnostic_qc_json,
            "map_diagnostics_pdf": moment0_pdf,
        }
        if map_summary_pdf is not None:
            report_sources["map_summary_pdf"] = map_summary_pdf
        if raw_mean_pdf.is_file():
            report_sources["raw_diagnostic_mean_pdf"] = raw_mean_pdf
        reference_auxiliary_pdf = reference_time_auxiliary_path(raw_diagnostic_pdf)
        if reference_auxiliary_pdf.is_file():
            report_sources["raw_reference_time_auxiliary_pdf"] = reference_auxiliary_pdf
        if raw_diagnostic_range_pdf is not None:
            report_sources["raw_diagnostic_range_pdf"] = (
                raw_diagnostic_range_pdf
            )
        published_reports = {
            label: publish_artifact(path, Path("reports"))
            for label, path in report_sources.items()
        }
        published_beam_scale_config = (
            None
            if run_options.beam_scale_config_path is None
            else publish_artifact(
                run_options.beam_scale_config_path,
                Path("reports") / "beam-scale",
            )
        )
        published_input_provenance = [
            {
                **publish_artifact(
                    artifact.path,
                    Path("reports") / "provenance",
                ),
                "sha256": artifact.sha256,
            }
            for artifact in run_options.provenance_artifacts
        ]
        published_diagnostics = {
            "raw": [
                publish_artifact(path, Path("diagnostics") / "raw")
                for path in raw_diagnostic_png_paths
            ],
            "processed": [
                publish_artifact(path, Path("diagnostics") / "processed")
                for path in processed_diagnostic_png_paths
            ],
        }
        published_maps: list[dict[str, Any]] = []
        for map_product in map_products:
            record: dict[str, Any] = {
                "line_name": map_product.line_name,
                "stream_name": map_product.stream_name,
                "otf_fits": publish_artifact(
                    map_product.fits_path,
                    Path("maps"),
                ),
                "moment0_png": publish_artifact(
                    map_product.png_path,
                    Path("maps"),
                ),
                "geometry": {
                    "x0_arcsec": map_product.geometry.x0_arcsec,
                    "y0_arcsec": map_product.geometry.y0_arcsec,
                    "nx": map_product.geometry.nx,
                    "ny": map_product.geometry.ny,
                    "cell_arcsec": map_product.geometry.cell_arcsec,
                },
            }
            if map_product.rms_png_path is not None:
                record["rms_png"] = publish_artifact(
                    map_product.rms_png_path,
                    Path("maps"),
                )
            if map_product.scan_png_path is not None:
                record["scan_region_png"] = publish_artifact(
                    map_product.scan_png_path,
                    Path("maps"),
                )
            published_maps.append(record)
        published_map_summaries = [
            publish_artifact(
                path,
                Path("maps") / "summaries",
            )
            for path in map_summary_png_paths
        ]

        review_json_relative = (
            Path("reports") / "observation-review-summary.json"
        )
        review_text_relative = (
            Path("reports") / "observation-review-summary.txt"
        )
        observation_review_summary["review_artifacts"] = {
            "raw_diagnostic_pdf": published_reports[
                "raw_diagnostic_pdf"
            ]["path"],
            "processed_diagnostic_pdf": published_reports[
                "processed_diagnostic_pdf"
            ]["path"],
            "processed_diagnostic_auxiliary_pdf": published_reports[
                "processed_diagnostic_auxiliary_pdf"
            ]["path"],
            "map_diagnostics_pdf": published_reports[
                "map_diagnostics_pdf"
            ]["path"],
            "map_summary_directory": "maps/summaries",
            "summary_json": review_json_relative.as_posix(),
            "summary_text": review_text_relative.as_posix(),
        }
        if "map_summary_pdf" in published_reports:
            observation_review_summary["review_artifacts"]["map_summary_pdf"] = (
                published_reports["map_summary_pdf"]["path"]
            )
        if "raw_diagnostic_mean_pdf" in published_reports:
            observation_review_summary["review_artifacts"]["raw_diagnostic_mean_pdf"] = (
                published_reports["raw_diagnostic_mean_pdf"]["path"]
            )
        for relative_path in (review_json_relative, review_text_relative):
            relative_text = relative_path.as_posix()
            if relative_text in published_paths:
                raise RuntimeError(
                    f"完成版の観測QC要約名が重複しています: "
                    f"{relative_text}"
                )
            published_paths.add(relative_text)
        review_json_target = staging / review_json_relative
        review_json_target.parent.mkdir(parents=True, exist_ok=True)
        review_json_target.write_text(
            json.dumps(
                observation_review_summary,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        review_text_target = staging / review_text_relative
        review_text_target.write_text(
            observation_review_summary_text(observation_review_summary),
            encoding="utf-8",
        )
        published_reports["observation_review_summary_json"] = {
            "path": review_json_relative.as_posix(),
            "size_bytes": int(review_json_target.stat().st_size),
            "generated": True,
        }
        published_reports["observation_review_summary_text"] = {
            "path": review_text_relative.as_posix(),
            "size_bytes": int(review_text_target.stat().st_size),
            "generated": True,
        }

        manifest = {
            "schema_version": ANALYSIS_COMPLETE_SCHEMA_VERSION,
            "status": "complete",
            "pipeline_revision": PIPELINE_REVISION,
            "completed_at_utc": stamp.isoformat(),
            "observation_name": data_dir.name,
            "raw_data_directory": str(data_dir),
            "final_sdfits_directory": str(destination),
            "product_count": len(product_records),
            "products": product_records,
            "input_product_count": len(input_product_records),
            "input_sdfits": input_product_records,
            "published_reports": published_reports,
            "published_input_provenance": published_input_provenance,
            "published_diagnostics": published_diagnostics,
            "published_map_count": len(published_maps),
            "published_maps": published_maps,
            "published_map_summary_count": len(published_map_summaries),
            "published_map_summaries": published_map_summaries,
            "observation_review_summary": {
                "status": observation_review_summary["status"],
                "review_recommended": observation_review_summary[
                    "review_recommended"
                ],
                "affected_product_count": observation_review_summary[
                    "cross_stage"
                ]["affected_product_count"],
                "published_json": published_reports[
                    "observation_review_summary_json"
                ],
                "published_text": published_reports[
                    "observation_review_summary_text"
                ],
            },
            "diagnostic_pdf": str(diagnostic_pdf.resolve()),
            "processed_diagnostic_auxiliary_pdf": str(processed_auxiliary_pdf.resolve()),
            "processed_diagnostic_qc_json": str(
                processed_diagnostic_qc_json.resolve()
            ),
            "raw_diagnostic_pdf": str(raw_diagnostic_pdf.resolve()),
            "raw_diagnostic_mean_pdf": (
                str(raw_mean_pdf.resolve()) if raw_mean_pdf.is_file() else None
            ),
            "raw_diagnostic_range_pdf": (
                None
                if raw_diagnostic_range_pdf is None
                else str(raw_diagnostic_range_pdf.resolve())
            ),
            "raw_diagnostic_qc_json": str(raw_diagnostic_qc_json.resolve()),
            "moment0_pdf": str(moment0_pdf.resolve()),
            "map_diagnostics_pdf": str(moment0_pdf.resolve()),
            "map_summary_pdf": (
                None if map_summary_pdf is None else str(map_summary_pdf.resolve())
            ),
            "run_options": {
                "velocity_range_kms": run_options.velocity_range_kms,
                "raw_diagnostic_velocity_range_kms": (
                    run_options.raw_diagnostic_velocity_range_kms
                ),
                "raw_diagnostic_frequency_range_ghz": (
                    run_options.raw_diagnostic_frequency_range_ghz
                ),
                "linefree_ranges_kms": run_options.linefree_ranges_kms,
                "spur_mode": run_options.spur_mode,
                "beam_scale": {
                    "source": run_options.beam_scale_source,
                    "reference_beam": BEAM_SCALE_REFERENCE_BEAM,
                    "response_ratios_by_polarization": {
                        polarization: {
                            str(fdnum): value
                            for fdnum, value in ratios.items()
                        }
                        for polarization, ratios in (
                            effective_beam_response_ratios(
                                run_options.beam_response_ratios
                            ).items()
                        )
                    },
                    "source_config_path": (
                        None
                        if run_options.beam_scale_config_path is None
                        else str(run_options.beam_scale_config_path)
                    ),
                    "source_config_sha256": (
                        run_options.beam_scale_config_sha256
                    ),
                    "published_config": published_beam_scale_config,
                },
            },
        }
        bundle_inventory = []
        for relative_text in sorted(published_paths):
            bundle_path = staging / relative_text
            if not bundle_path.is_file():
                raise FileNotFoundError(
                    "完成版inventoryへ記録する成果物がありません: "
                    f"{bundle_path}"
                )
            size_bytes = int(bundle_path.stat().st_size)
            hash_contents = size_bytes <= COMPLETED_BUNDLE_HASH_MAX_BYTES
            bundle_inventory.append(
                {
                    "path": relative_text,
                    "size_bytes": size_bytes,
                    "verification": (
                        "sha256" if hash_contents else "size_only"
                    ),
                    "sha256": (
                        sha256_file(bundle_path) if hash_contents else None
                    ),
                }
            )
        manifest["bundle_file_count"] = len(bundle_inventory)
        manifest["bundle_integrity_policy"] = {
            "hash_algorithm": "sha256",
            "hash_max_bytes": COMPLETED_BUNDLE_HASH_MAX_BYTES,
            "large_file_verification": (
                "size_only_with_processed_sdfits_semantic_qc"
            ),
            "manifest_excluded_from_inventory": "analysis_complete.json",
        }
        manifest["bundle_inventory"] = bundle_inventory
        manifest_path = staging / "analysis_complete.json"
        manifest_path.write_text(
            json.dumps(
                manifest,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        if destination.exists():
            if not overwrite:
                raise RuntimeError(
                    "完成版SDFITSディレクトリが公開直前に作成されました: "
                    f"{destination}"
                )
            backup = destination.with_name(
                f"{destination.name}.previous-{tag}"
            )
            destination.replace(backup)
        try:
            staging.replace(destination)
        except OSError:
            if (
                backup is not None
                and backup.exists()
                and not destination.exists()
            ):
                backup.replace(destination)
            raise
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    return destination / "analysis_complete.json", backup


def main(
    argv: Sequence[str] | None = None,
    *,
    raw_diagnostic_cache: Path | None = None,
    working_directory: Path | None = None,
) -> int:
    args = parse_args(argv)
    data_dir = args.data_dir.expanduser().resolve()
    working_directory = working_directory or Path.cwd()
    observation_name = data_dir.name
    final_sdfits_directory = resolve_final_sdfits_directory(
        args.final_fits_dir,
        working_directory=working_directory,
        observation_name=observation_name,
    )
    print(f"Revision : {PIPELINE_REVISION}", flush=True)

    try:
        run_options = build_run_options(args)
        print(
            "Run policy: "
            f"velocity={'auto' if run_options.velocity_range_kms is None else run_options.velocity_range_kms}, "
            "raw-diagnostic-range="
            f"{run_options.raw_diagnostic_velocity_range_kms or run_options.raw_diagnostic_frequency_range_ghz or 'full-only'}, "
            f"line-free={'auto' if not run_options.linefree_ranges_kms else run_options.linefree_ranges_kms}, "
            f"spur={run_options.spur_mode}, "
            f"beam-scale={run_options.beam_scale_source!r}",
            flush=True,
        )
        # Fail before the long reduction if the analysis environment,
        # observation instruction, or existing SDFITS set is incomplete.
        _import_analysis_dependencies()
        observation_center = read_observation_center(data_dir)
        products = load_existing_sdfits_products(
            data_dir,
            working_directory,
            selected_stream_names=args.stream_names,
            allowed_input_paths=args.input_sdfits_paths,
        )
        validate_sdfits_pointing(products, observation_center)
        if args.coordinate_qc_only:
            print(
                "Coordinate QC finished successfully. "
                "Calibration and mapping were not run.",
                flush=True,
            )
            return 0
        validate_analysis_dependency_api()
        validate_final_sdfits_target(
            final_sdfits_directory,
            working_directory=working_directory,
            overwrite=args.overwrite_final_fits,
        )
        raw_diagnostic_options = {}
        if raw_diagnostic_cache is not None:
            from nanten2_raw_diagnostics import load_diagnostics

            _, raw_series = load_diagnostics(
                raw_diagnostic_cache, data_dir=data_dir,
                working_directory=working_directory,
                selected_streams=args.stream_names,
            )
            if set(raw_series) != {(p.line_name, p.stream_name) for p in products}:
                raise RuntimeError("事前RAW診断と今回のSDFITS集合が一致しません。")
            raw_diagnostic_options = dict(precomputed_diagnostics=raw_series, reuse_main_plots=True)
        (
            raw_diagnostic_pdf,
            raw_diagnostic_png_paths,
            raw_diagnostic_qc_json,
        ) = (
            save_if_diagnostic_plots(
                products=products,
                output_directory=(
                    working_directory / DIAGNOSTIC_DIRECTORY
                ),
                observation_name=observation_name,
                stage="raw-precalibration",
                **raw_diagnostic_options,
            )
        )
        raw_diagnostic_range_pdf = None
        if (
            run_options.raw_diagnostic_velocity_range_kms is not None
            or run_options.raw_diagnostic_frequency_range_ghz is not None
        ):
            (
                raw_diagnostic_range_pdf,
                raw_diagnostic_range_png_paths,
            ) = save_raw_diagnostic_range_plots(
                products=products,
                output_directory=(
                    working_directory / DIAGNOSTIC_DIRECTORY
                ),
                observation_name=observation_name,
                velocity_range_kms=(
                    run_options.raw_diagnostic_velocity_range_kms
                ),
                frequency_range_ghz=(
                    run_options.raw_diagnostic_frequency_range_ghz
                ),
            )
            raw_diagnostic_png_paths.extend(
                raw_diagnostic_range_png_paths
            )
        broad_velocity_configs = resolve_observation_velocity_configs(
            products
        )
        broad_velocity_configs = apply_spur_mode_to_configs(
            broad_velocity_configs,
            spur_mode=run_options.spur_mode,
        )
        if run_options.velocity_range_kms is None:
            runtime_configs = refine_velocity_configs_from_detected_signal(
                products,
                broad_velocity_configs,
                beam_response_ratios=run_options.beam_response_ratios,
            )
        else:
            runtime_configs = apply_requested_velocity_range(
                broad_velocity_configs,
                run_options.velocity_range_kms,
            )
        validate_linefree_ranges_for_configs(
            runtime_configs,
            run_options.linefree_ranges_kms,
        )
        print(
            f"Completed SDFITS publish target: {final_sdfits_directory}",
            flush=True,
        )
        reduced_lines = reduce_all_lines(
            products=products,
            output_directory=working_directory / PROCESSED_DIRECTORY,
            observation_name=observation_name,
            runtime_configs=runtime_configs,
            linefree_ranges_kms=run_options.linefree_ranges_kms,
            spur_mode=run_options.spur_mode,
            beam_response_ratios=run_options.beam_response_ratios,
        )
        diagnostic_products = diagnostic_products_from_reduced_lines(
            reduced_lines
        )
        pdf_path, png_paths, processed_diagnostic_qc_json = (
            save_if_diagnostic_plots(
                products=diagnostic_products,
                output_directory=working_directory / DIAGNOSTIC_DIRECTORY,
                observation_name=observation_name,
                stage="processed",
            )
        )
        (
            map_products,
            map_pdf_path,
            map_summary_pdf_path,
            map_summary_png_paths,
        ) = create_otf_maps(
            reduced_lines,
            ref_coord=observation_center.coordinate,
            output_directory=working_directory / MAP_DIRECTORY,
            observation_name=observation_name,
            linefree_ranges_kms=run_options.linefree_ranges_kms,
        )
        final_manifest_path, previous_final_directory = (
            publish_completed_sdfits(
                diagnostic_products,
                input_products=products,
                map_products=map_products,
                raw_diagnostic_png_paths=raw_diagnostic_png_paths,
                processed_diagnostic_png_paths=png_paths,
                destination=final_sdfits_directory,
                data_dir=data_dir,
                diagnostic_pdf=pdf_path,
                processed_diagnostic_qc_json=processed_diagnostic_qc_json,
                raw_diagnostic_pdf=raw_diagnostic_pdf,
                raw_diagnostic_qc_json=raw_diagnostic_qc_json,
                moment0_pdf=map_pdf_path,
                overwrite=args.overwrite_final_fits,
                run_options=run_options,
                map_summary_png_paths=map_summary_png_paths,
                map_summary_pdf=map_summary_pdf_path,
                raw_diagnostic_range_pdf=raw_diagnostic_range_pdf,
            )
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    print(
        "All finished. "
        f"{len(products)} existing SDFITS inputs, "
        f"{len(diagnostic_products)} processed IF products, "
        f"{len(raw_diagnostic_png_paths)} raw and "
        f"{len(png_paths)} processed diagnostic PNGs, and "
        f"{len(map_products)} baselined OTF moment-0/RMS map pairs plus "
        f"{len(map_summary_png_paths)} all-IF map summaries were created."
    )
    print(f"Raw HOT/ON/OFF diagnostic PDF: {raw_diagnostic_pdf}")
    print(f"Raw 10 s mean diagnostic PDF: {total_power_statistic_pdf_path(raw_diagnostic_pdf, 'mean')}")
    if raw_diagnostic_range_pdf is not None:
        print(
            "Requested-range raw diagnostic PDF: "
            f"{raw_diagnostic_range_pdf}"
        )
    print(f"Raw diagnostic QC JSON: {raw_diagnostic_qc_json}")
    print(f"Processed diagnostic PDF: {pdf_path}")
    print(f"Processed review PDF: {reference_time_auxiliary_path(pdf_path)}")
    print(f"Processed diagnostic QC JSON: {processed_diagnostic_qc_json}")
    if map_summary_pdf_path is not None:
        print(f"Moment-0/RMS summary PDF: {map_summary_pdf_path}")
    print(f"Moment-0/RMS detail PDF: {map_pdf_path}")
    print(
        "All-IF map summaries: "
        + ", ".join(str(path) for path in map_summary_png_paths)
    )
    print(f"Final analysis directory: {final_sdfits_directory}")
    print(f"Analysis completion manifest: {final_manifest_path}")
    print(
        "Observation review summary: "
        f"{final_sdfits_directory / 'reports' / 'observation-review-summary.txt'}"
    )
    if previous_final_directory is not None:
        print(
            "Previous final SDFITS preserved at: "
            f"{previous_final_directory}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
