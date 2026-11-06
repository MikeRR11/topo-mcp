"""Compila el núcleo Rust `rust/topo_core` y deja la biblioteca en `topo_mcp/_lib/` (no se versiona).

En Windows, sin administrador (no hay MSVC), se usa el destino GNU de conda-forge: un entorno conda con
`rust`, `rust-std-x86_64-pc-windows-gnu` y `gcc_win-64`. Por omisión es el entorno `rust-dev` hermano del Python
que ejecuta este script (…/envs/rust-dev); otro se indica con `--rust-env` o con la variable `TOPO_RUST_ENV`.
Sin crates externos: la compilación va con `--offline`.

uso: python scripts/build_core.py [--rust-env RUTA]
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / "rust" / "topo_core"
LIB_DIR = ROOT / "topo_mcp" / "_lib"
GNU = "x86_64-pc-windows-gnu"


def lib_name() -> str:
    if sys.platform == "win32":
        return "topo_core.dll"
    return "libtopo_core.dylib" if sys.platform == "darwin" else "libtopo_core.so"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rust-env", default=os.environ.get("TOPO_RUST_ENV"),
                    help="entorno conda con rust (por omisión, envs/rust-dev junto al Python actual)")
    a = ap.parse_args()
    env = dict(os.environ)
    target = CRATE / "target"
    env["CARGO_HOME"] = str(target / "cargo_home")
    cmd = ["cargo", "build", "--release", "--offline"]
    if sys.platform == "win32":
        renv = Path(a.rust_env) if a.rust_env else Path(sys.executable).resolve().parents[1] / "rust-dev"
        if not (renv / "Library" / "bin").is_dir():
            print(f"No encuentro el entorno de Rust en {renv}. Indícalo con --rust-env.", file=sys.stderr)
            return 2
        env["PATH"] = os.pathsep.join([str(renv / "Library" / "bin"), str(renv), env.get("PATH", "")])
        env["CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER"] = "x86_64-w64-mingw32-gcc.exe"
        cmd += ["--target", GNU]
        built = target / GNU / "release" / lib_name()
    else:
        built = target / "release" / lib_name()
    cargo = shutil.which("cargo", path=env.get("PATH"))  # en Windows, CreateProcess no busca en el PATH de env
    if cargo is None:
        print("No encuentro cargo en el PATH.", file=sys.stderr)
        return 2
    cmd[0] = cargo
    print(" ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=CRATE, env=env)
    if r.returncode != 0:
        return r.returncode
    LIB_DIR.mkdir(exist_ok=True)
    dst = LIB_DIR / lib_name()
    shutil.copy2(built, dst)
    print(f"{dst} ({dst.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
