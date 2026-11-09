#!/usr/bin/env python3
"""Benchmark conversion-time velocity slicing, using the current pipeline."""

from __future__ import annotations

import copy
import datetime as dt
import functools
import inspect
import json
import math
import re
from pathlib import Path
from typing import Any, Sequence

import profile_nanten2_pipeline as profiler


VELOCITY_BENCHMARK_REVISION = "2026-10-16-conversion-velocity-slice-v1"


def validate_options(options: Any, bounds: Sequence[float]) -> None:
    if len(bounds) != 2 or not all(math.isfinite(value) for value in bounds) or bounds[0] >= bounds[1]:
        raise ValueError("変換速度範囲は有限の MIN < MAX で指定してください。")
    for name in ("skip_conversion", "allow_unmanifested_sdfits", "plan_only", "coordinate_qc_only", "overwrite_final_fits"):
        if getattr(options, name, False):
            raise ValueError(f"速度切り出し比較では --{name.replace('_', '-')} は使えません。")
    if options.converter_channel_mode != "full":
        raise ValueError("速度切り出し比較では --converter-channel-mode config は使えません。")
    analysis = options.velocity_range
    if analysis is None or not all(math.isfinite(value) for value in analysis):
        raise ValueError("比較条件を固定するため、解析側の --velocity-range も指定してください。")
    if not bounds[0] < analysis[0] < analysis[1] < bounds[1]:
        raise ValueError("変換速度範囲は解析速度範囲より広く指定してください（チャンネル端・時刻補正の余白）。")


# Shared with the production converter; retain these names for benchmark callers.
from nanten2_sdfits_converter import (
    toml_value, config_without_channel_slices, slice_channel_count,
)


class VelocitySliceConversion:
    """Adapt the existing transactional converter without changing its source.

    Existing staging, raw/config stability checks and coordinate/site checks remain
    active. Only the command's spectral selection and expected channel count change.
    A distinct manifest kind prevents reuse as a normal full-channel conversion.
    """
    def __init__(self, pipeline: Any, bounds: tuple[float, float], output: Path):
        self.pipeline = pipeline
        self.converter = pipeline.converter
        self.bounds = bounds
        self.output = output
        self.originals: list[tuple[Any, str, Any]] = []
        self.metadata: dict[str, Any] = {}
        self.slice_records: list[dict[str, Any]] = []

    def prepare(self, arguments: list[str]) -> list[str]:
        options = self.pipeline.parse_args(arguments)
        self.source = self.converter.resolve_converter_config_path(options.converter_config, working_directory=Path.cwd())
        self.source_fingerprint = self.converter.converter_config_fingerprint(self.source)
        original_bytes = self.source.read_bytes()
        encoded, removed = config_without_channel_slices(original_bytes)
        self.snapshot = self.output / "source-spectrometer.conf"
        self.effective = self.output / "velocity-slice-spectrometer.conf"
        self.snapshot.write_bytes(original_bytes)
        self.effective.write_text(encoded, encoding="utf-8")
        self.full_counts = self.converter.load_stream_channel_counts(self.effective)
        self.metadata = {
            "velocity_benchmark_revision": VELOCITY_BENCHMARK_REVISION,
            "conversion_velocity_range_kms": list(self.bounds),
            "conversion_velocity_basis": "first ON row per stream; fixed channel slice for all rows",
            "source_converter_config": self.source_fingerprint,
            "source_config_snapshot": str(self.snapshot), "effective_converter_config": str(self.effective),
            "removed_channel_slice_keys": removed,
            "capacity_estimate": "conservative full-channel upper bound",
            "raw_diagnostic_band": "full necstdb band",
        }
        return [*arguments, "--converter-config", str(self.effective)]

    def check_source(self) -> None:
        if self.converter.converter_config_fingerprint(self.source) != self.source_fingerprint:
            raise RuntimeError("元configが比較試験中に変更されました。")

    def replace(self, owner: Any, name: str, function: Any) -> None:
        self.originals.append((owner, name, getattr(owner, name)))
        setattr(owner, name, function)

    def install(self) -> None:
        converter = self.converter
        convert = converter.convert_all

        @functools.wraps(convert)
        def benchmark_conversion(*args: Any, **kwargs: Any) -> Any:
            # This benchmark supplies an independent, wider conversion range.
            kwargs.pop("conversion_velocity_range_kms", None)
            return convert(*args, **kwargs)
        build = converter.build_converter_command
        signature = inspect.signature(build)

        @functools.wraps(build)
        def velocity_command(*args: Any, **kwargs: Any) -> list[str]:
            self.check_source()
            arguments = dict(signature.bind_partial(*args, **kwargs).arguments)
            arguments["channel_slice"] = None
            arguments["vlsrk_kms_slice"] = f"[{self.bounds[0]:.17g},{self.bounds[1]:.17g}]"
            return build(**arguments)

        validate = converter.inspect_converted_sdfits_coordinates

        @functools.wraps(validate)
        def validate_slice(path: Path, **kwargs: Any) -> dict[str, str]:
            from astropy.io import fits
            with fits.open(path, mode="readonly", memmap=True, lazy_load_hdus=True) as hdul:
                history = converter._history_from_hdul(hdul)
            stream = kwargs["stream_name"]
            expected = slice_channel_count(history, stream, self.bounds, self.full_counts[stream])
            result = validate(path, **{**kwargs, "expected_channel_count": expected})
            self.slice_records.append({"line_name": kwargs["line_name"], "stream_name": stream,
                                       "full_channel_count": self.full_counts[stream],
                                       "output_channel_count": expected,
                                       "velocity_slice_history": {key: value for key, value in history.items()
                                                                  if key.startswith("vlsrk_")}})
            return result

        write_manifest = self.pipeline.write_conversion_run_manifest

        @functools.wraps(write_manifest)
        def write_velocity_manifest(*args: Any, **kwargs: Any) -> Path:
            self.check_source()
            policy = copy.copy(kwargs["args"])
            # Even if interrupted during manifest rewriting, never label this run full.
            policy.converter_channel_mode = "velocity_slice_benchmark"
            path = write_manifest(*args, **{**kwargs, "args": policy})
            document = json.loads(path.read_text(encoding="utf-8"))
            document.update({"schema_version": "velocity-slice-benchmark-v1",
                             "kind": "velocity_slice_benchmark", "normal_pipeline_reuse_supported": False,
                             "conversion_spectral_policy": {"mode": "velocity_slice_benchmark",
                                                            "velocity_range_kms": list(self.bounds),
                                                            "reference": "first ON per stream"},
                             "velocity_benchmark": {**self.metadata, "products": self.slice_records}})
            staging = path.with_name(f".{path.name}.velocity-policy.tmp")
            staging.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            staging.replace(path)
            return path

        analysis_args = self.pipeline.analysis_arguments

        @functools.wraps(analysis_args)
        def with_source_config(*args: Any, **kwargs: Any) -> list[str]:
            return [*analysis_args(*args, **kwargs), "--provenance-artifact", str(self.snapshot)]

        self.replace(converter, "build_converter_command", velocity_command)
        self.replace(converter, "convert_all", benchmark_conversion)
        self.replace(converter, "inspect_converted_sdfits_coordinates", validate_slice)
        self.replace(self.pipeline, "write_conversion_run_manifest", write_velocity_manifest)
        self.replace(self.pipeline, "analysis_arguments", with_source_config)

    def restore(self) -> None:
        for owner, name, original in reversed(self.originals):
            setattr(owner, name, original)
        self.originals.clear()


def main(argv: Sequence[str] | None = None) -> int:
    return profiler.main(argv, velocity_slice=True)


if __name__ == "__main__":
    raise SystemExit(main())
