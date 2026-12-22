from __future__ import annotations

import unittest
import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

import analyze_existing_sdfits_test as analyzer
import analyze_existing_sdfits_1LU_test as quick_1lu
import analyze_existing_sdfits_2LU_test as quick_2lu
import check_pipeline_environment as environment_check
import inspect_sdfits_diagnostics as standalone_diagnostics
import nanten2_pipeline as unified
import verify_completed_analysis as completed_verifier


def beam_scale_document() -> dict[str, object]:
    return {
        "schema_version": 1,
        "source": "test measurement 2026-08-15",
        "reference_beam": 2,
        "polarizations": {
            "L": {"2": 1.0, "3": 0.9, "4": 0.8, "5": 0.7},
            "R": {"2": 1.0, "3": 0.85, "4": 0.75, "5": 0.65},
        },
    }


def final_publication_qc_document(
    *,
    stage: str,
    flagged_rows: int,
    spur_candidates: int,
    spur_repaired: int,
    candidate: bool,
    source_sdfits: Path | None = None,
) -> dict[str, object]:
    """Build a complete small QC input for final review-summary tests."""
    resolved_source = (
        source_sdfits
        if source_sdfits is not None
        else Path(f"/test/{stage}-1LU.fits")
    ).expanduser().resolve()
    source_stat = resolved_source.stat() if resolved_source.is_file() else None
    candidate_records = (
        [
            {
                "line_name": "12CO(2-1)",
                "stream_name": "1LU",
                "mode": "HOT",
                "candidate_reasons": ["reference_mode_abrupt_step"],
            }
        ]
        if candidate
        else []
    )
    cause_summaries = (
        [
            {
                "line_name": "12CO(2-1)",
                "stream_name": "1LU",
                "hints": [
                    {
                        "code": "if_local_reference_step_candidate",
                        "interpretation": "test review hint",
                        "evidence": "test",
                        "next_check": "inspect raw timeline",
                    }
                ],
            }
        ]
        if candidate
        else []
    )
    return {
        "status": "diagnostics_complete",
        "pipeline_revision": analyzer.PIPELINE_REVISION,
        "observation_name": "observation",
        "stage": stage,
        "product_count": 1,
        "products": [
            {
                "line_name": "12CO(2-1)",
                "stream_name": "1LU",
                "source_sdfits": str(
                    resolved_source
                ),
                "source_size_bytes": (
                    0 if source_stat is None else int(source_stat.st_size)
                ),
                "source_mtime_ns": (
                    0 if source_stat is None else int(source_stat.st_mtime_ns)
                ),
                "row_count": 10,
                "channel_count": (
                    32768 if stage == "raw-precalibration" else 501
                ),
                "flagged_row_count": flagged_rows,
                "spur_candidate_count": spur_candidates,
                "spur_repaired_count": spur_repaired,
            }
        ],
        "cross_if_comparison": {
            "candidate_count": len(candidate_records),
            "candidates": candidate_records,
            "reference_step_coincidence_count": 0,
            "reference_step_coincidences": [],
            "cross_mode_step_coincidence_count": 0,
            "cross_mode_step_coincidences": [],
            "cause_hint_summary_count": len(cause_summaries),
            "cause_hint_summaries": cause_summaries,
        },
    }


def write_default_converter_config(root: Path) -> Path:
    path = root / unified.converter.CONFIG_FILENAME
    path.write_text("[spectrometer]\nname = 'test'\n", encoding="utf-8")
    return path


def write_identity_sdfits(
    path: Path,
    *,
    rest_frequency_hz: float,
    identities: list[tuple[int, int, int, str]],
) -> None:
    """Write a small DATA table with explicit NANTEN2 stream identity rows."""
    from astropy.io import fits

    row_count = len(identities)
    single_dish = fits.BinTableHDU.from_columns(
        [
            fits.Column(
                name="DATA",
                format="3E",
                array=[[1.0, 2.0, 3.0] for _ in range(row_count)],
            ),
            fits.Column(
                name="FDNUM",
                format="J",
                array=[identity[0] for identity in identities],
            ),
            fits.Column(
                name="IFNUM",
                format="J",
                array=[identity[1] for identity in identities],
            ),
            fits.Column(
                name="PLNUM",
                format="J",
                array=[identity[2] for identity in identities],
            ),
            fits.Column(
                name="POLARIZA",
                format="2A",
                array=[identity[3] for identity in identities],
            ),
        ],
        name="SINGLE DISH",
    )
    single_dish.header["RESTFREQ"] = rest_frequency_hz
    fits.HDUList([fits.PrimaryHDU(), single_dish]).writeto(path)


def mock_sdfits_input_identity(
    path: Path,
    *,
    expected_line_name: str,
    expected_stream_name: str,
) -> dict[str, object]:
    """Return deterministic modern identity metadata for manifest tests."""
    del path
    topology = analyzer.stream_topology(expected_stream_name)
    if topology is None:
        raise AssertionError(f"unexpected stream in test: {expected_stream_name}")
    polarization = str(topology["polarization"])
    sideband = str(topology["sideband"])
    return {
        "row_count": 10,
        "channel_count": 3,
        "rest_frequency_hz": analyzer.LINE_RESTFREQ_HZ[expected_line_name],
        "stream_identity_status": "verified",
        "fdnum": int(topology["beam_id"]),
        "ifnum": 0 if sideband == "U" else 1,
        "plnum": 1 if polarization == "L" else 0,
        "polariza": "LL" if polarization == "L" else "RR",
    }


def mock_converter_run_creating_output(
    command: list[str],
    **_kwargs: object,
) -> str:
    """Simulate the external converter writing the requested --out file."""
    output_path = Path(command[command.index("--out") + 1])
    output_path.write_bytes(b"new validated SDFITS")
    return "converter log"


def mock_rebase_creating_converter_manifest(
    *,
    staging_path: Path,
    output_path: Path,
) -> Path:
    """Simulate a rebased formal-converter sidecar for batch publishing."""
    staging_manifest = (
        unified.converter.converter_output_config_manifest_path(staging_path)
    )
    output_manifest = (
        unified.converter.converter_output_config_manifest_path(output_path)
    )
    staging_manifest.write_text(
        json.dumps({"manifest_path": str(output_manifest)}) + "\n",
        encoding="utf-8",
    )
    return staging_manifest


def write_mock_standalone_diagnostic_outputs(
    **kwargs: object,
) -> tuple[Path, list[Path], Path]:
    output = Path(kwargs["output_directory"])
    observation_name = str(kwargs["observation_name"])
    stage = str(kwargs["stage"])
    pdf = output / "diagnostics.pdf"
    png = output / "diagnostics.png"
    qc = output / f"{observation_name}-{stage}-diagnostic-qc.json"
    for path in (pdf, png):
        path.write_bytes(b"complete")
    products = list(kwargs["products"])
    qc.write_text(
        json.dumps(
            {
                "status": "diagnostics_complete",
                "pipeline_revision": analyzer.PIPELINE_REVISION,
                "product_count": len(products),
                "products": [
                    {
                        "line_name": product.line_name,
                        "stream_name": product.stream_name,
                        "source_sdfits": str(product.path),
                        "channel_count": 3,
                    }
                    for product in products
                ],
            }
        ),
        encoding="utf-8",
    )
    return pdf, [png], qc


class PipelineOptionTests(unittest.TestCase):
    def test_quick_wrappers_follow_current_pipeline_features(self) -> None:
        for wrapper, configure, expected_line, expected_stream, expected_root in (
            (
                quick_1lu,
                quick_1lu.configure_1lu_only,
                "12CO(2-1)",
                "1LU",
                Path("data_test_1LU_quick"),
            ),
            (
                quick_2lu,
                quick_2lu.configure_2lu_only,
                "12CO(1-0)",
                "2LU",
                Path("data_test_2LU_quick"),
            ),
        ):
            with self.subTest(stream=expected_stream), mock.patch.multiple(
                analyzer,
                CONVERSION_GROUPS=analyzer.CONVERSION_GROUPS,
                LINE_REDUCTION_CONFIGS=analyzer.LINE_REDUCTION_CONFIGS,
                LINE_REDUCTION_CONFIG_BY_NAME=(
                    analyzer.LINE_REDUCTION_CONFIG_BY_NAME
                ),
                GRID_DEBUG_ONLY=analyzer.GRID_DEBUG_ONLY,
                MAP_BASELINE_MODE=analyzer.MAP_BASELINE_MODE,
                PROCESSED_DIRECTORY=analyzer.PROCESSED_DIRECTORY,
                FINAL_SDFITS_ROOT=analyzer.FINAL_SDFITS_ROOT,
                DIAGNOSTIC_DIRECTORY=analyzer.DIAGNOSTIC_DIRECTORY,
                MAP_DIRECTORY=analyzer.MAP_DIRECTORY,
            ):
                configure()
                self.assertEqual(wrapper.TEST_OUTPUT_ROOT, expected_root)
                self.assertEqual(len(analyzer.CONVERSION_GROUPS), 1)
                self.assertEqual(
                    analyzer.CONVERSION_GROUPS[0].line_name,
                    expected_line,
                )
                self.assertEqual(
                    analyzer.CONVERSION_GROUPS[0].stream_names,
                    (expected_stream,),
                )
                self.assertFalse(analyzer.LINE_REDUCTION_CONFIGS[0].make_combined)
                self.assertEqual(
                    analyzer.FINAL_SDFITS_ROOT,
                    expected_root / "final_sdfits",
                )

    def test_sdfits_row_count_rejects_cube_provenance_table(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "gridded-cube.fits"
            provenance = fits.BinTableHDU.from_columns(
                [fits.Column(name="STEPID", format="8A", array=["step-1"])],
                name="PROVSTEP",
            )
            fits.HDUList([fits.PrimaryHDU(), provenance]).writeto(path)

            with self.assertRaisesRegex(
                RuntimeError,
                "DATA列を持つbinary tableがありません",
            ):
                analyzer.sdfits_table_row_count(path)

    def test_sdfits_row_count_skips_non_spectral_binary_tables(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "sdfits-with-provenance.fits"
            provenance = fits.BinTableHDU.from_columns(
                [fits.Column(name="STEPID", format="8A", array=["step-1"])],
                name="PROVSTEP",
            )
            single_dish = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="DATA",
                        format="3E",
                        array=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                    )
                ],
                name="SINGLE DISH",
            )
            fits.HDUList(
                [fits.PrimaryHDU(), provenance, single_dish]
            ).writeto(path)

            self.assertEqual(analyzer.sdfits_table_row_count(path), 2)

    def test_sdfits_line_identity_accepts_restfrq_within_tolerance(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "12co10.fits"
            single_dish = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="DATA",
                        format="3E",
                        array=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                    )
                ],
                name="SINGLE DISH",
            )
            single_dish.header["RESTFRQ"] = 115.2710000e9
            fits.HDUList([fits.PrimaryHDU(), single_dish]).writeto(path)

            self.assertEqual(
                analyzer.sdfits_table_row_count(
                    path,
                    expected_line_name="12CO(1-0)",
                ),
                2,
            )

    def test_sdfits_line_identity_rejects_wrong_declared_line(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "mislabeled.fits"
            single_dish = fits.BinTableHDU.from_columns(
                [fits.Column(name="DATA", format="3E", array=[[1.0, 2.0, 3.0]])],
                name="SINGLE DISH",
            )
            single_dish.header["RESTFREQ"] = 115.2712018e9
            fits.HDUList([fits.PrimaryHDU(), single_dish]).writeto(path)

            with self.assertRaisesRegex(RuntimeError, "指定輝線と一致しません"):
                analyzer.sdfits_table_row_count(
                    path,
                    expected_line_name="12CO(2-1)",
                )

    def test_sdfits_line_identity_requires_recorded_rest_frequency(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "missing-restfreq.fits"
            single_dish = fits.BinTableHDU.from_columns(
                [fits.Column(name="DATA", format="3E", array=[[1.0, 2.0, 3.0]])],
                name="SINGLE DISH",
            )
            fits.HDUList([fits.PrimaryHDU(), single_dish]).writeto(path)

            with self.assertRaisesRegex(RuntimeError, "静止周波数.*確認できません"):
                analyzer.sdfits_table_row_count(
                    path,
                    expected_line_name="13CO(1-0)",
                )

    def test_sdfits_line_identity_reads_rest_frequency_column(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "column-restfreq.fits"
            single_dish = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="DATA",
                        format="3E",
                        array=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                    ),
                    fits.Column(
                        name="RESTFREQ",
                        format="D",
                        array=[110.2013540e9, 110.2013540e9],
                    ),
                ],
                name="SINGLE DISH",
            )
            fits.HDUList([fits.PrimaryHDU(), single_dish]).writeto(path)

            self.assertEqual(
                analyzer.sdfits_table_row_count(
                    path,
                    expected_line_name="13CO(1-0)",
                ),
                2,
            )

    def test_sdfits_stream_identity_accepts_modern_metadata(self) -> None:
        try:
            import astropy  # noqa: F401
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "13co-4ll.fits"
            write_identity_sdfits(
                path,
                rest_frequency_hz=110.2013540e9,
                identities=[(4, 1, 1, "LL"), (4, 1, 1, "LL")],
            )
            identity = analyzer.sdfits_input_identity(
                path,
                expected_line_name="13CO(1-0)",
                expected_stream_name="4LL",
            )
            self.assertEqual(identity["row_count"], 2)
            self.assertEqual(identity["channel_count"], 3)

    def test_sdfits_stream_identity_rejects_metadata_mismatch(self) -> None:
        try:
            import astropy  # noqa: F401
        except ImportError:
            self.skipTest("Astropy is unavailable")

        cases = (
            ("beam", (4, 1, 1, "LL"), "2LL", "FDNUM"),
            ("sideband", (2, 0, 1, "LL"), "2LL", "IFNUM"),
            ("polarization", (2, 1, 0, "RR"), "2LL", "PLNUM"),
        )
        for label, identity, expected_stream, mismatch_column in cases:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as temporary:
                    path = Path(temporary) / f"wrong-{label}.fits"
                    write_identity_sdfits(
                        path,
                        rest_frequency_hz=110.2013540e9,
                        identities=[identity],
                    )
                    with self.assertRaisesRegex(
                        RuntimeError,
                        f"指定IFと一致しません.*{mismatch_column}",
                    ):
                        analyzer.sdfits_table_row_count(
                            path,
                            expected_line_name="13CO(1-0)",
                            expected_stream_name=expected_stream,
                        )

    def test_sdfits_stream_identity_rejects_mixed_rows(self) -> None:
        try:
            import astropy  # noqa: F401
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "mixed-streams.fits"
            write_identity_sdfits(
                path,
                rest_frequency_hz=110.2013540e9,
                identities=[(2, 1, 1, "LL"), (4, 1, 1, "LL")],
            )
            with self.assertRaisesRegex(RuntimeError, "複数のstream識別値"):
                analyzer.sdfits_table_row_count(
                    path,
                    expected_line_name="13CO(1-0)",
                    expected_stream_name="2LL",
                )

    def test_sdfits_stream_identity_accepts_legacy_zero_metadata(self) -> None:
        try:
            import astropy  # noqa: F401
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "legacy-single-stream.fits"
            write_identity_sdfits(
                path,
                rest_frequency_hz=115.2710000e9,
                identities=[(0, 0, 0, "XX"), (0, 0, 0, "XX")],
            )
            self.assertEqual(
                analyzer.sdfits_table_row_count(
                    path,
                    expected_line_name="12CO(1-0)",
                    expected_stream_name="2LU",
                ),
                2,
            )

    def test_pointing_validation_uses_data_table_after_provenance(self) -> None:
        try:
            from astropy.coordinates import SkyCoord
            from astropy.io import fits
            import astropy.units as u
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "sdfits-with-provenance.fits"
            provenance = fits.BinTableHDU.from_columns(
                [fits.Column(name="STEPID", format="8A", array=["step-1"])],
                name="PROVSTEP",
            )
            single_dish = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="DATA",
                        format="3E",
                        array=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                    ),
                    fits.Column(name="RA", format="D", array=[83.0, 83.1]),
                    fits.Column(name="DEC", format="D", array=[-5.0, -5.1]),
                    fits.Column(
                        name="OBSMODE",
                        format="3A",
                        array=["ON", "ON"],
                    ),
                ],
                name="SINGLE DISH",
            )
            fits.HDUList(
                [fits.PrimaryHDU(), provenance, single_dish]
            ).writeto(path)
            product = analyzer.ConversionProduct(
                line_name="12CO(2-1)",
                stream_name="1LU",
                path=path,
            )
            center = analyzer.ObservationCenter(
                coordinate=SkyCoord(ra=83.05 * u.deg, dec=-5.05 * u.deg),
                ra_deg=83.05,
                dec_deg=-5.05,
                source_paths=(),
            )

            with mock.patch("builtins.print"):
                analyzer.validate_sdfits_pointing([product], center)

    def test_converter_output_qc_validates_data_channel_count(self) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "converted.fits"
            primary = fits.PrimaryHDU()
            primary.header["SITELAT"] = unified.converter.NANTEN2_SITE_LAT_DEG
            primary.header["SITELON"] = unified.converter.NANTEN2_SITE_LON_DEG
            primary.header["SITEELEV"] = unified.converter.NANTEN2_SITE_ELEV_M
            history = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="KEY",
                        format="32A",
                        array=["site_source"],
                    ),
                    fits.Column(
                        name="VALUE",
                        format="64A",
                        array=["lat=cli; lon=cli; elev=cli"],
                    ),
                ],
                name="HISTORY",
            )
            single_dish = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="DATA",
                        format="4E",
                        array=[[1.0, 2.0, 3.0, 4.0]] * 2,
                    ),
                    fits.Column(name="RA", format="D", array=[83.0, 83.1]),
                    fits.Column(name="DEC", format="D", array=[-5.0, -5.1]),
                    fits.Column(
                        name="OBSMODE",
                        format="3A",
                        array=["ON", "ON"],
                    ),
                ],
                name="SINGLE DISH",
            )
            fits.HDUList([primary, history, single_dish]).writeto(path)

            history_values = (
                unified.converter.inspect_converted_sdfits_coordinates(
                    path,
                    stream_name="2LU",
                    line_name="12CO(1-0)",
                    expected_site=unified.converter.NANTEN2_SITE,
                    expected_channel_count=4,
                )
            )
            self.assertEqual(
                history_values["site_source"],
                "lat=cli; lon=cli; elev=cli",
            )
            with self.assertRaisesRegex(RuntimeError, "DATA channel数"):
                unified.converter.inspect_converted_sdfits_coordinates(
                    path,
                    stream_name="2LU",
                    line_name="12CO(1-0)",
                    expected_site=unified.converter.NANTEN2_SITE,
                    expected_channel_count=5,
                )

    def test_atomic_conversion_rebases_converter_manifest_provenance(
        self,
    ) -> None:
        try:
            from astropy.io import fits
        except ImportError:
            self.skipTest("Astropy is unavailable")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            staging = root / ".observation-2LU.staging-test.fits"
            output = root / "observation-2LU.fits"
            staging_manifest = (
                unified.converter.converter_output_config_manifest_path(
                    staging
                )
            )
            output_manifest = (
                unified.converter.converter_output_config_manifest_path(
                    output
                )
            )
            history = fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="KEY",
                        format="32A",
                        array=["config_manifest"],
                    ),
                    fits.Column(
                        name="VALUE",
                        format="1024A",
                        array=[str(staging_manifest)],
                    ),
                ],
                name="HISTORY",
            )
            fits.HDUList([fits.PrimaryHDU(), history]).writeto(staging)
            staging_manifest.write_text(
                json.dumps({"manifest_path": str(staging_manifest)}) + "\n",
                encoding="utf-8",
            )

            returned = (
                unified.converter.rebase_staged_converter_config_manifest(
                    staging_path=staging,
                    output_path=output,
                )
            )
            self.assertEqual(returned, staging_manifest)
            document = json.loads(staging_manifest.read_text(encoding="utf-8"))
            self.assertEqual(document["manifest_path"], str(output_manifest))
            with fits.open(staging, memmap=False) as hdul:
                history_values = unified.converter._history_from_hdul(hdul)
            self.assertEqual(
                history_values["config_manifest"],
                str(output_manifest),
            )
            self.assertFalse(output_manifest.exists())

    def test_raw_inventory_ignores_only_identical_converter_sidecars(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary) / "observation"
            raw.mkdir()
            config_source = raw / "session_config.toml"
            observation_source = raw / "session.toml"
            config_source.write_bytes(b"site config")
            observation_source.write_bytes(b"observation config")
            before = unified.converter.raw_dataset_inventory(raw)

            (raw / "config.toml").write_bytes(config_source.read_bytes())
            derived_observation = raw / "session.obs"
            derived_observation.write_bytes(observation_source.read_bytes())
            after_identical_copies = unified.converter.raw_dataset_inventory(raw)
            self.assertEqual(after_identical_copies, before)

            derived_observation.write_bytes(b"different content")
            after_divergent_copy = unified.converter.raw_dataset_inventory(raw)
            self.assertNotEqual(after_divergent_copy, before)

    def test_standalone_discovery_maps_standard_names_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for line_suffix in ("", "_C18O"):
                for stream_name in ("2LL", "2RL", "3LL", "4LL", "4RL"):
                    (root / f"orion-kl-{stream_name}{line_suffix}.fits").touch()
            (root / "unrelated.fits").touch()
            args = standalone_diagnostics.parse_args(
                [
                    "--discover-directory",
                    str(root),
                    "--line",
                    "13CO(1-0)",
                    "--line",
                    "C18O(1-0)",
                    "--stream",
                    "2LL",
                    "--stream",
                    "2RL",
                    "--stream",
                    "4LL",
                    "--stream",
                    "4RL",
                ]
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_table_row_count",
                return_value=10,
            ):
                products, observation_name = (
                    standalone_diagnostics.products_from_args(args)
                )
            self.assertEqual(observation_name, "orion-kl")
            self.assertEqual(
                [
                    (product.line_name, product.stream_name, product.path.name)
                    for product in products
                ],
                [
                    ("13CO(1-0)", "2LL", "orion-kl-2LL.fits"),
                    ("13CO(1-0)", "2RL", "orion-kl-2RL.fits"),
                    ("13CO(1-0)", "4LL", "orion-kl-4LL.fits"),
                    ("13CO(1-0)", "4RL", "orion-kl-4RL.fits"),
                    ("C18O(1-0)", "2LL", "orion-kl-2LL_C18O.fits"),
                    ("C18O(1-0)", "2RL", "orion-kl-2RL_C18O.fits"),
                    ("C18O(1-0)", "4LL", "orion-kl-4LL_C18O.fits"),
                    ("C18O(1-0)", "4RL", "orion-kl-4RL_C18O.fits"),
                ],
            )

    def test_standalone_discovery_rejects_mixed_observations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "orion-kl-a-2LL.fits").touch()
            (root / "orion-kl-b-4LL.fits").touch()
            args = standalone_diagnostics.parse_args(
                [
                    "--discover-directory",
                    str(root),
                    "--line",
                    "13CO(1-0)",
                ]
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_table_row_count",
                return_value=10,
            ):
                with self.assertRaisesRegex(RuntimeError, "異なる観測名"):
                    standalone_diagnostics.products_from_args(args)

    def test_standalone_discovery_rejects_duplicate_line_and_if(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "orion-kl-a-2LL.fits").touch()
            (root / "orion-kl-b-2LL.fits").touch()
            args = standalone_diagnostics.parse_args(
                [
                    "--discover-directory",
                    str(root),
                    "--line",
                    "13CO(1-0)",
                ]
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_table_row_count",
                return_value=10,
            ):
                with self.assertRaisesRegex(RuntimeError, "複数"):
                    standalone_diagnostics.products_from_args(args)

    def test_standalone_discovery_rejects_unknown_stream(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "orion-kl-2LL.fits").touch()
            args = standalone_diagnostics.parse_args(
                [
                    "--discover-directory",
                    str(root),
                    "--stream",
                    "9XX",
                ]
            )
            with self.assertRaisesRegex(ValueError, "未定義"):
                standalone_diagnostics.products_from_args(args)

    def test_standalone_diagnostics_accepts_arbitrary_sdfits_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdfits = root / "received-from-observer.fits"
            sdfits.touch()
            args = standalone_diagnostics.parse_args(
                [
                    "--input",
                    "13CO(1-0)",
                    "2ll",
                    str(sdfits),
                    "--observation-name",
                    "Orion KL / check",
                ]
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_table_row_count",
                return_value=12,
            ) as row_counter:
                products, observation_name = (
                    standalone_diagnostics.products_from_args(args)
                )
            row_counter.assert_called_once_with(
                sdfits.resolve(),
                expected_line_name="13CO(1-0)",
                expected_stream_name="2LL",
            )
            self.assertEqual(observation_name, "Orion-KL-check")
            self.assertEqual(
                [
                    (product.line_name, product.stream_name, product.path)
                    for product in products
                ],
                [("13CO(1-0)", "2LL", sdfits.resolve())],
            )

    def test_standalone_diagnostics_rejects_wrong_stream_for_line(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            sdfits = Path(temporary) / "wrong.fits"
            sdfits.touch()
            args = standalone_diagnostics.parse_args(
                ["--input", "12CO(2-1)", "2LL", str(sdfits)]
            )
            with self.assertRaisesRegex(ValueError, "未定義のIF"):
                standalone_diagnostics.products_from_args(args)

    def test_standalone_diagnostics_rejects_duplicate_product(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first.fits"
            second = root / "second.fits"
            first.touch()
            second.touch()
            args = standalone_diagnostics.parse_args(
                [
                    "--input",
                    "C18O(1-0)",
                    "4LL",
                    str(first),
                    "--input",
                    "C18O(1-0)",
                    "4ll",
                    str(second),
                ]
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_table_row_count",
                return_value=10,
            ):
                with self.assertRaisesRegex(ValueError, "重複"):
                    standalone_diagnostics.products_from_args(args)

    def test_standalone_diagnostics_publishes_complete_directory_atomically(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdfits = root / "input.fits"
            sdfits.touch()
            output_root = root / "diagnostics"
            args = standalone_diagnostics.parse_args(
                [
                    "--input",
                    "12CO(2-1)",
                    "1LU",
                    str(sdfits),
                    "--observation-name",
                    "atomic-test",
                    "--output-root",
                    str(output_root),
                ]
            )

            with (
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_table_row_count",
                    return_value=10,
                ),
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_input_identity",
                    side_effect=mock_sdfits_input_identity,
                ),
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "save_if_diagnostic_plots",
                    side_effect=write_mock_standalone_diagnostic_outputs,
                ),
            ):
                destination = standalone_diagnostics.run(args)
            self.assertEqual(
                destination,
                (
                    output_root / "atomic-test-raw-precalibration"
                ).resolve(),
            )
            self.assertEqual(
                sorted(path.name for path in destination.iterdir()),
                [
                    "atomic-test-raw-precalibration-diagnostic-qc.json",
                    "atomic-test-raw-precalibration-diagnostic-run.json",
                    "diagnostics.pdf",
                    "diagnostics.png",
                ],
            )
            manifest = json.loads(
                (
                    destination
                    / "atomic-test-raw-precalibration-diagnostic-run.json"
                ).read_text(encoding="utf-8")
            )
            self.assertEqual(
                manifest["status"],
                "standalone_diagnostics_complete",
            )
            self.assertEqual(manifest["schema_version"], 4)
            self.assertEqual(manifest["input_count"], 1)
            self.assertEqual(manifest["inputs"][0]["row_count"], 10)
            self.assertEqual(manifest["inputs"][0]["channel_count"], 3)
            self.assertEqual(
                manifest["inputs"][0]["rest_frequency_hz"],
                230.5380000e9,
            )
            self.assertEqual(
                manifest["inputs"][0]["stream_identity_status"],
                "verified",
            )
            self.assertEqual(
                {
                    key: manifest["inputs"][0][key]
                    for key in ("fdnum", "ifnum", "plnum", "polariza")
                },
                {"fdnum": 1, "ifnum": 0, "plnum": 1, "polariza": "LL"},
            )
            self.assertEqual(manifest["artifact_count"], 3)
            self.assertEqual(
                {
                    record["relative_path"]
                    for record in manifest["artifacts"]
                },
                {
                    "atomic-test-raw-precalibration-diagnostic-qc.json",
                    "diagnostics.pdf",
                    "diagnostics.png",
                },
            )
            self.assertTrue(
                all(
                    re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
                    for record in manifest["artifacts"]
                )
            )
            self.assertFalse(
                any("staging" in path.name for path in output_root.iterdir())
            )
            manifest_path = (
                destination
                / "atomic-test-raw-precalibration-diagnostic-run.json"
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_input_identity",
                side_effect=mock_sdfits_input_identity,
            ):
                report = (
                    standalone_diagnostics.validate_diagnostic_run_manifest(
                        manifest_path
                    )
                )
            self.assertEqual(report["status"], "verified")
            self.assertEqual(report["artifact_count"], 3)
            self.assertEqual(report["schema_version"], 4)

            changed_identity = mock_sdfits_input_identity(
                sdfits,
                expected_line_name="12CO(2-1)",
                expected_stream_name="1LU",
            )
            changed_identity["fdnum"] = 4
            with (
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_input_identity",
                    return_value=changed_identity,
                ),
                self.assertRaisesRegex(RuntimeError, "物理identity metadata"),
            ):
                standalone_diagnostics.validate_diagnostic_run_manifest(
                    manifest_path
                )

            changed_channel_identity = mock_sdfits_input_identity(
                sdfits,
                expected_line_name="12CO(2-1)",
                expected_stream_name="1LU",
            )
            changed_channel_identity["channel_count"] = 4
            with (
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_input_identity",
                    return_value=changed_channel_identity,
                ),
                self.assertRaisesRegex(RuntimeError, "channel_count"),
            ):
                standalone_diagnostics.validate_diagnostic_run_manifest(
                    manifest_path
                )

            legacy_schema_three = json.loads(
                manifest_path.read_text(encoding="utf-8")
            )
            legacy_schema_three["schema_version"] = 3
            legacy_schema_three["inputs"][0].pop("channel_count")
            manifest_path.write_text(
                json.dumps(legacy_schema_three),
                encoding="utf-8",
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_input_identity",
                side_effect=mock_sdfits_input_identity,
            ):
                legacy_three_report = (
                    standalone_diagnostics.validate_diagnostic_run_manifest(
                        manifest_path
                    )
                )
            self.assertEqual(legacy_three_report["schema_version"], 3)

            legacy_manifest = json.loads(
                manifest_path.read_text(encoding="utf-8")
            )
            legacy_manifest["schema_version"] = 2
            for key in (
                "rest_frequency_hz",
                "stream_identity_status",
                "fdnum",
                "ifnum",
                "plnum",
                "polariza",
            ):
                legacy_manifest["inputs"][0].pop(key)
            manifest_path.write_text(
                json.dumps(legacy_manifest),
                encoding="utf-8",
            )
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_table_row_count",
                return_value=10,
            ):
                legacy_report = (
                    standalone_diagnostics.validate_diagnostic_run_manifest(
                        manifest_path
                    )
                )
            self.assertEqual(legacy_report["schema_version"], 2)

    def test_standalone_manifest_detects_missing_tampered_and_changed_files(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdfits = root / "input.fits"
            sdfits.touch()
            output_root = root / "diagnostics"
            args = standalone_diagnostics.parse_args(
                [
                    "--input",
                    "12CO(2-1)",
                    "1LU",
                    str(sdfits),
                    "--observation-name",
                    "verify-test",
                    "--output-root",
                    str(output_root),
                ]
            )
            with (
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_table_row_count",
                    return_value=10,
                ),
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_input_identity",
                    side_effect=mock_sdfits_input_identity,
                ),
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "save_if_diagnostic_plots",
                    side_effect=write_mock_standalone_diagnostic_outputs,
                ),
            ):
                destination = standalone_diagnostics.run(args)
            manifest_path = (
                destination
                / "verify-test-raw-precalibration-diagnostic-run.json"
            )
            pdf = destination / "diagnostics.pdf"
            original_pdf = pdf.read_bytes()
            with mock.patch.object(
                standalone_diagnostics.analyzer,
                "sdfits_input_identity",
                side_effect=mock_sdfits_input_identity,
            ):
                pdf.unlink()
                with self.assertRaisesRegex(FileNotFoundError, "成果物"):
                    standalone_diagnostics.validate_diagnostic_run_manifest(
                        manifest_path
                    )
                pdf.write_bytes(original_pdf)
                pdf.write_bytes(b"tampered")
                self.assertEqual(len(original_pdf), len(b"tampered"))
                with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                    standalone_diagnostics.validate_diagnostic_run_manifest(
                        manifest_path
                    )
                pdf.write_bytes(original_pdf)
                sdfits.write_bytes(b"input changed")
                with self.assertRaisesRegex(RuntimeError, "サイズ"):
                    standalone_diagnostics.validate_diagnostic_run_manifest(
                        manifest_path
                    )

    def test_standalone_diagnostics_removes_partial_staging_on_failure(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdfits = root / "input.fits"
            sdfits.touch()
            output_root = root / "diagnostics"
            args = standalone_diagnostics.parse_args(
                [
                    "--input",
                    "12CO(2-1)",
                    "1LU",
                    str(sdfits),
                    "--observation-name",
                    "failed-test",
                    "--output-root",
                    str(output_root),
                ]
            )

            def fail_after_partial_write(**kwargs: object) -> None:
                output = Path(kwargs["output_directory"])
                (output / "partial.pdf").write_bytes(b"partial")
                raise RuntimeError("synthetic diagnostic failure")

            with (
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_table_row_count",
                    return_value=10,
                ),
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "save_if_diagnostic_plots",
                    side_effect=fail_after_partial_write,
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "synthetic"):
                    standalone_diagnostics.run(args)
            self.assertFalse(
                (output_root / "failed-test-raw-precalibration").exists()
            )
            self.assertEqual(list(output_root.iterdir()), [])

    def test_standalone_processed_diagnostics_requires_and_publishes_review_companion(self) -> None:
        for include_auxiliary in (False, True):
            with self.subTest(include_auxiliary=include_auxiliary), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                sdfits = root / "input.fits"
                sdfits.touch()
                args = standalone_diagnostics.parse_args([
                    "--input", "12CO(2-1)", "1LU", str(sdfits),
                    "--observation-name", "processed-review", "--stage", "processed",
                    "--output-root", str(root / "diagnostics"),
                ])

                def outputs(**kwargs):
                    result = write_mock_standalone_diagnostic_outputs(**kwargs)
                    if include_auxiliary:
                        analyzer.reference_time_auxiliary_path(result[0]).write_bytes(b"review tables")
                    return result

                with (
                    mock.patch.object(analyzer, "sdfits_table_row_count", return_value=10),
                    mock.patch.object(analyzer, "sdfits_input_identity", side_effect=mock_sdfits_input_identity),
                    mock.patch.object(analyzer, "save_if_diagnostic_plots", side_effect=outputs),
                ):
                    if include_auxiliary:
                        destination = standalone_diagnostics.run(args)
                        auxiliary = destination / "diagnostics-aux-review.pdf"
                        self.assertEqual(auxiliary.read_bytes(), b"review tables")
                        manifest = json.loads(next(destination.glob("*-diagnostic-run.json")).read_text())
                        self.assertIn(auxiliary.name, {record["relative_path"] for record in manifest["artifacts"]})
                    else:
                        with self.assertRaisesRegex(RuntimeError, "aux-review.pdf"):
                            standalone_diagnostics.run(args)
                        self.assertEqual(list((root / "diagnostics").iterdir()), [])

    def test_standalone_diagnostics_never_overwrites_completed_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdfits = root / "input.fits"
            sdfits.touch()
            output_root = root / "diagnostics"
            destination = output_root / "protected-raw-precalibration"
            destination.mkdir(parents=True)
            marker = destination / "keep.txt"
            marker.write_text("original", encoding="utf-8")
            args = standalone_diagnostics.parse_args(
                [
                    "--input",
                    "12CO(2-1)",
                    "1LU",
                    str(sdfits),
                    "--observation-name",
                    "protected",
                    "--output-root",
                    str(output_root),
                ]
            )
            with (
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "sdfits_table_row_count",
                    return_value=10,
                ),
                mock.patch.object(
                    standalone_diagnostics.analyzer,
                    "save_if_diagnostic_plots",
                ) as save,
            ):
                with self.assertRaisesRegex(FileExistsError, "上書き"):
                    standalone_diagnostics.run(args)
            save.assert_not_called()
            self.assertEqual(marker.read_text(encoding="utf-8"), "original")

    def test_raw_diagnostic_does_not_label_detector_values_as_kelvin(
        self,
    ) -> None:
        scantable = SimpleNamespace(
            meta={"BUNIT": "K"},
            table=SimpleNamespace(columns=()),
        )
        self.assertEqual(
            analyzer.diagnostic_intensity_unit(
                scantable,
                raw_detector_values=True,
            ),
            "raw detector units",
        )
        self.assertEqual(
            analyzer.diagnostic_intensity_unit(scantable),
            "K",
        )

    def test_environment_check_reports_missing_dependencies_without_raw(
        self,
    ) -> None:
        args = SimpleNamespace(
            working_directory=Path("/work"),
            converter_runner="auto",
            analysis_only=False,
        )
        with (
            mock.patch.object(
                environment_check,
                "module_record",
                side_effect=lambda name: {
                    "available": name != "sd_radio_spectral_fits"
                },
            ),
            mock.patch.object(
                environment_check.converter,
                "resolve_converter_command_prefix",
                side_effect=FileNotFoundError("converter missing"),
            ),
        ):
            report = environment_check.check_environment(args)
        self.assertEqual(report["status"], "incomplete")
        self.assertIn(
            "sd_radio_spectral_fits",
            report["analysis_api"]["missing_modules"],
        )
        self.assertFalse(report["converter_cli"]["ready"])

    def test_environment_check_proves_analysis_and_converter_apis(self) -> None:
        args = SimpleNamespace(
            working_directory=Path("/work"),
            converter_runner="path",
            analysis_only=False,
        )
        prefix = ("/active/bin/necst_v4_sdfits_converter",)
        with (
            mock.patch.object(
                environment_check,
                "module_record",
                return_value={"available": True, "version": "test"},
            ),
            mock.patch.object(
                environment_check.analyzer,
                "validate_analysis_dependency_api",
            ) as validate_analysis,
            mock.patch.object(
                environment_check.converter,
                "resolve_converter_command_prefix",
                return_value=prefix,
            ) as resolve_converter,
            mock.patch.object(
                environment_check.converter,
                "preflight_converter_command",
            ) as preflight_converter,
        ):
            report = environment_check.check_environment(args)
        self.assertEqual(report["status"], "ready")
        validate_analysis.assert_called_once_with()
        resolve_converter.assert_called_once_with(
            working_directory=Path("/work"),
            runner="path",
            explicit_command=None,
        )
        preflight_converter.assert_called_once_with(
            prefix,
            working_directory=Path("/work"),
        )

    def test_dependency_signature_preflight_accepts_keywords_or_kwargs(self) -> None:
        def explicit(*, required: object) -> None:
            del required

        def flexible(**kwargs: object) -> None:
            del kwargs

        analyzer._require_callable_keywords(
            explicit,
            label="explicit",
            keywords=("required",),
        )
        analyzer._require_callable_keywords(
            flexible,
            label="flexible",
            keywords=("any_future_keyword",),
        )

    def test_dependency_signature_preflight_rejects_incompatible_api(self) -> None:
        def incompatible(*, old_name: object) -> None:
            del old_name

        with self.assertRaisesRegex(RuntimeError, "missing=new_name"):
            analyzer._require_callable_keywords(
                incompatible,
                label="incompatible",
                keywords=("new_name",),
            )

    def test_quicklook_defaults_to_non_interpolating_spur_mode(self) -> None:
        args = analyzer.parse_args(["/tmp/raw"])
        options = analyzer.build_run_options(args)
        self.assertEqual(options.spur_mode, "flag")
        self.assertIsNone(options.velocity_range_kms)
        self.assertIsNone(options.raw_diagnostic_velocity_range_kms)
        self.assertIsNone(options.raw_diagnostic_frequency_range_ghz)
        self.assertEqual(options.linefree_ranges_kms, ())
        self.assertEqual(
            options.beam_scale_source,
            analyzer.BUILTIN_BEAM_SCALE_SOURCE,
        )
        self.assertEqual(
            options.beam_response_ratios,
            analyzer.BEAM_RESPONSE_RATIO_BY_POLARIZATION,
        )
        self.assertIsNone(options.beam_scale_config_path)

    def test_external_beam_scale_config_is_strictly_validated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "beam-scale.json"
            config_path.write_text(
                json.dumps(beam_scale_document()),
                encoding="utf-8",
            )
            options = analyzer.build_run_options(
                analyzer.parse_args(
                    [
                        "/tmp/raw",
                        "--beam-scale-config",
                        str(config_path),
                    ]
                )
            )
            self.assertEqual(
                options.beam_scale_source,
                "test measurement 2026-08-15",
            )
            self.assertEqual(options.beam_response_ratios["L"][4], 0.8)
            self.assertEqual(
                options.beam_scale_config_path,
                config_path.resolve(),
            )
            self.assertRegex(options.beam_scale_config_sha256 or "", r"^[0-9a-f]{64}$")

    def test_invalid_beam_scale_configs_are_rejected(self) -> None:
        missing_beam = beam_scale_document()
        del missing_beam["polarizations"]["L"]["5"]
        negative_ratio = beam_scale_document()
        negative_ratio["polarizations"]["R"]["4"] = -0.1
        non_unit_reference = beam_scale_document()
        non_unit_reference["polarizations"]["L"]["2"] = 0.99
        unknown_key = beam_scale_document()
        unknown_key["comment"] = "typo catcher"
        cases = (
            ("missing beam", missing_beam, "beam 2,3,4,5"),
            ("negative ratio", negative_ratio, "正の有限値"),
            ("reference ratio", non_unit_reference, "1.0"),
            ("unknown key", unknown_key, "unknown=comment"),
        )
        with tempfile.TemporaryDirectory() as temporary:
            for index, (label, document, pattern) in enumerate(cases):
                with self.subTest(label=label):
                    config_path = Path(temporary) / f"invalid-{index}.json"
                    config_path.write_text(
                        json.dumps(document),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(ValueError, pattern):
                        analyzer.load_beam_scale_config(config_path)

    def test_manual_ranges_are_validated_and_sorted(self) -> None:
        args = analyzer.parse_args(
            [
                "/tmp/raw",
                "--velocity-range",
                "-80",
                "100",
                "--raw-diagnostic-frequency-range",
                "114.9",
                "115.4",
                "--line-free-range",
                "50",
                "80",
                "--line-free-range",
                "-70",
                "-30",
                "--spur-mode",
                "repair",
            ]
        )
        options = analyzer.build_run_options(args)
        self.assertEqual(options.velocity_range_kms, (-80.0, 100.0))
        self.assertEqual(
            options.raw_diagnostic_frequency_range_ghz,
            (114.9, 115.4),
        )
        self.assertEqual(
            options.linefree_ranges_kms,
            ((-70.0, -30.0), (50.0, 80.0)),
        )
        self.assertEqual(options.spur_mode, "repair")

    def test_overlapping_linefree_ranges_are_rejected(self) -> None:
        args = analyzer.parse_args(
            [
                "/tmp/raw",
                "--line-free-range",
                "-50",
                "20",
                "--line-free-range",
                "10",
                "40",
            ]
        )
        with self.assertRaisesRegex(ValueError, "重なっ"):
            analyzer.build_run_options(args)

    def test_requested_velocity_must_fit_every_selected_line(self) -> None:
        template = analyzer.LINE_REDUCTION_CONFIGS[0]
        broad = {
            template.line_name: replace(
                template,
                calibration_vlsrk_range_kms=(-100.0, 120.0),
                velocity_min_kms=-100.0,
                velocity_max_kms=120.0,
            )
        }
        manual = analyzer.apply_requested_velocity_range(
            broad,
            (-40.0, 60.0),
        )
        self.assertEqual(
            analyzer.resolved_velocity_bounds(manual[template.line_name]),
            (-40.0, 60.0),
        )
        with self.assertRaisesRegex(ValueError, "共通SDFITS帯域"):
            analyzer.apply_requested_velocity_range(
                broad,
                (-120.0, 60.0),
            )

    def test_spur_off_disables_rejection_parameters(self) -> None:
        template = replace(
            analyzer.LINE_REDUCTION_CONFIGS[0],
            calibration_vlsrk_range_kms=(-50.0, 50.0),
            velocity_min_kms=-50.0,
            velocity_max_kms=50.0,
        )
        disabled = analyzer.apply_spur_mode_to_configs(
            {template.line_name: template},
            spur_mode="off",
        )[template.line_name]
        self.assertIsNone(disabled.calibration_qc_sigma)
        self.assertIsNone(disabled.row_qc_sigma)
        self.assertIsNone(disabled.row_qc_abs_peak_k)

    def test_automatic_signal_range_rejects_single_channel_spike(self) -> None:
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy is not installed in this Python runtime")
        velocity_axis = np.arange(-200.0, 201.0, 1.0)
        rng = np.random.default_rng(20260824)
        spectrum = rng.normal(0.0, 0.15, velocity_axis.size)
        spectrum += 3.0 * np.exp(
            -0.5 * ((velocity_axis + 40.0) / 4.0) ** 2
        )
        spectrum[velocity_axis == 60.0] += 30.0
        template = next(
            config
            for config in analyzer.LINE_REDUCTION_CONFIGS
            if config.line_name == "12CO(1-0)"
        )
        config = replace(
            template,
            calibration_vlsrk_range_kms=(-200.0, 200.0),
            velocity_min_kms=-200.0,
            velocity_max_kms=200.0,
            velocity_step_kms=1.0,
        )
        with (
            mock.patch.object(
                analyzer,
                "_import_analysis_dependencies",
                return_value=(np, None, None, None),
            ),
            mock.patch.object(
                analyzer,
                "spectral_axis_in_display_unit",
                return_value=(velocity_axis, "km/s"),
            ),
            mock.patch.object(
                analyzer,
                "exposure_weighted_mean_on_spectrum",
                return_value=(spectrum, 8),
            ),
        ):
            selected = analyzer.select_automatic_signal_analysis_range(
                object(),
                config=config,
                signal_windows=("-50:-30", "55:65"),
            )
        self.assertEqual(selected, (-80.0, 0.0))
        self.assertFalse(selected[0] <= 60.0 <= selected[1])

    def test_automatic_signal_range_stops_for_only_channel_artifacts(
        self,
    ) -> None:
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy is not installed in this Python runtime")
        velocity_axis = np.arange(-200.0, 201.0, 1.0)
        rng = np.random.default_rng(20260824)
        spectrum = rng.normal(0.0, 0.15, velocity_axis.size)
        spectrum[velocity_axis == 60.0] += 30.0
        template = next(
            config
            for config in analyzer.LINE_REDUCTION_CONFIGS
            if config.line_name == "12CO(1-0)"
        )
        config = replace(
            template,
            calibration_vlsrk_range_kms=(-200.0, 200.0),
            velocity_min_kms=-200.0,
            velocity_max_kms=200.0,
            velocity_step_kms=1.0,
        )
        with (
            mock.patch.object(
                analyzer,
                "_import_analysis_dependencies",
                return_value=(np, None, None, None),
            ),
            mock.patch.object(
                analyzer,
                "spectral_axis_in_display_unit",
                return_value=(velocity_axis, "km/s"),
            ),
            mock.patch.object(
                analyzer,
                "exposure_weighted_mean_on_spectrum",
                return_value=(spectrum, 8),
            ),
            self.assertRaisesRegex(RuntimeError, "channel artifact"),
        ):
            analyzer.select_automatic_signal_analysis_range(
                object(),
                config=config,
                signal_windows=("55:65",),
            )

    def test_runtime_beam_scale_is_used_for_automatic_velocity_reference(
        self,
    ) -> None:
        template = next(
            config
            for config in analyzer.LINE_REDUCTION_CONFIGS
            if config.line_name == "12CO(1-0)"
        )
        config = replace(
            template,
            calibration_vlsrk_range_kms=(-100.0, 100.0),
            velocity_min_kms=-100.0,
            velocity_max_kms=100.0,
        )
        product = analyzer.ConversionProduct(
            "12CO(1-0)",
            "2LU",
            Path("reference-2LU.fits"),
        )
        calibrated = object()
        broad_velocity = object()
        ratios = {
            "L": {2: 1.0, 3: 0.9, 4: 0.8, 5: 0.7},
            "R": {2: 1.0, 3: 0.85, 4: 0.75, 5: 0.65},
        }
        regrid = SimpleNamespace(
            run_velocity_regrid=mock.Mock(return_value=broad_velocity)
        )
        with (
            mock.patch.object(
                analyzer,
                "_import_reduction_dependencies",
                return_value=(None, regrid, None, None, None),
            ),
            mock.patch.object(
                analyzer,
                "calibrate_if_product",
                return_value=calibrated,
            ),
            mock.patch.object(
                analyzer,
                "apply_manual_beam_relative_scale",
            ) as apply_scale,
            mock.patch.object(
                analyzer,
                "detect_row_baseline_signal_windows",
                return_value=(),
            ),
            mock.patch.object(
                analyzer,
                "select_automatic_signal_analysis_range",
                return_value=(-40.0, 60.0),
            ),
        ):
            refined = analyzer.refine_velocity_configs_from_detected_signal(
                [product],
                {config.line_name: config},
                beam_response_ratios=ratios,
            )
        apply_scale.assert_called_once_with(
            calibrated,
            product,
            beam_response_ratios=ratios,
        )
        self.assertEqual(
            analyzer.resolved_velocity_bounds(refined[config.line_name]),
            (-40.0, 60.0),
        )

    def test_runtime_beam_scale_controls_fdnum_multipliers(self) -> None:
        class FakeColumn:
            def drop_duplicates(self) -> "FakeColumn":
                return self

            def tolist(self) -> list[int]:
                return [2, 4]

        class FakeTable:
            columns = ("FDNUM",)

            def __getitem__(self, key: str) -> FakeColumn:
                self.assert_fdnum(key)
                return FakeColumn()

            @staticmethod
            def assert_fdnum(key: str) -> None:
                if key != "FDNUM":
                    raise KeyError(key)

        ratios = {
            "L": {2: 1.0, 3: 0.9, 4: 0.8, 5: 0.7},
            "R": {2: 1.0, 3: 0.85, 4: 0.75, 5: 0.65},
        }
        scale_api = mock.Mock()
        scantable_utils = SimpleNamespace(apply_relative_scale=scale_api)
        with mock.patch.object(
            analyzer,
            "_import_reduction_dependencies",
            return_value=(None, None, None, scantable_utils, None),
        ):
            analyzer.apply_manual_beam_relative_scale(
                SimpleNamespace(table=FakeTable()),
                analyzer.ConversionProduct(
                    "12CO(1-0)",
                    "2LU",
                    Path("2LU.fits"),
                ),
                beam_response_ratios=ratios,
            )
        self.assertEqual(scale_api.call_args.args[1], {2: 1.0, 4: 1.25})
        self.assertEqual(
            scale_api.call_args.kwargs["key_columns"],
            analyzer.RELATIVE_SCALE_KEY_COLUMNS,
        )

    def test_runtime_beam_scale_reaches_every_if_reduction(self) -> None:
        config = replace(
            analyzer.LINE_REDUCTION_CONFIGS[0],
            calibration_vlsrk_range_kms=(-40.0, 60.0),
            velocity_min_kms=-40.0,
            velocity_max_kms=60.0,
            make_combined=False,
        )
        product = analyzer.ConversionProduct(
            config.line_name,
            "1LU",
            Path("1LU.fits"),
        )
        reduced = analyzer.ReducedIfProduct(
            source=product,
            scantable=object(),
            path=Path("1LU-reduced.fits"),
        )
        ratios = {
            "L": {2: 1.0, 3: 0.9, 4: 0.8, 5: 0.7},
            "R": {2: 1.0, 3: 0.85, 4: 0.75, 5: 0.65},
        }
        with (
            mock.patch.object(
                analyzer,
                "_import_reduction_dependencies",
                return_value=(None, None, None, SimpleNamespace(), None),
            ),
            mock.patch.object(
                analyzer,
                "reduce_if_product",
                return_value=reduced,
            ) as reduce_one,
        ):
            results = analyzer.reduce_all_lines(
                [product],
                Path("work"),
                "observation",
                {config.line_name: config},
                beam_response_ratios=ratios,
            )
        self.assertEqual(len(results), 1)
        reduce_one.assert_called_once_with(
            product,
            config,
            Path("work"),
            linefree_ranges_kms=(),
            spur_mode="flag",
            beam_response_ratios=ratios,
        )

    def test_unified_entry_forwards_every_analysis_choice(self) -> None:
        args = unified.parse_args(
            [
                "/tmp/raw",
                "--stream",
                "1LU",
                "--velocity-range",
                "-40",
                "60",
                "--raw-diagnostic-velocity-range",
                "-120",
                "140",
                "--line-free-range",
                "-40",
                "-20",
                "--line-free-range",
                "30",
                "60",
                "--spur-mode",
                "off",
                "--final-fits-dir",
                "final",
                "--overwrite-final-fits",
            ]
        )
        forwarded = unified.analysis_arguments(args)
        reparsed = analyzer.parse_args(forwarded)
        options = analyzer.build_run_options(reparsed)
        self.assertEqual(reparsed.stream_names, ["1LU"])
        self.assertEqual(options.velocity_range_kms, (-40.0, 60.0))
        self.assertEqual(
            options.raw_diagnostic_velocity_range_kms,
            (-120.0, 140.0),
        )
        self.assertEqual(
            options.linefree_ranges_kms,
            ((-40.0, -20.0), (30.0, 60.0)),
        )
        self.assertEqual(options.spur_mode, "off")
        self.assertTrue(reparsed.overwrite_final_fits)

    def test_unified_entry_forwards_exact_converter_outputs(self) -> None:
        args = unified.parse_args(["/tmp/raw", "--stream", "1LU"])
        exact_path = Path("/tmp/work/data_test/fits_data/raw-1LU.fits")
        provenance_paths = [
            Path("/tmp/work/data_test/fits_data/raw-conversion-run.json"),
            Path("/tmp/work/configs/observation.conf"),
        ]
        forwarded = unified.analysis_arguments(
            args,
            input_sdfits_paths=[exact_path],
            provenance_artifact_paths=provenance_paths,
        )
        reparsed = analyzer.parse_args(forwarded)
        self.assertEqual(reparsed.input_sdfits_paths, [exact_path])
        self.assertEqual(
            reparsed.provenance_artifact_paths,
            provenance_paths,
        )

    def test_unified_entry_forwards_beam_scale_config(self) -> None:
        config_path = Path("calibration/beam-scale.json")
        args = unified.parse_args(
            [
                "/tmp/raw",
                "--beam-scale-config",
                str(config_path),
            ]
        )
        reparsed = analyzer.parse_args(unified.analysis_arguments(args))
        self.assertEqual(reparsed.beam_scale_config, config_path)

    def test_exact_input_list_ignores_stale_matching_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            input_directory = root / analyzer.OUTPUT_DIRECTORY
            raw.mkdir()
            input_directory.mkdir(parents=True)
            current = input_directory / "observation-1LU.fits"
            stale = input_directory / "observation-2LU.fits"
            current.touch()
            stale.touch()
            with mock.patch.object(
                analyzer,
                "sdfits_table_row_count",
                return_value=10,
            ):
                products = analyzer.load_existing_sdfits_products(
                    raw,
                    root,
                    allowed_input_paths=[current],
                )
            self.assertEqual(
                [(product.line_name, product.stream_name) for product in products],
                [("12CO(2-1)", "1LU")],
            )
            self.assertNotIn(stale.resolve(), {item.path.resolve() for item in products})

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_records_exact_files(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"validated-sdfits-placeholder")
            converter_config_manifest = (
                unified.converter.converter_output_config_manifest_path(
                    output_path
                )
            )
            converter_config_manifest.write_text(
                json.dumps({"manifest_path": str(converter_config_manifest)})
                + "\n",
                encoding="utf-8",
            )
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            manifest_path = unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            document = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(document["status"], "conversion_complete")
            self.assertEqual(document["schema_version"], 9)
            self.assertEqual(document["converter_runner"], "auto")
            self.assertIsNone(document["converter_command"])
            self.assertEqual(document["converter_channel_mode"], "full")
            self.assertEqual(
                document["conversion_spectral_policy"],
                {
                    "mode": "full",
                    "full_mode_channel_slice": "[0, frequency_axis.nchan)",
                },
            )
            self.assertEqual(document["product_count"], 1)
            self.assertEqual(
                document["converter_config"]["path"],
                str(config_path.resolve()),
            )
            self.assertRegex(
                document["converter_config"]["sha256"],
                r"^[0-9a-f]{64}$",
            )
            self.assertEqual(
                document["products"][0]["path"],
                str(output_path.resolve()),
            )
            self.assertEqual(document["products"][0]["line_name"], "12CO(2-1)")
            self.assertEqual(document["products"][0]["stream_name"], "1LU")
            self.assertEqual(document["products"][0]["row_count"], 10)
            self.assertEqual(document["products"][0]["channel_count"], 3)
            self.assertEqual(
                document["products"][0]["rest_frequency_hz"],
                analyzer.LINE_RESTFREQ_HZ["12CO(2-1)"],
            )
            self.assertEqual(
                document["products"][0]["stream_identity_status"],
                "verified",
            )
            self.assertEqual(document["products"][0]["fdnum"], 1)
            self.assertEqual(document["products"][0]["ifnum"], 0)
            self.assertEqual(document["products"][0]["plnum"], 1)
            self.assertEqual(document["products"][0]["polariza"], "LL")
            sidecar_record = document["products"][0][
                "converter_config_manifest"
            ]
            self.assertEqual(
                sidecar_record["path"],
                str(converter_config_manifest.resolve()),
            )
            self.assertRegex(sidecar_record["sha256"], r"^[0-9a-f]{64}$")
            loaded = unified.load_conversion_run_manifest(
                args=args,
                working_directory=root,
            )
            self.assertEqual(loaded, (output_path.resolve(),))
            converter_config_manifest.write_text(
                "tampered converter provenance\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                RuntimeError,
                "converter config manifest.*変更",
            ):
                unified.load_conversion_run_manifest(
                    args=args,
                    working_directory=root,
                )

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_rejects_changed_sdfits(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"first-version")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            output_path.write_bytes(b"changed-version-is-longer")
            with self.assertRaisesRegex(RuntimeError, "サイズ"):
                unified.load_conversion_run_manifest(
                    args=args,
                    working_directory=root,
                )

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_rejects_changed_channel_mode(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"full-channel-sdfits")
            full_args = unified.parse_args([str(raw), "--stream", "1LU"])
            unified.write_conversion_run_manifest(
                args=full_args,
                output_paths=[output_path],
                working_directory=root,
            )
            config_args = unified.parse_args(
                [
                    str(raw),
                    "--stream",
                    "1LU",
                    "--converter-channel-mode",
                    "config",
                ]
            )
            with self.assertRaisesRegex(RuntimeError, "channel mode"):
                unified.load_conversion_run_manifest(
                    args=config_args,
                    working_directory=root,
                )

    def test_conversion_manifest_rejects_changed_physical_identity(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"same-file-metadata")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            initial_identity = mock_sdfits_input_identity(
                output_path,
                expected_line_name="12CO(2-1)",
                expected_stream_name="1LU",
            )
            changed_identity = dict(initial_identity)
            changed_identity.update(
                {
                    "stream_identity_status": "legacy_unverified_zero_metadata",
                    "fdnum": 0,
                    "ifnum": 0,
                    "plnum": 0,
                    "polariza": "XX",
                }
            )
            with mock.patch.object(
                unified.analyzer,
                "sdfits_input_identity",
                side_effect=[initial_identity, changed_identity],
            ):
                unified.write_conversion_run_manifest(
                    args=args,
                    output_paths=[output_path],
                    working_directory=root,
                )
                with self.assertRaisesRegex(
                    RuntimeError,
                    "物理identity metadata",
                ):
                    unified.load_conversion_run_manifest(
                        args=args,
                        working_directory=root,
                    )

    def test_conversion_manifest_rejects_changed_data_channel_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"same-file-channel-metadata")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            initial_identity = mock_sdfits_input_identity(
                output_path,
                expected_line_name="12CO(2-1)",
                expected_stream_name="1LU",
            )
            changed_identity = dict(initial_identity)
            changed_identity["channel_count"] = 4
            with mock.patch.object(
                unified.analyzer,
                "sdfits_input_identity",
                side_effect=[initial_identity, changed_identity],
            ):
                unified.write_conversion_run_manifest(
                    args=args,
                    output_paths=[output_path],
                    working_directory=root,
                )
                with self.assertRaisesRegex(RuntimeError, "DATA channel数"):
                    unified.load_conversion_run_manifest(
                        args=args,
                        working_directory=root,
                    )

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_accepts_legacy_schema_four(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"legacy-schema-four")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            manifest_path = unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            document = json.loads(manifest_path.read_text(encoding="utf-8"))
            document["schema_version"] = 4
            for key in (
                "line_name",
                "stream_name",
                "row_count",
                "rest_frequency_hz",
                "stream_identity_status",
                "fdnum",
                "ifnum",
                "plnum",
                "polariza",
                "channel_count",
            ):
                document["products"][0].pop(key)
            manifest_path.write_text(
                json.dumps(document, ensure_ascii=False),
                encoding="utf-8",
            )

            loaded = unified.load_conversion_run_manifest(
                args=args,
                working_directory=root,
            )
            self.assertEqual(loaded, (output_path.resolve(),))

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_accepts_legacy_schema_five(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"legacy-schema-five")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            manifest_path = unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            document = json.loads(manifest_path.read_text(encoding="utf-8"))
            document["schema_version"] = 5
            document.pop("converter_channel_mode")
            document.pop("conversion_spectral_policy")
            manifest_path.write_text(
                json.dumps(document, ensure_ascii=False),
                encoding="utf-8",
            )

            loaded = unified.load_conversion_run_manifest(
                args=args,
                working_directory=root,
            )
            self.assertEqual(loaded, (output_path.resolve(),))

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_accepts_legacy_schema_six(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"legacy-schema-six")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            manifest_path = unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            document = json.loads(manifest_path.read_text(encoding="utf-8"))
            document["schema_version"] = 6
            document["products"][0].pop("channel_count")
            manifest_path.write_text(
                json.dumps(document, ensure_ascii=False),
                encoding="utf-8",
            )

            loaded = unified.load_conversion_run_manifest(
                args=args,
                working_directory=root,
            )
            self.assertEqual(loaded, (output_path.resolve(),))

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_rejects_changed_raw_inventory(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            raw = root / "observation"
            raw.mkdir()
            raw_file = raw / "spectral-table.db"
            raw_file.write_bytes(b"raw-version-one")
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"converted-from-version-one")
            args = unified.parse_args([str(raw), "--stream", "1LU"])
            unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            raw_file.write_bytes(b"raw-version-two-is-different")
            with self.assertRaisesRegex(RuntimeError, "rawデータ"):
                unified.load_conversion_run_manifest(
                    args=args,
                    working_directory=root,
                )

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_rejects_same_basename_different_raw(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_default_converter_config(root)
            first_raw = root / "first" / "observation"
            second_raw = root / "second" / "observation"
            first_raw.mkdir(parents=True)
            second_raw.mkdir(parents=True)
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"same-basename")
            first_args = unified.parse_args([str(first_raw), "--stream", "1LU"])
            unified.write_conversion_run_manifest(
                args=first_args,
                output_paths=[output_path],
                working_directory=root,
            )
            second_args = unified.parse_args([str(second_raw), "--stream", "1LU"])
            with self.assertRaisesRegex(RuntimeError, "rawデータ"):
                unified.load_conversion_run_manifest(
                    args=second_args,
                    working_directory=root,
                )

    @mock.patch.object(
        unified.analyzer,
        "sdfits_input_identity",
        side_effect=mock_sdfits_input_identity,
    )
    def test_conversion_manifest_rejects_changed_explicit_config(
        self,
        _identity: mock.Mock,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "configs" / "august-observation.conf"
            config_path.parent.mkdir()
            config_path.write_bytes(b"config-version-one")
            raw = root / "observation"
            raw.mkdir()
            output_directory = root / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"converted-with-explicit-config")
            args = unified.parse_args(
                [
                    str(raw),
                    "--stream",
                    "1LU",
                    "--converter-config",
                    str(config_path),
                ]
            )
            unified.write_conversion_run_manifest(
                args=args,
                output_paths=[output_path],
                working_directory=root,
            )
            config_path.write_bytes(b"config-version-two")
            with self.assertRaisesRegex(RuntimeError, "spectrometer config"):
                unified.load_conversion_run_manifest(
                    args=args,
                    working_directory=root,
                )

    def test_relative_converter_config_resolves_from_working_directory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            expected = root / "configs" / "observation.conf"
            expected.parent.mkdir()
            expected.touch()
            resolved = unified.converter.resolve_converter_config_path(
                Path("configs/observation.conf"),
                working_directory=root,
            )
            self.assertEqual(resolved, expected.resolve())

    def test_converter_runner_prefers_active_path_executable(self) -> None:
        executable = "/opt/nanten/bin/necst_v4_sdfits_converter"
        with mock.patch.object(
            unified.converter.shutil,
            "which",
            side_effect=lambda name: (
                executable
                if name == unified.converter.CONVERTER_EXECUTABLE
                else None
            ),
        ):
            prefix = unified.converter.resolve_converter_command_prefix(
                working_directory=Path("/tmp"),
                runner="auto",
            )
        self.assertEqual(prefix, (str(Path(executable).resolve()),))

    def test_explicit_converter_command_supports_python_module_prefix(
        self,
    ) -> None:
        python = "/opt/nanten converter/bin/python"
        with mock.patch.object(
            unified.converter.shutil,
            "which",
            side_effect=lambda name: python if name == python else None,
        ):
            prefix = unified.converter.resolve_converter_command_prefix(
                working_directory=Path("/tmp"),
                runner="poetry",
                explicit_command=(
                    f"'{python}' -m necst.necst_v4_sdfits_converter"
                ),
            )
        self.assertEqual(
            prefix,
            (python, "-m", "necst.necst_v4_sdfits_converter"),
        )

    def test_explicit_converter_command_rejects_empty_value(self) -> None:
        with self.assertRaisesRegex(ValueError, "空"):
            unified.converter.resolve_converter_command_prefix(
                working_directory=Path("/tmp"),
                explicit_command="   ",
            )

    def test_explicit_converter_command_preserves_venv_python_symlink(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "base-python"
            target.write_text("#!/bin/sh\n", encoding="utf-8")
            target.chmod(0o755)
            venv_python = root / "venv-python"
            venv_python.symlink_to(target)
            with mock.patch.object(
                unified.converter.shutil,
                "which",
                return_value=str(venv_python),
            ):
                prefix = unified.converter.resolve_converter_command_prefix(
                    working_directory=root,
                    explicit_command=(
                        f"{venv_python} -m "
                        "necst.necst_v4_sdfits_converter"
                    ),
                )
            self.assertEqual(prefix[0], str(venv_python))

    def test_converter_runner_uses_poetry_only_with_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with mock.patch.object(
                unified.converter.shutil,
                "which",
                side_effect=lambda name: (
                    "/opt/bin/poetry" if name == "poetry" else None
                ),
            ):
                with self.assertRaisesRegex(FileNotFoundError, "pyproject"):
                    unified.converter.resolve_converter_command_prefix(
                        working_directory=root,
                        runner="poetry",
                    )
                (root / "pyproject.toml").write_text(
                    "[project]\nname = 'nanten-test'\nversion = '0.0.0'\n",
                    encoding="utf-8",
                )
                prefix = unified.converter.resolve_converter_command_prefix(
                    working_directory=root,
                    runner="poetry",
                )
            self.assertEqual(
                prefix,
                (
                    str(Path("/opt/bin/poetry").resolve()),
                    "run",
                    unified.converter.CONVERTER_EXECUTABLE,
                ),
            )

    def test_converter_commands_share_resolved_runner_prefix(self) -> None:
        prefix = ("/active/bin/necst_v4_sdfits_converter",)
        convert_command = unified.converter.converter_command(
            data_dir=Path("/raw"),
            config_path=Path("/config.toml"),
            stream_name="2LU",
            output_path=Path("/out.fits"),
            channel_slice="[0,32768)",
            command_prefix=prefix,
        )
        inspect_command = unified.converter.spectral_table_inspection_command(
            Path("/raw"),
            command_prefix=prefix,
        )
        self.assertEqual(convert_command[0], prefix[0])
        self.assertEqual(inspect_command[0], prefix[0])
        self.assertIn("--channel-slice", convert_command)
        self.assertNotIn("--vlsrk-kms-slice", convert_command)

    def test_converter_rejects_velocity_and_channel_slice_together(self) -> None:
        with self.assertRaisesRegex(ValueError, "同時に指定"):
            unified.converter.converter_command(
                data_dir=Path("/raw"),
                config_path=Path("/config.toml"),
                stream_name="2LU",
                output_path=Path("/out.fits"),
                vlsrk_kms_slice="[-500,400]",
                channel_slice="[0,32768)",
            )

    def test_converter_channel_mode_defaults_to_full(self) -> None:
        converter_args = unified.converter.parse_args(["/raw"])
        unified_args = unified.parse_args(["/raw"])
        self.assertEqual(converter_args.converter_channel_mode, "full")
        self.assertEqual(unified_args.converter_channel_mode, "full")
        explicit = unified.parse_args(
            ["/raw", "--converter-channel-mode", "config"]
        )
        self.assertEqual(explicit.converter_channel_mode, "config")

    def test_converter_reads_full_channel_count_with_both_toml_paths(self) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
channel_slice_spec = "[17000,18200)"
[spectrometers.frequency_axis]
nchan = 32768

[[spectrometers]]
name = "2LL"
[spectrometers.frequency_axis]
nchan = 16384
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            expected = {"2LU": 32768, "2LL": 16384}
            self.assertEqual(
                unified.converter.load_stream_channel_counts(config_path),
                expected,
            )
            with mock.patch.object(unified.converter, "tomllib", None):
                self.assertEqual(
                    unified.converter.load_stream_channel_counts(config_path),
                    expected,
                )

    def test_converter_reads_configured_slice_width_with_both_toml_paths(
        self,
    ) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
channel_slice_spec = "[17000,18200)"
[spectrometers.frequency_axis]
nchan = 32768

[[spectrometers]]
name = "2LL"
channel_slice_spec = "(9,20]"
[spectrometers.frequency_axis]
nchan = 16384

[[spectrometers]]
name = "1LU"
[spectrometers.frequency_axis]
nchan = 64
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            expected = {"2LU": 1200, "2LL": 11, "1LU": 64}
            self.assertEqual(
                unified.converter.load_configured_stream_channel_counts(
                    config_path
                ),
                expected,
            )
            with mock.patch.object(unified.converter, "tomllib", None):
                self.assertEqual(
                    unified.converter.load_configured_stream_channel_counts(
                        config_path
                    ),
                    expected,
                )

    def test_conversion_plan_is_non_mutating_and_reports_mode_widths(
        self,
    ) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
channel_slice_spec = "[10,20)"
[spectrometers.frequency_axis]
nchan = 32
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()
            config_path = root / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            output_directory = root / unified.converter.OUTPUT_DIRECTORY
            with (
                mock.patch.object(
                    unified.converter,
                    "resolve_converter_command_prefix",
                    return_value=("converter",),
                ),
                mock.patch.object(
                    unified.converter,
                    "preflight_converter_command",
                ),
                mock.patch.object(
                    unified.converter,
                    "inspect_available_spectral_tables",
                    return_value={"observation-xffts-board1": 2},
                ),
                mock.patch.object(
                    unified.converter.shutil,
                    "disk_usage",
                    return_value=SimpleNamespace(free=10 << 30),
                ),
            ):
                full_plan = unified.converter.build_conversion_plan(
                    raw,
                    root,
                    selected_stream_names=["2LU"],
                    converter_config_path=config_path,
                )
                config_plan = unified.converter.build_conversion_plan(
                    raw,
                    root,
                    selected_stream_names=["2LU"],
                    converter_config_path=config_path,
                    converter_channel_mode="config",
                )
            self.assertFalse(output_directory.exists())
            self.assertTrue(full_plan["ready"])
            self.assertFalse(full_plan["mutations_performed"])
            self.assertEqual(full_plan["schema_version"], 2)
            self.assertEqual(
                full_plan["raw_dataset_inventory"]["file_count"],
                0,
            )
            self.assertEqual(full_plan["product_count"], 1)
            self.assertEqual(
                full_plan["products"][0]["output_channel_count"],
                32,
            )
            self.assertEqual(
                config_plan["products"][0]["output_channel_count"],
                10,
            )
            self.assertLess(
                config_plan["estimated_bytes"],
                full_plan["estimated_bytes"],
            )

    def test_conversion_plan_reports_insufficient_disk_without_writing(
        self,
    ) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
[spectrometers.frequency_axis]
nchan = 32768
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()
            config_path = root / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            with (
                mock.patch.object(
                    unified.converter,
                    "resolve_converter_command_prefix",
                    return_value=("converter",),
                ),
                mock.patch.object(
                    unified.converter,
                    "preflight_converter_command",
                ),
                mock.patch.object(
                    unified.converter,
                    "inspect_available_spectral_tables",
                    return_value={"observation-xffts-board1": 10000},
                ),
                mock.patch.object(
                    unified.converter.shutil,
                    "disk_usage",
                    return_value=SimpleNamespace(free=0),
                ),
            ):
                plan = unified.converter.build_conversion_plan(
                    raw,
                    root,
                    selected_stream_names=["2LU"],
                    converter_config_path=config_path,
                )
            self.assertEqual(plan["status"], "insufficient_disk_space")
            self.assertFalse(plan["ready"])
            self.assertFalse(
                (root / unified.converter.OUTPUT_DIRECTORY).exists()
            )

    def test_full_channel_estimate_counts_both_lower_sideband_lines(self) -> None:
        total, products = unified.converter.estimate_full_channel_conversion_bytes(
            selected_streams={"2LL"},
            missing_streams={},
            stream_table_bindings={"2LL": "spectral-2LL"},
            available_table_rows={"observation-spectral-2LL": 10},
            stream_channel_counts={"2LL": 100},
        )
        per_product = (
            10
            * (100 * 4 + unified.converter.FULL_CHANNEL_ROW_OVERHEAD_BYTES)
            + unified.converter.FULL_CHANNEL_PRODUCT_OVERHEAD_BYTES
        )
        self.assertEqual(total, 2 * per_product)
        self.assertEqual(len(products), 2)
        self.assertEqual(
            {item["line_name"] for item in products},
            {"13CO(1-0)", "C18O(1-0)"},
        )

    def test_full_channel_disk_preflight_rejects_insufficient_space(self) -> None:
        with mock.patch.object(
            unified.converter.shutil,
            "disk_usage",
            return_value=SimpleNamespace(free=1 << 30),
        ):
            with self.assertRaisesRegex(RuntimeError, "空き容量"):
                unified.converter.preflight_full_channel_disk_space(
                    output_directory=Path("/out"),
                    estimated_bytes=2 << 30,
                    product_count=1,
                )

    def test_convert_all_full_mode_overrides_config_slice(self) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
channel_slice_spec = "[10,20)"
[spectrometers.frequency_axis]
nchan = 32
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()
            config_path = root / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            with (
                mock.patch.object(
                    unified.converter,
                    "resolve_converter_command_prefix",
                    return_value=("converter",),
                ),
                mock.patch.object(
                    unified.converter,
                    "preflight_converter_command",
                ),
                mock.patch.object(
                    unified.converter,
                    "inspect_available_spectral_tables",
                    return_value={"observation-xffts-board1": 2},
                ) as inspect_tables,
                mock.patch.object(
                    unified.converter.shutil,
                    "disk_usage",
                    return_value=SimpleNamespace(free=10 << 30),
                ),
                mock.patch.object(
                    unified.converter,
                    "run_converter_with_live_log",
                    side_effect=mock_converter_run_creating_output,
                ) as run_converter,
                mock.patch.object(
                    unified.converter,
                    "rebase_staged_converter_config_manifest",
                    side_effect=mock_rebase_creating_converter_manifest,
                ) as rebase_manifest,
                mock.patch.object(
                    unified.converter,
                    "inspect_converted_sdfits_coordinates",
                    return_value={},
                ) as inspect_sdfits,
                mock.patch.object(
                    unified.converter,
                    "validate_converter_site_provenance",
                ),
            ):
                outputs = unified.converter.convert_all(
                    raw,
                    root,
                    selected_stream_names=["2LU"],
                    converter_config_path=config_path,
                )
            self.assertEqual(len(outputs), 1)
            inspect_tables.assert_called_once()
            command = run_converter.call_args.args[0]
            self.assertEqual(
                command[command.index("--channel-slice") + 1],
                "[0,32)",
            )
            self.assertNotIn("--vlsrk-kms-slice", command)
            staging_path = Path(command[command.index("--out") + 1])
            self.assertNotEqual(staging_path, outputs[0])
            self.assertEqual(outputs[0].read_bytes(), b"new validated SDFITS")
            self.assertFalse(staging_path.exists())
            staging_manifest = (
                unified.converter.converter_output_config_manifest_path(
                    staging_path
                )
            )
            output_manifest = (
                unified.converter.converter_output_config_manifest_path(
                    outputs[0]
                )
            )
            self.assertFalse(staging_manifest.exists())
            self.assertEqual(
                json.loads(output_manifest.read_text(encoding="utf-8"))[
                    "manifest_path"
                ],
                str(output_manifest),
            )
            rebase_manifest.assert_called_once_with(
                staging_path=staging_path,
                output_path=outputs[0],
            )
            inspect_sdfits.assert_called_once_with(
                staging_path,
                stream_name="2LU",
                line_name="12CO(1-0)",
                expected_site=unified.converter.NANTEN2_SITE,
                expected_channel_count=32,
            )

    def test_convert_all_config_mode_keeps_config_slice_policy(self) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
channel_slice_spec = "[10,20)"
[spectrometers.frequency_axis]
nchan = 32
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()
            config_path = root / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            with (
                mock.patch.object(
                    unified.converter,
                    "resolve_converter_command_prefix",
                    return_value=("converter",),
                ),
                mock.patch.object(
                    unified.converter,
                    "preflight_converter_command",
                ),
                mock.patch.object(
                    unified.converter,
                    "inspect_available_spectral_tables",
                    return_value={"observation-xffts-board1": 2},
                ),
                mock.patch.object(
                    unified.converter,
                    "preflight_conversion_disk_space",
                ) as disk_preflight,
                mock.patch.object(
                    unified.converter,
                    "run_converter_with_live_log",
                    side_effect=mock_converter_run_creating_output,
                ) as run_converter,
                mock.patch.object(
                    unified.converter,
                    "inspect_converted_sdfits_coordinates",
                    return_value={},
                ) as inspect_sdfits,
                mock.patch.object(
                    unified.converter,
                    "validate_converter_site_provenance",
                ),
            ):
                outputs = unified.converter.convert_all(
                    raw,
                    root,
                    selected_stream_names=["2LU"],
                    converter_config_path=config_path,
                    converter_channel_mode="config",
                )
            command = run_converter.call_args.args[0]
            self.assertNotIn("--channel-slice", command)
            self.assertNotIn("--vlsrk-kms-slice", command)
            disk_preflight.assert_called_once()
            self.assertEqual(
                disk_preflight.call_args.kwargs["channel_mode"],
                "config",
            )
            self.assertEqual(
                disk_preflight.call_args.kwargs["product_count"],
                1,
            )
            staging_path = Path(command[command.index("--out") + 1])
            self.assertNotEqual(staging_path, outputs[0])
            self.assertEqual(outputs[0].read_bytes(), b"new validated SDFITS")
            self.assertFalse(staging_path.exists())
            inspect_sdfits.assert_called_once_with(
                staging_path,
                stream_name="2LU",
                line_name="12CO(1-0)",
                expected_site=unified.converter.NANTEN2_SITE,
                expected_channel_count=10,
            )

    def test_failed_conversion_validation_preserves_existing_output(self) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
[spectrometers.frequency_axis]
nchan = 32
""".strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()
            config_path = root / "multi.conf"
            config_path.write_text(config_text + "\n", encoding="utf-8")
            output_directory = root / unified.converter.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            existing_output = output_directory / "observation-2LU.fits"
            existing_output.write_bytes(b"previous validated SDFITS")
            with (
                mock.patch.object(
                    unified.converter,
                    "resolve_converter_command_prefix",
                    return_value=("converter",),
                ),
                mock.patch.object(
                    unified.converter,
                    "preflight_converter_command",
                ),
                mock.patch.object(
                    unified.converter,
                    "inspect_available_spectral_tables",
                    return_value={"observation-xffts-board1": 2},
                ),
                mock.patch.object(
                    unified.converter.shutil,
                    "disk_usage",
                    return_value=SimpleNamespace(free=10 << 30),
                ),
                mock.patch.object(
                    unified.converter,
                    "run_converter_with_live_log",
                    side_effect=mock_converter_run_creating_output,
                ),
                mock.patch.object(
                    unified.converter,
                    "inspect_converted_sdfits_coordinates",
                    side_effect=RuntimeError("channel QC failed"),
                ),
                mock.patch.object(
                    unified.converter,
                    "validate_converter_site_provenance",
                ) as provenance_qc,
            ):
                with self.assertRaisesRegex(RuntimeError, "channel QC failed"):
                    unified.converter.convert_all(
                        raw,
                        root,
                        selected_stream_names=["2LU"],
                        converter_config_path=config_path,
                    )
            self.assertEqual(
                existing_output.read_bytes(),
                b"previous validated SDFITS",
            )
            self.assertEqual(list(output_directory.glob(".*.fits")), [])
            provenance_qc.assert_not_called()

    def test_conversion_batch_rejects_changed_raw_or_config_before_publish(
        self,
    ) -> None:
        config_text = """
[[spectrometers]]
name = "2LU"
db_stream_name = "xffts-board1"
[spectrometers.frequency_axis]
nchan = 32
""".strip()
        cases = (
            ("raw", "rawデータがraw→SDFITS変換中に変更"),
            ("config", "spectrometer configがraw→SDFITS変換中に変更"),
        )
        for mutation_kind, expected_message in cases:
            with self.subTest(mutation=mutation_kind):
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    raw = root / "observation"
                    raw.mkdir()
                    (raw / "initial.data").write_bytes(b"initial raw")
                    config_path = root / "multi.conf"
                    config_path.write_text(
                        config_text + "\n",
                        encoding="utf-8",
                    )
                    output_directory = root / unified.converter.OUTPUT_DIRECTORY
                    output_directory.mkdir(parents=True)
                    existing_output = (
                        output_directory / "observation-2LU.fits"
                    )
                    existing_output.write_bytes(b"previous validated SDFITS")

                    def mutating_converter_run(
                        command: list[str],
                        **kwargs: object,
                    ) -> str:
                        log = mock_converter_run_creating_output(
                            command,
                            **kwargs,
                        )
                        if mutation_kind == "raw":
                            (raw / "arrived-during-conversion.data").write_bytes(
                                b"new raw"
                            )
                        else:
                            config_path.write_text(
                                config_text + "\n# changed during conversion\n",
                                encoding="utf-8",
                            )
                        return log

                    with (
                        mock.patch.object(
                            unified.converter,
                            "resolve_converter_command_prefix",
                            return_value=("converter",),
                        ),
                        mock.patch.object(
                            unified.converter,
                            "preflight_converter_command",
                        ),
                        mock.patch.object(
                            unified.converter,
                            "inspect_available_spectral_tables",
                            return_value={"observation-xffts-board1": 2},
                        ),
                        mock.patch.object(
                            unified.converter.shutil,
                            "disk_usage",
                            return_value=SimpleNamespace(free=10 << 30),
                        ),
                        mock.patch.object(
                            unified.converter,
                            "run_converter_with_live_log",
                            side_effect=mutating_converter_run,
                        ),
                        mock.patch.object(
                            unified.converter,
                            "inspect_converted_sdfits_coordinates",
                            return_value={},
                        ),
                        mock.patch.object(
                            unified.converter,
                            "validate_converter_site_provenance",
                        ),
                    ):
                        with self.assertRaisesRegex(
                            RuntimeError,
                            expected_message,
                        ):
                            unified.converter.convert_all(
                                raw,
                                root,
                                selected_stream_names=["2LU"],
                                converter_config_path=config_path,
                            )
                    self.assertEqual(
                        existing_output.read_bytes(),
                        b"previous validated SDFITS",
                    )
                    self.assertEqual(
                        list(output_directory.glob(".*.fits")),
                        [],
                    )

    def test_converter_runner_preflight_requires_successful_help(self) -> None:
        prefix = ("/active/bin/necst_v4_sdfits_converter",)
        with mock.patch.object(
            unified.converter.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout="usage", stderr=""),
        ) as run:
            unified.converter.preflight_converter_command(
                prefix,
                working_directory=Path("/work"),
            )
        self.assertEqual(run.call_args.args[0], [prefix[0], "--help"])
        with mock.patch.object(
            unified.converter.subprocess,
            "run",
            return_value=SimpleNamespace(
                returncode=2,
                stdout="",
                stderr="missing dependency",
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "missing dependency"):
                unified.converter.preflight_converter_command(
                    prefix,
                    working_directory=Path("/work"),
                )

    def test_plan_progress_preserves_single_json_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "observation"
            raw.mkdir()
            config = root / "multi.conf"
            config.write_text(
                '[[spectrometers]]\nname="2LU"\ndb_stream_name="xffts-board1"\n'
                '[spectrometers.frequency_axis]\nnchan=32\n',
            )
            worker = root / "converter.py"
            worker.write_text("""
from types import SimpleNamespace
def parse_args(argv): return SimpleNamespace()
def load_spectrometer_config(path):
    return {"streams": [SimpleNamespace(name="2LU"), SimpleNamespace(name="3LU")]}
def _resolve_runtime_naming(*args, **kwargs):
    return dict(db_namespace="", telescope="", spectral_time_source="", xffts_timestamp_scale="",
                xffts_gps_suffix_means="", spectrometer_time_offset_sec=0)
def _resolve_spec_table_name(namespace, telescope, stream):
    return "observation-xffts-board" + ("1" if stream.name == "2LU" else "10")
necstdb = SimpleNamespace(opendb=lambda path: None)
def _discover_spectral_time_tables_for_inspection(db):
    return [{"table": "observation-xffts-board10"}, {"table": "observation-xffts-board1"}], []
def _read_structured_array_tolerant(db, table):
    assert table == "observation-xffts-board1", table
    return [1, 2]
""")
            prefix = shlex.join([sys.executable, str(worker)])
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(unified.Path, "cwd", return_value=root),
                mock.patch.object(unified.converter.shutil, "disk_usage", return_value=SimpleNamespace(free=10 << 30)),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                result = unified.main([
                    str(raw), "--stream", "2LU", "--converter-config", str(config),
                    "--converter-command", prefix, "--plan-only",
                ])
            self.assertEqual(result, 0)
            plan = json.loads(stdout.getvalue())
            self.assertEqual(plan["available_table_rows"], {"observation-xffts-board1": 2})
            self.assertEqual(plan["missing_streams"], {})
            self.assertTrue(plan["ready"])
            self.assertFalse(plan["mutations_performed"])
            self.assertEqual(plan["product_count"], 1)
            self.assertEqual(Path(plan["output_directory"]).resolve(), root.resolve() / "observation_pipeline" / unified.converter.OUTPUT_DIRECTORY)
            self.assertFalse((root / "observation_pipeline").exists())
            self.assertFalse((root / unified.converter.OUTPUT_DIRECTORY).exists())
            self.assertIn("[plan +", stderr.getvalue())
            self.assertIn("PID=", stderr.getvalue())
            self.assertIn("変換計画が完了", stderr.getvalue())

    def test_raw_inspection_wait_reports_progress_without_corrupting_output(self) -> None:
        inspection = {
            "candidate_tables": [{"table": "spectral"}],
            "streams": [{"table": "spectral", "nrow_total": 7}],
        }
        worker = (
            "import json,sys,time; "
            f"report=json.dumps({inspection!r}); "
            "sys.stdout.write(report[:10]); sys.stdout.flush(); "
            "sys.stderr.write('x'*70000); sys.stderr.flush(); "
            "time.sleep(0.15); sys.stdout.write(report[10:]); sys.stdout.flush()"
        )
        messages = []
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            unified.converter, "SPECTRAL_INSPECTION_PROGRESS_INTERVAL_SECONDS", 0.02,
        ):
            rows = unified.converter.inspect_available_spectral_tables(
                Path(directory), Path(directory), os.environ.copy(),
                command_prefix=[sys.executable, "-c", worker], progress=messages.append,
            )
        self.assertEqual(rows, {"spectral": 7})
        self.assertTrue(any("完了待ち" in message for message in messages))

    def test_raw_inspection_interrupt_stops_child_process(self) -> None:
        processes = []
        real_popen = unified.converter.subprocess.Popen

        def launch(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            processes.append(process)
            return process

        def interrupt(message):
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            unified.converter.subprocess, "Popen", side_effect=launch,
        ):
            with self.assertRaises(KeyboardInterrupt):
                unified.converter._run_spectral_table_inspection(
                    [sys.executable, "-c", "import time; time.sleep(60)"],
                    working_directory=Path(directory), environment=os.environ.copy(),
                    progress=interrupt,
                )
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].poll())

    def test_converter_plan_only_does_not_start_conversion(self) -> None:
        plan = {"ready": True, "mutations_performed": False}
        with (
            mock.patch.object(
                unified.converter,
                "build_conversion_plan",
                return_value=plan,
            ) as build_plan,
            mock.patch.object(
                unified.converter,
                "convert_all",
            ) as convert_all,
            mock.patch("builtins.print") as print_output,
        ):
            result = unified.converter.main(
                ["/raw", "--stream", "2LU", "--plan-only"]
            )
        self.assertEqual(result, 0)
        build_plan.assert_called_once()
        convert_all.assert_not_called()
        self.assertEqual(print_output.call_count, 1)
        printed_plan = json.loads(print_output.call_args.args[0])
        self.assertFalse(printed_plan["mutations_performed"])

    def test_unified_plan_only_stops_before_conversion_and_analysis(self) -> None:
        plan = {"ready": True, "mutations_performed": False}
        with (
            mock.patch.object(
                unified.converter,
                "build_conversion_plan",
                return_value=plan,
            ) as build_plan,
            mock.patch.object(
                unified.converter,
                "convert_all",
            ) as convert_all,
            mock.patch.object(unified.analyzer, "main") as analyze,
            mock.patch.object(
                unified,
                "write_conversion_run_manifest",
            ) as write_manifest,
            mock.patch("builtins.print") as print_output,
        ):
            result = unified.main(
                ["/raw", "--stream", "2LU", "--plan-only"]
            )
        self.assertEqual(result, 0)
        build_plan.assert_called_once()
        convert_all.assert_not_called()
        analyze.assert_not_called()
        write_manifest.assert_not_called()
        self.assertEqual(print_output.call_count, 1)
        printed_plan = json.loads(print_output.call_args.args[0])
        self.assertEqual(
            printed_plan["pipeline_entry_revision"],
            unified.PIPELINE_ENTRY_REVISION,
        )

    def test_unified_plan_only_rejects_analysis_options(self) -> None:
        with mock.patch.object(
            unified.converter,
            "build_conversion_plan",
        ) as build_plan:
            result = unified.main(
                ["/raw", "--plan-only", "--velocity-range", "-5", "10"]
            )
        self.assertEqual(result, 2)
        build_plan.assert_not_called()

    def test_observation_output_collision_stops_before_conversion(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(unified.converter, "convert_all") as convert:
            root = Path(tmp).resolve()
            raw = root / "obs"
            raw.mkdir()
            work = root / "obs_pipeline"
            (work / "completed").mkdir(parents=True)
            with mock.patch.object(Path, "cwd", return_value=root), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(unified.main([str(raw)]), 2)
                self.assertEqual(unified.main([str(root)]), 2)
            convert.assert_not_called()

    def test_explicit_final_dir_keeps_original_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with (
                mock.patch.object(Path, "cwd", return_value=root),
                mock.patch.object(unified.converter, "convert_all", return_value=[root / "if.fits"]) as convert,
                mock.patch.object(unified, "write_conversion_run_manifest", return_value=None),
                mock.patch.object(analyzer, "main", return_value=0) as analyze,
            ):
                self.assertEqual(unified.main([str(root / "obs"), "--final-fits-dir", "custom"]), 0)
            self.assertEqual(convert.call_args.kwargs["output_root"], root)
            self.assertEqual(analyze.call_args.kwargs["working_directory"], root)
            self.assertEqual(analyzer.parse_args(analyze.call_args.args[0]).final_fits_dir, Path("custom"))
            self.assertFalse((root / "obs_pipeline").exists())

    def test_skip_conversion_uses_observation_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            work = root / "obs_pipeline"
            (work / analyzer.OUTPUT_DIRECTORY).mkdir(parents=True)
            with (
                mock.patch.object(Path, "cwd", return_value=root),
                mock.patch.object(unified, "load_conversion_run_manifest", return_value=()) as load,
                mock.patch.object(analyzer, "main", return_value=0) as analyze,
            ):
                self.assertEqual(unified.main([str(root / "obs"), "--skip-conversion"]), 0)
            self.assertEqual(load.call_args.kwargs["working_directory"], work)
            self.assertEqual(analyze.call_args.kwargs["working_directory"], work)

    def test_unified_run_preserves_converter_config_and_manifest_provenance(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()
            config_path = root / "configs" / "august.conf"
            config_path.parent.mkdir()
            config_path.write_text("[spectrometer]\n", encoding="utf-8")
            work = root / "observation_pipeline"
            output_directory = work / analyzer.OUTPUT_DIRECTORY
            output_directory.mkdir(parents=True)
            output_path = output_directory / "observation-1LU.fits"
            output_path.write_bytes(b"converted")
            converter_config_manifest = (
                unified.converter.converter_output_config_manifest_path(
                    output_path
                )
            )
            converter_config_manifest.write_text(
                json.dumps({"manifest_path": str(converter_config_manifest)})
                + "\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(
                    unified.Path,
                    "cwd",
                    return_value=root,
                ),
                mock.patch.object(
                    unified.converter,
                    "convert_all",
                    return_value=[output_path],
                ) as convert_all,
                mock.patch.object(
                    unified.analyzer,
                    "sdfits_input_identity",
                    side_effect=mock_sdfits_input_identity,
                ),
                mock.patch.object(
                    unified.analyzer,
                    "main",
                    return_value=0,
                ) as analyze,
            ):
                result = unified.main(
                    [
                        str(raw),
                        "--stream",
                        "1LU",
                        "--converter-config",
                        str(config_path),
                    ]
                )
            self.assertEqual(result, 0)
            convert_all.assert_called_once_with(
                raw,
                root,
                output_root=work,
                selected_stream_names=["1LU"],
                converter_config_path=config_path.resolve(),
                converter_runner="auto",
                converter_command=None,
                converter_channel_mode="full",
                raw_diagnostic_directory=mock.ANY,
                raw_diagnostic_callback=mock.ANY,
            )
            analyzer_arguments = analyze.call_args.args[0]
            reparsed = analyzer.parse_args(analyzer_arguments)
            self.assertEqual(analyze.call_args.kwargs["working_directory"], work)
            self.assertEqual(reparsed.final_fits_dir, work / "completed")
            self.assertEqual(reparsed.input_sdfits_paths, [output_path])
            self.assertEqual(
                reparsed.provenance_artifact_paths,
                [
                    (
                        output_directory
                        / "observation-conversion-run.json"
                    ).resolve(),
                    config_path.resolve(),
                    converter_config_manifest.resolve(),
                ],
            )

    def test_completed_qc_loader_rejects_wrong_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "raw-qc.json"
            path.write_text(
                json.dumps(
                    final_publication_qc_document(
                        stage="raw-precalibration",
                        flagged_rows=0,
                        spur_candidates=0,
                        spur_repaired=0,
                        candidate=False,
                    )
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "stage"):
                analyzer.load_completed_diagnostic_qc(
                    path,
                    observation_name="observation",
                    expected_stage="processed",
                )

    def test_completed_qc_provenance_binds_exact_sdfits_and_channels(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "observation-1LU.fits"
            source.write_bytes(b"raw-sdfits-placeholder")
            product = analyzer.ConversionProduct(
                "12CO(2-1)",
                "1LU",
                source,
            )
            document = final_publication_qc_document(
                stage="raw-precalibration",
                flagged_rows=0,
                spur_candidates=0,
                spur_repaired=0,
                candidate=False,
                source_sdfits=source,
            )
            current_identity = {
                "row_count": 10,
                "channel_count": 32768,
                "rest_frequency_hz": analyzer.LINE_RESTFREQ_HZ[
                    "12CO(2-1)"
                ],
                "stream_identity_status": "verified",
                "fdnum": 1,
                "ifnum": 0,
                "plnum": 1,
                "polariza": "LL",
            }
            with mock.patch.object(
                analyzer,
                "sdfits_input_identity",
                return_value=current_identity,
            ):
                validated = analyzer.validate_diagnostic_qc_product_provenance(
                    document=document,
                    expected_products=[product],
                    label="raw-precalibration",
                )
            self.assertEqual(len(validated), 1)
            self.assertEqual(next(iter(validated.values()))["channel_count"], 32768)

            wrong_source = json.loads(json.dumps(document))
            wrong_source["products"][0]["source_sdfits"] = str(
                (root / "another-observation-1LU.fits").resolve()
            )
            with (
                mock.patch.object(
                    analyzer,
                    "sdfits_input_identity",
                    return_value=current_identity,
                ),
                self.assertRaisesRegex(RuntimeError, "SDFITS集合"),
            ):
                analyzer.validate_diagnostic_qc_product_provenance(
                    document=wrong_source,
                    expected_products=[product],
                    label="raw-precalibration",
                )

            wrong_channels = json.loads(json.dumps(document))
            wrong_channels["products"][0]["channel_count"] = 3000
            with (
                mock.patch.object(
                    analyzer,
                    "sdfits_input_identity",
                    return_value=current_identity,
                ),
                self.assertRaisesRegex(RuntimeError, "DATA channel数"),
            ):
                analyzer.validate_diagnostic_qc_product_provenance(
                    document=wrong_channels,
                    expected_products=[product],
                    label="raw-precalibration",
                )

            source.write_bytes(b"raw-sdfits-placeholder-changed")
            with (
                mock.patch.object(
                    analyzer,
                    "sdfits_input_identity",
                    return_value=current_identity,
                ),
                self.assertRaisesRegex(RuntimeError, "ファイルmetadata"),
            ):
                analyzer.validate_diagnostic_qc_product_provenance(
                    document=document,
                    expected_products=[product],
                    label="raw-precalibration",
                )

    def test_completed_bundle_verifier_cli_rejects_malformed_manifest(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / "analysis_complete.json"
            manifest.write_text("{}", encoding="utf-8")
            with mock.patch("builtins.print"):
                result = completed_verifier.main([str(manifest)])
            self.assertEqual(result, 2)

    def test_observation_review_summary_is_not_automatic_pass_fail(
        self,
    ) -> None:
        raw_qc = final_publication_qc_document(
            stage="raw-precalibration",
            flagged_rows=0,
            spur_candidates=0,
            spur_repaired=0,
            candidate=False,
        )
        processed_qc = final_publication_qc_document(
            stage="processed",
            flagged_rows=0,
            spur_candidates=0,
            spur_repaired=0,
            candidate=False,
        )
        geometry = analyzer.AutoMapGeometry(
            data_x_min_arcsec=-10.0,
            data_x_max_arcsec=10.0,
            data_y_min_arcsec=-10.0,
            data_y_max_arcsec=10.0,
            padding_arcsec=78.0,
            x0_arcsec=-88.0,
            y0_arcsec=-88.0,
            nx=5,
            ny=5,
            cell_arcsec=39.0,
        )
        complete_map = analyzer.OtfMapProduct(
            line_name="12CO(2-1)",
            stream_name="1LU",
            fits_path=Path("map.fits"),
            png_path=Path("moment0.png"),
            geometry=geometry,
            rms_png_path=Path("rms.png"),
        )
        no_candidate = analyzer.build_observation_review_summary(
            observation_name="observation",
            raw_qc_document=raw_qc,
            processed_qc_document=processed_qc,
            map_products=[complete_map],
            map_summary_count=1,
        )
        self.assertFalse(no_candidate["review_recommended"])
        self.assertEqual(
            no_candidate["status"],
            "no_screening_candidate_detected",
        )
        self.assertNotIn("pass", no_candidate["status"])
        self.assertIn("not a data quality pass/fail", no_candidate["interpretation"])
        self.assertEqual(
            no_candidate["stages"]["raw-precalibration"]["channel_count_min"],
            32768,
        )
        self.assertTrue(
            no_candidate["stages"]["raw-precalibration"]
            ["channel_count_uniform"]
        )
        self.assertEqual(
            no_candidate["stages"]["processed"]["product_channel_counts"],
            [
                {
                    "line_name": "12CO(2-1)",
                    "stream_name": "1LU",
                    "channel_count": 501,
                }
            ],
        )

        missing_rms = analyzer.build_observation_review_summary(
            observation_name="observation",
            raw_qc_document=raw_qc,
            processed_qc_document=processed_qc,
            map_products=[replace(complete_map, rms_png_path=None)],
            map_summary_count=1,
        )
        self.assertTrue(missing_rms["review_recommended"])
        self.assertFalse(missing_rms["maps"]["rms_complete"])
        self.assertEqual(
            missing_rms["maps"]["missing_rms_products"],
            [{"line_name": "12CO(2-1)", "stream_name": "1LU"}],
        )
        processed_qc["products"][0]["channel_count"] = 0
        with self.assertRaisesRegex(RuntimeError, "行・channel・スプリア数"):
            analyzer.build_observation_review_summary(
                observation_name="observation",
                raw_qc_document=raw_qc,
                processed_qc_document=processed_qc,
                map_products=[complete_map],
                map_summary_count=1,
            )

    def test_completed_publication_requires_separate_map_summary_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            detail_pdf = root / "maps-details.pdf"
            detail_pdf.write_bytes(b"test report")
            summary_pdf = root / "maps-summary.pdf"
            summary_pdf.write_bytes(b"test summary")
            arguments = dict(
                products=[SimpleNamespace()],
                input_products=[SimpleNamespace()],
                map_products=[SimpleNamespace()],
                raw_diagnostic_png_paths=[root / "raw.png"],
                processed_diagnostic_png_paths=[root / "processed.png"],
                destination=root / "final",
                data_dir=root,
                diagnostic_pdf=detail_pdf,
                processed_diagnostic_qc_json=detail_pdf,
                raw_diagnostic_pdf=detail_pdf,
                raw_diagnostic_qc_json=detail_pdf,
                moment0_pdf=detail_pdf,
                overwrite=False,
                run_options=analyzer.PipelineRunOptions(),
                map_summary_png_paths=[root / "summary.png"],
            )
            for summary, exception, message in (
                (None, RuntimeError, "全IFマップ一覧PDF"),
                (detail_pdf, ValueError, "別のファイル"),
                (root / "missing-summary.pdf", FileNotFoundError, "map summary PDF"),
                (summary_pdf, FileNotFoundError, "processed diagnostic auxiliary PDF"),
            ):
                with self.subTest(summary=summary), self.assertRaisesRegex(exception, message):
                    analyzer.publish_completed_sdfits(**arguments, map_summary_pdf=summary)
                self.assertFalse(arguments["destination"].exists())

    def test_completed_publication_contains_reports_and_maps(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "observation"
            raw.mkdir()

            def artifact(name: str) -> Path:
                path = root / "work" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(f"artifact:{name}".encode())
                return path

            input_path = artifact("observation-1LU.fits")
            processed_path = artifact("observation-1LU-processed.fits")
            raw_pdf = artifact("raw-10s-median.pdf")
            raw_mean_pdf = artifact("raw-10s-mean.pdf")
            raw_qc = root / "work" / "raw.json"
            raw_qc.write_text(
                json.dumps(
                    final_publication_qc_document(
                        stage="raw-precalibration",
                        flagged_rows=2,
                        spur_candidates=1,
                        spur_repaired=0,
                        candidate=True,
                        source_sdfits=input_path,
                    )
                ),
                encoding="utf-8",
            )
            processed_pdf = artifact("processed.pdf")
            processed_auxiliary = analyzer.reference_time_auxiliary_path(processed_pdf)
            processed_auxiliary.write_bytes(b"processed review tables")
            raw_range_pdf = artifact(
                "raw-precalibration-frequency-range.pdf"
            )
            processed_qc = root / "work" / "processed.json"
            processed_qc.write_text(
                json.dumps(
                    final_publication_qc_document(
                        stage="processed",
                        flagged_rows=1,
                        spur_candidates=1,
                        spur_repaired=1,
                        candidate=True,
                        source_sdfits=processed_path,
                    )
                ),
                encoding="utf-8",
            )
            map_pdf = artifact("observation-moment0-maps-details.pdf")
            map_summary_pdf = artifact("observation-moment0-maps-summary.pdf")
            raw_png = artifact("raw-1LU.png")
            processed_png = artifact("processed-1LU.png")
            map_fits = artifact("1LU-map.fits")
            moment_png = artifact("1LU-moment0.png")
            rms_png = artifact("1LU-rms.png")
            scan_png = artifact("1LU-scan.png")
            map_summary_png = artifact("12CO_2-1-all-if-summary.png")
            beam_config = root / "work" / "beam-scale.json"
            beam_config.write_text(
                json.dumps(beam_scale_document()),
                encoding="utf-8",
            )
            conversion_config = artifact("august-observation.conf")
            conversion_manifest = artifact("observation-conversion-run.json")
            run_options = analyzer.build_run_options(
                analyzer.parse_args(
                    [
                        str(raw),
                        "--beam-scale-config",
                        str(beam_config),
                        "--raw-diagnostic-frequency-range",
                        "230.4",
                        "230.6",
                        "--provenance-artifact",
                        str(conversion_manifest),
                        "--provenance-artifact",
                        str(conversion_config),
                    ]
                )
            )
            geometry = analyzer.AutoMapGeometry(
                data_x_min_arcsec=-10.0,
                data_x_max_arcsec=10.0,
                data_y_min_arcsec=-10.0,
                data_y_max_arcsec=10.0,
                padding_arcsec=78.0,
                x0_arcsec=-88.0,
                y0_arcsec=-88.0,
                nx=5,
                ny=5,
                cell_arcsec=39.0,
            )
            destination = root / "final" / "observation"
            def publication_identity(
                path: Path,
                *,
                expected_line_name: str,
                expected_stream_name: str | None,
            ) -> dict[str, object]:
                return {
                    "row_count": 10,
                    "channel_count": (
                        501 if "processed" in path.name else 32768
                    ),
                    "rest_frequency_hz": analyzer.LINE_RESTFREQ_HZ[
                        expected_line_name
                    ],
                    "stream_identity_status": "verified",
                    "fdnum": 1,
                    "ifnum": 0,
                    "plnum": 1,
                    "polariza": "LL",
                }

            auxiliary = analyzer.reference_time_auxiliary_path(raw_pdf)
            auxiliary.write_bytes(b"synthetic auxiliary PDF")
            with mock.patch.object(
                analyzer,
                "sdfits_input_identity",
                side_effect=publication_identity,
            ):
                manifest_path, backup = analyzer.publish_completed_sdfits(
                    [
                        analyzer.ConversionProduct(
                            "12CO(2-1)",
                            "1LU",
                            processed_path,
                        )
                    ],
                    input_products=[
                        analyzer.ConversionProduct(
                            "12CO(2-1)",
                            "1LU",
                            input_path,
                        )
                    ],
                    map_products=[
                        analyzer.OtfMapProduct(
                            line_name="12CO(2-1)",
                            stream_name="1LU",
                            fits_path=map_fits,
                            png_path=moment_png,
                            geometry=geometry,
                            rms_png_path=rms_png,
                            scan_png_path=scan_png,
                        )
                    ],
                    raw_diagnostic_png_paths=[raw_png],
                    processed_diagnostic_png_paths=[processed_png],
                    destination=destination,
                    data_dir=raw,
                    diagnostic_pdf=processed_pdf,
                    processed_diagnostic_qc_json=processed_qc,
                    raw_diagnostic_pdf=raw_pdf,
                    raw_diagnostic_qc_json=raw_qc,
                    moment0_pdf=map_pdf,
                    overwrite=False,
                    run_options=run_options,
                    map_summary_png_paths=[map_summary_png],
                    map_summary_pdf=map_summary_pdf,
                    raw_diagnostic_range_pdf=raw_range_pdf,
                )
            self.assertIsNone(backup)
            document = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(document["schema_version"], 1)
            self.assertEqual(document["map_summary_pdf"], str(map_summary_pdf.resolve()))
            for label, source in (
                ("map_diagnostics_pdf", map_pdf),
                ("map_summary_pdf", map_summary_pdf),
                ("processed_diagnostic_auxiliary_pdf", processed_auxiliary),
            ):
                self.assertEqual(
                    (destination / document["published_reports"][label]["path"]).read_bytes(),
                    source.read_bytes(),
                )
            self.assertEqual(
                (destination / document["published_reports"]
                 ["raw_diagnostic_mean_pdf"]["path"]).read_bytes(),
                raw_mean_pdf.read_bytes(),
            )
            self.assertEqual(
                (destination / document["published_reports"]
                 ["raw_reference_time_auxiliary_pdf"]["path"]).read_bytes(),
                auxiliary.read_bytes(),
            )
            self.assertTrue(
                (
                    destination
                    / document["published_reports"]
                    ["raw_diagnostic_range_pdf"]["path"]
                ).is_file()
            )
            self.assertEqual(
                document["run_options"]
                ["raw_diagnostic_frequency_range_ghz"],
                [230.4, 230.6],
            )
            self.assertEqual(
                document["bundle_file_count"],
                len(document["bundle_inventory"]),
            )
            self.assertEqual(document["published_map_count"], 1)
            self.assertEqual(document["input_sdfits"][0]["row_count"], 10)
            self.assertEqual(
                document["input_sdfits"][0]["channel_count"],
                32768,
            )
            self.assertEqual(document["products"][0]["row_count"], 10)
            self.assertEqual(document["products"][0]["channel_count"], 501)
            self.assertEqual(document["published_map_summary_count"], 1)
            self.assertTrue(
                (destination / document["published_maps"][0]["otf_fits"]["path"]).is_file()
            )
            self.assertTrue(
                (
                    destination
                    / document["published_reports"]["raw_diagnostic_qc_json"]["path"]
                ).is_file()
            )
            self.assertTrue(
                (
                    destination
                    / document["published_diagnostics"]["processed"][0]["path"]
                ).is_file()
            )
            self.assertTrue(
                (
                    destination
                    / document["published_map_summaries"][0]["path"]
                ).is_file()
            )
            review_record = document["observation_review_summary"]
            self.assertEqual(
                review_record["status"],
                "review_candidates_present",
            )
            self.assertTrue(review_record["review_recommended"])
            self.assertEqual(review_record["affected_product_count"], 1)
            review_json_path = (
                destination / review_record["published_json"]["path"]
            )
            review_text_path = (
                destination / review_record["published_text"]["path"]
            )
            review = json.loads(review_json_path.read_text(encoding="utf-8"))
            for label in ("map_summary_pdf", "map_diagnostics_pdf", "processed_diagnostic_auxiliary_pdf"):
                self.assertEqual(
                    review["review_artifacts"][label],
                    document["published_reports"][label]["path"],
                )
            self.assertEqual(review["schema_version"], 2)
            self.assertEqual(
                review["stages"]["raw-precalibration"]["flagged_row_count"],
                2,
            )
            self.assertEqual(
                review["stages"]["raw-precalibration"]
                ["cross_if_candidate_mode_count"],
                1,
            )
            self.assertEqual(
                review["stages"]["processed"]["spur_repaired_count"],
                1,
            )
            self.assertTrue(review["maps"]["rms_complete"])
            self.assertEqual(
                review["stages"]["raw-precalibration"]["channel_count_max"],
                32768,
            )
            self.assertEqual(
                review["stages"]["processed"]["channel_count_min"],
                501,
            )
            self.assertEqual(
                review["cross_stage"]["persisting_products"],
                [{"line_name": "12CO(2-1)", "stream_name": "1LU"}],
            )
            review_text = review_text_path.read_text(encoding="utf-8")
            self.assertIn("Recommended review order", review_text)
            self.assertIn("processed review tables: reports/processed-aux-review.pdf", review_text)
            self.assertIn("3. moment-0/RMS summary: reports/observation-moment0-maps-summary.pdf", review_text)
            self.assertIn("4. moment-0/RMS details: reports/observation-moment0-maps-details.pdf", review_text)
            self.assertIn("not a data-quality pass/fail decision", review_text)
            self.assertIn("12CO(2-1)/1LU: 32768 channels", review_text)
            self.assertIn("12CO(2-1)/1LU: 501 channels", review_text)
            beam_scale = document["run_options"]["beam_scale"]
            self.assertEqual(
                beam_scale["source"],
                "test measurement 2026-08-15",
            )
            self.assertEqual(
                beam_scale["response_ratios_by_polarization"]["R"]["4"],
                0.75,
            )
            published_config = destination / beam_scale["published_config"]["path"]
            self.assertEqual(
                published_config.read_bytes(),
                beam_config.read_bytes(),
            )
            self.assertEqual(
                beam_scale["source_config_sha256"],
                run_options.beam_scale_config_sha256,
            )
            self.assertEqual(len(document["published_input_provenance"]), 2)
            for source, record in zip(
                (conversion_manifest, conversion_config),
                document["published_input_provenance"],
            ):
                published = destination / record["path"]
                self.assertEqual(published.read_bytes(), source.read_bytes())
                self.assertRegex(record["sha256"], r"^[0-9a-f]{64}$")

            with mock.patch.object(
                completed_verifier.analyzer,
                "sdfits_input_identity",
                side_effect=publication_identity,
            ):
                verification = (
                    completed_verifier.verify_completed_analysis_manifest(
                        manifest_path,
                        require_input_sdfits=True,
                    )
                )
            self.assertEqual(verification["status"], "verified")
            self.assertEqual(
                verification["bundle_file_count"],
                document["bundle_file_count"],
            )
            self.assertEqual(
                verification["external_input_sdfits_verified_count"],
                1,
            )

            original_review_text = review_text_path.read_bytes()
            review_text_path.write_bytes(b"X" * len(original_review_text))
            with (
                mock.patch.object(
                    completed_verifier.analyzer,
                    "sdfits_input_identity",
                    side_effect=publication_identity,
                ),
                self.assertRaisesRegex(RuntimeError, "SHA-256"),
            ):
                completed_verifier.verify_completed_analysis_manifest(
                    manifest_path
                )
            review_text_path.write_bytes(original_review_text)

            extra_path = destination / "unexpected.txt"
            extra_path.write_text("unexpected", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "未登録ファイル"):
                completed_verifier.verify_completed_analysis_manifest(
                    manifest_path
                )
            with mock.patch.object(
                completed_verifier.analyzer,
                "sdfits_input_identity",
                side_effect=publication_identity,
            ):
                allowed_extra_verification = (
                    completed_verifier.verify_completed_analysis_manifest(
                        manifest_path,
                        allow_extra_files=True,
                    )
                )
            self.assertEqual(
                allowed_extra_verification["status"],
                "verified",
            )
            extra_path.unlink()

            moved_destination = root / "shared" / "renamed-observation"
            moved_destination.parent.mkdir()
            destination.rename(moved_destination)
            moved_manifest = moved_destination / "analysis_complete.json"
            with mock.patch.object(
                completed_verifier.analyzer,
                "sdfits_input_identity",
                side_effect=publication_identity,
            ):
                moved_verification = (
                    completed_verifier.verify_completed_analysis_manifest(
                        moved_manifest,
                        require_input_sdfits=True,
                    )
                )
            self.assertEqual(moved_verification["status"], "verified")
            self.assertEqual(
                moved_verification["bundle_root"],
                str(moved_destination.resolve()),
            )
            input_path.unlink()
            with mock.patch.object(
                completed_verifier.analyzer,
                "sdfits_input_identity",
                side_effect=publication_identity,
            ):
                shared_verification = (
                    completed_verifier.verify_completed_analysis_manifest(
                        moved_manifest
                    )
                )
            self.assertEqual(
                shared_verification[
                    "external_input_sdfits_unavailable_count"
                ],
                1,
            )
            with (
                mock.patch.object(
                    completed_verifier.analyzer,
                    "sdfits_input_identity",
                    side_effect=publication_identity,
                ),
                self.assertRaisesRegex(
                    FileNotFoundError,
                    "外部入力SDFITS",
                ),
            ):
                completed_verifier.verify_completed_analysis_manifest(
                    moved_manifest,
                    require_input_sdfits=True,
                )


class RmsMapTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy is not installed in this Python runtime")
        self.np = np
        self.original_importer = analyzer._import_analysis_dependencies
        analyzer._import_analysis_dependencies = lambda: (
            np,
            None,
            None,
            None,
        )

    def tearDown(self) -> None:
        if hasattr(self, "original_importer"):
            analyzer._import_analysis_dependencies = self.original_importer

    def test_rms_uses_only_linefree_channels_and_support_pixels(self) -> None:
        np = self.np
        bundle = SimpleNamespace(
            data=np.asarray(
                [
                    [[1.0], [2.0]],
                    [[100.0], [100.0]],
                    [[3.0], [4.0]],
                    [[200.0], [200.0]],
                ]
            ),
            image_ext={
                "LINEFREE_USED": np.asarray([True, False, True, False])
            },
            support_mask=np.asarray([[True], [False]]),
            meta={},
        )
        rms = analyzer.add_linefree_rms_map(bundle)
        self.assertAlmostEqual(rms[0, 0], np.sqrt(5.0))
        self.assertTrue(np.isnan(rms[1, 0]))
        np.testing.assert_array_equal(
            bundle.image_ext["RMS_NCHAN"],
            np.asarray([[2], [2]], dtype="int32"),
        )
        self.assertEqual(
            bundle.meta["pipeline_rms_linefree_source"],
            "LINEFREE_USED",
        )

    def test_diagnostic_qc_record_preserves_mode_facts(self) -> None:
        np = self.np
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        source_path = Path(temporary.name) / "observation-4LL_C18O.fits"
        source_path.write_bytes(b"synthetic-sdfits")
        product = analyzer.ConversionProduct(
            line_name="C18O(1-0)",
            stream_name="4LL",
            path=source_path,
        )
        diagnostic = analyzer.IfDiagnosticSeries(
            channel=np.arange(4),
            spectral_axis=np.arange(4, dtype=float),
            spectral_axis_unit="km/s",
            elapsed_seconds=np.asarray([0.0, 1.0, 2.0, 3.0]),
            modes=np.asarray(["ON", "ON", "OFF", "HOT"], dtype=object),
            weighted_mean_spectra={
                "ON": np.asarray([-1.0, 0.0, 1.0, 2.0]),
                "HOT": np.asarray([4.0, 5.0, 6.0, 7.0]),
                "OFF": np.asarray([-2.0, -1.0, 0.0, 1.0]),
            },
            spectral_integrated_intensity=np.asarray([1.0, -1.0, 0.0, 4.0]),
            intensity_unit="K",
            integrated_intensity_unit="K km/s",
            row_count=4,
            flagged_row_count=1,
            spur_candidate_channels=(2,),
            spur_repaired_channels=(2,),
            spur_processing_mode="repair",
            spur_candidate_before_values=((2, -3.0),),
        )
        record = analyzer.diagnostic_qc_record(product, diagnostic)
        self.assertEqual(record["row_count"], 4)
        self.assertEqual(record["channel_count"], 4)
        self.assertEqual(record["source_size_bytes"], len(b"synthetic-sdfits"))
        self.assertEqual(
            record["source_mtime_ns"],
            source_path.stat().st_mtime_ns,
        )
        self.assertEqual(record["flagged_row_fraction"], 0.25)
        self.assertEqual(record["spur_candidate_channels"], [2])
        self.assertEqual(record["spur_processing_mode"], "repair")
        self.assertEqual(
            record["spur_candidate_before_after"],
            [
                {
                    "channel": 2,
                    "detector_input_weighted_mean": -3.0,
                    "final_on_weighted_mean": 1.0,
                    "final_minus_detector_input": 4.0,
                    "repaired": True,
                }
            ],
        )
        self.assertEqual(record["modes"]["ON"]["row_count"], 2)
        self.assertEqual(
            record["modes"]["ON"]["integrated_intensity"]["median"],
            0.0,
        )
        self.assertEqual(
            record["modes"]["ON"]["integrated_intensity"]["negative_fraction"],
            0.5,
        )

    def test_history_channel_value_pairs_rejects_malformed_mapping(self) -> None:
        valid = SimpleNamespace(
            history={"values": '{"9": -1.25, "3": 0.5}'},
        )
        self.assertEqual(
            analyzer._history_channel_value_pairs(valid, "values"),
            ((3, 0.5), (9, -1.25)),
        )

        malformed = SimpleNamespace(history={"values": '{"-1": 0.5}'})
        self.assertEqual(
            analyzer._history_channel_value_pairs(malformed, "values"),
            (),
        )

    def test_mode_centered_fractional_variation_uses_per_mode_level(self) -> None:
        np = self.np
        normalized, center, scale = (
            analyzer._mode_centered_fractional_variation(
                np.asarray([95.0, 100.0, 105.0, np.nan])
            )
        )
        self.assertEqual(center, 100.0)
        self.assertEqual(scale, 100.0)
        np.testing.assert_allclose(
            normalized[:3],
            np.asarray([-0.05, 0.0, 0.05]),
        )
        self.assertTrue(np.isnan(normalized[3]))

        zero_centered, center, scale = (
            analyzer._mode_centered_fractional_variation(
                np.asarray([-2.0, 0.0, 2.0])
            )
        )
        self.assertEqual(center, 0.0)
        self.assertEqual(scale, 2.0)
        np.testing.assert_allclose(zero_centered, [-1.0, 0.0, 1.0])

    def test_raw_diagnostic_figures_hide_only_spur_annotations(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        np = self.np
        product = analyzer.ConversionProduct(
            line_name="12CO(1-0)",
            stream_name="2LU",
            path=Path("synthetic-2LU.fits"),
        )
        diagnostic = analyzer.IfDiagnosticSeries(
            channel=np.arange(4),
            spectral_axis=np.arange(4, dtype=float),
            spectral_axis_unit="km/s",
            elapsed_seconds=np.arange(3, dtype=float),
            modes=np.asarray(["ON", "ON", "ON"], dtype=object),
            weighted_mean_spectra={
                "ON": np.asarray([1.0, 9.0, 10.0, 1.0])
            },
            spectral_integrated_intensity=np.asarray([1.0, 2.0, 3.0]),
            intensity_unit="K",
            integrated_intensity_unit="K km/s",
            row_count=3,
            flagged_row_count=1,
            spur_candidate_channels=(1, 2),
            spur_repaired_channels=(2,),
            spur_processing_mode="repair",
            spur_candidate_before_values=((1, 9.0), (2, 10.0)),
        )
        figures = []
        try:
            raw_if = analyzer.create_if_diagnostic_figure(
                product,
                diagnostic,
                normalize_total_power=True,
                stage="raw-precalibration",
            )
            processed_if = analyzer.create_if_diagnostic_figure(
                product,
                diagnostic,
                stage="processed",
            )
            raw_summary = analyzer.create_line_diagnostic_summary_figure(
                [(product, diagnostic)],
                stage="raw-precalibration",
            )
            processed_summary = (
                analyzer.create_line_diagnostic_summary_figure(
                    [(product, diagnostic)],
                    stage="processed",
                )
            )
            figures.extend(
                (raw_if, processed_if, raw_summary, processed_summary)
            )

            raw_if_title = raw_if._suptitle.get_text()
            processed_if_title = processed_if._suptitle.get_text()
            self.assertNotIn("FLAGROW", raw_if_title)
            self.assertNotIn("FLAGROW", processed_if_title)
            self.assertNotIn("spur", raw_if_title.lower())
            self.assertNotIn("repaired", raw_if_title.lower())
            self.assertIn("spur candidates=2", processed_if_title)
            self.assertIn("repaired=1", processed_if_title)
            self.assertEqual(len(raw_if.axes[0].collections), 0)
            self.assertEqual(len(raw_if.axes[0].patches), 0)
            self.assertEqual(len(processed_if.axes[0].collections), 1)
            self.assertEqual(len(processed_if.axes[0].patches), 2)
            self.assertEqual(
                processed_if.axes[0].get_xlabel(),
                "LSRK velocity [km/s]",
            )
            self.assertEqual(
                processed_if.axes[0].child_axes[0].get_xlabel(),
                "Frequency [GHz]",
            )

            raw_summary_title = raw_summary.axes[0].get_title()
            processed_summary_title = processed_summary.axes[0].get_title()
            self.assertNotIn("FLAGROW", raw_summary_title)
            self.assertNotIn("FLAGROW", processed_summary_title)
            self.assertNotIn("spur", raw_summary_title.lower())
            self.assertNotIn("repaired", raw_summary_title.lower())
            self.assertIn("spur=2", processed_summary_title)
            self.assertIn("repaired=1", processed_summary_title)
            self.assertEqual(len(raw_summary.axes[0].collections), 0)
            self.assertEqual(len(raw_summary.axes[0].patches), 0)
            self.assertEqual(len(processed_summary.axes[0].collections), 1)
            self.assertEqual(len(processed_summary.axes[0].patches), 2)
        finally:
            for figure in figures:
                plt.close(figure)

    def test_raw_bandpass_uses_channel_axis_and_adds_frequency_axis(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        np = self.np
        product = analyzer.ConversionProduct(
            line_name="12CO(1-0)",
            stream_name="2LU",
            path=Path("synthetic-2LU.fits"),
        )
        diagnostic = analyzer.IfDiagnosticSeries(
            channel=np.arange(8),
            spectral_axis=np.linspace(116.0, 114.0, 8),
            spectral_axis_unit="GHz",
            elapsed_seconds=np.arange(3, dtype=float),
            modes=np.asarray(["ON", "HOT", "OFF"], dtype=object),
            weighted_mean_spectra={
                "ON": np.asarray([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 1000.0]),
                "HOT": np.arange(8, dtype=float) + 10.0,
                "OFF": np.arange(8, dtype=float) + 5.0,
            },
            spectral_integrated_intensity=np.asarray([1.0, 2.0, 3.0]),
            intensity_unit="raw detector units",
            integrated_intensity_unit="raw detector units GHz",
            row_count=3,
            velocity_axis_kms=np.linspace(-500.0, 500.0, 8),
            velocity_axis_label="LSRK velocity [km/s]",
        )
        full = analyzer.create_if_diagnostic_figure(
            product,
            diagnostic,
            normalize_total_power=True,
            stage="raw-precalibration",
        )
        zoom = analyzer.create_if_diagnostic_figure(
            product,
            diagnostic,
            normalize_total_power=True,
            stage="raw-precalibration-frequency-range",
            spectrum_channel_range=(2.0, 5.0),
        )
        full_summary = analyzer.create_line_diagnostic_summary_figure(
            [(product, diagnostic)],
            stage="raw-precalibration",
            panel="spectrum",
        )
        try:
            full.canvas.draw()
            zoom.canvas.draw()
            full_summary.canvas.draw()
            self.assertEqual(full.axes[0].get_xlim(), (0.0, 7.0))
            np.testing.assert_allclose(
                zoom.axes[0].get_xlim(),
                (115.4285714286, 114.5714285714),
            )
            self.assertLess(zoom.axes[0].get_ylim()[1], 20.0)
            self.assertEqual(full.axes[0].get_xlabel(), "Channel")
            self.assertAlmostEqual(
                full.axes[0].xaxis.label.get_fontsize(),
                11.7,
            )
            self.assertEqual(len(full.axes[0].child_axes), 1)
            self.assertEqual(
                full.axes[0].child_axes[0].get_xlabel(),
                "Frequency [GHz]",
            )
            self.assertEqual(zoom.axes[0].get_xlabel(), "Frequency [GHz]")
            self.assertEqual(
                zoom.axes[0].child_axes[0].get_xlabel(),
                "LSRK velocity [km/s]",
            )
            self.assertEqual(full_summary.axes[0].get_xlabel(), "Channel")
            self.assertEqual(
                full_summary.axes[0].child_axes[0].get_xlabel(),
                "Frequency [GHz]",
            )
        finally:
            plt.close(full)
            plt.close(zoom)
            plt.close(full_summary)

    def test_requested_raw_axis_range_maps_to_channels(self) -> None:
        np = self.np
        descending = np.linspace(116.0, 114.0, 9)
        self.assertEqual(
            analyzer.requested_axis_channel_range(
                descending,
                (114.5, 115.0),
            ),
            (3.5, 6.5),
        )
        self.assertIsNone(
            analyzer.requested_axis_channel_range(
                descending,
                (120.0, 121.0),
            )
        )

    def test_raw_velocity_zoom_uses_row_vframe_in_lsrk_axis(self) -> None:
        np = self.np
        import pandas as pd

        scantable = SimpleNamespace(
            data=np.ones((1, 4), dtype=float),
            table=pd.DataFrame(
                {
                    "OBSMODE": ["ON"],
                    "FLAGROW": [False],
                    "VFRAME": [12500.0],
                    "CTYPE1": ["FREQ"],
                    "CUNIT1": ["Hz"],
                    "CRVAL1": [115.0e9],
                    "CRPIX1": [1.0],
                    "CDELT1": [1.0e6],
                    "SPECSYS": ["TOPOCENT"],
                    "RESTFREQ": [115.2712018e9],
                }
            ),
            meta={},
            copy=mock.Mock(),
        )
        scantable.copy.return_value = scantable
        regrid = SimpleNamespace(
            vlsrk_axis_for_spectrum=mock.Mock(
                return_value=np.asarray([-1.0, 0.0, 1.0, 2.0])
            )
        )
        with (
            mock.patch.object(
                analyzer,
                "_import_analysis_dependencies",
                return_value=(np, pd, None, None),
            ),
            mock.patch.object(
                analyzer,
                "_import_reduction_dependencies",
                return_value=(SimpleNamespace(), regrid, None, None, None),
            ),
        ):
            axis = analyzer.raw_diagnostic_lsrk_axis_kms(scantable)
        np.testing.assert_allclose(axis, [-1.0, 0.0, 1.0, 2.0])
        self.assertEqual(
            regrid.vlsrk_axis_for_spectrum.call_args.kwargs["v_corr_kms"],
            12.5,
        )
        self.assertEqual(
            regrid.vlsrk_axis_for_spectrum.call_args.kwargs["nchan"],
            4,
        )

    def test_requested_frequency_raw_diagnostic_is_separate_file(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        np = self.np
        product = analyzer.ConversionProduct(
            line_name="12CO(1-0)",
            stream_name="2LU",
            path=Path("synthetic-2LU.fits"),
        )
        diagnostic = analyzer.IfDiagnosticSeries(
            channel=np.arange(8),
            spectral_axis=np.linspace(116.0, 114.0, 8),
            spectral_axis_unit="GHz",
            elapsed_seconds=np.arange(3, dtype=float),
            modes=np.asarray(["ON", "HOT", "OFF"], dtype=object),
            weighted_mean_spectra={
                "ON": np.ones(8),
                "HOT": np.ones(8) * 2.0,
                "OFF": np.ones(8) * 1.5,
            },
            spectral_integrated_intensity=np.asarray([1.0, 2.0, 1.5]),
            intensity_unit="raw detector units",
            integrated_intensity_unit="raw detector units GHz",
            row_count=3,
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                mock.patch.object(
                    analyzer,
                    "read_diagnostic_scantable",
                    return_value=SimpleNamespace(),
                ),
                mock.patch.object(
                    analyzer,
                    "calculate_if_diagnostics",
                    return_value=diagnostic,
                ),
                mock.patch.object(
                    analyzer,
                    "raw_diagnostic_lsrk_axis_kms",
                    return_value=np.linspace(-1000.0, 1000.0, 8),
                ),
            ):
                pdf, pngs = analyzer.save_raw_diagnostic_range_plots(
                    [product],
                    output,
                    "orion-kl",
                    frequency_range_ghz=(114.5, 115.5),
                )
            self.assertTrue(pdf.is_file())
            self.assertIn("frequency-range", pdf.name)
            self.assertEqual(len(pngs), 1)
            self.assertTrue(pngs[0].is_file())
            self.assertIn("frequency-range", pngs[0].name)
        plt.close("all")

    def test_cross_if_comparison_identifies_mode_and_peak_channel(self) -> None:
        np = self.np
        entries = []
        for stream_name in ("2LL", "3LL", "4LL", "5LL"):
            is_outlier = stream_name == "5LL"
            spectrum = (
                np.asarray([1.0, 1.0, 10.0, 1.0])
                if is_outlier
                else np.ones(4, dtype=float)
            )
            integrated = (
                np.asarray([10.0, 20.0, 30.0])
                if is_outlier
                else np.asarray([10.0, 10.0, 10.0])
            )
            product = analyzer.ConversionProduct(
                line_name="13CO(1-0)",
                stream_name=stream_name,
                path=Path(f"{stream_name}.fits"),
            )
            diagnostic = analyzer.IfDiagnosticSeries(
                channel=np.arange(4),
                spectral_axis=np.arange(4, dtype=float),
                spectral_axis_unit="km/s",
                elapsed_seconds=np.asarray([0.0, 1.0, 2.0]),
                modes=np.asarray(["HOT", "HOT", "HOT"], dtype=object),
                weighted_mean_spectra={"HOT": spectrum},
                spectral_integrated_intensity=integrated,
                intensity_unit="count",
                integrated_intensity_unit="count km/s",
            )
            entries.append((product, diagnostic))
        comparison = analyzer.build_cross_if_diagnostic_comparison(
            {"13CO(1-0)": entries},
            stage="raw-precalibration",
        )
        self.assertEqual(comparison["candidate_count"], 1)
        candidate = comparison["candidates"][0]
        self.assertEqual(candidate["stream_name"], "5LL")
        self.assertEqual(candidate["mode"], "HOT")
        self.assertEqual(candidate["peak_channel"], 2)
        self.assertEqual(candidate["peak_spectral_coordinate"], 2.0)
        self.assertEqual(candidate["peak_spectral_axis_unit"], "km/s")
        self.assertEqual(
            comparison["spectral_level_normalization"],
            "median_absolute_spectral_level_per_if",
        )
        self.assertIn(
            "large_peer_normalized_spectral_residual",
            candidate["candidate_reasons"],
        )
        self.assertIn(
            "large_reference_mode_time_variability",
            candidate["candidate_reasons"],
        )
        self.assertEqual(comparison["cause_hint_summary_count"], 1)
        hint_codes = {
            hint["code"]
            for hint in comparison["cause_hint_summaries"][0]["hints"]
        }
        self.assertIn("hot_load_or_hot_path_variation", hint_codes)
        self.assertIn(
            "coupled_spectral_and_total_power_anomaly",
            hint_codes,
        )

    def test_cross_if_cause_hints_preserve_multimode_evidence(self) -> None:
        shared_spectral_reason = "localized_peer_spectral_residual"
        time_reason = "reference_mode_abrupt_step"
        summaries = analyzer.build_cross_if_cause_hint_summaries(
            [
                {
                    "line_name": "13CO(1-0)",
                    "stream_name": "4LL",
                    "mode": "ON",
                    "candidate_reasons": [shared_spectral_reason],
                    "peak_channel": 913,
                },
                {
                    "line_name": "13CO(1-0)",
                    "stream_name": "4LL",
                    "mode": "HOT",
                    "candidate_reasons": [shared_spectral_reason, time_reason],
                    "peak_channel": 913,
                },
                {
                    "line_name": "13CO(1-0)",
                    "stream_name": "4LL",
                    "mode": "OFF",
                    "candidate_reasons": [shared_spectral_reason, time_reason],
                    "peak_channel": 913,
                },
                {
                    "line_name": "C18O(1-0)",
                    "stream_name": "2RL",
                    "mode": "OFF",
                    "candidate_reasons": [
                        "reference_mode_two_group_separation"
                    ],
                    "peak_channel": None,
                },
            ]
        )
        self.assertEqual(len(summaries), 2)
        shared = next(
            summary
            for summary in summaries
            if summary["line_name"] == "13CO(1-0)"
        )
        self.assertEqual(shared["candidate_modes"], ["ON", "HOT", "OFF"])
        self.assertEqual(
            shared["reference_time_candidate_modes"],
            ["HOT", "OFF"],
        )
        self.assertEqual(
            shared["peak_channels_by_mode"],
            {"ON": [913], "HOT": [913], "OFF": [913]},
        )
        shared_codes = {hint["code"] for hint in shared["hints"]}
        self.assertEqual(
            shared_codes,
            {
                "coupled_spectral_and_total_power_anomaly",
                "shared_hot_off_total_power_variation",
                "persistent_channel_feature_across_modes",
            },
        )
        off_only = next(
            summary
            for summary in summaries
            if summary["line_name"] == "C18O(1-0)"
        )
        self.assertEqual(
            [hint["code"] for hint in off_only["hints"]],
            ["off_reference_or_atmosphere_variation"],
        )

    def test_cross_if_cause_hint_summary_renders(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        comparison = {
            "cause_hint_summaries": [
                {
                    "line_name": "C18O(1-0)",
                    "stream_name": "4RL",
                    "candidate_modes": ["HOT", "OFF"],
                    "spectral_candidate_modes": [],
                    "reference_time_candidate_modes": ["HOT", "OFF"],
                    "hints": [
                        {
                            "code": "shared_hot_off_total_power_variation",
                        }
                    ],
                }
            ],
            "reference_step_coincidences": [
                {
                    "line_name": "C18O(1-0)",
                    "mode": "OFF",
                    "median_elapsed_seconds": 123.5,
                    "elapsed_spread_seconds": 0.5,
                    "maximum_matching_tolerance_seconds": 1.5,
                    "stream_names": ["2RL", "4RL"],
                    "stream_coverage_fraction": 0.5,
                    "topology_scope": "multi_beam_single_polarization",
                    "beam_ids": [2, 4],
                    "polarizations": ["R"],
                }
            ],
            "cross_mode_step_coincidences": [
                {
                    "line_name": "C18O(1-0)",
                    "stream_name": "4RL",
                    "median_elapsed_seconds": 201.0,
                    "elapsed_spread_seconds": 2.0,
                    "common_interval_width_seconds": 4.0,
                    "step_elapsed_seconds_by_mode": {
                        "HOT": 200.0,
                        "OFF": 202.0,
                    },
                }
            ],
        }
        cause_figures = analyzer.create_cross_if_cause_hint_summary_figures(
            comparison,
            stage="raw-precalibration",
            plt=plt,
        )
        event_figures = analyzer.create_cross_if_reference_step_event_figures(
            comparison,
            stage="raw-precalibration",
            plt=plt,
        )
        cross_mode_figures = (
            analyzer.create_cross_mode_reference_step_event_figures(
                comparison,
                stage="raw-precalibration",
                plt=plt,
            )
        )
        figures = cause_figures + event_figures + cross_mode_figures
        try:
            self.assertEqual(len(figures), 3)
            for figure in figures:
                figure.canvas.draw()
            self.assertEqual(comparison["cause_hint_summary_page_count"], 1)
            self.assertEqual(comparison["reference_step_event_page_count"], 1)
            self.assertEqual(
                comparison["cross_mode_step_event_page_count"],
                1,
            )
            page_text = "\n".join(
                text.get_text() for text in cause_figures[0].axes[0].texts
            )
            self.assertIn("HOT+OFF power", page_text)
            self.assertIn("C18O(1-0)", page_text)
            event_text = "\n".join(
                text.get_text() for text in event_figures[0].axes[0].texts
            )
            self.assertIn("123.5", event_text)
            self.assertIn("2RL,4RL", event_text)
            self.assertIn("50.0%", event_text)
            self.assertIn("multi_beam_single_polarization", event_text)
            cross_mode_text = "\n".join(
                text.get_text()
                for text in cross_mode_figures[0].axes[0].texts
            )
            self.assertIn("201", cross_mode_text)
            self.assertIn("200", cross_mode_text)
            self.assertIn("202", cross_mode_text)
        finally:
            for figure in figures:
                plt.close(figure)

    def test_save_diagnostics_publishes_positive_cause_hints(self) -> None:
        from matplotlib.backends.backend_pdf import PdfPages
        saved_titles = {}

        class recording_pdf(PdfPages):
            def __init__(self, path):
                super().__init__(path)
                self.recorded_path = Path(path)
                saved_titles[self.recorded_path] = []

            def savefig(self, figure, **kwargs):
                title = figure._suptitle
                saved_titles[self.recorded_path].append(
                    title.get_text() if title is not None else ""
                )
                super().savefig(figure, **kwargs)

        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        np = self.np
        modes = np.asarray(
            ["ON"] * 6 + ["HOT"] * 6 + ["OFF"] * 6,
            dtype=object,
        )
        elapsed = np.arange(modes.size, dtype=float)
        products = []
        diagnostics = []
        for stream_name in ("2LL", "3LL", "4LL", "5LL"):
            is_outlier = stream_name == "5LL"
            products.append(
                analyzer.ConversionProduct(
                    line_name="13CO(1-0)",
                    stream_name=stream_name,
                    path=Path(f"{stream_name}.fits"),
                )
            )
            integrated = np.full(modes.size, 10.0)
            if is_outlier:
                integrated[9:12] = 20.0
            diagnostics.append(
                analyzer.IfDiagnosticSeries(
                    channel=np.arange(4),
                    spectral_axis=np.arange(4, dtype=float),
                    spectral_axis_unit="GHz",
                    elapsed_seconds=elapsed,
                    modes=modes,
                    weighted_mean_spectra={
                        "ON": np.ones(4),
                        "HOT": (
                            np.asarray([1.0, 1.0, 10.0, 1.0])
                            if is_outlier
                            else np.ones(4)
                        ),
                        "OFF": np.ones(4),
                    },
                    spectral_integrated_intensity=integrated,
                    intensity_unit="count",
                    integrated_intensity_unit="count GHz",
                    row_count=modes.size,
                    raw_total_counts=100.0 + integrated,
                )
            )
        trace = analyzer.CandidateChannelTrace(
            elapsed_seconds=elapsed,
            modes=modes,
            values=np.linspace(10.0, 20.0, modes.size),
            flagged_rows=np.zeros(modes.size, dtype=bool),
            intensity_unit="count",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            products = [
                replace(product, path=output / product.path.name)
                for product in products
            ]
            for product in products:
                product.path.write_bytes(
                    f"synthetic:{product.stream_name}".encode()
                )
            with (
                mock.patch.object(
                    analyzer,
                    "read_diagnostic_scantable",
                    return_value=SimpleNamespace(),
                ),
                mock.patch.object(
                    analyzer,
                    "calculate_if_diagnostics",
                    side_effect=diagnostics,
                ),
                mock.patch.object(
                    analyzer,
                    "raw_diagnostic_lsrk_axis_kms",
                    return_value=np.arange(4, dtype=float),
                ),
                mock.patch.object(
                    analyzer,
                    "extract_candidate_channel_trace",
                    return_value=trace,
                ),
                mock.patch("matplotlib.backends.backend_pdf.PdfPages", recording_pdf),
            ):
                pdf, pngs, qc_json = analyzer.save_if_diagnostic_plots(
                    products,
                    output,
                    "synthetic-cause-hints",
                    stage="raw-precalibration",
                )
            self.assertTrue(pdf.is_file())
            self.assertGreater(pdf.stat().st_size, 0)
            auxiliary = analyzer.reference_time_auxiliary_path(pdf)
            self.assertTrue(auxiliary.is_file())
            self.assertTrue(any("reference-mode review" in title
                                for title in saved_titles[auxiliary]))
            self.assertFalse(any("reference-mode review" in title
                                 for title in saved_titles[pdf]))
            self.assertEqual(len(saved_titles[pdf]), 3)
            self.assertTrue(all("quick-look" in title for title in saved_titles[pdf]))
            mean_pdf = analyzer.total_power_statistic_pdf_path(pdf, "mean")
            self.assertTrue(pdf.name.endswith("-10s-median.pdf"))
            self.assertTrue(mean_pdf.is_file())
            self.assertEqual(len(saved_titles[mean_pdf]), 3)
            self.assertTrue(all("10 s median" in title for title in saved_titles[pdf][1:]))
            self.assertTrue(all("10 s mean" in title for title in saved_titles[mean_pdf][1:]))
            self.assertFalse(any("MAD" in title for title in saved_titles[mean_pdf]))
            self.assertEqual(len(saved_titles[auxiliary]), 4)
            self.assertTrue(any("candidate channel traces" in title
                                for title in saved_titles[auxiliary]))
            self.assertEqual(len(pngs), 20)
            self.assertTrue(all(path.is_file() for path in pngs))
            self.assertEqual(
                {path.name.rsplit("-", 1)[-1] for path in pngs},
                {"bandpass.png", "median.png", "mean.png"},
            )
            self.assertEqual(len([path for path in pngs if path.name.endswith("-10s-mean.png")]), 8)
            self.assertEqual(len([path for path in pngs if path.name.endswith("-10s-median.png")]), 8)
            document = json.loads(qc_json.read_text(encoding="utf-8"))
            self.assertEqual(document["raw_total_power_display"]["point_statistics"], ["median", "mean"])
            self.assertFalse(document["raw_total_power_display"]["scatter_bars_shown"])
            tp_bin = document["products"][0]["modes"]["ON"]["raw_total_power"]["bins"][0]
            self.assertIn("mean_counts", tp_bin)
            self.assertIn("mad_sigma_counts", tp_bin)
            comparison = document["cross_if_comparison"]
            self.assertEqual(comparison["candidate_count"], 1)
            self.assertEqual(
                comparison["reference_step_coincidence_count"],
                0,
            )
            self.assertEqual(comparison["reference_step_event_page_count"], 0)
            self.assertEqual(
                comparison["cross_mode_step_coincidence_count"],
                0,
            )
            self.assertEqual(
                comparison["cross_mode_step_event_page_count"],
                0,
            )
            self.assertEqual(comparison["cause_hint_summary_count"], 1)
            self.assertEqual(comparison["cause_hint_summary_page_count"], 1)
            self.assertEqual(comparison["reference_time_trace_count"], 1)
            self.assertEqual(comparison["candidate_channel_trace_count"], 1)
            hint_codes = {
                hint["code"]
                for hint in comparison["cause_hint_summaries"][0]["hints"]
            }
            self.assertIn(
                "coupled_spectral_and_total_power_anomaly",
                hint_codes,
            )
            self.assertIn("hot_load_or_hot_path_variation", hint_codes)
            self.assertIn("if_local_reference_step_candidate", hint_codes)
        plt.close("all")

    def test_review_page_routing_preserves_processed_and_raw_sections(self) -> None:
        from contextlib import ExitStack
        names = [
            "create_cross_if_cause_hint_summary_figures",
            "create_cross_if_reference_step_event_figures",
            "create_cross_mode_reference_step_event_figures",
            "create_cross_if_candidate_summary_figures",
            "create_cross_if_reference_time_figures",
            "create_cross_if_candidate_channel_figures",
        ]
        for stage, expected in (("raw-precalibration", names), ("processed", names[:4])):
            with self.subTest(stage=stage), ExitStack() as stack:
                for name in names:
                    stack.enter_context(mock.patch.object(analyzer, name, return_value=[name]))
                save_page = stack.enter_context(
                    mock.patch.object(analyzer, "save_diagnostic_pdf_page")
                )
                pdf, plt = mock.Mock(), mock.Mock()
                analyzer.write_diagnostic_review_pages(pdf, {}, {}, stage=stage, plt=plt)
                self.assertEqual(save_page.call_args_list, [mock.call(pdf, name) for name in expected])
                self.assertEqual(plt.close.call_args_list, [mock.call(name) for name in expected])

    def test_candidate_channel_trace_preserves_modes_time_and_flags(self) -> None:
        np = self.np
        import pandas as pd

        scantable = SimpleNamespace(
            data=np.arange(12, dtype=float).reshape(3, 4),
            table=pd.DataFrame(
                {
                    "TIME": [10.0, 11.0, 12.0],
                    "OBSMODE": ["ON", "HOT", "OFF"],
                    "FLAGROW": [False, True, False],
                }
            ),
            meta={"BUNIT": "count"},
        )
        with mock.patch.object(
            analyzer,
            "_import_analysis_dependencies",
            return_value=(np, pd, None, None),
        ):
            trace = analyzer.extract_candidate_channel_trace(scantable, 2)
        np.testing.assert_array_equal(trace.elapsed_seconds, [0.0, 1.0, 2.0])
        np.testing.assert_array_equal(trace.modes, ["ON", "HOT", "OFF"])
        np.testing.assert_array_equal(trace.values, [2.0, 6.0, 10.0])
        np.testing.assert_array_equal(trace.flagged_rows, [False, True, False])
        self.assertEqual(trace.intensity_unit, "count")

    def test_cross_if_alignment_ignores_shifted_reversed_sampling(self) -> None:
        np = self.np
        base_axis = np.linspace(0.0, 5.0, 6)
        axes = (
            base_axis,
            base_axis + 0.1,
            (base_axis + 0.2)[::-1],
            base_axis - 0.1,
        )
        entries = []
        for stream_name, spectral_axis in zip(
            ("2LL", "3LL", "4LL", "5LL"),
            axes,
        ):
            product = analyzer.ConversionProduct(
                line_name="13CO(1-0)",
                stream_name=stream_name,
                path=Path(f"{stream_name}.fits"),
            )
            diagnostic = analyzer.IfDiagnosticSeries(
                channel=np.arange(spectral_axis.size),
                spectral_axis=spectral_axis,
                spectral_axis_unit="GHz",
                elapsed_seconds=np.asarray([0.0, 1.0, 2.0]),
                modes=np.asarray(["ON", "ON", "ON"], dtype=object),
                weighted_mean_spectra={
                    "ON": 2.0 * spectral_axis + 5.0,
                },
                spectral_integrated_intensity=np.ones(3, dtype=float),
                intensity_unit="count",
                integrated_intensity_unit="count GHz",
            )
            entries.append((product, diagnostic))

        comparison = analyzer.build_cross_if_diagnostic_comparison(
            {"13CO(1-0)": entries}
        )
        self.assertEqual(comparison["candidate_count"], 0)
        self.assertIn("linearly interpolated", comparison["spectral_alignment"])
        products = comparison["lines"][0]["modes"]["ON"]["products"]
        self.assertTrue(
            all(
                item["peer_spectrum_residual"]["status"] == "compared"
                for item in products
            )
        )
        self.assertTrue(
            all(
                item["peer_spectrum_residual"]["axis_alignment"]
                == "linear_interpolation_in_spectral_coordinate"
                for item in products
            )
        )

    def test_cross_if_alignment_requires_physical_band_overlap(self) -> None:
        np = self.np
        entries = []
        for index, stream_name in enumerate(("2LL", "3LL", "4LL", "5LL")):
            spectral_axis = np.linspace(
                10.0 * index,
                10.0 * index + 1.0,
                4,
            )
            product = analyzer.ConversionProduct(
                line_name="C18O(1-0)",
                stream_name=stream_name,
                path=Path(f"{stream_name}.fits"),
            )
            diagnostic = analyzer.IfDiagnosticSeries(
                channel=np.arange(4),
                spectral_axis=spectral_axis,
                spectral_axis_unit="GHz",
                elapsed_seconds=np.asarray([0.0, 1.0]),
                modes=np.asarray(["ON", "ON"], dtype=object),
                weighted_mean_spectra={"ON": np.ones(4, dtype=float)},
                spectral_integrated_intensity=np.ones(2, dtype=float),
                intensity_unit="count",
                integrated_intensity_unit="count GHz",
            )
            entries.append((product, diagnostic))

        comparison = analyzer.build_cross_if_diagnostic_comparison(
            {"C18O(1-0)": entries}
        )
        self.assertEqual(comparison["candidate_count"], 0)
        products = comparison["lines"][0]["modes"]["ON"]["products"]
        self.assertTrue(
            all(
                item["peer_spectrum_residual"]["status"]
                == "no_finite_overlap"
                for item in products
            )
        )

    def test_raw_cross_if_comparison_removes_multiplicative_gain(self) -> None:
        np = self.np
        spectral_axis = np.arange(5, dtype=float)
        common_shape = np.asarray([1.0, 1.1, 1.8, 1.1, 1.0])
        entries = []
        for stream_name, gain in zip(
            ("2LL", "3LL", "4LL", "5LL"),
            (1.0, 2.0, 3.0, 4.0),
        ):
            product = analyzer.ConversionProduct(
                line_name="13CO(1-0)",
                stream_name=stream_name,
                path=Path(f"{stream_name}.fits"),
            )
            diagnostic = analyzer.IfDiagnosticSeries(
                channel=np.arange(5),
                spectral_axis=spectral_axis,
                spectral_axis_unit="GHz",
                elapsed_seconds=np.asarray([0.0, 1.0]),
                modes=np.asarray(["ON", "ON"], dtype=object),
                weighted_mean_spectra={"ON": gain * common_shape},
                spectral_integrated_intensity=np.ones(2, dtype=float),
                intensity_unit="count",
                integrated_intensity_unit="count GHz",
            )
            entries.append((product, diagnostic))

        comparison = analyzer.build_cross_if_diagnostic_comparison(
            {"13CO(1-0)": entries},
            stage="raw-precalibration",
        )
        self.assertEqual(comparison["candidate_count"], 0)
        self.assertEqual(
            comparison["spectral_level_normalization"],
            "median_absolute_spectral_level_per_if",
        )
        products = comparison["lines"][0]["modes"]["ON"]["products"]
        self.assertTrue(
            all(
                item["peer_spectrum_residual"][
                    "spectral_level_normalization"
                ]
                == "median_absolute_spectral_level_per_if"
                for item in products
            )
        )

    def test_reference_time_structure_separates_step_from_stable_noise(
        self,
    ) -> None:
        np = self.np
        two_levels = analyzer._robust_time_structure_metrics(
            np.asarray([10.0, 10.0, 10.0, 20.0, 20.0, 20.0]),
            np.arange(6, dtype=float),
        )
        self.assertTrue(two_levels["adjacent_step_with_zero_scatter"])
        self.assertEqual(two_levels["largest_adjacent_step"], 10.0)
        self.assertEqual(
            two_levels["largest_adjacent_step_elapsed_seconds"],
            3.0,
        )
        self.assertEqual(two_levels["median_sample_spacing_seconds"], 1.0)
        self.assertEqual(two_levels["elapsed_minimum_seconds"], 0.0)
        self.assertEqual(two_levels["elapsed_maximum_seconds"], 5.0)
        self.assertTrue(
            two_levels["two_group_gap_with_zero_within_scatter"]
        )
        self.assertEqual(two_levels["two_group_median_gap"], 10.0)
        self.assertEqual(two_levels["two_group_lower_median"], 10.0)
        self.assertEqual(two_levels["two_group_upper_median"], 20.0)
        self.assertEqual(two_levels["two_group_lower_count"], 3)
        self.assertEqual(two_levels["two_group_upper_count"], 3)

        stable = analyzer._robust_time_structure_metrics(
            np.asarray([9.9, 10.1, 10.0, 10.1, 9.9, 10.0]),
            np.arange(6, dtype=float),
        )
        self.assertFalse(stable["adjacent_step_with_zero_scatter"])
        self.assertFalse(stable["two_group_gap_with_zero_within_scatter"])
        self.assertLess(
            stable["adjacent_step_robust_sigma"],
            analyzer.CROSS_IF_REFERENCE_MODE_STEP_NSIGMA,
        )
        self.assertLess(
            stable["two_group_gap_robust_sigma"],
            analyzer.CROSS_IF_REFERENCE_MODE_GROUP_GAP_NSIGMA,
        )

    def test_cross_if_screening_marks_reference_two_group_series(self) -> None:
        np = self.np
        entries = []
        for stream_name in ("2LL", "3LL", "4LL", "5LL"):
            values = (
                np.asarray([10.0, 10.0, 10.0, 20.0, 20.0, 20.0])
                if stream_name == "5LL"
                else np.full(6, 10.0)
            )
            product = analyzer.ConversionProduct(
                line_name="C18O(1-0)",
                stream_name=stream_name,
                path=Path(f"{stream_name}.fits"),
            )
            diagnostic = analyzer.IfDiagnosticSeries(
                channel=np.arange(4),
                spectral_axis=np.arange(4, dtype=float),
                spectral_axis_unit="GHz",
                elapsed_seconds=np.arange(6, dtype=float),
                modes=np.full(6, "HOT", dtype=object),
                weighted_mean_spectra={"HOT": np.ones(4, dtype=float)},
                spectral_integrated_intensity=values,
                intensity_unit="count",
                integrated_intensity_unit="count GHz",
            )
            entries.append((product, diagnostic))

        comparison = analyzer.build_cross_if_diagnostic_comparison(
            {"C18O(1-0)": entries},
            stage="raw-precalibration",
        )
        self.assertEqual(comparison["candidate_count"], 1)
        candidate = comparison["candidates"][0]
        self.assertEqual(candidate["stream_name"], "5LL")
        self.assertIn(
            "reference_mode_abrupt_step",
            candidate["candidate_reasons"],
        )
        self.assertIn(
            "reference_mode_two_group_separation",
            candidate["candidate_reasons"],
        )
        self.assertEqual(candidate["time_step_elapsed_seconds"], 3.0)
        self.assertEqual(candidate["time_group_lower_median"], 10.0)
        self.assertEqual(candidate["time_group_upper_median"], 20.0)
        self.assertEqual(candidate["time_group_lower_count"], 3)
        self.assertEqual(candidate["time_group_upper_count"], 3)
        fake_figure = mock.MagicMock()
        fake_axes = np.empty((3, 2), dtype=object)
        for index in range(fake_axes.size):
            fake_axes.flat[index] = mock.MagicMock()
        fake_plt = SimpleNamespace(
            subplots=mock.Mock(return_value=(fake_figure, fake_axes)),
        )
        figures = analyzer.create_cross_if_reference_time_figures(
            comparison,
            {"C18O(1-0)": entries},
            stage="raw-precalibration",
            plt=fake_plt,
        )
        self.assertEqual(figures, [fake_figure])
        self.assertEqual(comparison["reference_time_trace_count"], 1)
        fake_axes[0, 0].axvline.assert_called_once()
        self.assertEqual(fake_axes[0, 0].axhline.call_count, 2)

    def test_cross_if_screening_clusters_simultaneous_reference_steps(
        self,
    ) -> None:
        np = self.np
        entries = []
        for stream_name in ("2LL", "3LL", "4LL", "5LL"):
            values = (
                np.asarray([10.0, 10.0, 10.0, 20.0, 20.0, 20.0])
                if stream_name in {"4LL", "5LL"}
                else np.full(6, 10.0)
            )
            entries.append(
                (
                    analyzer.ConversionProduct(
                        line_name="13CO(1-0)",
                        stream_name=stream_name,
                        path=Path(f"{stream_name}.fits"),
                    ),
                    analyzer.IfDiagnosticSeries(
                        channel=np.arange(4),
                        spectral_axis=np.arange(4, dtype=float),
                        spectral_axis_unit="GHz",
                        elapsed_seconds=(
                            np.arange(6, dtype=float) + 0.5
                            if stream_name == "5LL"
                            else np.arange(6, dtype=float)
                        ),
                        modes=np.full(6, "HOT", dtype=object),
                        weighted_mean_spectra={"HOT": np.ones(4)},
                        spectral_integrated_intensity=values,
                        intensity_unit="count",
                        integrated_intensity_unit="count GHz",
                    ),
                )
            )
        comparison = analyzer.build_cross_if_diagnostic_comparison(
            {"13CO(1-0)": entries},
            stage="raw-precalibration",
        )
        self.assertEqual(comparison["candidate_count"], 2)
        self.assertEqual(comparison["reference_step_coincidence_count"], 1)
        event = comparison["reference_step_coincidences"][0]
        self.assertEqual(event["mode"], "HOT")
        self.assertEqual(event["stream_names"], ["4LL", "5LL"])
        self.assertEqual(event["available_stream_count"], 4)
        self.assertEqual(event["stream_coverage_fraction"], 0.5)
        self.assertEqual(event["beam_ids"], [4, 5])
        self.assertEqual(event["polarizations"], ["L"])
        self.assertEqual(
            event["topology_scope"],
            "multi_beam_single_polarization",
        )
        self.assertEqual(event["median_elapsed_seconds"], 3.25)
        self.assertEqual(event["elapsed_spread_seconds"], 0.5)
        self.assertEqual(
            event["median_sample_spacing_seconds_by_stream"],
            {"4LL": 1.0, "5LL": 1.0},
        )
        for summary in comparison["cause_hint_summaries"]:
            hint_codes = {hint["code"] for hint in summary["hints"]}
            self.assertIn(
                "simultaneous_reference_step_across_ifs",
                hint_codes,
            )
            self.assertIn(
                "single_polarization_multi_beam_step_candidate",
                hint_codes,
            )
            self.assertNotIn(
                "if_local_reference_step_candidate",
                hint_codes,
            )
            self.assertEqual(len(summary["reference_step_coincidences"]), 1)

    def test_cross_if_step_topology_marks_receiver_and_beam_scope(self) -> None:
        def candidate(stream_name: str, elapsed: float = 100.0) -> dict:
            return {
                "line_name": "13CO(1-0)",
                "stream_name": stream_name,
                "mode": "HOT",
                "candidate_reasons": ["reference_mode_abrupt_step"],
                "time_step_elapsed_seconds": elapsed,
                "time_median_sample_spacing_seconds": 1.0,
                "time_step_robust_sigma": 12.0,
            }

        available = {
            ("13CO(1-0)", "HOT"): ["2LL", "2RL", "4LL", "4RL"]
        }
        receiver_candidates = [
            candidate(stream_name)
            for stream_name in available[("13CO(1-0)", "HOT")]
        ]
        receiver_events = analyzer.build_cross_if_reference_step_coincidences(
            receiver_candidates,
            available_streams_by_line_mode=available,
        )
        self.assertEqual(len(receiver_events), 1)
        receiver_event = receiver_events[0]
        self.assertEqual(receiver_event["stream_coverage_fraction"], 1.0)
        self.assertEqual(receiver_event["beam_ids"], [2, 4])
        self.assertEqual(receiver_event["polarizations"], ["L", "R"])
        self.assertEqual(receiver_event["sidebands"], ["L"])
        self.assertEqual(
            receiver_event["topology_scope"],
            "multi_beam_dual_polarization",
        )
        summaries = analyzer.build_cross_if_cause_hint_summaries(
            receiver_candidates,
            reference_step_coincidences=receiver_events,
        )
        for summary in summaries:
            hint_codes = {hint["code"] for hint in summary["hints"]}
            self.assertIn(
                "receiver_wide_reference_step_candidate",
                hint_codes,
            )

        beam_candidates = [candidate("2LL"), candidate("2RL")]
        beam_events = analyzer.build_cross_if_reference_step_coincidences(
            beam_candidates,
            available_streams_by_line_mode=available,
        )
        self.assertEqual(len(beam_events), 1)
        self.assertEqual(
            beam_events[0]["topology_scope"],
            "single_beam_dual_polarization",
        )
        beam_summaries = analyzer.build_cross_if_cause_hint_summaries(
            beam_candidates,
            reference_step_coincidences=beam_events,
        )
        for summary in beam_summaries:
            hint_codes = {hint["code"] for hint in summary["hints"]}
            self.assertIn(
                "single_beam_dual_polarization_step_candidate",
                hint_codes,
            )
        self.assertEqual(
            analyzer.stream_topology("2rl"),
            {"beam_id": 2, "polarization": "R", "sideband": "L"},
        )
        self.assertIsNone(analyzer.stream_topology("COMBINED"))

    def test_step_coincidence_requires_common_interval_not_chain(self) -> None:
        candidates = []
        for stream_name, elapsed in (
            ("2LL", 0.0),
            ("3LL", 2.0),
            ("4LL", 4.0),
        ):
            candidates.append(
                {
                    "line_name": "C18O(1-0)",
                    "stream_name": stream_name,
                    "mode": "OFF",
                    "candidate_reasons": ["reference_mode_abrupt_step"],
                    "time_step_elapsed_seconds": elapsed,
                    "time_median_sample_spacing_seconds": 1.0,
                    "time_step_robust_sigma": 12.0,
                }
            )
        events = analyzer.build_cross_if_reference_step_coincidences(
            candidates
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["stream_names"], ["2LL", "3LL"])
        self.assertEqual(events[0]["elapsed_spread_seconds"], 2.0)

    def test_cross_mode_steps_separate_same_and_different_times(self) -> None:
        candidates = []
        for stream_name, hot_time, off_time, spacing in (
            ("2LL", 100.0, 105.0, 10.0),
            ("4LL", 100.0, 110.0, 1.0),
        ):
            for mode, elapsed in (("HOT", hot_time), ("OFF", off_time)):
                candidates.append(
                    {
                        "line_name": "13CO(1-0)",
                        "stream_name": stream_name,
                        "mode": mode,
                        "candidate_reasons": [
                            "reference_mode_abrupt_step"
                        ],
                        "time_step_elapsed_seconds": elapsed,
                        "time_median_sample_spacing_seconds": spacing,
                        "time_step_robust_sigma": 12.0,
                    }
                )
        events = analyzer.build_cross_mode_reference_step_coincidences(
            candidates
        )
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["stream_name"], "2LL")
        self.assertEqual(event["median_elapsed_seconds"], 102.5)
        self.assertEqual(event["elapsed_spread_seconds"], 5.0)
        self.assertEqual(
            event["step_elapsed_seconds_by_mode"],
            {"HOT": 100.0, "OFF": 105.0},
        )
        summaries = analyzer.build_cross_if_cause_hint_summaries(
            candidates,
            cross_mode_step_coincidences=events,
        )
        by_stream = {summary["stream_name"]: summary for summary in summaries}
        coincident_codes = {
            hint["code"] for hint in by_stream["2LL"]["hints"]
        }
        separate_codes = {
            hint["code"] for hint in by_stream["4LL"]["hints"]
        }
        self.assertIn(
            "coincident_hot_off_reference_step",
            coincident_codes,
        )
        self.assertNotIn(
            "shared_hot_off_total_power_variation",
            coincident_codes,
        )
        self.assertIn(
            "hot_off_reference_steps_at_different_times",
            separate_codes,
        )
        self.assertNotIn(
            "shared_hot_off_total_power_variation",
            separate_codes,
        )
        self.assertEqual(
            len(by_stream["2LL"]["cross_mode_step_coincidences"]),
            1,
        )
        self.assertEqual(
            by_stream["4LL"]["cross_mode_step_coincidences"],
            [],
        )

    def test_rms_rejects_mask_with_ambiguous_shape(self) -> None:
        np = self.np
        bundle = SimpleNamespace(
            data=np.ones((4, 2, 2)),
            image_ext={"LINEFREE_USED": np.ones((2, 2), dtype=bool)},
            support_mask=np.ones((2, 2), dtype=bool),
            meta={},
        )
        with self.assertRaisesRegex(RuntimeError, "shape"):
            analyzer.add_linefree_rms_map(bundle)

    def test_map_reports_separate_summary_from_individual_and_combined_details(self) -> None:
        import matplotlib.pyplot as plt
        import pandas as pd
        np = self.np
        geometry = analyzer.AutoMapGeometry(-1, 1, -1, 1, 0, -1, -1, 3, 3, 1)
        map_config = SimpleNamespace(x0=-1, y0=-1, nx=3, ny=3, cell_arcsec=1, convsupport=1)
        scantable = SimpleNamespace(table=pd.DataFrame(index=range(2)))
        lines = []
        for template in analyzer.LINE_REDUCTION_CONFIGS[:2]:
            config = replace(template, velocity_min_kms=-10, velocity_max_kms=10)
            individuals = tuple(analyzer.ReducedIfProduct(
                analyzer.ConversionProduct(config.line_name, stream, Path(f"{stream}.fits")),
                scantable, Path(f"{stream}-processed.fits"),
            ) for stream in config.stream_names)
            lines.append(analyzer.ReducedLineProduct(
                config, individuals, scantable if config.make_combined else None, None,
            ))
        expected_streams = [
            (line.config.line_name, stream)
            for line in lines
            for stream in (*line.config.stream_names, *(("COMBINED",) if line.config.make_combined else ()))
        ]

        def bundle_for_grid(*args, **kwargs):
            return SimpleNamespace(
                support_mask=np.ones((3, 3), dtype=bool),
                image_ext={"HIT": np.ones((3, 3)), "MOMENT0": np.ones((3, 3)),
                           "RMS": np.full((3, 3), .1)}, meta={},
            )

        def quicklook(bundle, **kwargs):
            figure, axis = plt.subplots(figsize=(2, 2))
            axis.set_title(kwargs["title"])
            return {"fig": figure}

        baseline = SimpleNamespace(
            LineFreeConfig=lambda **kwargs: kwargs,
            BaselineConfig=lambda **kwargs: kwargs,
            subtract_baseline_from_bundle=lambda bundle, **kwargs: bundle,
        )
        for debug, windows, suffix in (
            (False, (), "moment0-maps"),
            (False, ((-10, -5),), "moment0-manual"),
            (True, (), "grid-debug"),
        ):
            reports = {}

            class RecordingPdfPages:
                def __init__(self, path):
                    self.pages = reports.setdefault(Path(path).name, [])

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def savefig(self, figure):
                    self.pages.append(
                        figure._suptitle.get_text() if figure._suptitle else figure.axes[0].get_title()
                    )

            with (
                self.subTest(debug=debug, windows=windows),
                tempfile.TemporaryDirectory() as temporary,
                mock.patch.object(analyzer, "GRID_DEBUG_ONLY", debug),
                mock.patch.object(analyzer, "_import_mapping_dependencies", return_value=(
                    SimpleNamespace(grid_otf_family=bundle_for_grid, write_otf_bundle=mock.Mock()), None, None)),
                mock.patch.object(analyzer, "_import_map_baseline_dependency", return_value=baseline),
                mock.patch.object(analyzer, "_import_map_plotting_dependencies", return_value=(
                    SimpleNamespace(quicklook=quicklook), plt, RecordingPdfPages)),
                mock.patch.object(analyzer, "build_auto_map_config", return_value=(map_config, geometry)),
                mock.patch.object(analyzer, "validate_gridding_integration_times"),
                mock.patch.object(analyzer, "gridder_icrs_offsets", return_value=(np.array([-1, 1]), np.array([-1, 1]))),
                mock.patch.object(analyzer, "baseline_bundle_has_detected_signal", return_value=True),
                mock.patch.object(analyzer, "print_baseline_bundle_statistics", return_value={
                    "finite_cube": 1, "signal_true": 1, "moment0_finite": 1, "moment0_nonzero": 1}),
                mock.patch.object(analyzer, "add_linefree_rms_map"),
                mock.patch.object(analyzer, "validate_written_map_extensions"),
                mock.patch("matplotlib.figure.Figure.savefig"),
            ):
                products, details, summary, pngs = analyzer.create_otf_maps(
                    lines, ref_coord=object(), output_directory=Path(temporary),
                    observation_name="observation", linefree_ranges_kms=windows,
                )
                self.assertEqual(len(products), len(expected_streams))
                detail_pages = reports[details.name]
                self.assertEqual(len(detail_pages), 2 * len(expected_streams))
                for index, (line, stream) in enumerate(expected_streams):
                    for title in detail_pages[index * 2:index * 2 + 2]:
                        self.assertIn(f"{line} / {stream}", title)
                        self.assertNotIn("individual IF maps", title)
                if debug:
                    self.assertIsNone(summary)
                    self.assertEqual(details.name, "observation-grid-debug.pdf")
                    self.assertEqual(len(reports), 1)
                    self.assertEqual(pngs, [])
                else:
                    self.assertEqual(details.name, f"observation-{suffix}-details.pdf")
                    self.assertEqual(summary.name, f"observation-{suffix}-summary.pdf")
                    summary_pages = reports[summary.name]
                    self.assertEqual(len(reports), 2)
                    self.assertEqual(len(summary_pages), 3)
                    self.assertEqual(len(pngs), len(summary_pages))
                    self.assertTrue(all("individual IF maps" in title for title in summary_pages))
                    self.assertTrue(all("COMBINED" not in title for title in summary_pages))
                    self.assertIn("12CO(2-1)", summary_pages[0])
                    self.assertTrue(all("12CO(1-0)" in title for title in summary_pages[1:]))
            plt.close("all")

    def test_all_if_map_summary_uses_shared_robust_limits(self) -> None:
        np = self.np
        moment_limits = analyzer.shared_map_color_limits(
            [
                np.asarray([[-2.0, 0.0], [2.0, 4.0]]),
                np.asarray([[-1.0, 1.0], [3.0, 5.0]]),
            ],
            nonnegative=False,
        )
        rms_limits = analyzer.shared_map_color_limits(
            [
                np.asarray([[0.5, 1.0], [1.5, 2.0]]),
                np.asarray([[0.6, 1.1], [1.6, 2.1]]),
            ],
            nonnegative=True,
        )
        self.assertLess(moment_limits[0], 0.0)
        self.assertGreater(moment_limits[1], 4.0)
        self.assertEqual(rms_limits[0], 0.0)
        self.assertGreater(rms_limits[1], 2.0)

    def test_all_if_map_summary_rejects_geometry_mismatch(self) -> None:
        np = self.np
        geometry = analyzer.AutoMapGeometry(
            data_x_min_arcsec=0.0,
            data_x_max_arcsec=1.0,
            data_y_min_arcsec=0.0,
            data_y_max_arcsec=1.0,
            padding_arcsec=0.0,
            x0_arcsec=0.0,
            y0_arcsec=0.0,
            nx=2,
            ny=2,
            cell_arcsec=1.0,
        )
        entry = analyzer.MapSummaryEntry(
            line_name="12CO(1-0)",
            stream_name="2LU",
            moment0=np.ones((2, 3)),
            rms=np.ones((2, 2)),
            geometry=geometry,
        )
        with self.assertRaisesRegex(RuntimeError, "geometry"):
            analyzer.create_line_map_summary_figure(
                [entry],
                plt=SimpleNamespace(),
            )

    def test_all_if_map_summary_renders_one_figure(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        np = self.np
        geometry = analyzer.AutoMapGeometry(
            data_x_min_arcsec=-1.0,
            data_x_max_arcsec=1.0,
            data_y_min_arcsec=-1.0,
            data_y_max_arcsec=1.0,
            padding_arcsec=0.0,
            x0_arcsec=-1.0,
            y0_arcsec=-1.0,
            nx=3,
            ny=3,
            cell_arcsec=1.0,
        )
        entries = [
            analyzer.MapSummaryEntry(
                line_name="12CO(1-0)",
                stream_name=stream_name,
                moment0=np.arange(9, dtype=float).reshape(3, 3) + index,
                rms=np.full((3, 3), 0.5 + index * 0.1),
                geometry=geometry,
            )
            for index, stream_name in enumerate(("2LU", "2RU", "3LU", "3RU"))
        ]
        figure = analyzer.create_line_map_summary_figure(entries, plt=plt)
        try:
            figure.canvas.draw()
            self.assertEqual(len(figure.axes), 10)
        finally:
            plt.close(figure)

    def test_map_pages_preserve_all_ifs_and_global_scales(self) -> None:
        import matplotlib.pyplot as plt
        np = self.np
        geometry = analyzer.AutoMapGeometry(-1, 1, -1, 1, 0, -1, -1, 3, 3, 1)
        entries = [analyzer.MapSummaryEntry(
            line_name="12CO(1-0)", stream_name=f"IF{index}",
            moment0=np.arange(9).reshape(3, 3) + index * 10,
            rms=np.full((3, 3), .1 + index / 10), geometry=geometry,
        ) for index in range(9)]
        figures = list(analyzer.create_line_map_summary_pages(entries, plt=plt))
        try:
            self.assertEqual(len(figures), 3)
            images = [[ax.images[0] for ax in fig.axes if ax.images] for fig in figures]
            self.assertEqual([len(page) for page in images], [8, 8, 2])
            for label in ("moment-0", "line-free RMS"):
                self.assertEqual(len({ax.images[0].get_clim() for fig in figures
                                      for ax in fig.axes if ax.images and label in ax.get_title()}), 1)
            for fig in figures:
                fig.canvas.draw()
                colorbars = fig.axes[-2:]
                self.assertGreater(colorbars[0].get_position().y0, colorbars[1].get_position().y1)
            with self.assertRaises(ValueError):
                analyzer.create_line_map_summary_figure(entries)
        finally:
            for fig in figures:
                plt.close(fig)

    def test_multi_if_raw_summary_keeps_one_page(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            self.skipTest("matplotlib is not installed in this Python runtime")
        np = self.np
        channel = np.arange(8)
        modes = np.asarray(["ON", "HOT", "OFF"], dtype=object)
        entries = []
        for stream_name in ("2LU", "2RU", "3LU", "3RU"):
            product = analyzer.ConversionProduct(
                line_name="12CO(1-0)",
                stream_name=stream_name,
                path=Path(f"{stream_name}.fits"),
            )
            diagnostic = analyzer.IfDiagnosticSeries(
                channel=channel,
                spectral_axis=channel.astype(float),
                spectral_axis_unit="km/s",
                elapsed_seconds=np.asarray([0.0, 1.0, 2.0]),
                modes=modes,
                weighted_mean_spectra={
                    "ON": np.linspace(0.0, 1.0, 8),
                    "HOT": np.linspace(1.0, 2.0, 8),
                    "OFF": np.linspace(-1.0, 0.0, 8),
                },
                spectral_integrated_intensity=np.asarray([1.0, 2.0, 0.5]),
                intensity_unit="K",
                integrated_intensity_unit="K km/s",
                spur_candidate_channels=(3,),
            )
            entries.append((product, diagnostic))
        figures = list(analyzer.create_line_diagnostic_summary_pages(
            entries, stage="raw-precalibration", panel="spectrum",
        ))
        self.assertEqual(len(figures), 1)
        for figure in figures:
            try:
                figure.canvas.draw()
                self.assertEqual(len(figure.axes), 6)
            finally:
                plt.close(figure)


if __name__ == "__main__":
    unittest.main()
