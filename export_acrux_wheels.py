#!/usr/bin/env python3
"""Export the installed NANTEN2 packages, including local dependency changes.

Run with the tested environment's Python. Other packages are recorded as version
constraints, so unrelated observation-control and notebook packages are not
requested for installation. The original environment is not modified.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import csv
from email.parser import Parser
import hashlib
from importlib import metadata
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
import zipfile

from pip._vendor.packaging.requirements import Requirement


PIPELINE_PACKAGES = (
    "necstdb",
    "sd-radio-spectral-fits",
    "sd-radio-spectral-fits-tools",
)


def normalized_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def requirement_key(value: str) -> tuple:
    requirement = Requirement(value)
    return (
        normalized_name(requirement.name),
        tuple(sorted(requirement.extras)),
        tuple(sorted(str(item) for item in requirement.specifier)),
        str(requirement.marker),
        requirement.url,
    )


def verify_wheel(path: Path, distribution: metadata.Distribution) -> None:
    with zipfile.ZipFile(path) as archive:
        metadata_paths = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(metadata_paths) != 1:
            raise RuntimeError(f"wheel内のMETADATAが一意ではありません: {path}")
        record = Parser().parsestr(archive.read(metadata_paths[0]).decode())
        if normalized_name(record["Name"]) != normalized_name(distribution.metadata["Name"]):
            raise RuntimeError(f"wheelのパッケージ名が元環境と異なります: {path}")
        if record["Version"] != distribution.version:
            raise RuntimeError(f"wheelの版が元環境と異なります: {path}")
        expected = {requirement_key(value) for value in distribution.requires or []}
        actual = {requirement_key(value) for value in record.get_all("Requires-Dist", [])}
        if actual != expected:
            raise RuntimeError(
                f"{distribution.metadata['Name']}: ソースから作ったwheelの依存条件が"
                "元環境と異なります。インストールは行わず、元の依存条件を確認してください。\n"
                f"元環境: {distribution.requires}\nwheel: {record.get_all('Requires-Dist', [])}"
            )
        expected_scripts = {
            entry.name: entry.value for entry in distribution.entry_points
            if entry.group == "console_scripts"
        }
        entry_path = metadata_paths[0].rsplit("/", 1)[0] + "/entry_points.txt"
        config = configparser.ConfigParser(interpolation=None)
        config.optionxform = str
        if entry_path in archive.namelist():
            config.read_string(archive.read(entry_path).decode())
        actual_scripts = dict(config.items("console_scripts")) if config.has_section("console_scripts") else {}
        if expected_scripts != actual_scripts:
            raise RuntimeError(f"wheelのコマンド登録が元環境と異なります: {path}")


def repack_installed(distribution: metadata.Distribution, destination: Path) -> Path:
    """Snapshot an ordinary pure-Python installation with its actual metadata."""
    wheel_metadata = distribution.read_text("WHEEL")
    if not wheel_metadata:
        raise RuntimeError(f"WHEEL metadataがありません: {distribution.metadata['Name']}")
    record = Parser().parsestr(wheel_metadata)
    tags = record.get_all("Tag", [])
    if record.get("Root-Is-Purelib", "").lower() != "true" or not tags or any(not tag.endswith("-none-any") for tag in tags):
        raise RuntimeError(f"実体の再パッケージ化はpure-Python wheelのみ対応します: {distribution.metadata['Name']}")
    tag = next((value for value in tags if value.startswith("py3-")), tags[0])
    name = normalized_name(distribution.metadata["Name"]).replace("-", "_")
    version = distribution.version.replace("-", "_")
    path = destination / f"{name}-{version}-{tag}.whl"
    scripts = {entry.name for entry in distribution.entry_points if entry.group == "console_scripts"}
    rows = []
    record_paths = []
    code_files = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in distribution.files or []:
            relative = PurePosixPath(str(item))
            source = Path(distribution.locate_file(item))
            if ".." in relative.parts or relative.is_absolute():
                if source.parent.name == "bin" and source.name in scripts:
                    continue  # pip recreates these from entry_points.txt.
                raise RuntimeError(f"site-packages外のファイルには対応していません: {item}")
            if relative.suffix == ".pth":
                raise RuntimeError(f"ソースを参照するpthファイルがあります: {item}")
            if relative.suffix == ".pyc" or "__pycache__" in relative.parts:
                continue
            in_dist_info = any(part.endswith(".dist-info") for part in relative.parts)
            if in_dist_info and relative.name == "RECORD":
                record_paths.append(str(relative))
                continue
            if in_dist_info and relative.name in {"INSTALLER", "REQUESTED", "direct_url.json", "RECORD.jws", "RECORD.p7s"}:
                continue
            if not source.is_file():
                raise RuntimeError(f"導入済みファイルがありません: {source}")
            data = source.read_bytes()
            archive.writestr(str(relative), data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rows.append((str(relative), "sha256=" + digest, str(len(data))))
            if not in_dist_info:
                code_files += 1
        if len(record_paths) != 1 or not code_files:
            raise RuntimeError(f"パッケージ本体またはRECORDがありません: {distribution.metadata['Name']}")
        rows.append((record_paths[0], "", ""))
        text = io.StringIO(newline="")
        csv.writer(text).writerows(rows)
        archive.writestr(record_paths[0], text.getvalue())
    return path


def export_package(name: str, destination: Path, *, no_build_isolation: bool) -> dict:
    distribution = metadata.distribution(name)
    direct_url = json.loads(distribution.read_text("direct_url.json") or "{}")
    if direct_url.get("dir_info", {}).get("editable"):
        url = urlsplit(direct_url.get("url", ""))
        if url.scheme != "file" or url.netloc not in {"", "localhost"}:
            raise RuntimeError(f"editableソースの場所を特定できません: {name}")
        source = Path(unquote(url.path))
        if not source.is_dir():
            raise RuntimeError(f"editableソースがありません: {source}")
        # Build a copy, preserving local edits without writing build files into
        # the source used by the original tested environment.
        with tempfile.TemporaryDirectory(prefix="nanten2-wheel-source-") as temporary:
            staged = Path(temporary) / "source"
            shutil.copytree(source, staged, ignore=shutil.ignore_patterns(
                ".git", ".venv", "__pycache__", "*.pyc", "build", "dist", "*.egg-info",
            ))
            before = set(destination.glob("*.whl"))
            command = [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-cache-dir",
                       "--wheel-dir", str(destination)]
            if no_build_isolation:
                command.append("--no-build-isolation")
            subprocess.run([*command, str(staged)], check=True)
            created = set(destination.glob("*.whl")) - before
            if len(created) != 1:
                raise RuntimeError(f"wheelを一意に特定できません: {name}")
            wheel = created.pop()
        method = "build_from_copied_editable_source"
    else:
        wheel = repack_installed(distribution, destination)
        method = "snapshot_installed_pure_python_files"
    verify_wheel(wheel, distribution)
    print(f"Verified: {wheel.name} (依存条件・コマンド登録が元環境と一致)", flush=True)
    return {
        "name": distribution.metadata["Name"], "version": distribution.version,
        "requires": distribution.requires, "original_direct_url": direct_url,
        "method": method, "wheel": "wheels/" + wheel.name,
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="新規または空の配布用ディレクトリ")
    parser.add_argument("--package", action="append", help="出力対象。省略時はパイプライン用の3パッケージ")
    parser.add_argument("--no-build-isolation", action="store_true", help="現在の環境にbuild依存が揃っている場合のみ使用")
    args = parser.parse_args()
    output = args.output_dir.expanduser().resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        parser.error(f"出力先は新規または空のディレクトリにしてください: {output}")
    output.mkdir(parents=True, exist_ok=True)
    wheels = output / "wheels"
    wheels.mkdir()
    try:
        records = [export_package(name, wheels, no_build_isolation=args.no_build_isolation)
                   for name in args.package or PIPELINE_PACKAGES]
        versions = {}
        for distribution in metadata.distributions():
            name = distribution.metadata.get("Name")
            if not name:
                continue
            key = normalized_name(name)
            value = distribution.version
            if key in versions and versions[key] != value:
                raise RuntimeError(f"複数の版のmetadataがあります: {name}")
            versions[key] = value
        (output / "constraints-acrux.txt").write_text(
            "# Installed versions; constraints do not request unrelated packages.\n"
            + "".join(f"{name}=={version}\n" for name, version in sorted(versions.items())),
            encoding="utf-8",
        )
        (output / "base-python.txt").write_text(sys._base_executable + "\n", encoding="utf-8")
        (output / "package-provenance.json").write_text(json.dumps({
            "python": sys.version, "python_executable": sys.executable,
            "packages": records,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (output / "EXPORT_COMPLETE").write_text("verified\n", encoding="utf-8")
    except (RuntimeError, OSError, ValueError, metadata.PackageNotFoundError, subprocess.CalledProcessError) as error:
        print(f"Export failed: {error}\n未完了の出力は導入に使わず、新しい出力先で再試行してください。", file=sys.stderr)
        return 2
    print(f"Export complete: {output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
