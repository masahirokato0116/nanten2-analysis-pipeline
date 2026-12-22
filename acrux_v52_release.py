"""Orion KL v51 -> v52 acceptance checks. Run with stable .venv/bin/python -B."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np
from astropy.io import fits

BASE = Path("/home/controlteam/1p85comissioning/Analysis").resolve()
STABLE = BASE / "nanten2_pipeline"
PRE = BASE / "nanten2_pipeline_pre"
OBS = "necst_otf_20260321_201209_orion-kl"
RAW = Path("/mnt/HDPH-UT/data") / OBS
OUT = OBS + "_pipeline"
OLD = BASE / "Kato" / OUT
NEW = BASE / "Kato/v52_test" / OUT
V51 = "2026-12-21-observation-output-v51"
DEV = "2026-12-22-selected-raw-v52-pre"
V52 = DEV.removesuffix("-pre")
ENTRY = "nanten2_pipeline.py"
CHANGES = [ENTRY, "nanten2_sdfits_converter.py", "nanten2_raw_diagnostics.py"]
CONF = "config/12co-NANTEN2-multi_260331TO.conf"


def require(ok, label):
    if not ok:
        raise RuntimeError(label)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(root):
    return {str(p.relative_to(root)): sha(p) for sub in ("scripts", "config", "bin")
            for p in sorted((root / sub).rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def revision(folder):
    return re.search(r'^PIPELINE_ENTRY_REVISION = "([^"]+)"',
                     (folder / ENTRY).read_text(), re.M)[1]


def equal(a, b, label):
    require(a.shape == b.shape and a.dtype.kind == b.dtype.kind, label + " shape/type")
    if a.dtype.kind == "O":
        for i, (x, y) in enumerate(zip(a, b)):
            equal(np.asarray(x), np.asarray(y), f"{label} row {i}")
    elif a.dtype.kind in "biufc":
        for i in range(0, len(a), 256):
            x, y = a[i:i+256], b[i:i+256]
            if not np.array_equal(x, y, equal_nan=True):
                raise RuntimeError(f"{label} mismatch at first-axis block {i}:{i+len(x)}")


def compare_fits(left, right):
    """Exact physical numeric values, flags, array shapes and key WCS metadata."""
    keys = re.compile(r'^(?:CRPIX|CRVAL|CDELT|CTYPE|CUNIT|CROTA|PC|CD)\d+(?:_\d+)?$|^(?:BUNIT|SPECSYS|RESTFRQ|RESTFREQ|RADESYS|EQUINOX|VELREF|BLANK)$')
    count = 0
    with fits.open(left, memmap=False) as a, fits.open(right, memmap=False) as b:
        require(len(a) == len(b), f"{left.name} HDU count")
        for i, (x, y) in enumerate(zip(a, b)):
            label = f"{left.name} HDU {i} ({x.name})"
            require(type(x) is type(y) and x.name == y.name, label + " HDU")
            def wcs(hdu):
                return {k: hdu.header[k] for k in hdu.header if keys.match(k)}
            require(wcs(x) == wcs(y), label + " WCS")
            require((x.data is None) == (y.data is None), label + " data")
            if x.data is None:
                continue
            if isinstance(x, (fits.BinTableHDU, fits.TableHDU)):
                def schema(h):
                    return [(c.name, str(c.format), c.unit, c.dim, c.null) for c in h.columns]
                require(schema(x) == schema(y) and len(x.data) == len(y.data), label + " schema")
                for name in x.columns.names:
                    u, v = x.data[name], y.data[name]
                    # Step elapsed seconds vary between runs. Never exempt DSEC
                    # in an observation table, or any other numeric column.
                    if ("-otf-cube-" in left.name and x.name.upper() == "PROVSTEP"
                            and name.upper() == "DSEC" and u.dtype.kind in "iuf"):
                        require(u.shape == v.shape and u.dtype.kind == v.dtype.kind,
                                label + " DSEC shape/type")
                        require(np.array_equal(np.isfinite(u), np.isfinite(v))
                                and np.array_equal(u[~np.isfinite(u)], v[~np.isfinite(v)], equal_nan=True),
                                label + " DSEC nonfinite mismatch")
                        if not np.array_equal(u, v, equal_nan=True):
                            print("PROVENANCE ONLY", label, "DSEC", u.tolist(), "->", v.tolist(), flush=True)
                        continue
                    equal(u, v, label + " " + name)
                    if name.upper() == "DATA" and u.size:
                        count += 1
            else:
                equal(x.data, y.data, label + " image")
                if x.data.size:
                    count += 1
    require(count, f"{left} has no spectra/image")
    print("MATCH", left.name, flush=True)


def verify(root, version, all_if=False):
    from verify_completed_analysis import verify_completed_analysis_manifest
    import nanten2_sdfits_converter as converter
    path = root / "completed/analysis_complete.json"
    report = verify_completed_analysis_manifest(path, require_input_sdfits=True)
    doc = json.loads(path.read_text())
    conv = json.loads((root / "data_test/fits_data" / (OBS + "-conversion-run.json")).read_text())
    require(conv["unified_entry_revision"] == version and conv["status"] == "conversion_complete", "revision")
    require(doc["observation_name"] == OBS and Path(conv["raw_data_directory"]).resolve() == RAW.resolve(), "RAW")
    require(conv["conversion_spectral_policy"]["velocity_range_kms"] == [-100, 120], "velocity")
    require(conv["converter_config"]["sha256"] == sha(STABLE / CONF), "spectrometer config changed")
    require(Path(doc["final_sdfits_directory"]).resolve() == path.parent.resolve(), "wrong completed directory")
    require(conv["conversion_workers"] == (4 if all_if else 1), "IF workers")
    require(conv["selected_streams"] == (None if all_if else ["2LU"]), "IF selection")
    expected = {(g.line_name, s) for g in converter.CONVERSION_GROUPS for s in g.stream_names
                if s != "3LL" and (all_if or s == "2LU")}
    require(len(expected) == (23 if all_if else 1), "unexpected IF definitions")
    processed = expected | {(line, "COMBINED") for line, _ in expected if line != "12CO(2-1)"}
    for items, wanted in [(conv["products"], expected), (doc["input_sdfits"], expected),
                          (doc["products"], processed), (doc["published_maps"], processed)]:
        actual = {(p["line_name"], p["stream_name"]) for p in items}
        require(actual == wanted and len(items) == len(wanted),
                f"product mismatch: missing={wanted-actual} extra={actual-wanted} count={len(items)}")
    print(version, report["status"], "inputs", len(expected), "processed/maps", len(processed), flush=True)
    return conv


def compare():
    a = verify(OLD, V51)
    b = verify(NEW, DEV)
    require(a["raw_dataset_inventory"] == b["raw_dataset_inventory"], "RAW inventory")
    for sub, expected in [("data_test/fits_data", 1), ("completed", 2), ("completed/maps", 2)]:
        names = {p.name for p in (OLD / sub).glob("*.fits")}
        require(len(names) == expected and names == {p.name for p in (NEW / sub).glob("*.fits")}, sub)
        for name in sorted(names):
            compare_fits(OLD / sub / name, NEW / sub / name)
    print("2LU FITS OK", flush=True)


def check(root):
    cmd = root / "bin" / ("nanten2-pipeline-pre" if root == PRE else "nanten2-pipeline")
    subprocess.run([cmd, "--check"], check=True)
    subprocess.run([cmd, "--help"], stdout=subprocess.DEVNULL, check=True)
    return cmd


def test():
    require(revision(STABLE / "scripts") == V51 and revision(PRE / "scripts") == DEV, "expected v51 and v52-pre")
    parent = BASE / "nanten2_pipeline_archive"
    parent.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="v51-" + time.strftime("%Y%m%d-%H%M%S-"), dir=parent))
    print("RUN =", run, flush=True)
    backup = run / "v51"
    shutil.copytree(STABLE, backup, symlinks=True)
    state = {"stable": fingerprint(STABLE), "pre": fingerprint(PRE)}
    require(fingerprint(backup) == state["stable"], "backup mismatch")
    print("BACKUP OK", backup, flush=True)
    for name in [CONF, "scripts/analyze_existing_sdfits_test.py", "scripts/check_pipeline_environment.py"]:
        require(sha(STABLE / name) == sha(PRE / name), "unexpected change: " + name)
    for root in (STABLE, PRE):
        check(root)
        py = root / ".venv/bin/python"
        subprocess.run([py, "-m", "pip", "check"], check=True)
        packages = subprocess.check_output([py, "-m", "pip", "list", "--format=freeze", "--disable-pip-version-check"])
        (run / (root.name + ".txt")).write_bytes(packages)
    compare()
    print("LOG =", run / "all-if.log", flush=True)
    work = Path(tempfile.mkdtemp(prefix="v52-all-", dir=BASE / "Kato"))
    print("WORK =", work, "free GiB =", shutil.disk_usage(work).free // 2**30, flush=True)
    state["work"] = str(work)
    start = time.monotonic()
    with (run / "all-if.log").open("x") as log:
        subprocess.run([PRE / "bin/nanten2-pipeline-pre", RAW, "--velocity-range", "-100", "120",
                        "--conversion-workers", "4"], cwd=work, stdout=log, stderr=subprocess.STDOUT, check=True)
    print("ALL IF seconds", round(time.monotonic()-start, 2))
    all_run = verify(work / OUT, DEV, True)
    require(all_run["raw_dataset_inventory"] == json.loads(
        (NEW / "data_test/fits_data" / (OBS + "-conversion-run.json")).read_text()
    )["raw_dataset_inventory"], "RAW changed after 2LU trial")
    require(state["pre"] == fingerprint(PRE) and state["stable"] == fingerprint(STABLE), "installation changed")
    (run / "passed.json").write_text(json.dumps(state, indent=2))
    print("TESTS PASSED — review before promotion:", work / OUT / "completed/reports")
    print("RUN =", run)


def switch(run, rollback):
    require(run.parent == BASE / "nanten2_pipeline_archive", "unexpected archive directory")
    state = json.loads((run / "passed.json").read_text())
    backup = run / "v51"
    require(fingerprint(backup) == state["stable"], "invalid v51 backup")
    live = STABLE / "scripts"
    require(revision(live) == (V52 if rollback else V51), "unexpected active version")
    if not rollback:
        require(fingerprint(STABLE) == state["stable"] and fingerprint(PRE) == state["pre"], "changed since test")
        verify(Path(state["work"]) / OUT, DEV, True)
        compare()
    stage = Path(tempfile.mkdtemp(prefix=".switch-", dir=STABLE))
    candidate = stage / "scripts"
    shutil.copytree(backup / "scripts", candidate, ignore=shutil.ignore_patterns("__pycache__"))
    if not rollback:
        for file in CHANGES:
            shutil.copy2(PRE / "scripts" / file, candidate / file)
        p = candidate / ENTRY
        p.write_text(p.read_text().replace(DEV, V52))
    require(revision(candidate) == (V51 if rollback else V52), "invalid candidate version")
    python = STABLE / ".venv/bin/python"
    subprocess.run([python, "-B", candidate / ENTRY, "--help"], stdout=subprocess.DEVNULL, check=True)
    subprocess.run([python, "-B", candidate / "check_pipeline_environment.py", "--converter-command",
                    STABLE / ".venv/bin/necst_v4_sdfits_converter"], check=True)
    # Keep prior scripts intact and restore on a failed switch. Run only during downtime.
    saved = stage / "previous"
    try:
        live.rename(saved)
        candidate.rename(live)
        check(STABLE)
    except BaseException:
        if not saved.exists():
            raise
        if live.exists():
            live.rename(stage / "failed")
        saved.rename(live)
        raise
    print("ACTIVE", revision(live), "previous scripts:", saved)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("compare", "test", "promote", "rollback"))
    parser.add_argument("run", nargs="?", type=Path)
    args = parser.parse_args()
    os.environ.pop("PYTHONPATH", None)
    os.environ["MPLBACKEND"] = "Agg"
    sys.path[:0] = [str(STABLE / "scripts"), str(Path(__file__).resolve().parent)]
    if args.action == "compare":
        compare()
    elif args.action == "test":
        test()
    else:
        if args.run is None:
            parser.error("Specify the RUN directory")
        switch(args.run.resolve(), args.action == "rollback")
