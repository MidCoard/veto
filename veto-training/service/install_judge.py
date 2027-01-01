"""Install the pinned CPython WASI guest and host bindings outside the repository sources."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import platform
import py_compile
import sys
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2] / "work/training-judge"
GUEST = ("https://github.com/brettcannon/cpython-wasi-build/releases/download/v3.13.17/python-3.13.17-wasi_sdk-24.zip",
         "ceec2512d4bf2d2377a4791603e9879329c9b6aa0e7514a19ef827cdefe3b274")
WHEELS = {
    "Windows": ("8c/77/4ab35eab43a4c333c19b41c6150335444b95cb45069959e3ea73b3b6ad7b", "win_amd64",
                "ee0f1c5da515e1b8caaeb755102421a610704777830771d06290fb1e37a9cc49"),
    "Linux": ("37/86/b15ec450e98047a9a468f6c883ebe3fba259ea6ddd2503f20aa450c3e957", "manylinux1_x86_64",
              "cb4a48bae3de3c0ca99a67e05debbe4bfe48bea7f25ac71ee42fb3fd681ef93c"),
}


def install(url, digest):
    with urlopen(url, timeout=45) as response:
        data = response.read(18_000_001)
    if len(data) > 18_000_000 or sha256(data).hexdigest() != digest:
        raise ValueError("Unverified Python judge dependency")
    with ZipFile(BytesIO(data)) as archive:
        total = sum(item.file_size for item in archive.infolist())
        if total > 110_000_000:
            raise ValueError("Oversize Python judge dependency")
        for item in archive.infolist():
            path = ROOT / item.filename
            if path.resolve() != path or not path.is_relative_to(ROOT):
                raise ValueError("Invalid runtime destination")
            if item.is_dir():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            body = archive.read(item)
            if not path.exists():
                with path.open("xb") as stream:
                    stream.write(body)
            elif path.read_bytes() != body:
                raise ValueError("Unexpected existing runtime file")
            if (sys.version_info[:2] == (3, 13) and path.suffix == ".py"
                    and path.is_relative_to(ROOT / "lib/python3.13")):
                py_compile.compile(str(path), cfile=str(path.parent / "__pycache__" / (path.stem + ".cpython-313.pyc")),
                                   dfile="/python/" + path.relative_to(ROOT).as_posix(),
                                   invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        print(digest, total, "bytes", flush=True)


if __name__ == "__main__":
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit("This installer requires x86-64")
    prefix, target, digest = WHEELS[platform.system()]
    install(*GUEST)
    install(f"https://files.pythonhosted.org/packages/{prefix}/wasmtime-51.0.0-py3-none-{target}.whl", digest)
