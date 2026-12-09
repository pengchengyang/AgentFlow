#!/usr/bin/env python3
"""Build and package the AgentFlow binary SDK."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARTIFACTS = ROOT / "artifacts"
STAGING = ARTIFACTS / "AgentFlow.Sdk"
BUILD_ROOT = ARTIFACTS / "sdk-dll-build"
ZIP_PATH = ARTIFACTS / "AgentFlow.Sdk.zip"
WINDOWS_NATIVE_DIR = ARTIFACTS / "WindowsNative"
EXTERNAL_DIR = ARTIFACTS / "External"
EXTERNAL_BUILD_DIR = ARTIFACTS / "External-Build"
NODE_BUILD_ROOT = ARTIFACTS / "node-dll-build"
STAGING_NODE_BUILD = STAGING / "node-dll-build"
# In the packaged (staging) layout the node script may write intermediates under
# STAGING/artifacts; that whole layer is pure build state and must not ship.
STAGING_INTERMEDIATE = STAGING / "artifacts"
NODE_PACKAGE_SCRIPT = ROOT / "package-node-dll.py"

SHARED_PROJECTS = (
    "AgentFlow.Contracts",
    "AgentFlow.Core",
    "BroadcastKit",
    "BroadcastKit.Contracts",
    "Hosting.Logging",
)
REQUIRED_SHARED_ASSEMBLIES = (
    "AgentFlow.Contracts.dll",
    "AgentFlow.Core.dll",
    "BroadcastKit.dll",
    "BroadcastKit.Contracts.dll",
    "Hosting.Logging.dll",
)


WINDOWS_NATIVE_SOURCE = ROOT / "Plugins" / "Windows" / "Src"
WINDOWS_NATIVE_API_HEADER = (
    WINDOWS_NATIVE_SOURCE / "AgentFlow.NativeNodeApi" / "agentflow_node_api.h"
)
WINDOWS_NATIVE_BROADCAST_HEADER = (
    WINDOWS_NATIVE_SOURCE / "AgentFlow.NativeNodeApi" / "agentflow_broadcast_helpers.h"
)
NATIVE_NODE_CODEGEN_PROJECT = ROOT / "Tools" / "NativeNodeCodeGen" / "NativeNodeCodeGen.csproj"
DESKTOP_PROJECT = ROOT / "AgentFlow.Desktop" / "AgentFlow.Desktop.csproj"
DESKTOP_RID = "win-x64"
DEMO_PROJECTS = ("Demo.Cli", "Demo.Desktop")

# Sources copied into the package so the Demo host can compile the example plugins.
PLUGINS_SOURCE = ROOT / "Plugins"
RTS_SHARED_SOURCE = ROOT / "RTS.Shared"
SCRIPTS_SOURCE = ROOT / "Scripts"
SDK_SOURCE = ROOT / "SDK"
# Worker-side SDK sources the External C/Cpp/Python nodes compile against.
EXTERNAL_SDK_DIRS = ("C", "Cpp", "Python")
BUILD_PROPS_SOURCE = ROOT / "Directory.Build.props"
BUILD_TARGETS_SOURCE = ROOT / "Directory.Build.targets"
CMAKE_ZIP = ROOT / "cmake-4.5.0-windows-x86_64.zip"
CMAKE_DIR_NAME = "cmake-4.5.0-windows-x86_64"

# Build/product folders stripped when sources are copied into the SDK package.
SOURCE_IGNORE_DIRS = {
    "bin", "obj", "dist", "publish", "win-x64", "win-arm64", "Generated",
    "__pycache__", "_internal", "venv", "build", "CMakeFiles", "cmake-build",
    "pyinstaller-work", "spec", "External-Build", "artifacts-quick", ".vs",
}
SOURCE_IGNORE_FILES = ("*.user", "*.suo", "*.userosscache")

# Repository source projects that plugin copies reference as SharedDlls DLLs.
# RTS.Shared ships as source (its project is kept as a ProjectReference), and the
# NativeNodeCodeGen tool is referenced from the packaged SDK output.
SHARED_REFERENCE_MAP = {
    "AgentFlow.Contracts": "AgentFlow.Contracts.dll",
    "AgentFlow.Core": "AgentFlow.Core.dll",
    "BroadcastKit": "BroadcastKit.dll",
    "BroadcastKit.Contracts": "BroadcastKit.Contracts.dll",
    "Hosting.Logging": "Hosting.Logging.dll",
}
CODEGEN_PROJECT_NAME = "NativeNodeCodeGen"
RTS_PROJECT_NAME = "RTS.Shared"

# NuGet packages the plugin sources consume but previously inherited transitively from
# the referenced base projects. DLL references do not carry transitive package assets, so
# packaged plugin copies must declare these directly.
PLUGIN_PACKAGE_REFERENCES = (
    ("Microsoft.Extensions.Logging.Abstractions", "10.0.12"),
)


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


def msbuild_property(project: Path, property_name: str) -> str:
    completed = subprocess.run(
        ["dotnet", "msbuild", str(project), "-nologo", f"-getProperty:{property_name}"],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or "").strip() or (completed.stdout or "").strip() or
                           f"Failed to read {property_name} from {project}.")
    value = (completed.stdout or "").strip()
    if not value:
        raise RuntimeError(f"{property_name} is empty for {project}.")
    return value


def build_shared(configuration: str) -> None:
    destination = STAGING / "SharedDlls" / "x64" / configuration
    destination.mkdir(parents=True, exist_ok=True)
    log("")
    log(f"Building and packaging {configuration} Shared assemblies...")
    for project_name in SHARED_PROJECTS:
        project = ROOT / project_name / f"{project_name}.csproj"
        if not project.is_file():
            raise FileNotFoundError(f"Shared project not found: {project}")
        output = BUILD_ROOT / "Shared" / configuration / project_name
        if output.exists():
            shutil.rmtree(output)
        run([
            "dotnet", "build", project, "-c", configuration, "-p:Platform=x64",
            "-p:CopyLocalLockFileAssemblies=true", "-o", output, "-v:minimal",
        ])
        for file in output.glob("*.dll"):
            shutil.copy2(file, destination / file.name)
        if configuration == "Debug":
            for file in output.glob("*.pdb"):
                shutil.copy2(file, destination / file.name)
    for name in REQUIRED_SHARED_ASSEMBLIES:
        if not (destination / name).is_file():
            raise FileNotFoundError(f"Required Shared assembly is missing: {destination / name}")


def publish_desktop(configuration: str) -> None:
    """Publish a clean Desktop host for the given configuration.

    The host follows the existing publish profile: self-contained, single file,
    win-x64. Plugin nodes are supplied by the consuming project, so every ``Plugins``
    folder produced along with the host is stripped before it is copied into the
    staging package. ``AgentFlowPackagePublish=true`` keeps plugin projects out of the
    host reference graph and skips the plugin distribution targets, so the clean host
    never compiles repository plugins. The native-node and external-node toolchain
    targets are also disabled here: they only affect the (removed) plugin payload.
    """
    if platform.system() != "Windows":
        log("")
        log(f"Skipping Desktop host publish for {configuration}: build host is not Windows.")
        return
    if not DESKTOP_PROJECT.is_file():
        raise FileNotFoundError(f"Desktop host project was not found: {DESKTOP_PROJECT}")

    publish_output = BUILD_ROOT / "App" / configuration / DESKTOP_RID
    if publish_output.exists():
        shutil.rmtree(publish_output)

    run([
        "dotnet", "publish", DESKTOP_PROJECT, "-c", configuration,
        "-p:Platform=x64", f"-p:RuntimeIdentifier={DESKTOP_RID}",
        "-p:SelfContained=true", "-p:PublishSingleFile=true",
        "-p:PublishTrimmed=false", "-p:PublishReadyToRun=false",
        "-p:AgentFlowPackagePublish=true",
        "-p:AgentFlowBuildWindowsNativeNodes=false",
        "-p:AgentFlowExternalNodeEnabled=false",
        "-o", publish_output, "-v:minimal",
    ])

    # Remove the plugin payload: node assemblies are supplied by the consuming project.
    plugins_output = publish_output / "Plugins"
    if plugins_output.exists():
        shutil.rmtree(plugins_output)

    # Strip project-specific and toolchain residuals that do not belong to the clean host.
    for residual in publish_output.glob("RTS.Shared.*"):
        residual.unlink()
    codegen_config = publish_output / "NativeNodeCodeGen.runtimeconfig.json"
    if codegen_config.is_file():
        codegen_config.unlink()

    app_destination = STAGING / "App" / DESKTOP_RID / configuration
    if app_destination.exists():
        shutil.rmtree(app_destination)
    shutil.copytree(publish_output, app_destination)
    log(f"  published clean Desktop host ({configuration}, {DESKTOP_RID}, "
        "self-contained, single file): "
        f"{app_destination}")


def package_windows_native_sdk(configuration: str) -> None:
    if platform.system() != "Windows":
        return
    if not WINDOWS_NATIVE_API_HEADER.is_file():
        raise FileNotFoundError(f"Windows native API header was not found: {WINDOWS_NATIVE_API_HEADER}")
    if not WINDOWS_NATIVE_BROADCAST_HEADER.is_file():
        raise FileNotFoundError(
            f"Windows native broadcast helper header was not found: {WINDOWS_NATIVE_BROADCAST_HEADER}"
        )

    header_destination = STAGING / "SDK" / "Windows" / "NativeNodeApi"
    header_destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(WINDOWS_NATIVE_API_HEADER, header_destination / WINDOWS_NATIVE_API_HEADER.name)
    shutil.copy2(
        WINDOWS_NATIVE_BROADCAST_HEADER,
        header_destination / WINDOWS_NATIVE_BROADCAST_HEADER.name,
    )

    codegen_output = BUILD_ROOT / "NativeNodeCodeGen" / configuration
    if codegen_output.exists():
        shutil.rmtree(codegen_output)
    run([
        "dotnet", "publish", NATIVE_NODE_CODEGEN_PROJECT, "-c", configuration,
        "-p:Platform=x64", "-p:CopyLocalLockFileAssemblies=true", "-o", codegen_output,
        "-v:minimal",
    ])
    codegen_destination = STAGING / "SDK" / "Windows" / "NativeNodeCodeGen" / configuration
    if codegen_destination.exists():
        shutil.rmtree(codegen_destination)
    shutil.copytree(codegen_output, codegen_destination)
    log(f"  copied Windows native SDK support files for {configuration}.")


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


def write_binary_versions_fallback(root: Path, output: Path) -> None:
    entries = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix().lower()):
        if not path.is_file() or path.suffix.lower() not in {".dll", ".exe"}:
            continue
        entries.append({
            "relativePath": path.relative_to(root).as_posix(),
            "fileName": path.name,
            "assemblyVersion": None,
            "fileVersion": None,
            "productVersion": None,
            "length": path.stat().st_size,
            "sha256": sha256_file(path),
        })
    document = {
        "schemaVersion": 1,
        "generatedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": ".",
        "fileCount": len(entries),
        "files": entries,
    }
    output.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"Binary version report written by portable fallback: {output} ({len(entries)} files)")


def _safe_rmtree(target: Path) -> None:
    """Remove a staging tree, tolerating VS-locked caches and in-use files.

    Visual Studio keeps its ``.vs`` index cache open while a Demo solution is
    loaded, either at the staging root or nested under a Demo host folder. Those
    caches are never packaged, so a lock on them must not abort the run. Any other
    file held open by a running process is likewise preserved with a warning; all
    removable children are removed so stale build outputs cannot leak into the
    new staging directory.
    """
    if not target.exists():
        return

    def _onexc(func, path, exc_info):
        err = exc_info[1]
        if ".vs" in Path(path).parts:
            return  # VS solution cache: leave it untouched
        winerror = getattr(err, "winerror", None)
        if isinstance(err, PermissionError) and winerror == 32:
            log(f"  WARNING: file in use, preserved: {path}")
            return
        raise err

    shutil.rmtree(target, onexc=_onexc)


def _source_ignore(_directory: str, names: list[str]) -> set[str]:
    ignored_dirs = {name for name in names if name in SOURCE_IGNORE_DIRS}
    ignored_files = {
        name for name in names
        if any(fnmatch.fnmatch(name, pattern) for pattern in SOURCE_IGNORE_FILES)
    }
    return ignored_dirs | ignored_files


def _copytree_clean(source: Path, destination: Path) -> None:
    if destination.exists():
        _safe_rmtree(destination)
    shutil.copytree(source, destination, ignore=_source_ignore)


def copy_platform_build_files() -> None:
    """Copy Directory.Build.props/targets to the package root and inject SDK paths.

    MSBuild auto-imports these files for every project below the package root, so the
    Demo host and plugin projects inherit the plugin pipeline and resolved SDK paths.
    """
    log("")
    log("Copying platform build props/targets...")
    shutil.copy2(BUILD_TARGETS_SOURCE, STAGING / "Directory.Build.targets")

    props_text = BUILD_PROPS_SOURCE.read_text(encoding="utf-8")
    sdk_paths = (
        "  <PropertyGroup>\n"
        "    <!-- Resolved by layout: SharedDlls and the CodeGen tool sit beside this file. -->\n"
        "    <AgentFlowSdkRoot Condition=\"'$(AgentFlowSdkRoot)' == ''\">"
        "$(MSBuildThisFileDirectory)SharedDlls\\x64\\$(Configuration)</AgentFlowSdkRoot>\n"
        "    <AgentFlowCodeGenRoot Condition=\"'$(AgentFlowCodeGenRoot)' == ''\">"
        "$(MSBuildThisFileDirectory)SDK\\Windows\\NativeNodeCodeGen\\$(Configuration)</AgentFlowCodeGenRoot>\n"
        "    <!-- Windows native nodes are built by the vcxproj projects in the Desktop/CLI\n"
        "         solutions (VS/MSBuild), not by the CMake/powershell fallback script.\n"
        "         Set to true to restore that fallback. -->\n"
        "    <AgentFlowBuildWindowsNativeNodes Condition=\"'$(AgentFlowBuildWindowsNativeNodes)' == ''\">false</AgentFlowBuildWindowsNativeNodes>\n"
        "    <!-- Packaged Demo builds default to x64 to match the x64 SharedDlls base\n"
        "         assemblies and the solution platforms; AnyCPU would raise MSB3270\n"
        "         architecture mismatch warnings. Platforms declares the supported\n"
        "         platforms so VS maps the x64 solution configuration to every C# project. -->\n"
        "    <Platforms>AnyCPU;x64</Platforms>\n"
        "    <Platform Condition=\"'$(Platform)' == ''\">x64</Platform>\n"
        "  </PropertyGroup>\n"
    )
    if "AgentFlowSdkRoot" not in props_text:
        props_text = props_text.replace("</Project>", sdk_paths + "</Project>")
    (STAGING / "Directory.Build.props").write_text(props_text, encoding="utf-8")
    log("  copied Directory.Build.props and Directory.Build.targets")


def copy_rts_shared() -> None:
    """Copy the RTS.Shared source project; plugins keep their ProjectReference to it."""
    if not RTS_SHARED_SOURCE.is_dir():
        raise FileNotFoundError(f"RTS.Shared source was not found: {RTS_SHARED_SOURCE}")
    log("")
    log("Copying RTS.Shared source project...")
    _copytree_clean(RTS_SHARED_SOURCE, STAGING / RTS_SHARED_SOURCE.name)
    log(f"  copied: {STAGING / RTS_SHARED_SOURCE.name}")


def copy_scripts() -> None:
    """Copy the native/external node build scripts required by the plugin pipeline."""
    log("")
    log("Copying build scripts...")
    destination = STAGING / "Scripts"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    for script_name in ("build_windows_native.ps1", "build_external_nodes.py"):
        source = SCRIPTS_SOURCE / script_name
        if not source.is_file():
            raise FileNotFoundError(f"Build script was not found: {source}")
        shutil.copy2(source, destination / script_name)
    log(f"  copied scripts to {destination}")


def copy_node_package_script() -> None:
    """Copy the node packaging script to the SDK root so it can run after extraction.

    The script resolves its own root from ``__file__``, so it works both in the
    repository layout and next to the packaged ``SharedDlls``/``SDK``/``Plugins``
    folders inside the extracted SDK.
    """
    log("")
    log("Copying node packaging script to SDK root...")
    if not NODE_PACKAGE_SCRIPT.is_file():
        raise FileNotFoundError(f"Node packaging script was not found: {NODE_PACKAGE_SCRIPT}")
    shutil.copy2(NODE_PACKAGE_SCRIPT, STAGING / NODE_PACKAGE_SCRIPT.name)
    log(f"  copied: {STAGING / NODE_PACKAGE_SCRIPT.name}")


def build_node_assemblies() -> None:
    """Build every node category (managed, native C++, external) into PluginsDlls.

    Runs after the Shared base assemblies are staged so plugin projects resolve
    their ProjectReferences. The node script writes its outputs under
    ``PluginsDlls/x64/<Configuration>/Plugins`` (with the build report in
    ``<Configuration>/``) inside this SDK staging tree. A manual
    re-run of the copied script regenerates the node assemblies on demand.
    """
    if not NODE_PACKAGE_SCRIPT.is_file():
        raise FileNotFoundError(f"Node packaging script was not found: {NODE_PACKAGE_SCRIPT}")
    log("")
    log("Building node assemblies (managed, native C++, external)...")
    run([sys.executable, NODE_PACKAGE_SCRIPT, "--config", "both"], cwd=ROOT)


def copy_external_sdk_sources() -> None:
    """Copy the C/C++/Python worker SDK sources the External nodes compile against."""
    log("")
    log("Copying External worker SDK sources...")
    for directory in EXTERNAL_SDK_DIRS:
        source = SDK_SOURCE / directory
        if not source.is_dir():
            raise FileNotFoundError(f"External SDK directory was not found: {source}")
        destination = STAGING / "SDK" / directory
        _copytree_clean(source, destination)
        log(f"  copied SDK/{directory}")


def extract_portable_cmake() -> None:
    """Extract the bundled portable CMake so the native/external builds can find it.

    The scripts look for ``cmake-*/bin/cmake.exe`` at the package root before falling
    back to PATH, so the archive is extracted preserving its top-level folder name.
    """
    log("")
    log("Extracting portable CMake...")
    if not CMAKE_ZIP.is_file():
        raise FileNotFoundError(f"Portable CMake archive was not found: {CMAKE_ZIP}")
    destination = STAGING / CMAKE_DIR_NAME
    if destination.exists():
        shutil.rmtree(destination)
    with zipfile.ZipFile(CMAKE_ZIP, "r") as archive:
        archive.extractall(STAGING)
    cmake_exe = destination / "bin" / "cmake.exe"
    if not cmake_exe.is_file():
        raise FileNotFoundError(f"Portable CMake extracted without bin/cmake.exe: {cmake_exe}")
    log(f"  extracted portable CMake to {destination}")


def _rewrite_plugin_csproj(project: Path) -> None:
    """Rewrite source ProjectReferences in a packaged plugin copy to SharedDlls references."""
    text = project.read_text(encoding="utf-8")

    def replace_reference(match: re.Match[str]) -> str:
        include = match.group(1)
        stem = Path(include).stem
        if stem in SHARED_REFERENCE_MAP:
            dll = SHARED_REFERENCE_MAP[stem]
            return (
                f'<Reference Include="{stem}">\n'
                f'      <HintPath>$(AgentFlowSdkRoot)\\{dll}</HintPath>\n'
                f'    </Reference>'
            )
        if stem == CODEGEN_PROJECT_NAME:
            return (
                f'<Reference Include="{CODEGEN_PROJECT_NAME}">\n'
                f'      <HintPath>$(AgentFlowCodeGenRoot)\\NativeNodeCodeGen.dll</HintPath>\n'
                f'    </Reference>'
            )
        # RTS.Shared and anything unknown keeps its original ProjectReference.
        return match.group(0)

    text = re.sub(
        r'<ProjectReference\s+Include="([^"]+)"[^>]*?/>',
        replace_reference,
        text,
        flags=re.DOTALL,
    )

    # Point the NativeHost proxy generator at the packaged CodeGen tool output.
    def replace_codegen(match: re.Match[str]) -> str:
        return match.group(1) + "$(AgentFlowCodeGenRoot)\\NativeNodeCodeGen.dll" + match.group(2)

    text = re.sub(
        r'(<NativeNodeCodeGenAssembly\s+Condition="[^"]*">).*?(</NativeNodeCodeGenAssembly>)',
        replace_codegen,
        text,
        flags=re.DOTALL,
    )

    # Re-add packages the plugin sources consume but lost when base projects became DLL refs.
    missing = [
        f'<PackageReference Include="{package}" Version="{version}" />'
        for package, version in PLUGIN_PACKAGE_REFERENCES
        if f'Include="{package}"' not in text
    ]
    if missing:
        item_group = "  <ItemGroup>\n" + "".join(f"    {entry}\n" for entry in missing) + "  </ItemGroup>\n"
        text = text.replace("</Project>", item_group + "</Project>")

    project.write_text(text, encoding="utf-8")


def copy_plugins_sources() -> None:
    """Copy plugin sources into the package and rewrite their base assembly references."""
    log("")
    log("Copying plugin sources...")
    plugin_root = STAGING / "Plugins"
    _copytree_clean(PLUGINS_SOURCE, plugin_root)
    csproj_files = sorted(plugin_root.rglob("*.csproj"))
    for csproj in csproj_files:
        _rewrite_plugin_csproj(csproj)
    log(f"  copied {len(csproj_files)} plugin project(s) to {plugin_root}")


def _read_vcxproj_guid(project: Path) -> str:
    """Return the fixed ProjectGuid embedded in a vcxproj (VS requires the sln GUID to match)."""
    text = project.read_text(encoding="utf-8")
    match = re.search(r"<ProjectGuid>\s*({[0-9A-Fa-f\-]+})\s*</ProjectGuid>", text)
    if match:
        return match.group(1).upper()
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, project.relative_to(STAGING).as_posix())).upper() + "}"


def _write_demo_sln(host_project: Path, sln_name: str) -> None:
    """Write one standalone solution rooted at the given host project.

    The solution includes the host, the RTS.Shared source project, every managed
    plugin and the native vcxproj under Plugins. C# plugins sit under the Plugins
    folder; the Windows bridge host sits under Plugins/Windows, and the C++
    native projects under Plugins/Windows/Src, matching the repository layout.
    """
    csharp_type_guid = "{9A19103F-16F7-4668-BE54-9A1E7A4F7556}"
    vcx_type_guid = "{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}"
    folder_type_guid = "{2150E333-8FDC-42A3-9474-1A3956D46DE8}"
    plugins_folder_guid = "{4A77872D-FF2F-4D54-8D09-5C057487114B}"

    def guid_for(relative: str) -> str:
        return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, relative)).upper() + "}"

    # folder_key -> (display name, guid, parent folder_key)
    folders: dict[str, tuple[str, str, str | None]] = {
        "Plugins": ("Plugins", plugins_folder_guid, None),
        "Plugins/Windows": ("Windows", guid_for("Plugins/Windows"), "Plugins"),
        "Plugins/Windows/Src": ("Src", guid_for("Plugins/Windows/Src"), "Plugins/Windows"),
    }

    projects: list[dict[str, object]] = []

    def add_project(path: Path, type_guid: str, folder_key: str | None, guid: str | None = None) -> None:
        relative = path.relative_to(STAGING).as_posix().replace("/", "\\")
        projects.append(
            {
                "rel": relative,
                "name": path.stem,
                "type": type_guid,
                "guid": guid or guid_for(relative),
                "folder": folder_key,
            }
        )

    add_project(host_project, csharp_type_guid, None)

    rts_project = STAGING / RTS_SHARED_SOURCE.name / f"{RTS_SHARED_SOURCE.name}.csproj"
    if rts_project.is_file():
        add_project(rts_project, csharp_type_guid, None)

    plugin_root = STAGING / "Plugins"

    def folder_for_plugin(path: Path) -> str:
        relative_dir = path.parent.relative_to(plugin_root).as_posix()
        if relative_dir.startswith("Windows/Src/"):
            return "Plugins/Windows/Src"
        if relative_dir.startswith("Windows/"):
            return "Plugins/Windows"
        return "Plugins"

    for csproj in sorted(plugin_root.rglob("*.csproj")):
        add_project(csproj, csharp_type_guid, folder_for_plugin(csproj))
    for vcxproj in sorted(plugin_root.rglob("*.vcxproj")):
        add_project(
            vcxproj,
            vcx_type_guid,
            folder_for_plugin(vcxproj),
            _read_vcxproj_guid(vcxproj),
        )

    folder_entries: list[str] = []
    for key, (display, folder_guid, _parent) in folders.items():
        folder_entries.append(
            f'Project("{folder_type_guid}") = "{display}", "{key.split("/")[-1]}", "{folder_guid}"\n'
            "EndProject"
        )

    project_entries: list[str] = []
    nested: list[str] = []
    configs: list[str] = []
    for project in projects:
        guid = str(project["guid"])
        project_entries.append(
            f'Project("{str(project["type"])}") = "{project["name"]}", "{project["rel"]}", "{guid}"\n'
            "EndProject"
        )
        folder_key = project["folder"]
        if folder_key is not None:
            nested.append(f"\t\t{guid} = {folders[str(folder_key)][1]}")
        for configuration in ("Debug", "Release"):
            configs.append(f"\t\t{guid}.{configuration}|x64.ActiveCfg = {configuration}|x64")
            configs.append(f"\t\t{guid}.{configuration}|x64.Build.0 = {configuration}|x64")

    for key, (_display, folder_guid, parent) in folders.items():
        if parent is not None:
            nested.append(f"\t\t{folder_guid} = {folders[parent][1]}")

    solution = "\r\n".join([
        "Microsoft Visual Studio Solution File, Format Version 12.00",
        "# Visual Studio Version 17",
        "VisualStudioVersion = 17.12.35707.178",
        "MinimumVisualStudioVersion = 10.0.40219.1",
        "",
        *folder_entries,
        *project_entries,
        "Global",
        "\tGlobalSection(SolutionConfigurationPlatforms) = preSolution",
        "\t\tDebug|x64 = Debug|x64",
        "\t\tRelease|x64 = Release|x64",
        "\tEndGlobalSection",
        "\tGlobalSection(ProjectConfigurationPlatforms) = postSolution",
        *configs,
        "\tEndGlobalSection",
        "\tGlobalSection(SolutionProperties) = preSolution",
        "\t\tHideSolutionNode = FALSE",
        "\tEndGlobalSection",
        "\tGlobalSection(NestedProjects) = preSolution",
        *nested,
        "\tEndGlobalSection",
        "EndGlobal",
        "",
    ])
    (STAGING / sln_name).write_text(solution, encoding="utf-8")
    log(f"  generated {sln_name} with {len(projects)} project(s)")


def generate_demo_sln() -> None:
    """Generate standalone Desktop and CLI solutions for the packaged Demo."""
    log("")
    log("Generating Demo solutions...")
    desktop_project = STAGING / "Demo.Desktop" / "Demo.Desktop.csproj"
    cli_project = STAGING / "Demo.Cli" / "Demo.Cli.csproj"
    if desktop_project.is_file():
        _write_demo_sln(desktop_project, "Demo.Desktop.sln")
    if cli_project.is_file():
        _write_demo_sln(cli_project, "Demo.Cli.sln")


def copy_demo_projects() -> None:
    source_root = ROOT / "Samples"
    for project_name in DEMO_PROJECTS:
        source = source_root / project_name
        destination = STAGING / project_name
        if not source.is_dir():
            raise FileNotFoundError(f"Demo project was not found: {source}")
        if destination.exists():
            _safe_rmtree(destination)
        shutil.copytree(
            source,
            destination,
            ignore=shutil.ignore_patterns("bin", "obj", "__pycache__", ".vs"),
        )
        log(f"  copied demo project: {destination}")


def verify_binary_versions() -> None:
    log("")
    log("Validating binary version metadata...")
    powershell = find_powershell()
    if powershell:
        run([
            powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            ROOT / "Scripts" / "Verify-BinaryVersions.ps1", "-Root", STAGING,
            "-Output", STAGING / "BinaryVersions.json",
        ])
        return
    write_binary_versions_fallback(STAGING, STAGING / "BinaryVersions.json")


def write_readme(target_framework: str, plugin_framework: str) -> None:
    text = f"""AgentFlow Binary SDK

This archive ships the platform base assemblies, the clean Desktop host,
native-node SDK support, the Demo.Desktop and Demo.Cli example hosts, and the
example plugin sources (C#, Windows C++, External C/Cpp/Python) together with
the RTS.Shared source project and the build scripts. Open Demo.Desktop.sln or
Demo.Cli.sln to build the matching host and all example plugins.

Layout:
  SharedDlls/x64/Debug                   Debug platform base assemblies and PDB files
  SharedDlls/x64/Release                 Release platform base assemblies and dependencies
  App/win-x64/Debug                      Clean Debug Desktop host (self-contained, single file)
  App/win-x64/Release                    Clean Release Desktop host (self-contained, single file)
  SDK/Windows/NativeNodeApi/             Stable C ABI and broadcast helper headers for Windows native nodes
  SDK/Windows/NativeNodeCodeGen/<Configuration>
                                          Proxy generator for Windows native node manifests
  SDK/C/                                 C worker runtime sources for External C nodes
  SDK/Cpp/Include/                       C++ node headers for External Cpp nodes
  SDK/Python/AgentFlowWorker/            Python worker package for External Python nodes
  Demo.Desktop/                          Avalonia example workflow runner source project
  Demo.Cli/                              Minimal command-line workflow runner source project
  Plugins/                               Example plugin sources (C#, Windows native, External)
  RTS.Shared/                            Shared constants source project referenced by plugins
  Scripts/                               Native/external node build scripts
  cmake-4.5.0-windows-x86_64/           Bundled portable CMake used by the native/external builds
  Demo.Desktop.sln                       Standalone solution for the Desktop host and example plugins
  Demo.Cli.sln                           Standalone solution for the CLI host and example plugins

External projects should reference DLLs from the matching configuration:
  Debug projects   -> SharedDlls/x64/Debug
  Release projects -> SharedDlls/x64/Release

Keep SharedDlls from the same SDK archive. Do not mix Debug and Release.

Building:
  In Visual Studio, open Demo.Desktop.sln (or Demo.Cli.sln) and build; NuGet
  restore runs automatically.
  From the command line, restore before building. A bare Build fails with
  NETSDK1004 until the assets file (project.assets.json) exists:
    MSBuild Demo.Desktop.sln /t:Restore /p:Configuration=Debug /p:Platform=x64
    MSBuild Demo.Desktop.sln /t:Build  /p:Configuration=Debug /p:Platform=x64
  Replace Demo.Desktop.sln with Demo.Cli.sln to build the CLI host.
  Use Release in place of Debug to build the Release configuration.

Building the Windows native and External nodes requires the MSVC C++ workload, the
bundled portable CMake, and Python (for the External Python node); a missing toolchain
fails the build with an installation message.
BinaryVersions.json contains the file and assembly versions of every AgentFlow-owned binary.
Windows native SDK content is included when the package is built on Windows.
Application/shared target framework: {target_framework}.
Plugin target framework: {plugin_framework}.
"""
    (STAGING / "README.txt").write_text(text, encoding="utf-8")


def create_zip() -> None:
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(STAGING.rglob("*")):
            if path.is_file() and ".vs" not in path.relative_to(STAGING).parts:
                archive.write(path, (Path(STAGING.name) / path.relative_to(STAGING)).as_posix())


def cleanup_intermediate_after_package(*, keep_logs: bool = False) -> None:
    """Remove pure build intermediates after the SDK zip has been finalized.

    The staging directory and the zip are already produced, so removing these
    intermediates cannot affect the package. BUILD_ROOT holds the C# build and
    publish outputs, WINDOWS_NATIVE_DIR holds leftover Windows native CMake
    work/state, NODE_BUILD_ROOT holds the node-assembly C# build intermediates,
    and EXTERNAL_DIR/EXTERNAL_BUILD_DIR hold the external worker
    outputs and isolated build caches; none carries incremental reuse value.
    STAGING_INTERMEDIATE covers the staging-layout case where the node script
    wrote intermediates under STAGING/artifacts.

    Scattered *.log and *.exit marker files live only at the ARTIFACTS root as
    manual build/verify redirection leftovers; they are removed by default and
    preserved when ``keep_logs`` is set for traceability.
    """
    log("")
    log("Removing build intermediates after packaging...")
    for target in (
        BUILD_ROOT,
        WINDOWS_NATIVE_DIR,
        EXTERNAL_DIR,
        EXTERNAL_BUILD_DIR,
        NODE_BUILD_ROOT,
        STAGING_NODE_BUILD,
        STAGING_INTERMEDIATE,
    ):
        if not target.exists():
            log(f"  already absent: {target}")
            continue
        try:
            shutil.rmtree(target)
            log(f"  removed: {target}")
        except Exception as error:  # noqa: BLE001 - cleanup must not fail the package
            log(f"  WARNING: could not remove {target}: {error}")

    if keep_logs:
        log("  keep-logs: scattered *.log/*.exit files preserved for traceability.")
    else:
        for marker_pattern in ("*.log", "*.exit"):
            for marker in ARTIFACTS.glob(marker_pattern):
                if not marker.is_file():
                    continue
                try:
                    marker.unlink()
                    log(f"  removed: {marker}")
                except Exception as error:  # noqa: BLE001 - cleanup must not fail the package
                    log(f"  WARNING: could not remove {marker}: {error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep-logs",
        action="store_true",
        help="Keep build/verify *.log and *.exit marker files under artifacts "
        "after packaging instead of cleaning them (for traceability).",
    )
    args = parser.parse_args()

    print("==========================================")
    print("AgentFlow binary SDK packaging")
    print(f"Root:      {ROOT}")
    print(f"Staging:   {STAGING}")
    print(f"Output:    {ZIP_PATH}")
    print("==========================================")

    require_tool("dotnet")
    if not Path(sys.executable).is_file():
        raise RuntimeError("The current Python interpreter path is invalid.")

    target_framework = msbuild_property(
        ROOT / "AgentFlow.Contracts" / "AgentFlow.Contracts.csproj", "AgentFlowTargetFramework")
    plugin_framework = msbuild_property(
        ROOT / "AgentFlow.Contracts" / "AgentFlow.Contracts.csproj", "PluginTargetFramework")

    for path in (STAGING, BUILD_ROOT):
        _safe_rmtree(path)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    STAGING.mkdir(parents=True, exist_ok=True)
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)

    for configuration in ("Debug", "Release"):
        build_shared(configuration)
        publish_desktop(configuration)
        package_windows_native_sdk(configuration)

    copy_platform_build_files()
    copy_external_sdk_sources()
    copy_rts_shared()
    copy_plugins_sources()
    copy_scripts()
    copy_node_package_script()
    extract_portable_cmake()
    copy_demo_projects()
    generate_demo_sln()
    build_node_assemblies()
    verify_binary_versions()
    write_readme(target_framework, plugin_framework)
    create_zip()
    cleanup_intermediate_after_package(keep_logs=args.keep_logs)
    log("")
    log(f"Package created: {ZIP_PATH}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
