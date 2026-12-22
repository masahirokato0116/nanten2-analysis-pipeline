#!/usr/bin/env python3
"""Run RAW inspection and shared lower-IF conversion in the converter's Python.

The worker runs in the converter's Python environment. Only per-mode spectra
and per-dump sums cross the process boundary; full spectral cubes are discarded
after each table. No SDFITS or antenna coordinate calculations are needed.
The optional paired-conversion mode keeps one IF's RAW and identical common
calculations alive for the two independent 13CO/C18O output windows.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import dataclasses
import functools
import hashlib
import importlib
import importlib.machinery
import importlib.metadata
import importlib.util
import json
import inspect
import shlex
import sys
from collections import OrderedDict
from pathlib import Path


class SharedConversionCache:
    """Reuse immutable inputs and identical computations for one physical IF.

    Spectral cubes are cached only by the raw reader, never as calculation
    results. The cache is discarded after the two line products are written.
    All calculation arguments (including rest-frequency-dependent conditions)
    must match exactly; returned metadata is copied to prevent cross-line edits.
    """

    FUNCTIONS = (
        "_select_spectral_time_from_structured", "_extract_pos_labels_from_structured",
        "normalize_pointing", "apply_beam_offset", "select_radec_azel_source",
        "normalize_radec", "_radec_from_azel", "_gal_from_radec",
        "_calc_vlsrk_correction_kms_for_site", "_calc_refraction_deg",
        "_interp_lin", "_interp_az_deg",
    )

    def __init__(self, converter):
        self.converter = converter
        self.originals = []
        self.tables = {}
        self.structured_refs = {}
        self.statistics = {"table_reads": {}, "table_hits": {}, "calculations": {}, "calculation_hits": {}}

    def freeze(self, value):
        import numpy as np

        if isinstance(value, np.ndarray):
            if value.dtype.names:
                self.structured_refs[id(value)] = value
                return ("structured", id(value))
            if value.dtype.hasobject:
                raise TypeError("object array is not a calculation cache key")
            return ("array", value.dtype.str, value.shape,
                    hashlib.sha256(np.ascontiguousarray(value).tobytes()).digest())
        if isinstance(value, np.generic):
            return self.freeze(value.item())
        if value is None or isinstance(value, (str, bytes, bool, int)):
            return (type(value).__name__, value)
        if isinstance(value, float):
            return ("float", value.hex())
        if isinstance(value, (tuple, list)):
            return tuple(self.freeze(item) for item in value)
        if isinstance(value, dict):
            return tuple((key, self.freeze(item)) for key, item in sorted(value.items()))
        if dataclasses.is_dataclass(value):
            return (type(value).__qualname__, tuple(
                (field.name, self.freeze(getattr(value, field.name))) for field in dataclasses.fields(value)))
        # Never key unknown mutable objects by identity: their id could be reused.
        raise TypeError(f"unsupported calculation cache key: {type(value).__name__}")

    def patch(self, name, function):
        self.originals.append((name, getattr(self.converter, name)))
        setattr(self.converter, name, function)

    def reader(self, name):
        original = getattr(self.converter, name)

        @functools.wraps(original)
        def read(db, table_name):
            key = (name, str(table_name))
            bucket = self.statistics["table_hits" if key in self.tables else "table_reads"]
            bucket[str(table_name)] = bucket.get(str(table_name), 0) + 1
            if key not in self.tables:
                value = original(db, table_name)
                if name == "_read_structured_array_tolerant":
                    value.setflags(write=False)
                self.tables[key] = value
            value = self.tables[key]
            # Structured raw arrays are read-only. DataFrames may be edited by callers.
            return value if name == "_read_structured_array_tolerant" else copy.deepcopy(value)

        return read

    def calculation(self, name):
        original = getattr(self.converter, name)
        signature = inspect.signature(original)
        cache = OrderedDict()

        @functools.wraps(original)
        def calculate(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            try:
                key = self.freeze(dict(bound.arguments))
            except TypeError:
                key = None
            if key is not None and key in cache:
                self.statistics["calculation_hits"][name] = self.statistics["calculation_hits"].get(name, 0) + 1
                cache.move_to_end(key)
                return copy.deepcopy(cache[key])
            self.statistics["calculations"][name] = self.statistics["calculations"].get(name, 0) + 1
            result = original(*args, **kwargs)
            if key is not None:
                cache[key] = copy.deepcopy(result)
                if len(cache) > 32:
                    cache.popitem(last=False)
            return result

        return calculate

    def __enter__(self):
        try:
            for name in ("_read_structured_array_tolerant", "_safe_read_table"):
                if hasattr(self.converter, name):
                    self.patch(name, self.reader(name))
            for name in self.FUNCTIONS:
                if hasattr(self.converter, name):
                    self.patch(name, self.calculation(name))
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_error):
        for name, original in reversed(self.originals):
            setattr(self.converter, name, original)
        self.originals.clear()
        self.tables.clear()
        self.structured_refs.clear()


def convert_line_pair(conv, requests, *, converter_arguments=()):
    """Write two separate line products in one bounded converter process."""
    if not isinstance(requests, list) or len(requests) != 2:
        raise ValueError("共有変換には同じIFの2製品が必要です。")
    options = [conv.parse_args([*converter_arguments, *request["arguments"]]) for request in requests]
    first, second = options
    if (Path(first.rawdata).resolve() != Path(second.rawdata).resolve()
            or first.stream_names != second.stream_names or len(first.stream_names or ()) != 1
            or Path(first.spectrometer_config).resolve() != Path(second.spectrometer_config).resolve()
            or Path(first.out).resolve() == Path(second.out).resolve()):
        raise ValueError("共有変換のraw・IF・config・出力先が不正です。")
    # The parent supplies only the two line-specific spectral policies/out paths.
    allowed_differences = {"restfreq_ghz", "vlsrk_kms_slice", "channel_slice", "out"}
    for name in vars(first):
        if name not in allowed_differences and getattr(first, name) != getattr(second, name):
            raise ValueError(f"共有変換の共通条件が一致しません: {name}")
    with SharedConversionCache(conv) as cache:
        for request in requests:
            result = conv.main([*converter_arguments, *request["arguments"]])
            if result not in (None, 0):
                raise RuntimeError(f"共有変換に失敗しました: status={result}")
        statistics = copy.deepcopy(cache.statistics)
    print("Shared RAW conversion: " + json.dumps(statistics, sort_keys=True), flush=True)
    return statistics


def worker_command(command_prefix, *, raw, config, cache, selected_streams):
    """Run this worker with the same interpreter/module as the converter."""
    prefix = list(map(str, command_prefix))
    worker = str(Path(__file__).resolve())
    launcher = []
    if len(prefix) >= 2 and prefix[1] == "run" and Path(prefix[0]).name == "poetry":
        launcher, prefix = prefix[:2], prefix[2:]
    if not prefix:
        raise RuntimeError("変換器コマンドが空です。")
    if "-m" in prefix:
        index = prefix.index("-m")
        command = [*launcher, *prefix[:index], worker,
                   "--converter-module", prefix[index + 1]]
        fixed = prefix[index + 2:]
    elif len(prefix) >= 2 and Path(prefix[0]).name.startswith("python"):
        command = [*launcher, prefix[0], worker, "--converter-script", prefix[1]]
        fixed = prefix[2:]
    elif launcher:
        command = [*launcher, "python", worker, "--converter-entry", prefix[0]]
        fixed = prefix[1:]
    else:
        executable = Path(prefix[0]).resolve()
        with executable.open("rb") as stream:
            shebang = stream.readline().decode("utf-8", errors="replace").strip()
        if not shebang.startswith("#!"):
            raise RuntimeError("RAW診断にはPython変換器を指定してください: " + str(executable))
        interpreter = shlex.split(shebang[2:])
        if not interpreter or "python" not in Path(interpreter[-1]).name:
            raise RuntimeError("変換器のPythonを特定できません。--converter-command '/path/python -m necst.necst_v4_sdfits_converter' を指定してください。")
        command = [*interpreter, worker, "--converter-script", str(executable)]
        fixed = prefix[1:]
    return [*command, "--raw", str(raw), "--config", str(config),
            *(["--cache", str(cache)] if cache is not None else []),
            "--selected-streams", json.dumps(selected_streams),
            "--converter-arguments", json.dumps(fixed)]


def load_converter(args):
    if args.converter_module:
        return importlib.import_module(args.converter_module)
    if args.converter_entry:
        name = Path(args.converter_entry).name
        entries = importlib.metadata.entry_points(group="console_scripts", name=name)
        entry = next(iter(entries), None)
        if entry is None:
            raise RuntimeError(f"変換器entry pointがありません: {name}")
        return importlib.import_module(entry.module)
    path = str(Path(args.converter_script).resolve())
    loader = importlib.machinery.SourceFileLoader("_nanten2_raw_converter", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    main = getattr(module, "main", None)
    # Console launchers import the actual implementation's main function.
    if main is not None and main.__module__ != loader.name:
        return importlib.import_module(main.__module__)
    return module


def aggregate_table(conv, arr, stream, runtime, options):
    """Match uncollapsed converter mode selection and scan exposure weights."""
    import numpy as np

    if options.collapse:
        raise RuntimeError("necstdb直接診断は--collapseとの併用に対応していません。")
    wcs = stream.wcs_full or stream.wcs
    if not len(arr):
        raise RuntimeError("RAW spectral tableが空です。")
    # Select timing without materializing another full-NCHAN cube.
    times, time_meta = conv._select_spectral_time_from_structured(arr, **runtime)
    names = list(arr.dtype.names or ())
    field = conv._pick_field_name(names, None, ["data", "spectrum", "spec"])
    if field is None:
        raise RuntimeError("RAWにスペクトル列がありません。")
    spectra = np.asarray(arr[field])
    object_rows = spectra.ndim == 1 and spectra.dtype == object
    if not object_rows and (spectra.ndim != 2 or spectra.shape[1] != int(wcs.nchan)):
        raise RuntimeError(f"RAWのスペクトル形状がconfigと一致しません: {spectra.shape}")
    labels, _ = conv._extract_pos_labels_from_structured(arr, len(times))
    labels = np.asarray([conv._mode_from_pos(label) for label in labels], dtype=str)
    order = np.argsort(times)
    allowed = {mode.strip().upper() for mode in options.use_modes.split(",") if mode.strip()}
    if options.include_unknown:
        allowed.add("UNKNOWN")
    if options.skip_nonstandard_position:
        allowed &= {"ON", "OFF", "HOT", "SKY"}
    order = order[np.isin(labels[order], list(allowed))]
    if not order.size:
        raise RuntimeError("RAWの観測モード選択後に有効dumpがありません。")
    selected_times = np.asarray(times[order], dtype=float)
    if not np.all(np.isfinite(selected_times)):
        raise RuntimeError("RAWに非有限の使用対象時刻があります。")
    selected_modes = labels[order]
    ids = (np.asarray([conv._decode_label(value) for value in arr["id"]], dtype=object)
           if "id" in names else np.full(len(arr), "", dtype=object))
    exposures = np.empty(order.size, dtype=float)
    for start, stop in conv.iter_scan_blocks_indices(order, ids, labels, options.scan_key):
        exposures[start:stop] = conv._estimate_exposure_s(selected_times[start:stop], default=0.1)
    mode_names = list(dict.fromkeys(selected_modes))
    modes = [mode for mode in ("ON", "HOT", "OFF") if mode in mode_names]
    modes.extend(mode for mode in mode_names if mode not in modes)
    nchan = int(wcs.nchan)
    numerators = {mode: np.zeros(nchan) for mode in modes}
    denominators = {mode: np.zeros(nchan) for mode in modes}
    counts = np.empty(order.size)
    integrated = np.empty(order.size)
    width_ghz = abs(float(wcs.cdelt1_hz)) / 1e9
    for start in range(0, order.size, 128):
        stop = min(start + 128, order.size)
        # The converter writes float32 DATA; accumulate those values in float64.
        selected = spectra[order[start:stop]]
        if object_rows:
            rows = [np.asarray(row, dtype=np.float32) for row in selected]
            if any(row.shape != (nchan,) for row in rows):
                raise RuntimeError("RAWの各dumpのchannel数がconfigと一致しません。")
            block = np.stack(rows).astype(float)
        else:
            block = np.asarray(selected, dtype=np.float32).astype(float)
        finite = np.isfinite(block)
        counts[start:stop] = np.sum(block, axis=1, dtype=float)
        counts[start:stop][~finite.all(axis=1)] = np.nan
        valid_pairs = finite[:, :-1] & finite[:, 1:]
        areas = np.where(valid_pairs, 0.5 * (block[:, :-1] + block[:, 1:]), 0.0)
        integrated[start:stop] = np.sum(areas, axis=1) * width_ghz
        integrated[start:stop][~valid_pairs.any(axis=1)] = np.nan
        for mode in modes:
            rows = selected_modes[start:stop] == mode
            weights = exposures[start:stop][rows, None]
            numerators[mode] += np.sum(np.where(finite[rows], block[rows] * weights, 0.0), axis=0)
            denominators[mode] += np.sum(np.where(finite[rows], weights, 0.0), axis=0)
    means = []
    for mode in modes:
        mean = np.full(nchan, np.nan)
        np.divide(numerators[mode], denominators[mode], out=mean, where=denominators[mode] > 0)
        means.append(mean)
    frequency = (float(wcs.crval1_hz) +
                 (np.arange(nchan) + 1.0 - float(wcs.crpix1)) * float(wcs.cdelt1_hz)) / 1e9
    return dict(channel=np.arange(nchan), spectral_axis=frequency,
                elapsed_seconds=selected_times - selected_times.min(), modes=selected_modes,
                mean_modes=np.asarray(modes), mean_spectra=np.asarray(means),
                raw_total_counts=counts, spectral_integrated_intensity=integrated), {
                    "row_count": int(order.size), "raw_row_count": int(len(arr)),
                    "excluded_row_count": int(len(arr) - order.size), "time": time_meta,
                    "exposure_policy": "converter scan-block median cadence; singleton 0.1 s",
                }


def inspect_and_collect(conv, *, raw, config, cache, selected_streams, converter_arguments):
    """Inspect selected physical tables once. Without a cache only count rows."""
    import nanten2_sdfits_converter as wrapper

    if cache is not None:
        import numpy as np
        cache.mkdir(parents=True, exist_ok=False)
    inventory = wrapper.raw_dataset_inventory(raw)
    config_record = wrapper.converter_config_fingerprint(config)
    options = conv.parse_args([*converter_arguments, "--spectrometer-config", str(config), str(raw)])
    options.site_lat = wrapper.NANTEN2_SITE_LAT_DEG
    options.site_lon = wrapper.NANTEN2_SITE_LON_DEG
    options.site_elev = wrapper.NANTEN2_SITE_ELEV_M
    loader = (conv.load_spectrometer_config_via_adapter
              if getattr(options, "config_loader", "legacy") == "adapter"
              else conv.load_spectrometer_config)
    configuration = loader(str(config))
    naming = conv._resolve_runtime_naming(options, configuration,
                                        argv=converter_arguments)
    runtime = {name: naming[name] for name in (
        "spectral_time_source", "xffts_timestamp_scale", "xffts_gps_suffix_means",
        "spectrometer_time_offset_sec")}
    streams = {}
    selected_streams = {str(name).upper() for name in selected_streams or ()}
    for stream in configuration["streams"]:
        if selected_streams and stream.name.upper() not in selected_streams:
            continue
        table = conv._resolve_spec_table_name(naming["db_namespace"], naming["telescope"], stream)
        streams.setdefault(table, []).append(stream)
    db = conv.necstdb.opendb(str(raw))
    candidates, _ = conv._discover_spectral_time_tables_for_inspection(db)
    if selected_streams:
        # Discovery lists table names. Restrict reads before loading any spectra.
        candidates = [item for item in candidates if str(item["table"]) in streams]
    report = {"candidate_tables": candidates, "streams": []}
    records = []
    for candidate in candidates:
        table = str(candidate["table"])
        entry = {"table": table}
        print(f"[raw inspection] Reading {table}", file=sys.stderr, flush=True)
        try:
            arr = conv._read_structured_array_tolerant(db, table)
            entry["nrow_total"] = int(len(arr))
            targets = streams.get(table, ()) if cache is not None and len(arr) else ()
            for stream in targets:
                arrays, metadata = aggregate_table(conv, arr, stream, runtime, options)
                filename = f"stream-{len(records)}.npz"
                np.savez(cache / filename, **arrays)
                records.append({"stream_name": stream.name, "raw_table": table,
                                "arrays": filename, **metadata})
            del arr
        except Exception as error:
            entry["error"] = str(error)
        report["streams"].append(entry)
    if wrapper.raw_dataset_inventory(raw) != inventory or wrapper.converter_config_fingerprint(config) != config_record:
        raise RuntimeError("RAW診断の集計中にrawまたはconfigが変更されました。")
    if cache is None:
        return report
    document = {"schema_version": 1, "source_kind": "necstdb",
                "raw_data_directory": str(raw.resolve()), "raw_dataset_inventory": inventory,
                "converter_config": config_record, "streams": records}
    (cache / "manifest.json").write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return report


def load_diagnostics(cache, *, data_dir, working_directory, selected_streams=None):
    """Build the existing plot inputs from compact, non-pickle NPZ arrays."""
    import numpy as np
    import analyze_existing_sdfits_test as analyzer
    import nanten2_sdfits_converter as converter

    document = json.loads((cache / "manifest.json").read_text())
    if (document.get("schema_version") != 1 or document.get("source_kind") != "necstdb"
            or document.get("raw_data_directory") != str(data_dir.resolve())
            or document.get("raw_dataset_inventory") != converter.raw_dataset_inventory(data_dir)):
        raise RuntimeError("RAW診断cacheと今回のrawが一致しません。")
    config = document["converter_config"]
    if converter.converter_config_fingerprint(Path(config["path"])) != config:
        raise RuntimeError("RAW診断cache作成後にconfigが変更されました。")
    by_stream = {}
    selected_streams = {str(name).upper() for name in selected_streams or ()}
    for record in document["streams"]:
        name = str(record["stream_name"])
        if selected_streams and name not in selected_streams:
            continue
        filename = str(record["arrays"])
        if Path(filename).name != filename:
            raise RuntimeError("RAW診断cacheの配列パスが不正です。")
        with np.load(cache / filename, allow_pickle=False) as arrays:
            values = {key: arrays[key] for key in arrays.files}
        by_stream[name] = analyzer.IfDiagnosticSeries(
            channel=values["channel"], spectral_axis=values["spectral_axis"],
            spectral_axis_unit="GHz", elapsed_seconds=values["elapsed_seconds"],
            modes=values["modes"], weighted_mean_spectra=dict(zip(
                values["mean_modes"].tolist(), values["mean_spectra"])),
            spectral_integrated_intensity=values["spectral_integrated_intensity"],
            raw_total_counts=values["raw_total_counts"], intensity_unit="raw detector units",
            integrated_intensity_unit="raw detector units GHz", row_count=record["row_count"],
            raw_source={"raw_data_directory": document["raw_data_directory"],
                        "raw_dataset_inventory": document["raw_dataset_inventory"],
                        "converter_config": config, **{key: value for key, value in record.items()
                                                       if key != "arrays"}},
        )
    products, diagnostics = [], {}
    for group in converter.CONVERSION_GROUPS:
        for stream in group.stream_names:
            if stream not in by_stream:
                continue
            product = analyzer.ConversionProduct(group.line_name, stream,
                working_directory / converter.OUTPUT_DIRECTORY /
                f"{data_dir.name}-{stream}{group.output_suffix}.fits")
            products.append(product)
            diagnostics[(group.line_name, stream)] = by_stream[stream]
    if not products:
        raise RuntimeError("necstdbからRAW診断を作れるIFがありません。")
    return products, diagnostics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--converter-module")
    source.add_argument("--converter-script")
    source.add_argument("--converter-entry")
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--selected-streams", required=True)
    parser.add_argument("--converter-arguments", required=True)
    parser.add_argument("--convert-pair", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.convert_pair is not None:
            requests = json.loads(args.convert_pair.read_text(encoding="utf-8"))
            convert_line_pair(load_converter(args), requests,
                              converter_arguments=json.loads(args.converter_arguments))
            return 0
        with contextlib.redirect_stdout(sys.stderr):
            report = inspect_and_collect(load_converter(args), raw=args.raw, config=args.config,
                cache=args.cache, selected_streams=json.loads(args.selected_streams),
                converter_arguments=json.loads(args.converter_arguments))
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except Exception as error:
        print(f"RAW処理に失敗しました: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
