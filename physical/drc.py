"""Run ORFS's independent SKY130 HD back-end checks with KLayout."""

from pathlib import Path
import sys

root = Path("build/physical")
sys.path[:0] = [str(root / "klayout-pkg"), str(root / "platform")]
import klayout_drc
import klayout.rdb


if __name__ == "__main__":
    report = root / "layout.lyrdb"
    klayout_drc.main(["--deck", str(root / "platform/drc/sky130hd_drc.py"),
                      "--in-gds", str(root / "loom_soc.gds"),
                      "--report-file", str(report)])
    database = klayout.rdb.ReportDatabase("DRC")
    database.load(str(report))
    if database.num_items():
        raise SystemExit(f"Review {database.num_items()} markers in {report}")
