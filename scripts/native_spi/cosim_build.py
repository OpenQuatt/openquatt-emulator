"""Install and verify the official esp-emu used for Q Duo co-simulation."""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / ".tmp/native-spi"
VERSION = "1.7.0"
RUNTIME = LAB / "runtime" / "esp-emu.cosim"
ASSETS = {
    ("Darwin", "arm64"): (
        "aarch64-apple-darwin", "355f45c052ff3422b8a2e1a9100c1823027d1b7701415aff0b7c849eb8b55ee7",
        "7c098961d09826f4b9871ab431bb78945471dc44663d388c36f1be3f3b62c9d6",
    ),
    ("Linux", "x86_64"): (
        "x86_64-unknown-linux-gnu", "1f76d0a7857846cbbb5d2f0c2ab56bc1c3109097722e003b859b9c6b544dc95d",
        "a79aefaed92c1944943a534736f97fd2a564ebf495db16fe4dfb9c1b150f4aba",
    ),
    ("Linux", "aarch64"): (
        "aarch64-unknown-linux-gnu", "e03f0197ac27fb785fa96de2e7f82a508d07c50f2af243aedc1c807411b0c03a",
        "8c207faa7e170eb364ff1417b5cf77bbdc9cd850c70077ad7b0875f07be3cffb",
    ),
}
MODEL_SOURCES = (
    "native/odu_bridge.cpp", "native/odu_bridge.h", "native/quatt_hydraulic_model.h",
    "vendor/odu/quatt_odu_simulator_model.h", "vendor/odu/quatt_odu_communication_watchdog.h",
    "vendor/odu/quatt_odu_heating_limits.h", "vendor/odu/quatt_odu_performance.generated.h",
    "vendor/odu/quatt_odu_profiles.generated.h", "vendor/odu/quatt_odu_registers.generated.h",
    "device_model.h", "w5500.h", "ethernet_lan.h", "local_services.h", "native/cosim_devices.cpp",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def platform_asset():
    key = platform.system(), platform.machine()
    if key not in ASSETS:
        raise ValueError("Co-simulatie vereist Linux x64/arm64 of macOS arm64. Gebruik op Windows WSL2.")
    return ASSETS[key]


def install():
    platform_tag, archive_sha, executable_sha = platform_asset()
    if RUNTIME.is_file() and digest(RUNTIME) == executable_sha:
        return RUNTIME
    name = f"esp-emu-{VERSION}-{platform_tag}"
    url = f"https://github.com/espressif/esp-emulator/releases/download/v{VERSION}/{name}.tar.gz"
    with urllib.request.urlopen(url, timeout=30) as response:
        archive = response.read(12 * 1024 * 1024 + 1)
    if hashlib.sha256(archive).hexdigest() != archive_sha:
        raise ValueError("Checksum van het co-simulatiearchief klopt niet")
    RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
        member = bundle.getmember(f"{name}/esp-emu")
        if not member.isfile() or not 0 < member.size <= 64 * 1024 * 1024:
            raise ValueError("Ongeldig esp-emu-bestand in het geverifieerde archief")
        with bundle.extractfile(member) as executable, tempfile.TemporaryDirectory(dir=RUNTIME.parent) as folder:
            stage = Path(folder) / "esp-emu"
            stage.write_bytes(executable.read())
            if digest(stage) != executable_sha:
                raise ValueError("Checksum van het co-simulatieprogramma klopt niet")
            stage.chmod(0o755)
            os.replace(stage, RUNTIME)
    return RUNTIME


def ensure_cosim():
    platform_tag, _, executable_sha = platform_asset()
    try:
        install()
    except (OSError, tarfile.TarError, KeyError) as exc:
        raise ValueError(f"Installatie van esp-emu {VERSION} mislukt: {exc}") from exc
    mac = platform.system() == "Darwin"
    compiler = subprocess.check_output(["xcrun", "--find", "clang++"], text=True).strip() if mac else shutil.which("c++")
    if not compiler:
        raise ValueError("Geen C++-compiler beschikbaar voor het buitenunitmodel")
    flags = ["-dynamiclib"] if mac else ["-shared", "-fPIC"]
    if mac:
        sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
        flags += ["-isysroot", sdk, "-isystem", str(Path(sdk) / "usr/include/c++/v1")]
    base = ROOT / "scripts/native_spi"
    sources = {name: (base / name).read_bytes() for name in MODEL_SOURCES}
    try:
        slirp_version = subprocess.check_output(["pkg-config", "--modversion", "slirp"], text=True).strip()
        slirp_flags = shlex.split(subprocess.check_output(["pkg-config", "--cflags", "--libs", "slirp"], text=True))
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        packages = "pkgconf libslirp" if mac else "pkg-config libslirp-dev libglib2.0-dev"
        raise ValueError(f"Installeer {packages} voor de co-simulatiebackend") from exc
    identity = {"slirp": slirp_version, "slirp_flags": slirp_flags, "backend": "cosim", "platform": platform_tag, "version": VERSION, "original_sha256": executable_sha,
                "compiler": subprocess.check_output([compiler, "--version"], text=True), "compiler_flags": flags,
                "source_sha256": {name: hashlib.sha256(source).hexdigest() for name, source in sources.items()}}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    builds = RUNTIME.parent / "builds"
    builds.mkdir(exist_ok=True)
    folder = builds / f"cosim-{key}"
    filename = "odu.dylib" if mac else "odu.so"
    library = folder / filename
    with (RUNTIME.parent / ".build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not folder.exists():
            with tempfile.TemporaryDirectory(dir=builds) as stage:
                staged = Path(stage)
                for name, source in sources.items():
                    output = staged / name
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(source)
                subprocess.run([compiler, *flags, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                                "native/odu_bridge.cpp", "native/cosim_devices.cpp", *slirp_flags, "-o", filename],
                               cwd=staged, check=True, timeout=90)
                result = {**identity, "artifact_sha256": {filename: digest(staged / filename)}}
                (staged / "build.json").write_text(json.dumps(result))
                os.replace(staged, folder)
        result = json.loads((folder / "build.json").read_text())
        if (any(result.get(name) != value for name, value in identity.items())
                or digest(library) != result.get("artifact_sha256", {}).get(filename)):
            raise ValueError("Co-simulatiecache faalt de checksumcontrole")
    return RUNTIME, library, result


if __name__ == "__main__":
    print(install())
