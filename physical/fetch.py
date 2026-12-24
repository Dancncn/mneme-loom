"""Fetch only the pinned ORFS SKY130 HD files needed by this flow."""

import hashlib
import urllib.request
from pathlib import Path

REVISION = "df44b09f7fa26c05714b9670d860253315c9145d"
BASE = ("https://raw.githubusercontent.com/The-OpenROAD-Project/"
        f"OpenROAD-flow-scripts/{REVISION}/flow")


if __name__ == "__main__":
    for line in Path("physical/platform.sha256").read_text().splitlines():
        sha, name = line.split()
        path = Path("build/physical/platform") / name
        if path.exists():
            data = path.read_bytes()
        else:
            # GitHub raw returns the link target as text for symlinks.
            source = {"rcx_patterns.rules": "platforms/sky130hs/rcx_patterns.rules",
                      "klayout_drc.py": "util/klayout_drc.py"}.get(name, f"platforms/sky130hd/{name}")
            with urllib.request.urlopen(f"{BASE}/{source}", timeout=90) as stream:
                data = stream.read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"SKY130 HD checksum mismatch for {path}")
        if not path.exists():
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
