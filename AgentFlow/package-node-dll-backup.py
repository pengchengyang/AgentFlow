#!/usr/bin/env python3
"""Build and package every AgentFlow node assembly for Debug and Release.

This orchestrator compiles the three node categories and copies their outputs
into the SDK staging layout under ``PluginsDlls/x64/<Configuration>/Plugins``:

  * flat C# plugin assemblies (``Plugins/**/*.csproj``), PDBs in Debug.
  * ``Windows/``   - Native C++ Windows nodes built through the CMake/VC++ script.
  * ``External/``  - External C / Cpp / Python worker packages built by the
                     ``build_external_nodes.py`` orchestrator.

The ``node-build-report.json`` stays in ``<Configuration>/`` beside ``Plugins/``.

The script delegates the actual per-language compilation to the existing
repository scripts; it only resolves toolchains, drives the Debug/Release loop,
validates produced artifacts and writes a build report.

Examples
--------
Build every node for both Debug and Release (default, no clean-room verify)::

    python package-node-dll.py

Build Release only, running the external clean-room verification::

    python package-node-dll.py --config Release --verify

Build only the managed C# plugins for Debug::

    python package-node-dll.py --config Debug --targets managed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Distinguish the repository layout (SDK sources live at the repo root, staging
# under artifacts/) from an extracted SDK layout (packaged SharedDlls/SDK/Plugins
# sit beside this script). The detection keys on SharedDlls, which only exists
# in the packaged tree.
if (ROOT / "SharedDlls").is_dir():
    ARTIFACTS = ROOT
    STAGING = ROOT
else:
    ARTIFACTS = ROOT / "artifacts"
    STAGING = ARTIFACTS / "AgentFlow.Sdk.Binaries"
NODE_DLL_ROOT = STAGING / "PluginsDlls"
BUILD_ROOT = ARTIFACTS / "node-dll-build"

PLUGINS_SOURCE = ROOT / "Plugins"
EXTERNAL_SOURCE = PLUGINS_SOURCE / "External"
WINDOWS_NATIVE_OUTPUT = PLUGINS_SOURCE / "Windows" / "win-x64"

# In the packaged SDK the helper scripts ship under ``Scripts/``; resolve the
# script beside this file so the same path works in both layouts.
def _resolve_helper_script(name: str) -> Path:
    candidate = ROOT / "Scripts" / name
    return candidate if candidate.is_file() else ROOT / name


EXTERNAL_SCRIPT = _resolve_helper_script("build_external_nodes.py")
WINDOWS_NATIVE_SCRIPT = _resolve_helper_script("build_windows_native.ps1")

EXTERNAL_OUTPUT_ROOT = ARTIFACTS / "External"

CONFIGURATIONS = ("Debug", "Release")
PLATFORM = "x64"
DEFAULT_RID = "win-x64"


def log(message: str) -> None:
    print(message, flush=True)


def run(command: list[str | Path], *, cwd: Path = ROOT) -> None:
    rendered = " ".join(str(part) for part in command)
    log(f"  > {rendered}")
    completed = subprocess.run(
        [str(part) for part in command],
        cwd=str(cwd),
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"Command failed with exit code {completed.returncode}: {rendered}")


def require_tool(name: str) -> Path:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} was not found in PATH.")
    return Path(found)


def find_powershell() -> str | None:
    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found
    return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def host_rid() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows" and machine in {"amd64", "x86_64"}:
        return "win-x64"
    if system == "windows" and machine in {"arm64", "aarch64"}:
        return "win-arm64"
    if system == "linux" and machine in {"amd64", "x86_64"}:
        return "linux-x64"
    if system == "linux" and machine in {"arm64", "aarch64"}:
        return "linux-arm64"
    if system == "linux" and machine in {"arm", "armv7l", "armv8l", "armhf"}:
        return "linux-arm"
    return DEFAULT_RID


def output_dir(configuration: str) -> Path:
    return NODE_DLL_ROOT / PLATFORM / configuration


def plugins_dir(configuration: str) -> Path:
    """Root that holds all staged node products for a configuration.

    Managed assemblies, native ``Windows/`` and external ``External/`` packages
    sit under ``<Configuration>/Plugins/``; the build report stays one level up
    in ``<Configuration>/``.
    """
    return output_dir(configuration) / "Plugins"


def _safe_rmtree(target: Path) -> None:
    """Remove a staging tree, tolerating the VS-locked ``.vs`` solution cache."""
    if not target.exists():
        return
    for child in target.iterdir():
        if child.name == ".vs":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


# --------------------------------------------------------------------------- #
# Managed C# nodes
# --------------------------------------------------------------------------- #

def discover_managed_projects() -> list[Path]:
    """Return every plugin ``.csproj`` under ``Plugins`` (excludes External sources)."""
    projects: list[Path] = []
    for csproj in sorted(PLUGINS_SOURCE.rglob("*.csproj")):
        if EXTERNAL_SOURCE in csproj.parents:
            continue
        projects.append(csproj)
    return projects


def build_managed(configuration: str, failures: list[str]) -> list[dict[str, object]]:
    """Build every C# plugin project and copy its assembly under Plugins.

    Plugin assemblies (plus the Windows NativeHost) sit flat under
    ``PluginsDlls/x64/<Configuration>/Plugins/``, matching the runtime Plugins
    layout. Base/shared assemblies and their PDBs are not copied; only the
    plugin's own assembly and same-name PDB are kept.
    """
    projects = discover_managed_projects()
    destination = plugins_dir(configuration)
    destination.mkdir(parents=True, exist_ok=True)

    log("")
    log(f"Building managed C# nodes ({configuration}, {PLATFORM})...")
    built: list[dict[str, object]] = []
    for project in projects:
        project_name = project.stem
        build_output = BUILD_ROOT / "Managed" / configuration / project_name
        if build_output.exists():
            shutil.rmtree(build_output)
        try:
            run([
                "dotnet", "build", project, "-c", configuration,
                "-p:Platform=x64", "-p:CopyLocalLockFileAssemblies=true",
                "-o", build_output, "-v:minimal",
            ])
        except Exception as error:  # noqa: BLE001 - collect and report all failures
            failures.append(f"{project_name}: {error}")
            log(f"  BUILD FAIL: {error}")
            continue

        dll = build_output / f"{project_name}.dll"
        if not dll.is_file():
            failures.append(f"{project_name}: expected assembly {dll.name} was not produced.")
            log(f"  BUILD FAIL: missing {dll.name}")
            continue

        shutil.copy2(dll, destination / dll.name)
        if configuration == "Debug":
            pdb = build_output / f"{project_name}.pdb"
            if pdb.is_file():
                shutil.copy2(pdb, destination / pdb.name)

        built.append({
            "project": project.relative_to(ROOT).as_posix(),
            "assembly": dll.name,
            "sha256": sha256_file(dll),
        })
        log(f"  built {project_name} -> {dll.name}")

    return built


# --------------------------------------------------------------------------- #
# Native C++ Windows nodes
# --------------------------------------------------------------------------- #

def build_windows_native(
    configuration: str,
    rid: str,
    failures: list[str],
) -> list[dict[str, object]]:
    """Build the native C++ Windows nodes through the existing PowerShell/CMake script."""
    built: list[dict[str, object]] = []
    if platform.system() != "Windows":
        log("")
        log(f"Skipping native Windows nodes ({configuration}): build host is not Windows.")
        return built

    powershell = find_powershell()
    if powershell is None:
        raise RuntimeError("PowerShell was not found; required to build native Windows nodes.")
    if not WINDOWS_NATIVE_SCRIPT.is_file():
        raise FileNotFoundError(f"Native node build script was not found: {WINDOWS_NATIVE_SCRIPT}")

    destination = plugins_dir(configuration) / "Windows" / rid
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)

    log("")
    log(f"Building native C++ Windows nodes ({configuration})...")
    run([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        WINDOWS_NATIVE_SCRIPT, "-Configuration", configuration,
    ])

    if not WINDOWS_NATIVE_OUTPUT.is_dir():
        failures.append(f"Windows native output directory was not produced: {WINDOWS_NATIVE_OUTPUT}")
        return built

    dlls = sorted(WINDOWS_NATIVE_OUTPUT.rglob("*.dll"))
    if not dlls:
        failures.append(f"No native node DLL was produced under {WINDOWS_NATIVE_OUTPUT}.")
        return built

    for dll in dlls:
        relative = dll.relative_to(WINDOWS_NATIVE_OUTPUT)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dll, target)
        if configuration == "Debug":
            pdb = dll.parent / f"{dll.stem}.pdb"
            if pdb.is_file():
                shutil.copy2(pdb, target.parent / pdb.name)
        manifest = dll.parent / "manifest.json"
        if manifest.is_file():
            shutil.copy2(manifest, target.parent / manifest.name)
        built.append({
            "assembly": f"{rid}/{relative.as_posix()}",
            "sha256": sha256_file(dll),
        })
        log(f"  copied native {rid}/{relative.as_posix()}")

    return built


# --------------------------------------------------------------------------- #
# External C / Cpp / Python nodes
# --------------------------------------------------------------------------- #

def build_external(
    configuration: str,
    rid: str,
    verify: bool,
    failures: list[str],
) -> list[dict[str, object]]:
    """Build every external worker package through build_external_nodes.py."""
    built: list[dict[str, object]] = []
    if not EXTERNAL_SCRIPT.is_file():
        raise FileNotFoundError(f"External node build script was not found: {EXTERNAL_SCRIPT}")

    log("")
    log(f"Building external nodes ({configuration}, {rid})...")
    external_python = sys.executable or "python"

    # Pin the external artifacts root to this script's ARTIFACTS so the source
    # layout and the packaged (staging) layout both resolve to the same output
    # tree; otherwise the external helper defaults to <script-root>/artifacts
    # and the staged copy lands one directory level off.
    shared_artifacts = str(ARTIFACTS)
    build_command = [
        external_python, EXTERNAL_SCRIPT, "build", "--all",
        "--config", configuration, "--rid", rid,
        "--artifacts-root", shared_artifacts,
    ]
    run(build_command)

    if verify:
        log("")
        log(f"Running clean-room verification for external nodes ({configuration}, {rid})...")
        run([
            external_python, EXTERNAL_SCRIPT, "verify", "--all",
            "--config", configuration, "--rid", rid,
            "--artifacts-root", shared_artifacts,
        ])

    source_root = EXTERNAL_OUTPUT_ROOT / configuration / rid
    destination = plugins_dir(configuration) / "External" / rid
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)

    if not source_root.is_dir():
        failures.append(f"External output directory was not produced: {source_root}")
        return built

    packages = [path for path in sorted(source_root.iterdir()) if path.is_dir()]
    if not packages:
        failures.append(f"No external package was produced under {source_root}.")
        return built

    for package in packages:
        target = destination / package.name
        shutil.copytree(package, target, dirs_exist_ok=True)
        report = target / "build-report.json"
        entry: dict[str, object] = {"packageId": package.name, "rid": rid}
        if report.is_file():
            try:
                metadata = json.loads(report.read_text(encoding="utf-8"))
                entry["language"] = metadata.get("language")
                entry["nodeType"] = metadata.get("nodeType")
                entry["verification"] = metadata.get("verification", {"status": "not-run"})
            except json.JSONDecodeError:
                entry["verification"] = {"status": "unknown"}
        built.append(entry)
        log(f"  copied external package {rid}/{package.name}")

    return built


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #

def write_report(
    configuration: str,
    rid: str,
    managed: list[dict[str, object]],
    native: list[dict[str, object]],
    external: list[dict[str, object]],
    failures: list[str],
) -> Path:
    report = {
        "schemaVersion": 1,
        "generatedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "configuration": configuration,
        "platform": PLATFORM,
        "runtimeIdentifier": rid,
        "host": {
            "os": platform.platform(),
            "machine": platform.machine(),
            "python": sys.version,
        },
        "counts": {
            "managed": len(managed),
            "native": len(native),
            "external": len(external),
        },
        "managed": managed,
        "native": native,
        "external": external,
        "failures": failures,
    }
    report_path = output_dir(configuration) / "node-build-report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report_path


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--config", choices=(*CONFIGURATIONS, "both"), default="both",
        help="Build configuration (default: both Debug and Release).",
    )
    parser.add_argument(
        "--rid", default=host_rid(),
        help="Runtime identifier for external nodes (default: current host RID).",
    )
    parser.add_argument(
        "--targets", choices=("managed", "windows", "external", "all"), default="all",
        help="Node categories to build (default: all).",
    )
    parser.add_argument(
        "--verify", action="store_true",
        help="Run the external-node clean-room verification after building (off by default; "
             "slower). Without this flag external packages are built only and their "
             "verification status is recorded as not-run.",
    )
    parser.add_argument(
        "--fail-fast", action="store_true",
        help="Stop immediately on the first build failure instead of collecting all failures.",
    )
    parser.add_argument(
        "--clean", action="store_true", default=True,
        help="Remove previous PluginsDlls and node build intermediates before building (default: on).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    configurations = CONFIGURATIONS if args.config == "both" else (args.config,)
    targets = ("managed", "windows", "external") if args.targets == "all" else (args.targets,)

    print("==========================================")
    print("AgentFlow node assembly packaging")
    print(f"Root:      {ROOT}")
    print(f"Staging:   {NODE_DLL_ROOT}")
    print(f"Configs:   {', '.join(configurations)}")
    print(f"Targets:   {', '.join(targets)}")
    print(f"RID:       {args.rid}")
    print(f"Verify:    {'on' if args.verify else 'off'}")
    print("==========================================")

    require_tool("dotnet")
    if not Path(sys.executable).is_file():
        raise RuntimeError("The current Python interpreter path is invalid.")

    if args.clean:
        for target in (NODE_DLL_ROOT, BUILD_ROOT):
            if target.exists():
                log(f"Removing previous output: {target}")
                shutil.rmtree(target)

    overall_failures: list[str] = []

    for configuration in configurations:
        failures: list[str] = []
        managed: list[dict[str, object]] = []
        native: list[dict[str, object]] = []
        external: list[dict[str, object]] = []

        if "managed" in targets:
            managed = build_managed(configuration, failures)
        if "windows" in targets:
            native = build_windows_native(configuration, args.rid, failures)
        if "external" in targets:
            external = build_external(configuration, args.rid, args.verify, failures)

        report_path = write_report(configuration, args.rid, managed, native, external, failures)
        log(f"  report: {report_path}")

        if failures:
            overall_failures.extend(f"{configuration}: {failure}" for failure in failures)
            if args.fail_fast:
                break

    if overall_failures:
        log("")
        log("Node build failures:")
        for failure in overall_failures:
            log(f"  - {failure}")
        return 1

    log("")
    log(f"All node assemblies built under {NODE_DLL_ROOT}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:  # noqa: BLE001 - concise top-level error report
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
