#!/usr/bin/env python3
"""Compatibility entry for :mod:`nanten2_pipeline`.

The historical implementation remains in this module for provenance, but
``main()`` delegates to the maintained unified entry so old command lines do
not silently run the Orion-KL-specific reduction settings.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Sequence

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - converter自体もPython 3.11+が必要
    tomllib = None


CONFIG_FILENAME: Final = "12co-NANTEN2-multi_260331TO.conf"
OUTPUT_DIRECTORY: Final = Path("data") / "fits_data"
DIAGNOSTIC_DIRECTORY: Final = Path("data") / "diagnostics"
PROCESSED_DIRECTORY: Final = Path("data") / "processed_sdfits"
MAP_DIRECTORY: Final = Path("data") / "maps"
CO12_VLSRK_KMS_SLICE: Final[str | None] = None
ISOTOPOLOGUE_VLSRK_KMS_SLICE: Final[str | None] = None
C18O_RESTFREQ_GHZ: Final = 109.782173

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
    """同じ輝線・速度範囲・出力接尾辞を使うIF群。"""

    line_name: str
    stream_names: tuple[str, ...]
    vlsrk_kms_slice: str | None = None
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


@dataclass(frozen=True)
class LineReductionConfig:
    """輝線ごとの校正・速度軸・マップ基準値。"""

    line_name: str
    output_label: str
    stream_names: tuple[str, ...]
    calibration_vlsrk_range_kms: tuple[float, float]
    velocity_min_kms: float
    velocity_max_kms: float
    velocity_step_kms: float
    baseline_poly_order: int
    baseline_clip_iterations: int
    baseline_clip_sigma: float
    beam_fwhm_arcsec: float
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
    """個別IFまたは合成IFから作ったOTFキューブと積分強度図。"""

    line_name: str
    stream_name: str
    bundle: Any
    fits_path: Path
    png_path: Path
    geometry: AutoMapGeometry


@dataclass(frozen=True)
class ObservationCenter:
    """Observation center read from one or more NECST instruction files."""

    coordinate: Any
    ra_deg: float
    dec_deg: float
    source_paths: tuple[Path, ...]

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
        vlsrk_kms_slice=CO12_VLSRK_KMS_SLICE,
    ),
    ConversionGroup(
        line_name="12CO(1-0)",
        stream_names=CO12_1_0_IF_NAMES,
        vlsrk_kms_slice=CO12_VLSRK_KMS_SLICE,
    ),
    ConversionGroup(
        line_name="13CO(1-0)",
        stream_names=LOWER_IF_NAMES,
        vlsrk_kms_slice=ISOTOPOLOGUE_VLSRK_KMS_SLICE,
    ),
    ConversionGroup(
        line_name="C18O(1-0)",
        stream_names=LOWER_IF_NAMES,
        vlsrk_kms_slice=ISOTOPOLOGUE_VLSRK_KMS_SLICE,
        output_suffix="_C18O",
        restfreq_ghz=C18O_RESTFREQ_GHZ,
    ),
)


# 輝線と速度軸の基準値はnanten_otf_OriKL.ipynbを引き継ぐ。
# 固定のline-free/moment速度窓は他天体に流用できないため使わない。
# 相対応答比の逆数は校正直後に適用する。
LINE_REDUCTION_CONFIGS: Final = (
    LineReductionConfig(
        line_name="12CO(2-1)",
        output_label="12CO_2-1",
        stream_names=CO12_2_1_IF_NAMES,
        calibration_vlsrk_range_kms=(-35.0, 60.0),
        velocity_min_kms=-30.0,
        velocity_max_kms=55.0,
        velocity_step_kms=0.2,
        baseline_poly_order=1,
        baseline_clip_iterations=6,
        baseline_clip_sigma=4.0,
        beam_fwhm_arcsec=78.0,
        make_combined=False,
    ),
    LineReductionConfig(
        line_name="12CO(1-0)",
        output_label="12CO_1-0",
        stream_names=CO12_1_0_IF_NAMES,
        calibration_vlsrk_range_kms=(-35.0, 60.0),
        velocity_min_kms=-30.0,
        velocity_max_kms=55.0,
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
        calibration_vlsrk_range_kms=(-35.0, 60.0),
        velocity_min_kms=-30.0,
        velocity_max_kms=55.0,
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
        calibration_vlsrk_range_kms=(-35.0, 60.0),
        velocity_min_kms=-30.0,
        velocity_max_kms=55.0,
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
    return calibrate.run_tastar_calibration(
        input_data=raw_scantable,
        vlsrk_range_kms=config.calibration_vlsrk_range_kms,
        vcorr_chunk_sec=10,
        dtype="float32",
        verbose=True,
    )


def regrid_and_subtract_baseline(
    calibrated_scantable: Any,
    config: LineReductionConfig,
) -> Any:
    """Regrid to LSRK and fit each row with automatic line rejection."""
    _, regrid_vlsrk, baseline, _, _ = _import_reduction_dependencies()
    velocity_scantable = regrid_vlsrk.run_velocity_regrid(
        input_data=calibrated_scantable,
        vmin_kms=config.velocity_min_kms,
        vmax_kms=config.velocity_max_kms,
        dv_kms=config.velocity_step_kms,
        overwrite=True,
    )
    print(
        f"Automatic row baseline [{config.line_name}]: full band, "
        f"{config.baseline_clip_sigma:g}-sigma clipping x "
        f"{config.baseline_clip_iterations}, polynomial order "
        f"{config.baseline_poly_order}",
        flush=True,
    )
    return baseline.run_baseline_fit(
        input_data=velocity_scantable,
        # Empty vwin means the complete finite band. Iterative clipping then
        # removes emission/absorption automatically for every spectrum.
        vwin=[],
        poly_order=config.baseline_poly_order,
        iter_max=config.baseline_clip_iterations,
        iter_sigma=config.baseline_clip_sigma,
        overwrite=True,
    )


def apply_manual_beam_relative_scale(
    calibrated_scantable: Any,
    product: ConversionProduct,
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
    response_ratios = BEAM_RESPONSE_RATIO_BY_POLARIZATION[polarization]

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
) -> ReducedIfProduct:
    """1 IFの校正・速度再グリッド・baseline減算を実行して保存する。"""
    _, _, _, _, fitsio = _import_reduction_dependencies()
    calibrated_scantable = calibrate_if_product(product, config)
    apply_manual_beam_relative_scale(calibrated_scantable, product)
    reduced_scantable = regrid_and_subtract_baseline(calibrated_scantable, config)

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
) -> list[ReducedLineProduct]:
    """全IFを処理し、各J=1-0輝線で利用可能IFを一つに結合する。"""
    _, _, _, scantable_utils, fitsio = _import_reduction_dependencies()
    if not products:
        raise RuntimeError("校正できるSDFITSがありません。")

    seen: set[tuple[str, str]] = set()
    reduced_by_line: dict[str, list[ReducedIfProduct]] = {
        config.line_name: [] for config in LINE_REDUCTION_CONFIGS
    }
    for product in products:
        key = (product.line_name, product.stream_name)
        if key in seen:
            raise RuntimeError(
                f"同じ輝線/IFのSDFITSが重複しています: {key}"
            )
        seen.add(key)
        try:
            config = LINE_REDUCTION_CONFIG_BY_NAME[product.line_name]
        except KeyError as error:
            raise RuntimeError(f"未定義の輝線です: {product.line_name}") from error
        reduced = reduce_if_product(product, config, output_directory)
        reduced_by_line[product.line_name].append(reduced)

    results: list[ReducedLineProduct] = []
    for config in LINE_REDUCTION_CONFIGS:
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
        estimate_effective_beam=True,
    )
    print(
        f"Auto map grid [{line_config.line_name}]: "
        f"x={x0:.1f}..{x1:.1f} arcsec ({nx} px), "
        f"y={y0:.1f}..{y1:.1f} arcsec ({ny} px), cell={cell:.1f} arcsec"
    )
    return map_config, geometry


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


def create_otf_maps(
    line_products: Sequence[ReducedLineProduct],
    *,
    ref_coord: Any,
    output_directory: Path,
    observation_name: str,
) -> tuple[list[OtfMapProduct], Path]:
    """Create auto-baselined cubes and auto-detected moment-0 maps."""
    np, _, _, _ = _import_analysis_dependencies()
    map_3d, _, _ = _import_mapping_dependencies()
    map_baseline = _import_map_baseline_dependency()
    map_plotting, plt, PdfPages = _import_map_plotting_dependencies()
    if not line_products:
        raise RuntimeError("マップ作成対象の処理済みIFがありません。")
    if ref_coord is None:
        raise RuntimeError("マップ作成に中心座標が必要です。")
    output_directory.mkdir(parents=True, exist_ok=True)
    pdf_path = output_directory / f"{observation_name}-moment0-maps.pdf"
    map_products: list[OtfMapProduct] = []

    with PdfPages(pdf_path) as pdf:
        for line_product in line_products:
            line_config = line_product.config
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

            for stream_name, map_input in targets:
                output_stem = (
                    f"{observation_name}-{line_config.output_label}-{stream_name}"
                )
                fits_path = output_directory / f"{output_stem}-otf-cube-auto-bsl.fits"
                png_path = output_directory / f"{output_stem}-moment0-auto.png"
                scan_png_path = output_directory / f"{output_stem}-scan-region.png"
                print(
                    f"Gridding {stream_name} [{line_config.line_name}] ...",
                    flush=True,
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
                    vmin_kms=line_config.velocity_min_kms,
                    vmax_kms=line_config.velocity_max_kms,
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
                print(
                    f"Automatic 3-D line-free detection and baseline: "
                    f"{line_config.line_name}/{stream_name}",
                    flush=True,
                )
                linefree_config = map_baseline.LineFreeConfig(
                    mask_kind="voxel_3d",
                    auto_method="local_3d_poly",
                    auto_mask_profile="default",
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
                baseline_config = map_baseline.BaselineConfig(
                    poly_order=line_config.baseline_poly_order,
                    ripple=False,
                    robust=True,
                    robust_mode="selective",
                    voxel_solver="qr",
                )
                bundle = map_baseline.subtract_baseline_from_bundle(
                    gridded_bundle,
                    linefree_cfg=linefree_config,
                    linefree_mode="auto",
                    load_prior_from_input=False,
                    baseline_cfg=baseline_config,
                    add_qc_hdus=True,
                    update_mosaic_products=True,
                    gain_min=0.5,
                )
                finite_cube_count = int(
                    np.count_nonzero(np.isfinite(np.asarray(bundle.data)))
                )
                if finite_cube_count == 0:
                    raise RuntimeError(
                        "3次元ベースライン処理後のcubeに有限値がありません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                if "MOMENT0" not in getattr(bundle, "image_ext", {}):
                    raise RuntimeError(
                        "自動line-free検出後にMOMENT0が作られていません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                moment0 = np.asarray(bundle.image_ext["MOMENT0"])
                finite_moment0 = moment0[np.isfinite(moment0)]
                if (
                    finite_moment0.size == 0
                    or np.count_nonzero(finite_moment0) == 0
                ):
                    raise RuntimeError(
                        "自動信号検出後のMOMENT0に非ゼロの有限画素がありません: "
                        f"{line_config.line_name}/{stream_name}"
                    )
                map_3d.write_otf_bundle(
                    bundle,
                    str(fits_path),
                    overwrite=True,
                )
                plot_result = map_plotting.quicklook(
                    bundle,
                    ext="MOMENT0",
                    mode="identity",
                    cmap="inferno",
                    norm_mode="asinh",
                    title=(
                        f"{line_config.line_name} / {stream_name} "
                        "(auto-detected signal)"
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
                map_products.append(
                    OtfMapProduct(
                        line_name=line_config.line_name,
                        stream_name=stream_name,
                        bundle=bundle,
                        fits_path=fits_path,
                        png_path=png_path,
                        geometry=geometry,
                    )
                )
                print(f"Saved: {fits_path}")
                print(f"Saved: {png_path}")

    print(f"Saved: {pdf_path}")
    return map_products, pdf_path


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


def integration_times_seconds(table: Any) -> Any:
    """EXPOSURE/INTTIME/DURから行ごとの積分時間[s]を得る。

    列が無い場合や不正値は1.0とし、等重みとして扱う。
    """
    np, pd, _, _ = _import_analysis_dependencies()
    for column in ("EXPOSURE", "INTTIME", "DUR"):
        if column not in table.columns:
            continue
        values = pd.to_numeric(table[column], errors="coerce").to_numpy(dtype=float)
        valid = np.isfinite(values) & (values > 0.0)
        if valid.any():
            return np.where(valid, values, 1.0)
    return np.ones(len(table), dtype=float)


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

    metadata = row_spectral_wcs(scantable, row_index=0)
    try:
        crval1 = float(metadata["CRVAL1"])
        crpix1 = float(metadata.get("CRPIX1", 1.0))
        cdelt_axis = float(metadata["CDELT1"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(
            "SDFITSのCRVAL1/CDELT1/CRPIX1からスペクトル軸を作れません。"
        ) from error
    channel = np.arange(spectra.shape[1], dtype=float)
    spectral_axis = (
        crval1 + ((channel + 1.0) - crpix1) * cdelt_axis
    ) * scale

    left = spectra[:, :-1]
    right = spectra[:, 1:]
    valid_pair = np.isfinite(left) & np.isfinite(right)
    pair_areas = np.where(valid_pair, 0.5 * (left + right), 0.0)
    integrals = np.sum(pair_areas, axis=1) * widths
    integrals[~valid_pair.any(axis=1)] = np.nan
    return integrals, spectral_axis, display_unit


def calculate_if_diagnostics(scantable: Any) -> IfDiagnosticSeries:
    """1 IFの重み付き平均とスペクトル軸積分時系列を作る。"""
    np, _, _, _ = _import_analysis_dependencies()
    spectra = rectangular_spectral_data(scantable.data)
    if len(scantable.table) != spectra.shape[0]:
        raise RuntimeError(
            "SDFITSの観測tableとスペクトルの行数が一致しません。"
        )

    modes = observation_modes(scantable.table)
    exposure = integration_times_seconds(scantable.table)
    elapsed = elapsed_seconds_from_table(scantable.table)
    flagged = _flagged_rows(scantable.table)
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
    intensity_unit = _intensity_unit(scantable)
    return IfDiagnosticSeries(
        channel=np.arange(spectra.shape[1], dtype=int),
        spectral_axis=spectral_axis,
        spectral_axis_unit=spectral_axis_unit,
        elapsed_seconds=elapsed,
        modes=modes,
        weighted_mean_spectra=weighted_spectra,
        spectral_integrated_intensity=integrated,
        intensity_unit=intensity_unit,
        integrated_intensity_unit=f"{intensity_unit} {spectral_axis_unit}",
    )


def create_if_diagnostic_figure(
    product: ConversionProduct,
    diagnostic: IfDiagnosticSeries,
) -> Any:
    """1 IFの二段診断図を作成する。"""
    np, _, _, _ = _import_analysis_dependencies()
    try:
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise RuntimeError("SDFITSの作図にmatplotlibが必要です。") from error

    figure, (spectrum_axis, time_axis) = plt.subplots(
        2,
        1,
        figsize=(11.69, 8.27),
        constrained_layout=True,
    )
    figure.suptitle(f"{product.line_name} / {product.stream_name}")

    for mode, spectrum in diagnostic.weighted_mean_spectra.items():
        spectrum_axis.plot(
            diagnostic.channel,
            spectrum,
            linewidth=0.9,
            label=mode,
        )
    spectrum_axis.set_xlabel("Channel")
    spectrum_axis.set_ylabel(f"Exposure-weighted mean [{diagnostic.intensity_unit}]")
    spectrum_axis.set_title("Time-integrated spectrum")
    spectrum_axis.grid(True, alpha=0.3)
    spectrum_axis.legend(loc="best")

    for mode in diagnostic.weighted_mean_spectra:
        selected = (
            (diagnostic.modes == mode)
            & np.isfinite(diagnostic.elapsed_seconds)
            & np.isfinite(diagnostic.spectral_integrated_intensity)
        )
        if not selected.any():
            continue
        order = np.argsort(diagnostic.elapsed_seconds[selected])
        time_axis.scatter(
            diagnostic.elapsed_seconds[selected][order],
            diagnostic.spectral_integrated_intensity[selected][order],
            marker=".",
            s=7.0,
            label=mode,
        )
    time_axis.set_xlabel("Seconds from observation start")
    time_axis.set_ylabel(
        f"Spectral-axis-integrated intensity [{diagnostic.integrated_intensity_unit}]"
    )
    time_axis.set_title(
        f"Integrated time series ({diagnostic.spectral_axis_unit} axis)"
    )
    time_axis.grid(True, alpha=0.3)
    time_axis.legend(loc="best")
    return figure


def save_if_diagnostic_plots(
    products: Sequence[ConversionProduct],
    output_directory: Path,
    observation_name: str,
) -> tuple[Path, list[Path]]:
    """全IFの診断図を個別PNGと1つの複数ページPDFに保存する。"""
    try:
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError as error:
        raise RuntimeError("SDFITSの作図にmatplotlibが必要です。") from error

    if not products:
        raise RuntimeError("診断図を作れるSDFITSがありません。")
    output_directory.mkdir(parents=True, exist_ok=True)
    pdf_path = output_directory / f"{observation_name}-if-diagnostics.pdf"
    png_paths: list[Path] = []

    with PdfPages(pdf_path) as pdf:
        for product in products:
            print(
                f"Plotting {product.stream_name} [{product.line_name}] ...",
                flush=True,
            )
            scantable = read_diagnostic_scantable(product.path)
            diagnostic = calculate_if_diagnostics(scantable)
            figure = create_if_diagnostic_figure(product, diagnostic)
            config = LINE_REDUCTION_CONFIG_BY_NAME.get(product.line_name)
            line_label = (
                config.output_label
                if config is not None
                else product.line_name.replace("(", "_").replace(")", "").replace("/", "-")
            )
            png_path = output_directory / (
                f"{observation_name}-{line_label}-{product.stream_name}-diagnostics.png"
            )
            figure.savefig(png_path, dpi=160)
            pdf.savefig(figure)
            plt.close(figure)
            png_paths.append(png_path)
            print(f"Saved: {png_path}")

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
            "NANTEN2 rawデータをSDFITSへ変換し、Ta*校正、IF合成、"
            "診断図、OTFキューブと積分強度図まで作成します。"
            f"設定ファイルは実行ディレクトリの {CONFIG_FILENAME} を使用します。"
        )
    )
    parser.add_argument(
        "data_dir",
        type=Path,
        help="rawデータが格納されているディレクトリ",
    )
    parser.add_argument(
        "--stream",
        dest="stream_names",
        action="append",
        default=None,
        help=(
            "変換・解析するIF名（例: --stream 2LU）。複数回指定可能。"
            "省略時は利用可能な全IFを処理します。"
        ),
    )
    return parser.parse_args(argv)


def validate_inputs(data_dir: Path, config_path: Path) -> None:
    if not data_dir.exists():
        raise FileNotFoundError(f"rawデータディレクトリが存在しません: {data_dir}")
    if not data_dir.is_dir():
        raise NotADirectoryError(f"rawデータのパスがディレクトリではありません: {data_dir}")
    if not config_path.is_file():
        raise FileNotFoundError(
            "設定ファイルが実行ディレクトリに見つかりません: "
            f"{config_path}\n"
            f"{CONFIG_FILENAME} があるディレクトリで実行してください。"
        )
    if shutil.which("poetry") is None:
        raise FileNotFoundError(
            "poetryコマンドが見つかりません。Poetryを利用できる環境で実行してください。"
        )


def converter_command(
    data_dir: Path,
    config_path: Path,
    stream_name: str,
    output_path: Path,
    vlsrk_kms_slice: str | None,
    restfreq_ghz: float | None = None,
) -> list[str]:
    command = [
        "poetry",
        "run",
        "necst_v4_sdfits_converter",
        "--spectrometer-config",
        str(config_path),
    ]
    if restfreq_ghz is not None:
        command.extend(["--restfreq-ghz", str(restfreq_ghz)])
    if vlsrk_kms_slice is not None:
        command.extend(["--vlsrk-kms-slice", vlsrk_kms_slice])
    command.extend(
        ["--stream-name", stream_name, str(data_dir), "--out", str(output_path)]
    )
    return command


def spectral_table_inspection_command(data_dir: Path) -> list[str]:
    """raw内のspectral tableを列挙するconverter診断コマンドを作る。"""
    return [
        "poetry",
        "run",
        "necst_v4_sdfits_converter",
        "--inspect-spectral-time",
        "--inspect-spectral-time-all-streams",
        str(data_dir),
    ]


def inspect_available_spectral_tables(
    data_dir: Path,
    working_directory: Path,
    environment: dict[str, str],
) -> set[str]:
    """converterの診断機能を使い、raw内に実在するspectral table名を返す。"""
    result = subprocess.run(
        spectral_table_inspection_command(data_dir),
        cwd=working_directory,
        env=environment,
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        if result.stdout:
            print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="" if result.stderr.endswith("\n") else "\n")
        raise RuntimeError(
            "raw内のIF一覧を取得できませんでした "
            f"(終了コード: {result.returncode})"
        )

    # PoetryなどがJSONの前後にメッセージを出しても読み取れるようにする。
    json_start = result.stdout.find("{")
    json_end = result.stdout.rfind("}")
    if json_start < 0 or json_end < json_start:
        raise RuntimeError("IF一覧の診断結果にJSONが含まれていません。")
    try:
        report = json.loads(result.stdout[json_start : json_end + 1])
    except json.JSONDecodeError as error:
        raise RuntimeError(f"IF一覧の診断結果をJSONとして解釈できません: {error}") from error

    candidate_tables = {
        str(item["table"]).strip()
        for item in report.get("candidate_tables", [])
        if isinstance(item, dict) and str(item.get("table", "")).strip()
    }
    if not candidate_tables:
        raise RuntimeError(
            "raw内にspectral tableが一つも見つかりません。"
            "rawデータディレクトリの指定を確認してください。"
        )

    # table自体があってもrow数が0なら、IFデータなしとして扱う。
    # 読み取りエラーは欠測とは区別し、誤ってスキップせず停止する。
    available_tables: set[str] = set()
    for item in report.get("streams", []):
        if not isinstance(item, dict):
            continue
        table_name = str(item.get("table", "")).strip()
        if not table_name:
            continue
        if item.get("error"):
            raise RuntimeError(
                f"spectral table {table_name} の検査に失敗しました: {item['error']}"
            )
        try:
            nrow_total = int(item.get("nrow_total", 0))
        except (TypeError, ValueError):
            nrow_total = 0
        if nrow_total > 0:
            available_tables.add(table_name)

    if not available_tables:
        raise RuntimeError(
            "raw内のspectral tableにデータrowが一つもありません。"
            "rawデータディレクトリの指定を確認してください。"
        )
    return available_tables


def _strip_toml_comment(line: str) -> str:
    """引用符内の#は残し、TOMLの行末コメントだけを除く。"""
    quote: str | None = None
    escaped = False
    for index, character in enumerate(line):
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
            return line[:index]
    return line


def _parse_toml_string(value: str, *, key: str, line_number: int) -> str:
    """欠測判定に必要なTOML文字列値だけを読み取る。"""
    cleaned = _strip_toml_comment(value).strip()
    try:
        parsed = ast.literal_eval(cleaned)
    except (SyntaxError, ValueError) as error:
        raise RuntimeError(
            f"configの{line_number}行目にある {key} を文字列として読めません。"
        ) from error
    if not isinstance(parsed, str):
        raise RuntimeError(
            f"configの{line_number}行目にある {key} が文字列ではありません。"
        )
    return parsed.strip()


def _load_stream_table_bindings_without_tomllib(config_path: Path) -> dict[str, str]:
    """Python 3.10向けに必要なspectrometer scalarだけを抽出する。"""
    bindings: dict[str, str] = {}
    current: dict[str, str] | None = None
    accepting_scalar_fields = False

    def finish_current() -> None:
        if not current:
            return
        name = current.get("name", "").strip()
        if not name:
            return
        table_token = (
            current.get("db_table_name", "").strip()
            or current.get("db_stream_name", "").strip()
            or name
        )
        bindings[name] = table_token

    try:
        lines = config_path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        lines = config_path.read_text(encoding="utf-8-sig").splitlines()

    wanted_keys = {"name", "db_table_name", "db_stream_name"}
    for line_number, raw_line in enumerate(lines, start=1):
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line == "[[spectrometers]]":
            finish_current()
            current = {}
            accepting_scalar_fields = True
            continue
        if line.startswith("["):
            # [spectrometers.frequency_axis]などの子table内にある
            # 同名キーをstream本体の値と誤認しない。
            accepting_scalar_fields = False
            continue
        if current is None or not accepting_scalar_fields or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in wanted_keys:
            continue
        current[key] = _parse_toml_string(
            value,
            key=key,
            line_number=line_number,
        )
    finish_current()

    if not bindings:
        raise RuntimeError(
            "configから [[spectrometers]] 定義を読み取れません。"
        )
    return bindings


def load_stream_table_bindings(config_path: Path) -> dict[str, str]:
    """configのstream名から、raw内で期待するDB table名（または末尾名）を得る。"""
    if tomllib is None:
        return _load_stream_table_bindings_without_tomllib(config_path)
    try:
        with config_path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except tomllib.TOMLDecodeError as error:
        raise RuntimeError(f"設定ファイルをTOMLとして読み取れません: {error}") from error

    bindings: dict[str, str] = {}
    for stream in config.get("spectrometers", []):
        if not isinstance(stream, dict):
            continue
        name = str(stream.get("name", "")).strip()
        if not name:
            continue
        table_token = (
            str(stream.get("db_table_name", "")).strip()
            or str(stream.get("db_stream_name", "")).strip()
            or name
        )
        bindings[name] = table_token
    return bindings


def _table_token_exists(table_token: str, available_tables: set[str]) -> bool:
    """完全table名またはdb_stream_name末尾が候補tableに存在するか判定する。"""
    token = str(table_token).strip().rstrip("/")
    if not token:
        return False
    token_variants = {token, Path(token).name}
    for table_name in available_tables:
        table = str(table_name).strip()
        for variant in token_variants:
            if table == variant or table.endswith(f"-{variant}") or table.endswith(variant):
                return True
    return False


def find_missing_streams(
    data_dir: Path,
    config_path: Path,
    working_directory: Path,
    environment: dict[str, str],
) -> dict[str, str]:
    """config未定義またはrawにtableが無いstreamと理由を返す。"""
    available_tables = inspect_available_spectral_tables(
        data_dir=data_dir,
        working_directory=working_directory,
        environment=environment,
    )
    bindings = load_stream_table_bindings(config_path)
    # 13CO/C18Oで同じlower IFを使うため、stream名は重複を除いて調べる。
    target_streams = list(
        dict.fromkeys(
            name
            for group in CONVERSION_GROUPS
            for name in group.stream_names
        )
    )

    unavailable: dict[str, str] = {}
    for name in target_streams:
        if name not in bindings:
            unavailable[name] = "固定configにstream定義がありません"
        elif not _table_token_exists(bindings[name], available_tables):
            unavailable[name] = (
                f"raw内に対応table ({bindings[name]}) がありません"
            )
    return unavailable


def convert_all(
    data_dir: Path,
    working_directory: Path,
    selected_stream_names: Sequence[str] | None = None,
) -> list[ConversionProduct]:
    data_dir = data_dir.expanduser().resolve()
    working_directory = working_directory.resolve()
    config_path = working_directory / CONFIG_FILENAME
    output_directory = working_directory / OUTPUT_DIRECTORY

    validate_inputs(data_dir, config_path)
    output_directory.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["TELESCOPE"] = "NANTEN2"
    base_name = data_dir.name
    products: list[ConversionProduct] = []
    known_streams = {
        stream_name
        for group in CONVERSION_GROUPS
        for stream_name in group.stream_names
    }
    selected_streams = (
        None
        if not selected_stream_names
        else {str(name).strip().upper() for name in selected_stream_names}
    )
    if selected_streams is not None:
        unknown_streams = sorted(selected_streams - known_streams)
        if unknown_streams:
            raise ValueError(
                "未定義の --stream です: " + ", ".join(unknown_streams)
            )

    print("Inspecting available IF data ...", flush=True)
    missing_streams = find_missing_streams(
        data_dir=data_dir,
        config_path=config_path,
        working_directory=working_directory,
        environment=environment,
    )

    print(f"Raw data : {data_dir}")
    print(f"Config   : {config_path}")
    print(f"Output   : {output_directory}")
    print(f"Telescope: {environment['TELESCOPE']}")
    print("Site     : converter auto (raw/config)")
    print("RA/Dec   : converter config/default")
    if selected_streams is not None:
        print("Selected : " + ", ".join(sorted(selected_streams)))
    print("=============================")

    for group in CONVERSION_GROUPS:
        for stream_name in group.stream_names:
            if (
                selected_streams is not None
                and stream_name not in selected_streams
            ):
                continue
            if stream_name in missing_streams:
                print(
                    f"Skipping {stream_name} [{group.line_name}]: "
                    f"{missing_streams[stream_name]}。"
                )
                print("-----------------------------")
                continue

            output_path = output_directory / (
                f"{base_name}-{stream_name}{group.output_suffix}.fits"
            )
            command = converter_command(
                data_dir=data_dir,
                config_path=config_path,
                stream_name=stream_name,
                output_path=output_path,
                vlsrk_kms_slice=group.vlsrk_kms_slice,
                restfreq_ghz=group.restfreq_ghz,
            )

            print(f"Processing {stream_name} [{group.line_name}] ...", flush=True)
            subprocess.run(
                command,
                cwd=working_directory,
                env=environment,
                check=True,
            )
            products.append(
                ConversionProduct(
                    line_name=group.line_name,
                    stream_name=stream_name,
                    path=output_path,
                )
            )
            print(f"Saved: {output_path}")
            print("-----------------------------")

    if missing_streams:
        print("Skipped unavailable IFs: " + ", ".join(missing_streams))

    return products


def main(argv: Sequence[str] | None = None) -> int:
    """Compatibility alias for the maintained unified pipeline entry."""
    from nanten2_pipeline import main as unified_main

    print(
        "convert_orikl.py is a compatibility entry; dispatching to "
        "nanten2_pipeline.py.",
        flush=True,
    )
    return unified_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
