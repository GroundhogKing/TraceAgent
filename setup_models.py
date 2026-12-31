"""Install pinned Xenova/bge-m3 files from a local directory or Hugging Face."""

import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

REVISION = "4de13258303883538bd53b696b452bf8099f0858"
FILES = {
    "tokenizer.json": "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
    "onnx/model_quantized.onnx": "0826f8c1ab9edf1801db86c61919d4d108e8bfc0b809ec823ad366882ff0b77d",
}
ROOT = Path(__file__).resolve().parent / "data/models/bge-m3"


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def install(source=None):
    ROOT.mkdir(parents=True, exist_ok=True)
    for remote, expected in FILES.items():
        dest = ROOT / Path(remote).name
        if dest.is_file() and checksum(dest) == expected:
            continue
        print(f"Installing {dest.name}", flush=True)
        with NamedTemporaryFile(dir=ROOT, delete=False) as out:
            tmp = Path(out.name)
        try:
            with tmp.open("wb") as stream:
                if source:
                    with (source / dest.name).open("rb") as local:
                        while chunk := local.read(1048576):
                            stream.write(chunk)
                else:
                    url = f"https://huggingface.co/Xenova/bge-m3/resolve/{REVISION}/{remote}"
                    with httpx.stream("GET", url, follow_redirects=True, timeout=90) as response:
                        response.raise_for_status()
                        for chunk in response.iter_bytes(1048576):
                            stream.write(chunk)
            if checksum(tmp) != expected:
                raise ValueError(f"Checksum mismatch for {dest.name}")
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Local bge-m3 directory")
    install(parser.parse_args().source)
