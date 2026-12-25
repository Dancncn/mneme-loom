"""Pin the SKY130 HD Liberty tables used for mapping and timing."""

import gzip
import hashlib
import urllib.request
from pathlib import Path

ROOT = Path("build/asic")
REV = "2589cc8875f5377e6ddbb69612abec5781f3997e"
BASE = (f"https://raw.githubusercontent.com/siliconcompiler/lambdapdk/{REV}/"
        "lambdapdk/sky130/libs/sky130hd/nldm")
HASHES = {
    "tt_025C_1v80": "e66aab4e0a3eef8d0b13eb5b75aaadb725ba78b032203342eb1e419a2c111baf",
    "ss_n40C_1v40": "4eca8d14037385220315b6f17511f82560d96716799f4c2fb30316483d19122c",
    "ff_100C_1v95": "3980fbab70dbff25496fc48cf391362ef52c7f2a46c17f0f63a8d42cfed42558",
}


def liberty(corner):
    return ROOT / f"sky130_fd_sc_hd__{corner}.lib"


def prepare():
    ROOT.mkdir(parents=True, exist_ok=True)
    for corner, expected in HASHES.items():
        path = liberty(corner)
        archive = path.with_suffix(".lib.gz")
        if path.exists():
            data = path.read_bytes()
        else:
            if archive.exists():
                compressed = archive.read_bytes()
            else:
                with urllib.request.urlopen(f"{BASE}/{archive.name}", timeout=60) as response:
                    compressed = response.read()
            data = gzip.decompress(compressed)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Wrong SKY130 library checksum for {path}")
        if not path.exists():
            path.write_bytes(data)


if __name__ == "__main__":
    prepare()
