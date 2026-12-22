"""Exercise the actual RAW worker with a small in-memory converter adapter."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

import nanten2_raw_diagnostics as rawdiag


class SelectedRawTests(unittest.TestCase):
    def inspect(self, selected, *, cache=True, broken=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        raw = root / "raw"
        raw.mkdir()
        config = root / "config"
        config.write_text("[global]")
        wcs = SimpleNamespace(nchan=32768, crval1_hz=1e11, crpix1=1, cdelt1_hz=1e4)
        streams = [SimpleNamespace(name=name, table=table, wcs_full=wcs)
                   for name, table in [("2LU", "board1"), ("3LU", "board10"), ("2LL", "board2")]]
        tables = ["board10", "board1", "board2", "unconfigured"]
        reads = []

        def read(db, table):
            reads.append(table)
            if table == broken:
                raise RuntimeError("broken")
            data = np.ones(2, dtype=[("data", "f4", (32768,))])
            data["data"][:, -1] = 3
            return data

        conv = SimpleNamespace(
            parse_args=lambda argv: SimpleNamespace(collapse=False, use_modes="ON", include_unknown=False,
                                                    skip_nonstandard_position=False, scan_key="id"),
            load_spectrometer_config=lambda path: {"streams": streams},
            _resolve_runtime_naming=lambda *a, **kw: dict(db_namespace="", telescope="", spectral_time_source="",
                xffts_timestamp_scale="", xffts_gps_suffix_means="", spectrometer_time_offset_sec=0),
            _resolve_spec_table_name=lambda ns, tel, stream: stream.table,
            necstdb=SimpleNamespace(opendb=lambda path: None),
            _discover_spectral_time_tables_for_inspection=lambda db: ([{"table": t} for t in tables], []),
            _read_structured_array_tolerant=read,
            _select_spectral_time_from_structured=lambda arr, **kw: (np.arange(len(arr)), {}),
            _pick_field_name=lambda *a: "data",
            _extract_pos_labels_from_structured=lambda arr, n: (["ON"] * n, {}),
            _mode_from_pos=str,
            iter_scan_blocks_indices=lambda *a: [(0, 2)],
            _estimate_exposure_s=lambda *a, **kw: 1.,
        )
        dest = root / "cache"
        report = rawdiag.inspect_and_collect(conv, raw=raw, config=config, cache=dest if cache else None,
                                             selected_streams=selected, converter_arguments=[])
        if not cache:
            self.assertFalse(dest.exists())
        return reads, report, dest

    def test_single_if_ignores_unselected_error_and_preserves_full_band(self):
        reads, report, dest = self.inspect(["2LU"], broken="board10")
        self.assertEqual(reads, ["board1"])
        self.assertEqual(report["streams"], [{"table": "board1", "nrow_total": 2}])
        entries = json.loads((dest / "manifest.json").read_text())["streams"]
        self.assertEqual([s["stream_name"] for s in entries], ["2LU"])
        with np.load(dest / entries[0]["arrays"]) as packed:
            self.assertEqual(packed["mean_spectra"].shape, (1, 32768))
            self.assertEqual(packed["mean_spectra"][0, -1], 3)
            np.testing.assert_array_equal(packed["raw_total_counts"], [32770, 32770])

    def test_multiple_and_duplicate_selection(self):
        for cache in (True, False):
            reads, _, _ = self.inspect(["2LL", "2LU", "2LL"], cache=cache)
            self.assertEqual(reads, ["board1", "board2"])

    def test_all_ifs_unchanged(self):
        reads, _, _ = self.inspect(None)
        self.assertEqual(reads, ["board10", "board1", "board2", "unconfigured"])

    def test_missing_selection_never_falls_back_to_all(self):
        reads, report, _ = self.inspect(["3LL"])
        self.assertEqual(reads, [])
        self.assertEqual(report["streams"], [])

    def test_selected_read_error_preserved(self):
        reads, report, _ = self.inspect(["3LU"], broken="board10")
        self.assertEqual(reads, ["board10"])
        self.assertEqual(report["streams"][0]["error"], "broken")
