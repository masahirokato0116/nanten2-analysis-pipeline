#!/usr/bin/env python3
"""NANTEN2 rawデータをIFごとのSDFITSへ変換する。

既定では実行ディレクトリの
``12co-NANTEN2-multi_260331TO.conf`` を使用し、別観測期のconfigは
``--converter-config`` で明示してrawデータディレクトリを変換する。

raw内に存在しないIF、またはrow数0のIFは変換せずにスキップする。
その他の設定エラーや変換エラーは欠測と区別し、正常終了にはしない。
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final, Mapping, Sequence

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10以下
    tomllib = None


CONFIG_FILENAME: Final = "12co-NANTEN2-multi_260331TO.conf"
OUTPUT_DIRECTORY: Final = Path("data_test") / "fits_data"
CONVERTER_WRAPPER_REVISION: Final = "2026-10-26-parallel-if-conversion-v28"
CONVERSION_PLAN_SCHEMA_VERSION: Final = 2
CONVERTER_EXECUTABLE: Final = "necst_v4_sdfits_converter"
SPECTRAL_INSPECTION_PROGRESS_INTERVAL_SECONDS: Final = 30.0

# NANTEN2の観測地点は天体によらず固定。
# 緯度・経度は元解析notebookが読み込んだtrajectory CSVの保存値、
# 標高はNANTEN2公式ページのPampa la Bola観測地点（4865 m）による。
# https://astro.uni-koeln.de/en/observational-astrophysics/nanten2
NANTEN2_SITE_LAT_DEG: Final = -22.969956
NANTEN2_SITE_LON_DEG: Final = -67.703081
NANTEN2_SITE_ELEV_M: Final = 4865.0
NANTEN2_SITE: Final = (
    NANTEN2_SITE_LAT_DEG,
    NANTEN2_SITE_LON_DEG,
    NANTEN2_SITE_ELEV_M,
)

# Full mode exports every frequency-axis channel.  The analysis stage derives
# its exact common LSRK grid from the written SDFITS WCS/VFRAME.
FULL_CHANNEL_ROW_OVERHEAD_BYTES: Final = 16 * 1024
FULL_CHANNEL_PRODUCT_OVERHEAD_BYTES: Final = 1 << 20
C18O_RESTFREQ_GHZ: Final = 109.782173

CO12_2_1_IF_NAMES: Final = ("1LU",)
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

# 13CO(1-0)とC18O(1-0)は同じlower-sideband IFを使う。
# 3LLも候補に含め、rawに存在しなければ自動的にスキップする。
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


@dataclass(frozen=True)
class ConversionGroup:
    """同じ輝線・出力接尾辞を使うIF群。"""

    line_name: str
    stream_names: tuple[str, ...]
    output_suffix: str = ""
    restfreq_ghz: float | None = None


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


def positive_conversion_workers(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("conversion workersは1以上の整数で指定してください。")
    count = int(value)
    if count < 1:
        raise ValueError("conversion workersは1以上の整数で指定してください。")
    return count


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "NANTEN2 rawデータの各IFをSDFITSへ変換します。"
            f"既定では実行ディレクトリの {CONFIG_FILENAME} を使用します。"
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
            "変換するIF名（例: --stream 2LU）。複数回指定可能。"
            "省略時は利用可能な全IFを変換します。"
        ),
    )
    parser.add_argument(
        "--converter-config",
        "--config",
        dest="converter_config",
        type=Path,
        default=None,
        help=(
            "necst_v4_sdfits_converterへ渡すspectrometer config。"
            f"省略時は実行ディレクトリの{CONFIG_FILENAME}を使います。"
        ),
    )
    parser.add_argument(
        "--converter-runner",
        choices=("auto", "path", "poetry"),
        default="auto",
        help=(
            "変換器の起動方法。autoは有効環境の実行ファイルを優先し、"
            "次にpyprojectのあるPoetry環境を使います（既定: auto）。"
        ),
    )
    parser.add_argument(
        "--converter-channel-mode",
        choices=("full", "config"),
        default="full",
        help=(
            "SDFITSのスペクトル帯域。fullはconfigのnchan全体を"
            "CLIで明示し、config内のchannel_sliceを上書きします"
            "（既定）。configはconfigのsliceをそのまま使う"
            "容量制限時の明示モードです。"
        ),
    )
    parser.add_argument(
        "--conversion-workers", type=positive_conversion_workers, default=1,
        help="同時に変換するIF数（既定: 1）。同じIFの13CO/C18O共有変換は1枠。",
    )
    parser.add_argument(
        "--converter-command",
        default=None,
        help=(
            "変換器の明示的なコマンドprefix。例: "
            "'/path/to/python -m necst.necst_v4_sdfits_converter'。"
            "shellは介さず安全に分割し、--converter-runnerより優先します。"
        ),
    )
    parser.add_argument(
        "--velocity-range",
        nargs=2,
        type=float,
        metavar=("MIN_KMS", "MAX_KMS"),
        default=None,
        help="指定LSRK速度帯だけをSDFITSへ変換（端の補間用の小さな余白を含む）。configのsliceより優先。",
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help=(
            "変換を開始せず、raw table、対象IF、出力channel数、推定容量、"
            "空き容量、実行可否をJSONで表示します。"
        ),
    )
    return parser.parse_args(argv)



def toml_value(value: Any) -> str:
    """Lossless TOML inline values; only types returned by tomllib are accepted."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(key, ensure_ascii=False)} = {toml_value(item)}" for key, item in value.items()) + "}"
    raise TypeError(f"未対応のTOML値: {type(value).__name__}")


def config_without_channel_slices(source: bytes) -> tuple[str, list[str]]:
    import tomllib  # The converter's spectrometer-config mode also requires Python 3.11+.
    document = tomllib.loads(source.decode("utf-8-sig"))
    removed = []

    def remove(table: dict[str, Any], label: str) -> None:
        for key in ("channel_slice", "channel_slice_spec"):
            if key in table:
                table.pop(key)
                removed.append(f"{label}.{key}")

    remove(document, "root")
    remove(document.get("global", {}), "global")
    for index, stream in enumerate(document.get("spectrometers", [])):
        remove(stream, f"spectrometers[{index}]")
        remove(stream.get("frequency_axis", {}), f"spectrometers[{index}].frequency_axis")
    encoded = "\n".join(f"{json.dumps(key, ensure_ascii=False)} = {toml_value(value)}" for key, value in document.items()) + "\n"
    parsed = tomllib.loads(encoded)
    # Also handles TOML NaN and datetime values when checking the round trip.
    canonical = lambda value: json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    if canonical(parsed) != canonical(document):
        raise RuntimeError("速度切り出し用configの再変換で内容が変わりました。")
    return encoded, removed


def slice_channel_count(history: dict[str, str], stream: str, bounds: tuple[float, float], full_count: int) -> int:
    label = history.get("vlsrk_kms_slice_cli", "")
    match = re.fullmatch(r"\[\s*([^,]+),\s*([^\]]+)\]", label)
    if match is None:
        raise RuntimeError("変換後SDFITSに速度切り出しCLIの履歴がありません。")
    actual = tuple(float(value) for value in match.groups())
    if not all(math.isclose(left, right, rel_tol=0.0, abs_tol=1e-9) for left, right in zip(actual, bounds)):
        raise RuntimeError("変換後SDFITSの速度切り出し範囲が指定と一致しません。")
    records = [value for key, value in history.items()
               if key.startswith("vlsrk_slice_") and value.startswith(f"stream={stream};")]
    if len(records) != 1 or ";ref_mode=ON;" not in records[0]:
        raise RuntimeError("最初のONを基準にした一意な速度切り出し履歴がありません。")
    match = re.search(r";bounds=\(\s*(\d+),\s*(\d+)\);", records[0])
    if match is None:
        raise RuntimeError("速度切り出し履歴に元チャンネル範囲がありません。")
    start, stop = map(int, match.groups())
    if not 0 <= start < stop <= full_count:
        raise RuntimeError("速度切り出し後のチャンネル範囲が不正です。")
    return stop - start


def resolve_converter_config_path(
    requested: Path | None,
    *,
    working_directory: Path,
) -> Path:
    """Resolve the explicitly selected or backward-compatible config path."""
    if requested is None:
        candidate = working_directory / CONFIG_FILENAME
    else:
        candidate = requested.expanduser()
        if not candidate.is_absolute():
            candidate = working_directory / candidate
    return candidate.resolve()


def validated_conversion_velocity_range(values: Sequence[float] | None) -> tuple[float, float] | None:
    if values is None:
        return None
    if (len(values) != 2 or not all(math.isfinite(float(value)) for value in values)
            or float(values[0]) >= float(values[1])):
        raise ValueError("--velocity-rangeは有限の MIN < MAX で指定してください。")
    return float(values[0]), float(values[1])


def velocity_slice_config_path(source: Path, output_directory: Path, observation: str) -> Path:
    encoded, _ = config_without_channel_slices(source.read_bytes())
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
    return output_directory / f"{observation}-velocity-{digest}.conf"


def prepare_velocity_slice_config(source: Path, output_directory: Path, observation: str) -> Path:
    """Keep the original config and a permanent, content-addressed effective copy."""
    encoded, _ = config_without_channel_slices(source.read_bytes())
    target = velocity_slice_config_path(source, output_directory, observation)
    if target.exists():
        if target.read_text(encoding="utf-8") != encoded:
            raise RuntimeError(f"速度切り出し用configの内容が一致しません: {target}")
    else:
        staging = target.with_name(f".{target.name}.staging-{uuid.uuid4().hex}")
        try:
            staging.write_text(encoded, encoding="utf-8")
            staging.replace(target)
        finally:
            staging.unlink(missing_ok=True)
    return target


def padded_conversion_velocity_range(
    config_path: Path, group: ConversionGroup, stream_name: str,
    requested: tuple[float, float],
) -> tuple[float, float]:
    """Include native channel quantization and the analyzer's two-channel guard."""
    if tomllib is None:
        raise RuntimeError("速度切り出し変換にはPython 3.11以上が必要です。")
    import analyze_existing_sdfits_test as analyzer

    config = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
    stream = next(item for item in config["spectrometers"] if item.get("name") == stream_name)
    axis = stream["frequency_axis"]
    nchan = int(axis["nchan"])
    if "cdelt1_hz" in axis:
        spacing_hz = abs(float(axis["cdelt1_hz"]))
    elif "channel_spacing_hz" in axis:
        spacing_hz = abs(float(axis["channel_spacing_hz"]))
    else:
        divisor = nchan if str(axis.get("channel_origin", "edge")) == "edge" else max(nchan - 1, 1)
        spacing_hz = abs(float(axis["band_stop_hz"]) - float(axis["band_start_hz"])) / divisor
    rest_hz = (group.restfreq_ghz * 1e9 if group.restfreq_ghz is not None else
               float(axis["restfreq_hz"]) if "restfreq_hz" in axis else
               float(axis["restfreq_ghz"]) * 1e9)
    if not (math.isfinite(spacing_hz) and spacing_hz > 0 and math.isfinite(rest_hz) and rest_hz > 0):
        raise ValueError(f"速度切り出し用の周波数幅・静止周波数が不正です: {stream_name}")
    native_step = 299792.458 * spacing_hz / rest_hz
    output_step = analyzer.LINE_REDUCTION_CONFIG_BY_NAME[group.line_name].velocity_step_kms
    # Two native channels for center selection/interpolation, two output channels
    # for the existing edge guard, plus two for output-grid rounding/interpolation.
    margin = 2 * native_step + (analyzer.AUTO_VELOCITY_EDGE_GUARD_CHANNELS + 2) * output_step
    return requested[0] - margin, requested[1] + margin


def velocity_slice_product_policy(
    path: Path, *, config_path: Path, line_name: str, stream_name: str,
    requested: tuple[float, float],
) -> dict[str, object]:
    from astropy.io import fits

    group = next(group for group in CONVERSION_GROUPS if group.line_name == line_name)
    bounds = padded_conversion_velocity_range(config_path, group, stream_name, requested)
    full_count = load_stream_channel_counts(config_path)[stream_name]
    with fits.open(path, mode="readonly", memmap=True) as hdul:
        history = _history_from_hdul(hdul)
    count = slice_channel_count(history, stream_name, bounds, full_count)
    return {"requested_velocity_range_kms": list(requested),
            "conversion_velocity_range_kms": list(bounds),
            "reference": "first ON per stream", "full_channel_count": full_count,
            "output_channel_count": count,
            "history": {key: value for key, value in history.items() if key.startswith("vlsrk_")}}


def validate_inputs(data_dir: Path, config_path: Path) -> None:
    if not data_dir.exists():
        raise FileNotFoundError(f"rawデータディレクトリが存在しません: {data_dir}")
    if not data_dir.is_dir():
        raise NotADirectoryError(f"rawデータのパスがディレクトリではありません: {data_dir}")
    if not config_path.is_file():
        raise FileNotFoundError(
            "変換用spectrometer configが見つかりません: "
            f"{config_path}\n"
            f"別の設定を使う場合は--converter-configで指定してください。"
        )


def raw_dataset_inventory(data_dir: Path) -> dict[str, object]:
    """Fingerprint raw identity using relative paths and cheap metadata."""
    resolved_root = data_dir.expanduser().resolve()
    if not resolved_root.is_dir():
        raise NotADirectoryError(
            f"rawデータディレクトリがありません: {resolved_root}"
        )
    all_files = sorted(
        (path for path in resolved_root.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(resolved_root).as_posix(),
    )
    config_sources = sorted(resolved_root.glob("*_config.toml"))

    def is_redundant_converter_sidecar(path: Path) -> bool:
        candidate_sources: list[Path] = []
        if path.parent == resolved_root and path.name == "config.toml":
            candidate_sources.extend(config_sources)
        elif path.parent == resolved_root and path.suffix == ".obs":
            source = path.with_suffix(".toml")
            if source.name not in {
                "config.toml",
                "device_setting.toml",
                "pointing_param.toml",
            }:
                candidate_sources.append(source)
        try:
            path_stat = path.stat()
            return any(
                source.is_file()
                and source.stat().st_size == path_stat.st_size
                and source.read_bytes() == path.read_bytes()
                for source in candidate_sources
            )
        except OSError:
            return False

    files = [
        path for path in all_files if not is_redundant_converter_sidecar(path)
    ]
    digest = hashlib.sha256()
    total_size = 0
    newest_mtime_ns = 0
    for path in files:
        relative_path = path.relative_to(resolved_root).as_posix()
        stat = path.stat()
        size = int(stat.st_size)
        mtime_ns = int(stat.st_mtime_ns)
        total_size += size
        newest_mtime_ns = max(newest_mtime_ns, mtime_ns)
        digest.update(relative_path.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(mtime_ns).encode("ascii"))
        digest.update(b"\n")
    return {
        "algorithm": (
            "sha256(nonredundant_relative_path\\0size\\0mtime_ns\\n); "
            "exclude byte-identical converter-derived config.toml/*.obs"
        ),
        "file_count": len(files),
        "total_size_bytes": total_size,
        "newest_mtime_ns": newest_mtime_ns,
        "digest": digest.hexdigest(),
    }


def converter_config_fingerprint(config_path: Path) -> dict[str, object]:
    """Return content and metadata identity for one converter config."""
    stat = config_path.stat()
    return {
        "path": str(config_path),
        "size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
    }


def validate_output_directory_separation(
    *,
    data_dir: Path,
    output_directory: Path,
) -> None:
    """Prevent pipeline outputs from mutating the raw input inventory."""
    resolved_raw = data_dir.expanduser().resolve()
    resolved_output = output_directory.expanduser().resolve()
    if resolved_output == resolved_raw or resolved_raw in resolved_output.parents:
        raise ValueError(
            "SDFITS出力先をrawデータディレクトリ内に置けません: "
            f"raw={resolved_raw}, output={resolved_output}"
        )


def _nearest_pyproject(working_directory: Path) -> Path | None:
    """Return the pyproject Poetry itself would discover from this cwd."""
    current = working_directory.expanduser().resolve()
    for directory in (current, *current.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def resolve_converter_command_prefix(
    *,
    working_directory: Path,
    runner: str = "auto",
    explicit_command: str | None = None,
) -> tuple[str, ...]:
    """Select a converter already on PATH or a valid Poetry project."""
    if explicit_command is not None:
        try:
            command = tuple(shlex.split(str(explicit_command)))
        except ValueError as error:
            raise ValueError(
                "--converter-commandの引用符を解釈できません: "
                f"{explicit_command!r}"
            ) from error
        if not command:
            raise ValueError("--converter-commandが空です。")
        executable = shutil.which(command[0])
        if executable is None:
            candidate = Path(command[0]).expanduser()
            if not candidate.is_absolute():
                candidate = working_directory / candidate
            # Do not resolve symlinks here.  A venv's ``bin/python`` normally
            # points at the base interpreter, but invoking the symlink path is
            # what activates that venv's sys.prefix and site-packages.
            candidate = Path(os.path.abspath(candidate))
            if not candidate.is_file():
                raise FileNotFoundError(
                    "--converter-commandの実行ファイルがありません: "
                    f"{candidate}"
                )
            if not os.access(candidate, os.X_OK):
                raise PermissionError(
                    "--converter-commandの先頭は実行可能ファイルでは"
                    f"ありません: {candidate}"
                )
            executable = str(candidate)
        executable_path = Path(executable).expanduser()
        if not executable_path.is_absolute():
            executable_path = working_directory / executable_path
        return (
            str(Path(os.path.abspath(executable_path))),
            *command[1:],
        )

    normalized = str(runner).strip().lower()
    if normalized not in {"auto", "path", "poetry"}:
        raise ValueError(f"未対応のconverter runnerです: {runner!r}")
    executable_path = shutil.which(CONVERTER_EXECUTABLE)
    if normalized in {"auto", "path"} and executable_path is not None:
        return (str(Path(executable_path).expanduser().resolve()),)
    if normalized == "path":
        raise FileNotFoundError(
            f"{CONVERTER_EXECUTABLE} がPATHにありません。"
            "依存環境を有効化するか--converter-runner poetryを使って"
            "ください。"
        )

    poetry_path = shutil.which("poetry")
    pyproject_path = _nearest_pyproject(working_directory)
    if poetry_path is not None and pyproject_path is not None:
        return (
            str(Path(poetry_path).expanduser().resolve()),
            "run",
            CONVERTER_EXECUTABLE,
        )
    if normalized == "poetry" and poetry_path is None:
        raise FileNotFoundError(
            "--converter-runner poetryを指定しましたがpoetryがPATHに"
            "ありません。"
        )
    if normalized == "poetry" and pyproject_path is None:
        raise FileNotFoundError(
            "--converter-runner poetryを指定しましたが、実行ディレクトリ"
            "または親ディレクトリにpyproject.tomlがありません: "
            f"{working_directory}"
        )
    raise FileNotFoundError(
        f"{CONVERTER_EXECUTABLE} がPATHになく、実行ディレクトリまたは"
        "親ディレクトリにPoetry用pyproject.tomlもありません。"
        "依存環境を有効化して実行ファイルをPATHへ追加するか、"
        "Poetry projectから実行してください。"
    )


def preflight_converter_command(
    command_prefix: Sequence[str],
    *,
    working_directory: Path,
    announce: bool = True,
) -> None:
    """Prove the selected environment can start the converter CLI."""
    if not command_prefix:
        raise ValueError("converter command prefixが空です。")
    command = [*map(str, command_prefix), "--help"]
    try:
        result = subprocess.run(
            command,
            cwd=working_directory,
            check=False,
            text=True,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(
            "変換器CLIの起動前検査に失敗しました: "
            + " ".join(command)
        ) from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            "変換器CLIが--helpを正常終了できません: "
            f"command={' '.join(command)}, returncode={result.returncode}, "
            f"detail={detail[:1000]!r}"
        )
    if announce:
        print(
            "Converter runner preflight passed: "
            + " ".join(map(str, command_prefix)),
            flush=True,
        )


def converter_command(
    data_dir: Path,
    config_path: Path,
    stream_name: str,
    output_path: Path,
    vlsrk_kms_slice: str | None = None,
    restfreq_ghz: float | None = None,
    command_prefix: Sequence[str] = (CONVERTER_EXECUTABLE,),
    channel_slice: str | None = None,
) -> list[str]:
    if not command_prefix:
        raise ValueError("converter command prefixが空です。")
    if vlsrk_kms_slice is not None and channel_slice is not None:
        raise ValueError(
            "converterのvlsrk_kms_sliceとchannel_sliceは同時に指定できません。"
        )
    command = [
        *map(str, command_prefix),
        "--spectrometer-config",
        str(config_path),
        "--site-lat",
        str(NANTEN2_SITE_LAT_DEG),
        "--site-lon",
        str(NANTEN2_SITE_LON_DEG),
        "--site-elev",
        str(NANTEN2_SITE_ELEV_M),
    ]
    if restfreq_ghz is not None:
        command.extend(["--restfreq-ghz", str(restfreq_ghz)])
    if vlsrk_kms_slice is not None:
        command.extend(["--vlsrk-kms-slice", vlsrk_kms_slice])
    if channel_slice is not None:
        command.extend(["--channel-slice", channel_slice])
    command.extend(
        ["--stream-name", stream_name, str(data_dir), "--out", str(output_path)]
    )
    return command


# convert_allの後方互換引数 ``converter_command`` と名前が重なっても
# 呼び出せる、内部用の明示的な別名。
build_converter_command = converter_command


class ConversionProcessControl:
    """Cancel a batch without leaving converter processes writing into staging."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.log_lock = threading.Lock()
        self.cancelled = False
        self.processes: set[subprocess.Popen] = set()

    def start(self, command: Sequence[str], **kwargs: Any) -> subprocess.Popen:
        # Hold the lock across Popen and registration so cancellation cannot miss
        # a worker that has checked the flag but has not yet launched its child.
        with self.lock:
            if self.cancelled:
                raise RuntimeError("IF変換バッチは中断されています。")
            process = subprocess.Popen(list(command), **kwargs)
            self.processes.add(process)
            return process

    def discard(self, process: subprocess.Popen) -> None:
        with self.lock:
            self.processes.discard(process)

    def cancel(self) -> None:
        with self.lock:
            self.cancelled = True
            for process in self.processes:
                if process.poll() is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass

    def emit(self, prefix: str, line: str) -> None:
        with self.log_lock:
            print(f"[{prefix}] {line}", end="", flush=True)


def run_converter_with_live_log(
    command: Sequence[str],
    *,
    working_directory: Path,
    environment: dict[str, str],
    process_control: ConversionProcessControl | None = None,
    log_prefix: str = "converter",
) -> str:
    """Run one conversion while both displaying and retaining its log."""
    run_environment = environment.copy()
    run_environment.setdefault("PYTHONUNBUFFERED", "1")
    launch = subprocess.Popen if process_control is None else process_control.start
    process = launch(
        list(command),
        cwd=working_directory,
        env=run_environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    if process.stdout is None:  # pragma: no cover - subprocess contract guard
        raise RuntimeError("変換器の標準出力を取得できません。")

    output_lines: list[str] = []
    try:
        for line in process.stdout:
            if process_control is None:
                print(line, end="", flush=True)
            else:
                process_control.emit(log_prefix, line)
            output_lines.append(line)
        returncode = process.wait()
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        process.stdout.close()
        if process_control is not None:
            process_control.discard(process)
    if returncode != 0:
        raise subprocess.CalledProcessError(returncode, list(command))
    return "".join(output_lines)


def run_paired_converter_with_live_log(
    commands: Sequence[Sequence[str]], *, command_prefix: Sequence[str],
    data_dir: Path, config_path: Path, working_directory: Path,
    environment: dict[str, str],
    process_control: ConversionProcessControl | None = None,
    log_prefix: str = "converter",
) -> str:
    """Keep one IF's raw arrays/common calculations alive for its two lines."""
    from nanten2_raw_diagnostics import worker_command

    if len(commands) != 2 or any(list(command[:len(command_prefix)]) != list(command_prefix)
                                 for command in commands):
        raise ValueError("共有変換には同じ変換器の2コマンドが必要です。")
    with tempfile.TemporaryDirectory(prefix="nanten2-shared-conversion-") as temporary:
        root = Path(temporary)
        requests = root / "products.json"
        requests.write_text(json.dumps([
            {"arguments": list(command[len(command_prefix):])} for command in commands
        ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        command = worker_command(command_prefix, raw=data_dir, config=config_path,
                                 cache=root / "unused", selected_streams=None)
        return run_converter_with_live_log(
            [*command, "--convert-pair", str(requests)],
            working_directory=working_directory, environment=environment,
            **({"process_control": process_control, "log_prefix": log_prefix}
               if process_control is not None else {}),
        )


def conversion_jobs(plans: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Pair only 13CO/C18O products of the same physical lower IF."""
    pairs: dict[str, dict[str, dict[str, Any]]] = {}
    for plan in plans:
        if plan["group"].line_name in {"13CO(1-0)", "C18O(1-0)"}:
            pairs.setdefault(plan["stream_name"], {})[plan["group"].line_name] = plan
    jobs, done = [], set()
    for plan in plans:
        identity = (plan["group"].line_name, plan["stream_name"])
        if identity in done:
            continue
        pair = pairs.get(plan["stream_name"], {})
        job = ([pair["13CO(1-0)"], pair["C18O(1-0)"]]
               if plan["group"].line_name in pair and len(pair) == 2 else [plan])
        jobs.append(job)
        done.update((item["group"].line_name, item["stream_name"]) for item in job)
    return jobs


def execute_conversion_jobs(
    jobs: Sequence[list[dict[str, Any]]], *, conversion_workers: int,
    run_job: Callable[[list[dict[str, Any]], ConversionProcessControl | None], str],
    validate_job: Callable[[list[dict[str, Any]], str], None],
) -> None:
    """Run bounded subprocess jobs; validate in the parent before publication.

    Only subprocess orchestration uses threads. Each shared-cache converter has
    its own Python process. On any failure, reap every child before returning to
    the caller's staging cleanup, including failure during parent validation.
    """
    workers = min(positive_conversion_workers(conversion_workers), len(jobs))
    if workers <= 1:
        for job in jobs:
            validate_job(job, run_job(job, None))
        return
    control = ConversionProcessControl()
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sdfits")
    pending: dict[Any, list[dict[str, Any]]] = {}
    remaining = iter(jobs)

    def fill() -> None:
        while len(pending) < workers:
            job = next(remaining, None)
            if job is None:
                break
            pending[executor.submit(run_job, job, control)] = job

    try:
        fill()
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            # Surface conversion failures before doing parent-side validation.
            results = [(pending[future], future.result()) for future in completed]
            for future in completed:
                pending.pop(future)
            for job, log in results:
                validate_job(job, log)
            fill()
    except BaseException:
        control.cancel()
        for future in pending:
            future.cancel()
        raise
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


def converter_site_sources(log_text: str) -> tuple[str, str, str] | None:
    """Extract lat/lon/elevation provenance reported by the converter."""
    matches = re.findall(
        r"sources:\s*lat=([A-Za-z0-9_-]+),\s*"
        r"lon=([A-Za-z0-9_-]+),\s*"
        r"elev=([A-Za-z0-9_-]+)",
        log_text,
        flags=re.IGNORECASE,
    )
    if not matches:
        return None
    lat_source, lon_source, elev_source = matches[-1]
    return (
        lat_source.lower(),
        lon_source.lower(),
        elev_source.lower(),
    )


def history_site_sources(
    history: dict[str, str],
) -> tuple[str, str, str] | None:
    """Extract site provenance from the converter's HISTORY extension."""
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
    return tuple(part.lower() for part in match.groups())  # type: ignore[return-value]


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


def _header_float(headers: Sequence[object], keys: Sequence[str]) -> float | None:
    """Return the first finite numeric value found in FITS headers."""
    import math

    for header in headers:
        for key in keys:
            value = header.get(key)  # type: ignore[attr-defined]
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                return number
    return None


def inspect_converted_sdfits_coordinates(
    output_path: Path,
    *,
    stream_name: str,
    line_name: str,
    expected_site: tuple[float, float, float],
    expected_channel_count: int | None = None,
) -> dict[str, str]:
    """Validate spectral width and print site/ON-coordinate diagnostics."""
    try:
        import numpy as np
        from astropy.io import fits
    except ImportError as error:
        raise RuntimeError(
            "変換後SDFITSの座標検査にはNumPyとAstropyが必要です。"
            " `poetry run python nanten2_sdfits_converter.py ...` "
            "として実行してください。"
        ) from error

    try:
        with fits.open(
            output_path,
            mode="readonly",
            memmap=True,
            lazy_load_hdus=True,
        ) as hdul:
            required_columns = {"DATA", "RA", "DEC"}
            table_hdu = next(
                (
                    hdu
                    for hdu in hdul
                    if str(hdu.header.get("XTENSION", "")).strip().upper()
                    == "BINTABLE"
                    and required_columns.issubset(
                        {
                            str(name).strip().upper()
                            for name in (getattr(hdu.columns, "names", ()) or ())
                        }
                    )
                ),
                None,
            )
            if table_hdu is None or table_hdu.data is None:
                raise RuntimeError(
                    "変換後SDFITSにDATA/RA/DEC列を持つspectral "
                    f"binary tableがありません: {output_path}"
                )
            names = {
                str(name).strip().upper()
                for name in (table_hdu.data.dtype.names or ())
            }
            spectral_data = table_hdu.data["DATA"]
            if getattr(spectral_data, "ndim", 0) != 2:
                raise RuntimeError(
                    "変換後SDFITSのDATA列が固定channel数の2次元"
                    f"配列ではありません: {output_path}; "
                    f"shape={getattr(spectral_data, 'shape', None)!r}"
                )
            actual_channel_count = int(spectral_data.shape[1])
            if actual_channel_count <= 0:
                raise RuntimeError(
                    f"変換後SDFITSのDATA channel数が0です: {output_path}"
                )
            if (
                expected_channel_count is not None
                and actual_channel_count != expected_channel_count
            ):
                raise RuntimeError(
                    "全channel変換後SDFITSのDATA channel数がconfigの"
                    f"frequency_axis.nchanと一致しません: {output_path}; "
                    f"actual={actual_channel_count}, "
                    f"expected={expected_channel_count}"
                )

            headers = (hdul[0].header, table_hdu.header)
            site_lat = _header_float(headers, ("SITELAT", "SITE_LAT"))
            site_lon = _header_float(
                headers,
                ("SITELON", "SITELONG", "SITE_LON"),
            )
            site_elev = _header_float(
                headers,
                ("SITEELEV", "SITE_ELEV"),
            )
            history = _history_from_hdul(hdul)

            ra = np.asarray(table_hdu.data["RA"], dtype=float)
            dec = np.asarray(table_hdu.data["DEC"], dtype=float)
            use = np.isfinite(ra) & np.isfinite(dec)
            selection = "finite rows"
            if "OBSMODE" in names:
                modes = np.asarray(
                    [
                        (
                            value.decode(errors="replace")
                            if isinstance(value, (bytes, bytearray))
                            else str(value)
                        )
                        .strip()
                        .upper()
                        for value in table_hdu.data["OBSMODE"]
                    ],
                    dtype=object,
                )
                on_rows = modes == "ON"
                if np.any(on_rows):
                    use &= on_rows
                    selection = "ON rows"
            if "FLAGROW" in names:
                use &= ~np.asarray(table_hdu.data["FLAGROW"], dtype=bool)
                selection += ", FLAGROW excluded"
            if not np.any(use):
                raise RuntimeError(
                    f"変換後SDFITSに検査可能なRA/DECがありません: {output_path}"
                )

            ra_values = ra[use]
            dec_values = dec[use]
            row_count = int(np.count_nonzero(use))
            ra_summary = (
                float(np.min(ra_values)),
                float(np.median(ra_values)),
                float(np.max(ra_values)),
            )
            dec_summary = (
                float(np.min(dec_values)),
                float(np.median(dec_values)),
                float(np.max(dec_values)),
            )
            horizontal_match_summary = None
            if {"AZIMUTH", "ELEVATIO"}.issubset(names):
                azimuth = np.asarray(
                    table_hdu.data["AZIMUTH"],
                    dtype=float,
                )
                elevation = np.asarray(
                    table_hdu.data["ELEVATIO"],
                    dtype=float,
                )
                horizontal_use = (
                    use
                    & np.isfinite(azimuth)
                    & np.isfinite(elevation)
                )
                if np.count_nonzero(horizontal_use) >= 10:
                    ra_az_difference = np.abs(
                        (
                            (
                                ra[horizontal_use]
                                - azimuth[horizontal_use]
                                + 180.0
                            )
                            % 360.0
                        )
                        - 180.0
                    )
                    dec_el_difference = np.abs(
                        dec[horizontal_use] - elevation[horizontal_use]
                    )
                    horizontal_match_summary = (
                        float(np.median(ra_az_difference)),
                        float(np.percentile(ra_az_difference, 95.0)),
                        float(np.median(dec_el_difference)),
                        float(np.percentile(dec_el_difference, 95.0)),
                    )
    except OSError as error:
        raise RuntimeError(
            f"変換後SDFITSを座標検査のために開けません: {output_path}"
        ) from error

    expected_lat, expected_lon, expected_elev = expected_site
    missing_site_values = [
        name
        for name, value in (
            ("latitude", site_lat),
            ("longitude", site_lon),
            ("elevation", site_elev),
        )
        if value is None
    ]
    if missing_site_values:
        raise RuntimeError(
            "変換後SDFITS headerに観測地点が完全には保存されていません: "
            + ", ".join(missing_site_values)
        )
    assert site_lat is not None
    assert site_lon is not None
    assert site_elev is not None
    if (
        abs(site_lat - expected_lat) > 1.0e-6
        or abs(site_lon - expected_lon) > 1.0e-6
        or abs(site_elev - expected_elev) > 0.1
    ):
        raise RuntimeError(
            "変換後SDFITS headerの観測地点が指定したNANTEN2地点と"
            "一致しません: "
            f"header=({site_lat}, {site_lon}, {site_elev}), "
            f"expected=({expected_lat}, {expected_lon}, {expected_elev})"
        )

    print(
        f"Conversion coordinate QC [{line_name}/{stream_name}]: "
        f"rows={row_count} ({selection}); channels={actual_channel_count}; "
        f"site header=(lat={site_lat}, lon={site_lon}, elev={site_elev}); "
        "RA min/median/max="
        f"{ra_summary[0]:.8f}/{ra_summary[1]:.8f}/{ra_summary[2]:.8f} deg; "
        "Dec min/median/max="
        f"{dec_summary[0]:.8f}/{dec_summary[1]:.8f}/{dec_summary[2]:.8f} deg",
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
            "Conversion SDFITS provenance: " + "; ".join(provenance),
            flush=True,
        )
    else:
        print(
            "Warning: SDFITSに変換条件のHISTORYがありません。",
            file=sys.stderr,
            flush=True,
        )
    if horizontal_match_summary is not None:
        print(
            "Conversion coordinate-frame QC: "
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
            print(
                "Warning: RA/DECがAZIMUTH/ELEVATIOと実質的に同一です。"
                "天球座標へ変換されず、水平座標がRA/Dec列に入った可能性が"
                "あります。",
                file=sys.stderr,
                flush=True,
            )
    return history


def validate_converter_site_provenance(
    log_text: str,
    history: dict[str, str],
    *,
    expected_sources: tuple[str, str, str],
) -> None:
    """Reject silent fallback to the converter's unrelated built-in site."""
    log_sources = converter_site_sources(log_text)
    fits_sources = history_site_sources(history)
    if (
        log_sources is not None
        and fits_sources is not None
        and log_sources != fits_sources
    ):
        raise RuntimeError(
            "変換ログとSDFITS HISTORYで観測地点の取得元が一致しません: "
            f"log={log_sources}, SDFITS={fits_sources}"
        )
    sources = fits_sources if fits_sources is not None else log_sources
    if sources is None:
        print(
            "Warning: converter logとSDFITS HISTORYに観測地点の取得元が"
            "ありません。SDFITS headerの地点は表示しましたが、raw由来か"
            "確認できません。",
            file=sys.stderr,
            flush=True,
        )
        return
    print(
        "Conversion site provenance: "
        f"lat={sources[0]}, lon={sources[1]}, elev={sources[2]} "
        f"(source={'SDFITS HISTORY' if fits_sources is not None else 'log'})",
        flush=True,
    )
    if sources != expected_sources:
        raise RuntimeError(
            "変換器が指定したNANTEN2地点を期待した経路で使用していません: "
            f"actual={sources}, expected={expected_sources}"
        )
    if "default" in sources:
        raise RuntimeError(
            "変換器が観測地点をraw/configから取得できず、内蔵defaultへ"
            "フォールバックしました。天体座標が誤るため、このSDFITSは"
            "解析に使用しません。変換ログに表示されたraw設定ファイルを"
            "確認してください。"
        )


def spectral_table_inspection_command(
    data_dir: Path,
    *,
    command_prefix: Sequence[str] = (CONVERTER_EXECUTABLE,),
) -> list[str]:
    """raw内のspectral tableを列挙するconverter診断コマンド。"""
    return [
        *map(str, command_prefix),
        "--inspect-spectral-time",
        "--inspect-spectral-time-all-streams",
        str(data_dir),
    ]


def _run_spectral_table_inspection(
    command: Sequence[str],
    *,
    working_directory: Path,
    environment: dict[str, str],
    progress: Callable[[str], None] | None,
) -> subprocess.CompletedProcess[str]:
    """Capture the JSON report while making long raw reads visible."""
    if progress is None:
        return subprocess.run(
            command,
            cwd=working_directory,
            env=environment,
            check=False,
            text=True,
            capture_output=True,
        )
    started = time.monotonic()
    with subprocess.Popen(
        command,
        cwd=working_directory,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        try:
            progress(f"raw IF検査を起動しました (PID={process.pid})。結果は検査完了後に取得します。")
            while True:
                try:
                    stdout, stderr = process.communicate(
                        timeout=SPECTRAL_INSPECTION_PROGRESS_INTERVAL_SECONDS,
                    )
                    break
                except subprocess.TimeoutExpired:
                    progress(
                        "raw IF検査の完了待ち: "
                        f"経過 {time.monotonic() - started:.0f} 秒, PID={process.pid}。"
                        "対象IFのrawスペクトル読込みには時間がかかる場合があります。"
                    )
        except BaseException:
            process.kill()
            process.communicate()
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def inspect_available_spectral_tables(
    data_dir: Path,
    working_directory: Path,
    environment: dict[str, str],
    command_prefix: Sequence[str] = (CONVERTER_EXECUTABLE,),
    progress: Callable[[str], None] | None = None,
    raw_diagnostic_directory: Path | None = None,
    config_path: Path | None = None,
    selected_streams: Sequence[str] | None = None,
) -> dict[str, int]:
    """Return non-empty raw spectral table names and exact row counts."""
    if raw_diagnostic_directory is not None or selected_streams:
        from nanten2_raw_diagnostics import worker_command

        if config_path is None:
            raise ValueError("RAW診断の事前集計にはconfigが必要です。")
        command = worker_command(command_prefix, raw=data_dir, config=config_path,
                                 cache=raw_diagnostic_directory,
                                 selected_streams=selected_streams)
    else:
        command = spectral_table_inspection_command(data_dir, command_prefix=command_prefix)
    if progress and selected_streams:
        progress("RAW検査対象IF: " + ", ".join(selected_streams))
    result = _run_spectral_table_inspection(
        command,
        working_directory=working_directory,
        environment=environment,
        progress=progress,
    )
    if result.returncode != 0:
        if result.stdout:
            print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
        if result.stderr:
            print(
                result.stderr,
                file=sys.stderr,
                end="" if result.stderr.endswith("\n") else "\n",
            )
        raise RuntimeError(
            "raw内のIF一覧を取得できません "
            f"(終了コード: {result.returncode})"
        )

    # PoetryのメッセージがJSONの前後に出ても読み取る。
    json_start = result.stdout.find("{")
    json_end = result.stdout.rfind("}")
    if json_start < 0 or json_end < json_start:
        raise RuntimeError("IF一覧の診断結果にJSONが含まれていません。")
    try:
        report = json.loads(result.stdout[json_start : json_end + 1])
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"IF一覧の診断結果をJSONとして解釈できません: {error}"
        ) from error

    candidate_tables = {
        str(item["table"]).strip()
        for item in report.get("candidate_tables", [])
        if isinstance(item, dict) and str(item.get("table", "")).strip()
    }
    if selected_streams and not report.get("streams"):
        raise RuntimeError("指定IFのRAWテーブルがありません。configと観測データを確認してください: "
                           + ", ".join(selected_streams))
    if not candidate_tables:
        raise RuntimeError(
            "raw内にspectral tableが一つも見つかりません。"
            "rawデータディレクトリの指定を確認してください。"
        )

    available_tables: dict[str, int] = {}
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
            available_tables[table_name] = nrow_total

    if not available_tables:
        raise RuntimeError(
            "raw内のspectral tableにデータrowが一つもありません。"
            "rawデータディレクトリの指定を確認してください。"
        )
    if progress and selected_streams:
        progress("RAW検査で読み込んだテーブル: " + ", ".join(
            str(item["table"]) for item in report["streams"] if isinstance(item, dict) and "table" in item))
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
    """configのstream名とraw DB table名の対応を読み取る。"""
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


def _parse_positive_toml_integer(
    value: str,
    *,
    key: str,
    line_number: int,
) -> int:
    """Parse one positive integer from the Python 3.10 TOML fallback."""
    cleaned = _strip_toml_comment(value).strip()
    try:
        parsed = ast.literal_eval(cleaned)
        number = int(parsed)
    except (SyntaxError, TypeError, ValueError) as error:
        raise RuntimeError(
            f"configの{line_number}行目にある {key} を"
            "整数として読めません。"
        ) from error
    if not isinstance(parsed, int) or isinstance(parsed, bool) or number <= 0:
        raise RuntimeError(
            f"configの{line_number}行目にある {key} が"
            f"正の整数ではありません: {parsed!r}"
        )
    return number


def _load_stream_channel_counts_without_tomllib(
    config_path: Path,
) -> dict[str, int]:
    """Read stream frequency-axis nchan with the Python 3.10 fallback."""
    counts: dict[str, int] = {}
    current_name: str | None = None
    in_stream_root = False
    in_frequency_axis = False
    try:
        lines = config_path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        lines = config_path.read_text(encoding="utf-8-sig").splitlines()
    for line_number, raw_line in enumerate(lines, start=1):
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line == "[[spectrometers]]":
            current_name = None
            in_stream_root = True
            in_frequency_axis = False
            continue
        if line.startswith("["):
            in_stream_root = False
            in_frequency_axis = (
                current_name is not None
                and line == "[spectrometers.frequency_axis]"
            )
            continue
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if in_stream_root and key == "name":
            current_name = _parse_toml_string(
                value,
                key=key,
                line_number=line_number,
            )
        elif in_frequency_axis and key == "nchan" and current_name:
            if current_name in counts:
                raise RuntimeError(
                    f"configのstream {current_name!r} にnchan定義が"
                    "重複しています。"
                )
            counts[current_name] = _parse_positive_toml_integer(
                value,
                key=key,
                line_number=line_number,
            )
    if not counts:
        raise RuntimeError(
            "configから [[spectrometers]] ごとの"
            "frequency_axis.nchanを読み取れません。"
        )
    return counts


def load_stream_channel_counts(config_path: Path) -> dict[str, int]:
    """Return the configured full spectral channel count for every stream."""
    if tomllib is None:
        return _load_stream_channel_counts_without_tomllib(config_path)
    try:
        with config_path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except tomllib.TOMLDecodeError as error:
        raise RuntimeError(
            f"設定ファイルをTOMLとして読み取れません: {error}"
        ) from error
    counts: dict[str, int] = {}
    for index, stream in enumerate(config.get("spectrometers", [])):
        if not isinstance(stream, dict):
            continue
        name = str(stream.get("name", "")).strip()
        frequency_axis = stream.get("frequency_axis")
        if not name or not isinstance(frequency_axis, dict):
            continue
        try:
            raw_nchan = frequency_axis["nchan"]
            nchan = int(raw_nchan)
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                f"configのspectrometers[{index}] {name!r} の"
                "frequency_axis.nchanが不正です。"
            ) from error
        if (
            not isinstance(raw_nchan, int)
            or isinstance(raw_nchan, bool)
            or nchan <= 0
        ):
            raise RuntimeError(
                f"configのstream {name!r} のfrequency_axis.nchanが"
                f"正の整数ではありません: {raw_nchan!r}"
            )
        if name in counts:
            raise RuntimeError(
                f"configのstream名が重複しています: {name!r}"
            )
        counts[name] = nchan
    if not counts:
        raise RuntimeError(
            "configから [[spectrometers]] ごとの"
            "frequency_axis.nchanを読み取れません。"
        )
    return counts


def _parse_channel_slice_channel_count(
    value: str,
    *,
    stream_name: str,
    full_channel_count: int,
) -> int:
    """Return the exact integer-channel count represented by one interval."""
    match = re.fullmatch(
        r"\s*(\[|\()\s*(\d+)\s*,\s*(\d+)\s*(\]|\))\s*",
        str(value),
    )
    if match is None:
        raise RuntimeError(
            f"configのstream {stream_name!r} にあるchannel_slice_specを"
            f"解釈できません: {value!r}"
        )
    left, raw_start, raw_stop, right = match.groups()
    start = int(raw_start) + (1 if left == "(" else 0)
    stop_exclusive = int(raw_stop) + (1 if right == "]" else 0)
    if (
        start < 0
        or stop_exclusive <= start
        or stop_exclusive > full_channel_count
    ):
        raise RuntimeError(
            f"configのstream {stream_name!r} にあるchannel_slice_specが"
            f"frequency_axis.nchan={full_channel_count} の範囲外または空です: "
            f"{value!r}"
        )
    return stop_exclusive - start


def _load_stream_channel_slice_specs_without_tomllib(
    config_path: Path,
) -> dict[str, str]:
    """Read root-level channel_slice_spec fields with the TOML fallback."""
    specs: dict[str, str] = {}
    current_name: str | None = None
    in_stream_root = False
    try:
        lines = config_path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        lines = config_path.read_text(encoding="utf-8-sig").splitlines()
    for line_number, raw_line in enumerate(lines, start=1):
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line == "[[spectrometers]]":
            current_name = None
            in_stream_root = True
            continue
        if line.startswith("["):
            in_stream_root = False
            continue
        if not in_stream_root or "=" not in line:
            continue
        key, raw_value = (part.strip() for part in line.split("=", 1))
        if key == "name":
            current_name = _parse_toml_string(
                raw_value,
                key=key,
                line_number=line_number,
            )
        elif key == "channel_slice_spec" and current_name:
            if current_name in specs:
                raise RuntimeError(
                    f"configのstream {current_name!r} に"
                    "channel_slice_specが重複しています。"
                )
            specs[current_name] = _parse_toml_string(
                raw_value,
                key=key,
                line_number=line_number,
            )
    return specs


def load_stream_channel_slice_specs(config_path: Path) -> dict[str, str]:
    """Return explicitly configured spectral channel intervals by stream."""
    if tomllib is None:
        return _load_stream_channel_slice_specs_without_tomllib(config_path)
    try:
        with config_path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except tomllib.TOMLDecodeError as error:
        raise RuntimeError(
            f"設定ファイルをTOMLとして読み取れません: {error}"
        ) from error
    specs: dict[str, str] = {}
    for index, stream in enumerate(config.get("spectrometers", [])):
        if not isinstance(stream, dict):
            continue
        name = str(stream.get("name", "")).strip()
        if not name or "channel_slice_spec" not in stream:
            continue
        raw_spec = stream["channel_slice_spec"]
        if not isinstance(raw_spec, str) or not raw_spec.strip():
            raise RuntimeError(
                f"configのspectrometers[{index}] {name!r} にある"
                "channel_slice_specが文字列ではありません。"
            )
        if name in specs:
            raise RuntimeError(
                f"configのstream {name!r} にchannel_slice_specが"
                "重複しています。"
            )
        specs[name] = raw_spec.strip()
    return specs


def load_configured_stream_channel_counts(config_path: Path) -> dict[str, int]:
    """Return output channel counts after each configured channel slice."""
    full_counts = load_stream_channel_counts(config_path)
    slice_specs = load_stream_channel_slice_specs(config_path)
    unknown_slices = sorted(set(slice_specs) - set(full_counts))
    if unknown_slices:
        raise RuntimeError(
            "channel_slice_specのstreamにfrequency_axis.nchanがありません: "
            + ", ".join(unknown_slices)
        )
    return {
        stream_name: (
            full_channel_count
            if stream_name not in slice_specs
            else _parse_channel_slice_channel_count(
                slice_specs[stream_name],
                stream_name=stream_name,
                full_channel_count=full_channel_count,
            )
        )
        for stream_name, full_channel_count in full_counts.items()
    }


def _matching_table_row_count(
    table_token: str,
    available_table_rows: Mapping[str, int],
) -> int | None:
    """Resolve one config table token to one inspected non-empty raw table."""
    token = str(table_token).strip().rstrip("/")
    if not token:
        return None
    token_variants = {token, Path(token).name}
    exact_matches = [
        table_name
        for table_name in available_table_rows
        if str(table_name).strip() in token_variants
    ]
    if exact_matches:
        matches = exact_matches
    else:
        matches = [
            table_name
            for table_name in available_table_rows
            if any(
                str(table_name).strip().endswith(f"-{variant}")
                or str(table_name).strip().endswith(f"_{variant}")
                or str(table_name).strip().endswith(f"/{variant}")
                for variant in token_variants
            )
        ]
    if len(matches) > 1:
        raise RuntimeError(
            "configのraw table指定が複数tableに一致します: "
            f"token={table_token!r}, matches={sorted(map(str, matches))}"
        )
    if not matches:
        return None
    row_count = int(available_table_rows[matches[0]])
    return row_count if row_count > 0 else None


def _table_token_exists(
    table_token: str,
    available_tables: Mapping[str, int],
) -> bool:
    """完全table名またはdb_stream_name末尾が存在するかを調べる。"""
    return _matching_table_row_count(table_token, available_tables) is not None


def find_missing_streams(
    data_dir: Path,
    config_path: Path,
    working_directory: Path,
    environment: dict[str, str],
    command_prefix: Sequence[str] = (CONVERTER_EXECUTABLE,),
    available_table_rows: Mapping[str, int] | None = None,
    bindings: Mapping[str, str] | None = None,
    selected_streams: set[str] | None = None,
) -> dict[str, str]:
    """config未定義またはrawにtableが無いstreamと理由を返す。"""
    if available_table_rows is None:
        available_table_rows = inspect_available_spectral_tables(
            data_dir=data_dir,
            working_directory=working_directory,
            environment=environment,
            command_prefix=command_prefix,
            config_path=config_path,
            selected_streams=sorted(selected_streams) if selected_streams else None,
        )
    if bindings is None:
        bindings = load_stream_table_bindings(config_path)
    target_streams = list(
        dict.fromkeys(
            stream_name
            for group in CONVERSION_GROUPS
            for stream_name in group.stream_names
        )
    )

    unavailable: dict[str, str] = {}
    for name in target_streams:
        if selected_streams and name not in selected_streams:
            continue
        if name not in bindings:
            unavailable[name] = "選択したconfigにstream定義がありません"
        elif not _table_token_exists(bindings[name], available_table_rows):
            unavailable[name] = (
                f"raw内に対応table ({bindings[name]}) がありません"
            )
    return unavailable


def estimate_full_channel_conversion_bytes(
    *,
    selected_streams: set[str] | None,
    missing_streams: Mapping[str, str],
    stream_table_bindings: Mapping[str, str],
    available_table_rows: Mapping[str, int],
    stream_channel_counts: Mapping[str, int],
) -> tuple[int, tuple[dict[str, object], ...]]:
    """Estimate full-channel FITS size from raw rows and configured nchan."""
    total_bytes = 0
    products: list[dict[str, object]] = []
    for group in CONVERSION_GROUPS:
        for stream_name in group.stream_names:
            if selected_streams is not None and stream_name not in selected_streams:
                continue
            if stream_name in missing_streams:
                continue
            if stream_name not in stream_table_bindings:
                raise RuntimeError(
                    f"configにstream {stream_name!r} のraw table対応がありません。"
                )
            if stream_name not in stream_channel_counts:
                raise RuntimeError(
                    f"configにstream {stream_name!r} の"
                    "frequency_axis.nchanがありません。"
                )
            row_count = _matching_table_row_count(
                stream_table_bindings[stream_name],
                available_table_rows,
            )
            if row_count is None:
                raise RuntimeError(
                    f"stream {stream_name!r} に対応するraw table行数を"
                    "容量見積りに使えません。"
                )
            nchan = int(stream_channel_counts[stream_name])
            estimated_bytes = (
                row_count * (nchan * 4 + FULL_CHANNEL_ROW_OVERHEAD_BYTES)
                + FULL_CHANNEL_PRODUCT_OVERHEAD_BYTES
            )
            total_bytes += estimated_bytes
            products.append(
                {
                    "line_name": group.line_name,
                    "stream_name": stream_name,
                    "row_count": row_count,
                    "nchan": nchan,
                    "estimated_bytes": estimated_bytes,
                }
            )
    return total_bytes, tuple(products)


def _format_byte_size(byte_count: int) -> str:
    value = float(byte_count)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    for unit in units[:-1]:
        if value < 1024.0:
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} {units[-1]}"


def conversion_disk_space_report(
    *,
    output_directory: Path,
    estimated_bytes: int,
) -> dict[str, int | bool | str]:
    """Return the shared non-mutating capacity calculation for plan/run."""
    if estimated_bytes < 0:
        raise ValueError("変換推定容量が負です。")
    probe = output_directory.expanduser().resolve()
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free_bytes = int(shutil.disk_usage(probe).free)
    safety_bytes = (
        0
        if estimated_bytes == 0
        else max(1 << 30, (estimated_bytes + 19) // 20)
    )
    required_bytes = estimated_bytes + safety_bytes
    return {
        "probe_path": str(probe),
        "estimated_bytes": estimated_bytes,
        "estimated_human": _format_byte_size(estimated_bytes),
        "safety_bytes": safety_bytes,
        "safety_human": _format_byte_size(safety_bytes),
        "required_bytes": required_bytes,
        "required_human": _format_byte_size(required_bytes),
        "free_bytes": free_bytes,
        "free_human": _format_byte_size(free_bytes),
        "sufficient": free_bytes >= required_bytes,
    }


def conversion_staging_path(output_path: Path) -> Path:
    """Return a unique same-directory FITS path for atomic publication."""
    return output_path.with_name(
        f".{output_path.stem}.staging-{os.getpid()}-{uuid.uuid4().hex}"
        f"{output_path.suffix}"
    )


def converter_output_config_manifest_path(sdfits_path: Path) -> Path:
    """Return the sidecar name emitted by the formal converter."""
    return Path(str(sdfits_path) + ".config_manifest.json")


def rebase_staged_converter_config_manifest(
    *,
    staging_path: Path,
    output_path: Path,
) -> Path | None:
    """Point staged converter provenance at its final sidecar location."""
    staging_manifest = converter_output_config_manifest_path(staging_path)
    if not staging_manifest.is_file():
        return None
    output_manifest = converter_output_config_manifest_path(output_path)
    try:
        document = json.loads(staging_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(
            "converter config manifestを読み取れません: "
            f"{staging_manifest}"
        ) from error
    if not isinstance(document, dict):
        raise RuntimeError(
            "converter config manifestがJSON objectではありません: "
            f"{staging_manifest}"
        )
    document["manifest_path"] = str(output_manifest)
    staging_manifest.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    try:
        from astropy.io import fits
    except ImportError as error:  # pragma: no cover - converter already needs it
        raise RuntimeError(
            "staging SDFITSのconfig manifest参照更新にAstropyが必要です。"
        ) from error
    try:
        with fits.open(staging_path, mode="update", memmap=False) as hdul:
            history_hdu = next(
                (
                    hdu
                    for hdu in hdul
                    if str(getattr(hdu, "name", "")).strip().upper()
                    == "HISTORY"
                ),
                None,
            )
            if history_hdu is None or history_hdu.data is None:
                raise RuntimeError(
                    "converter sidecarがあるのにSDFITS HISTORY tableが"
                    f"ありません: {staging_path}"
                )
            names = set(history_hdu.data.dtype.names or ())
            if not {"KEY", "VALUE"}.issubset(names):
                raise RuntimeError(
                    "SDFITS HISTORY tableにKEY/VALUE列がありません: "
                    f"{staging_path}"
                )
            matches = [
                index
                for index, key in enumerate(history_hdu.data["KEY"])
                if _fits_text(key) == "config_manifest"
            ]
            if len(matches) != 1:
                raise RuntimeError(
                    "SDFITS HISTORYのconfig_manifest参照を一意に"
                    f"特定できません: {staging_path}; matches={matches}"
                )
            history_hdu.data["VALUE"][matches[0]] = str(output_manifest)
            hdul.flush()
    except OSError as error:
        raise RuntimeError(
            f"staging SDFITSのHISTORYを更新できません: {staging_path}"
        ) from error
    return staging_manifest


def remove_failed_conversion_staging(staging_path: Path) -> None:
    """Remove only the unpublished file created by the current conversion."""
    try:
        staging_path.unlink(missing_ok=True)
        converter_output_config_manifest_path(staging_path).unlink(
            missing_ok=True
        )
    except OSError as error:
        print(
            "Warning: 失敗した変換のstaging SDFITSを削除できません: "
            f"{staging_path}: {error}",
            file=sys.stderr,
            flush=True,
        )


def preflight_conversion_disk_space(
    *,
    output_directory: Path,
    estimated_bytes: int,
    product_count: int,
    channel_mode: str,
) -> None:
    """Refuse any conversion batch whose staged outputs do not fit."""
    if channel_mode not in {"full", "config"}:
        raise ValueError(f"未対応のchannel modeです: {channel_mode!r}")
    if estimated_bytes <= 0 or product_count <= 0:
        raise RuntimeError(
            "SDFITS変換の出力容量を見積れるproductがありません。"
        )
    report = conversion_disk_space_report(
        output_directory=output_directory,
        estimated_bytes=estimated_bytes,
    )
    print(
        "Conversion disk preflight: "
        f"mode={channel_mode}, products={product_count}, "
        f"estimate={_format_byte_size(estimated_bytes)}, "
        f"safety={report['safety_human']}, "
        f"free={report['free_human']}",
        flush=True,
    )
    if not report["sufficient"]:
        raise RuntimeError(
            f"{channel_mode} mode SDFITS変換の事前容量判定で空き容量が"
            f"不足しています: required={report['required_human']}, "
            f"free={report['free_human']}。出力先の空き容量を"
            "確保してください。"
        )


def preflight_full_channel_disk_space(
    *,
    output_directory: Path,
    estimated_bytes: int,
    product_count: int,
) -> None:
    """Backward-compatible full-mode capacity preflight entry."""
    preflight_conversion_disk_space(
        output_directory=output_directory,
        estimated_bytes=estimated_bytes,
        product_count=product_count,
        channel_mode="full",
    )


def build_conversion_plan(
    data_dir: Path,
    working_directory: Path,
    *,
    selected_stream_names: Sequence[str] | None = None,
    converter_config_path: Path | None = None,
    converter_runner: str = "auto",
    converter_command: str | None = None,
    converter_channel_mode: str = "full",
    output_root: Path | None = None,
) -> dict[str, object]:
    """Inspect one conversion request without creating outputs or converting."""
    started = time.monotonic()

    def report(message: str) -> None:
        print(
            f"[plan +{time.monotonic() - started:.0f}s] {message}",
            file=sys.stderr,
            flush=True,
        )

    report("変換計画を開始します。rawとconfigの場所を確認しています。")
    data_dir = data_dir.expanduser().resolve()
    working_directory = working_directory.expanduser().resolve()
    config_path = resolve_converter_config_path(
        converter_config_path,
        working_directory=working_directory,
    )
    output_directory = (output_root or working_directory) / OUTPUT_DIRECTORY
    if converter_channel_mode not in {"full", "config"}:
        raise ValueError(
            "converter_channel_modeは'full'または'config'で"
            f"指定してください: {converter_channel_mode!r}"
        )
    validate_inputs(data_dir, config_path)
    validate_output_directory_separation(
        data_dir=data_dir,
        output_directory=output_directory,
    )
    report("rawファイルの一覧・サイズ・更新時刻を確認しています。")
    raw_inventory_at_start = raw_dataset_inventory(data_dir)
    report(f"rawファイル確認済み: {raw_inventory_at_start['file_count']} ファイル。変換器の起動を確認します。")
    config_fingerprint_at_start = converter_config_fingerprint(config_path)
    command_prefix = resolve_converter_command_prefix(
        working_directory=working_directory,
        runner=converter_runner,
        explicit_command=converter_command,
    )
    preflight_converter_command(
        command_prefix,
        working_directory=working_directory,
        announce=False,
    )
    environment = os.environ.copy()
    environment["TELESCOPE"] = "NANTEN2"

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

    report("raw IF検査を開始します。この工程はrawスペクトルを読み込みます。")
    available_table_rows = inspect_available_spectral_tables(
        data_dir=data_dir,
        working_directory=working_directory,
        environment=environment,
        command_prefix=command_prefix,
        progress=report,
        config_path=config_path,
        selected_streams=sorted(selected_streams) if selected_streams else None,
    )
    report(f"raw IF検査が完了しました: {len(available_table_rows)} 個の有効テーブル。出力容量を計算します。")
    stream_table_bindings = load_stream_table_bindings(config_path)
    missing_streams = find_missing_streams(
        data_dir=data_dir,
        config_path=config_path,
        working_directory=working_directory,
        environment=environment,
        command_prefix=command_prefix,
        available_table_rows=available_table_rows,
        bindings=stream_table_bindings,
        selected_streams=selected_streams,
    )
    full_channel_counts = load_stream_channel_counts(config_path)
    output_channel_counts = (
        full_channel_counts
        if converter_channel_mode == "full"
        else load_configured_stream_channel_counts(config_path)
    )
    estimated_bytes, estimated_products = estimate_full_channel_conversion_bytes(
        selected_streams=selected_streams,
        missing_streams=missing_streams,
        stream_table_bindings=stream_table_bindings,
        available_table_rows=available_table_rows,
        stream_channel_counts=output_channel_counts,
    )
    products: list[dict[str, object]] = []
    for record in estimated_products:
        line_name = str(record["line_name"])
        stream_name = str(record["stream_name"])
        group = next(
            group
            for group in CONVERSION_GROUPS
            if group.line_name == line_name and stream_name in group.stream_names
        )
        output_path = output_directory / (
            f"{data_dir.name}-{stream_name}{group.output_suffix}.fits"
        )
        products.append(
            {
                "line_name": line_name,
                "stream_name": stream_name,
                "raw_table": stream_table_bindings[stream_name],
                "row_count": int(record["row_count"]),
                "full_channel_count": int(full_channel_counts[stream_name]),
                "output_channel_count": int(record["nchan"]),
                "estimated_bytes": int(record["estimated_bytes"]),
                "estimated_human": _format_byte_size(
                    int(record["estimated_bytes"])
                ),
                "output_path": str(output_path),
                "output_exists": output_path.exists(),
            }
        )
    disk = conversion_disk_space_report(
        output_directory=output_directory,
        estimated_bytes=estimated_bytes,
    )
    report("rawとconfigに検査中の変更がないか再確認しています。")
    raw_inventory_at_end = raw_dataset_inventory(data_dir)
    if raw_inventory_at_end != raw_inventory_at_start:
        raise RuntimeError(
            "rawデータが変換計画の作成中に変更されました。安定した状態で"
            "--plan-onlyを再実行してください。"
        )
    config_fingerprint_at_end = converter_config_fingerprint(config_path)
    if config_fingerprint_at_end != config_fingerprint_at_start:
        raise RuntimeError(
            "spectrometer configが変換計画の作成中に変更されました。"
            "configを固定して--plan-onlyを再実行してください。"
        )
    if not products:
        status = "no_convertible_products"
    elif not disk["sufficient"]:
        status = "insufficient_disk_space"
    else:
        status = "ready"
    report(f"変換計画が完了しました: status={status}, products={len(products)}。")
    return {
        "schema_version": CONVERSION_PLAN_SCHEMA_VERSION,
        "status": status,
        "ready": status == "ready",
        "mutations_performed": False,
        "converter_revision": CONVERTER_WRAPPER_REVISION,
        "raw_data_directory": str(data_dir),
        "raw_dataset_inventory": raw_inventory_at_start,
        "working_directory": str(working_directory),
        "output_directory": str(output_directory),
        "converter_config": config_fingerprint_at_start,
        "converter_runner": converter_runner,
        "converter_command_prefix": list(command_prefix),
        "converter_cli_preflight": "passed",
        "converter_channel_mode": converter_channel_mode,
        "selected_streams": (
            None if selected_streams is None else sorted(selected_streams)
        ),
        "available_table_rows": {
            str(key): int(value)
            for key, value in sorted(available_table_rows.items())
        },
        "missing_streams": dict(sorted(missing_streams.items())),
        "product_count": len(products),
        "products": products,
        "estimated_bytes": estimated_bytes,
        "estimated_human": _format_byte_size(estimated_bytes),
        "disk": disk,
    }


def convert_all(
    data_dir: Path,
    working_directory: Path,
    selected_stream_names: Sequence[str] | None = None,
    converter_config_path: Path | None = None,
    converter_runner: str = "auto",
    converter_command: str | None = None,
    converter_channel_mode: str = "full",
    raw_diagnostic_directory: Path | None = None,
    raw_diagnostic_callback: Callable[[Path], None] | None = None,
    conversion_velocity_range_kms: Sequence[float] | None = None,
    conversion_workers: int = 1,
    output_root: Path | None = None,
) -> list[Path]:
    conversion_workers = positive_conversion_workers(conversion_workers)
    velocity_range = validated_conversion_velocity_range(conversion_velocity_range_kms)
    data_dir = data_dir.expanduser().resolve()
    working_directory = working_directory.resolve()
    config_path = resolve_converter_config_path(
        converter_config_path,
        working_directory=working_directory,
    )
    output_directory = (output_root or working_directory) / OUTPUT_DIRECTORY

    if converter_channel_mode not in {"full", "config"}:
        raise ValueError(
            "converter_channel_modeは'full'または'config'で"
            f"指定してください: {converter_channel_mode!r}"
        )

    validate_inputs(data_dir, config_path)
    validate_output_directory_separation(
        data_dir=data_dir,
        output_directory=output_directory,
    )
    command_prefix = resolve_converter_command_prefix(
        working_directory=working_directory,
        runner=converter_runner,
        explicit_command=converter_command,
    )
    preflight_converter_command(
        command_prefix,
        working_directory=working_directory,
    )
    config_sha256_at_start = hashlib.sha256(
        config_path.read_bytes()
    ).hexdigest()
    raw_inventory_at_start = raw_dataset_inventory(data_dir)
    output_directory.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["TELESCOPE"] = "NANTEN2"
    base_name = data_dir.name
    output_paths: list[Path] = []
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
    available_table_rows = inspect_available_spectral_tables(
        data_dir=data_dir,
        working_directory=working_directory,
        environment=environment,
        command_prefix=command_prefix,
        progress=lambda message: print(f"[raw inspection] {message}", file=sys.stderr, flush=True),
        raw_diagnostic_directory=raw_diagnostic_directory,
        config_path=config_path,
        selected_streams=sorted(selected_streams) if selected_streams else None,
    )
    stream_table_bindings = load_stream_table_bindings(config_path)
    missing_streams = find_missing_streams(
        data_dir=data_dir,
        config_path=config_path,
        working_directory=working_directory,
        environment=environment,
        command_prefix=command_prefix,
        available_table_rows=available_table_rows,
        bindings=stream_table_bindings,
        selected_streams=selected_streams,
    )
    stream_channel_counts = (
        load_stream_channel_counts(config_path)
        if converter_channel_mode == "full" or velocity_range is not None
        else load_configured_stream_channel_counts(config_path)
    )
    estimated_bytes, estimated_products = estimate_full_channel_conversion_bytes(
        selected_streams=selected_streams,
        missing_streams=missing_streams,
        stream_table_bindings=stream_table_bindings,
        available_table_rows=available_table_rows,
        stream_channel_counts=stream_channel_counts,
    )
    if estimated_products:
        preflight_conversion_disk_space(
            output_directory=output_directory,
            estimated_bytes=estimated_bytes,
            product_count=len(estimated_products),
            channel_mode=converter_channel_mode,
        )

    if raw_diagnostic_callback is not None:
        if raw_diagnostic_directory is None:
            raise ValueError("RAW診断callbackには集計先が必要です。")
        raw_diagnostic_callback(raw_diagnostic_directory)

    effective_config = config_path
    if velocity_range is not None:
        effective_config = prepare_velocity_slice_config(config_path, output_directory, base_name)
    effective_config_fingerprint = converter_config_fingerprint(effective_config)

    print(f"Revision : {CONVERTER_WRAPPER_REVISION}")
    print(f"Raw data : {data_dir}")
    print(f"Config   : {config_path}")
    print(f"Runner   : {' '.join(command_prefix)}")
    print(f"Conversion workers: {conversion_workers}")
    print(f"Output   : {output_directory}")
    print(f"Telescope: {environment['TELESCOPE']}")
    print(
        "Site     : NANTEN2 fixed "
        f"(lat={NANTEN2_SITE_LAT_DEG}, lon={NANTEN2_SITE_LON_DEG}, "
        f"elev={NANTEN2_SITE_ELEV_M} m)"
    )
    print("RA/Dec   : converter config/default")
    if velocity_range is not None:
        print(f"Channels : LSRK {velocity_range[0]:g}..{velocity_range[1]:g} km/s plus edge guard")
        print(f"Effective config: {effective_config}")
    elif converter_channel_mode == "full":
        print("Channels : full [0, frequency_axis.nchan) via converter CLI")
    else:
        print("Channels : config channel_slice (explicit reduced-band mode)")
    if selected_streams is not None:
        print("Selected : " + ", ".join(sorted(selected_streams)))
    print("=============================")

    staged_products: list[tuple[Path, Path]] = []
    try:
        plans = []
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
                staging_path = conversion_staging_path(output_path)
                conversion_bounds = (
                    padded_conversion_velocity_range(config_path, group, stream_name, velocity_range)
                    if velocity_range is not None else None
                )
                command = build_converter_command(
                    data_dir=data_dir,
                    config_path=effective_config,
                    stream_name=stream_name,
                    output_path=staging_path,
                    restfreq_ghz=group.restfreq_ghz,
                    command_prefix=command_prefix,
                    channel_slice=(
                        f"[0,{stream_channel_counts[stream_name]})"
                        if converter_channel_mode == "full" and velocity_range is None
                        else None
                    ),
                    vlsrk_kms_slice=(
                        f"[{conversion_bounds[0]:.17g},{conversion_bounds[1]:.17g}]"
                        if conversion_bounds is not None else None
                    ),
                )
                staged_products.append((staging_path, output_path))

                plans.append(dict(group=group, stream_name=stream_name,
                                  staging_path=staging_path, output_path=output_path,
                                  conversion_bounds=conversion_bounds, command=command))

        def run_job(job: list[dict[str, Any]], control: ConversionProcessControl | None) -> str:
            label = f"{job[0]['stream_name']} " + (
                "13CO/C18O" if len(job) == 2 else job[0]["group"].line_name)
            parallel_options = ({"process_control": control, "log_prefix": label}
                                if control is not None else {})
            started = time.monotonic()
            if len(job) == 2:
                print(f"Processing {job[0]['stream_name']} [13CO/C18O shared RAW] ...", flush=True)
                converter_log = run_paired_converter_with_live_log(
                    [item["command"] for item in job], command_prefix=command_prefix,
                    data_dir=data_dir, config_path=effective_config,
                    working_directory=working_directory, environment=environment,
                    **parallel_options,
                )
            else:
                item = job[0]
                print(f"Processing {item['stream_name']} [{item['group'].line_name}] ...", flush=True)
                converter_log = run_converter_with_live_log(
                    item["command"], working_directory=working_directory, environment=environment,
                    **parallel_options,
                )
            print(f"[conversion job] {label}: {time.monotonic() - started:.2f} s", flush=True)
            return converter_log

        def validate_job(job: list[dict[str, Any]], converter_log: str) -> None:
            for item in job:
                group = item["group"]
                stream_name = item["stream_name"]
                staging_path = item["staging_path"]
                output_path = item["output_path"]
                conversion_bounds = item["conversion_bounds"]
                rebase_staged_converter_config_manifest(
                    staging_path=staging_path,
                    output_path=output_path,
                )
                expected_channels = stream_channel_counts[stream_name]
                if conversion_bounds is not None:
                    from astropy.io import fits

                    with fits.open(staging_path, mode="readonly", memmap=True) as hdul:
                        history = _history_from_hdul(hdul)
                    expected_channels = slice_channel_count(
                        history, stream_name, conversion_bounds, stream_channel_counts[stream_name]
                    )
                sdfits_history = inspect_converted_sdfits_coordinates(
                    staging_path,
                    stream_name=stream_name,
                    line_name=group.line_name,
                    expected_site=NANTEN2_SITE,
                    expected_channel_count=expected_channels,
                )
                validate_converter_site_provenance(
                    converter_log,
                    sdfits_history,
                    expected_sources=("cli", "cli", "cli"),
                )
                print(f"Validated staging: {staging_path.name}")
                print("-----------------------------")

        jobs = conversion_jobs(plans)
        print(f"Conversion jobs: {len(jobs)}; maximum concurrent IFs: {min(conversion_workers, len(jobs))}", flush=True)
        execute_conversion_jobs(jobs, conversion_workers=conversion_workers,
                                run_job=run_job, validate_job=validate_job)

        if missing_streams:
            print("Skipped unavailable IFs: " + ", ".join(missing_streams))

        config_sha256_at_end = hashlib.sha256(
            config_path.read_bytes()
        ).hexdigest()
        if (config_sha256_at_end != config_sha256_at_start
                or converter_config_fingerprint(effective_config) != effective_config_fingerprint):
            raise RuntimeError(
                "変換用spectrometer configがraw→SDFITS変換中に"
                f"変更されました: {config_path}。staging SDFITSを公開せず、"
                "configを固定して再実行してください。"
            )
        raw_inventory_at_end = raw_dataset_inventory(data_dir)
        if raw_inventory_at_end != raw_inventory_at_start:
            changed_fields = sorted(
                key
                for key in set(raw_inventory_at_start) | set(raw_inventory_at_end)
                if raw_inventory_at_start.get(key) != raw_inventory_at_end.get(key)
            )
            raise RuntimeError(
                "rawデータがraw→SDFITS変換中に変更されました。"
                "IF間で取得時点が混在するためstaging SDFITSを公開しません: "
                f"changed={changed_fields}"
            )

        for staging_path, output_path in staged_products:
            staging_manifest = converter_output_config_manifest_path(
                staging_path
            )
            output_manifest = converter_output_config_manifest_path(output_path)
            if not staging_manifest.is_file() and output_manifest.exists():
                raise RuntimeError(
                    "今回のconverterはconfig manifestを生成しませんでしたが、"
                    "置換対象の旧sidecarが残っています。誤ったprovenanceを"
                    f"残さないため公開を中止します: {output_manifest}"
                )

        for staging_path, output_path in staged_products:
            staging_manifest = converter_output_config_manifest_path(
                staging_path
            )
            output_manifest = converter_output_config_manifest_path(output_path)
            if staging_manifest.is_file():
                staging_manifest.replace(output_manifest)
            staging_path.replace(output_path)
            output_paths.append(output_path)
            print(f"Published atomically: {output_path}")
    except BaseException:
        for staging_path, _output_path in staged_products:
            remove_failed_conversion_staging(staging_path)
        raise

    return output_paths


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        velocity_range = validated_conversion_velocity_range(args.velocity_range)
        if args.plan_only and velocity_range is not None:
            raise ValueError("--plan-onlyでは--velocity-rangeを指定できません。")
        if args.plan_only:
            plan = build_conversion_plan(
                args.data_dir,
                Path.cwd(),
                selected_stream_names=args.stream_names,
                converter_config_path=args.converter_config,
                converter_runner=args.converter_runner,
                converter_command=args.converter_command,
                converter_channel_mode=args.converter_channel_mode,
            )
            plan["conversion_workers"] = args.conversion_workers
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0 if plan["ready"] else 2
        output_paths = convert_all(
            args.data_dir,
            Path.cwd(),
            selected_stream_names=args.stream_names,
            converter_config_path=args.converter_config,
            converter_runner=args.converter_runner,
            converter_command=args.converter_command,
            converter_channel_mode=args.converter_channel_mode,
            **({"conversion_workers": args.conversion_workers} if args.conversion_workers != 1 else {}),
            **({"conversion_velocity_range_kms": velocity_range} if velocity_range is not None else {}),
        )
    except (
        OSError,
        RuntimeError,
        ValueError,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as error:
        print(
            f"Error: SDFITS変換に失敗しました "
            f"(終了コード: {error.returncode})",
            file=sys.stderr,
        )
        return error.returncode or 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    print(f"All finished. {len(output_paths)} files were created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
