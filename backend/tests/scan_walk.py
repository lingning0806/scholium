"""Measure peak summed RSS of this test's Chromium processes only."""
from pathlib import Path
import argparse
import json
import subprocess
import time

import psutil


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="run.json from scan_load.py --hold")
    args = parser.parse_args()
    script = Path(__file__).resolve().parents[2]/"frontend/tests/scanLoad.cjs"
    with subprocess.Popen(["node", str(script), str(args.run.resolve()), "1", "walk"]) as child:
        owner = psutil.Process(child.pid)
        start = time.monotonic()
        peak = 0
        while child.poll() is None:
            rss = 0
            try:
                for proc in owner.children(recursive=True):
                    try:
                        if any(s in proc.name().lower() for s in ("chrome","chromium","msedge")):
                            rss += proc.memory_info().rss
                    except psutil.Error:
                        continue
            except psutil.Error:
                pass
            peak = max(peak, rss)
            print(json.dumps({"elapsed":round(time.monotonic()-start,2),"rssMiB":round(rss/1048576)}),flush=True)
            time.sleep(.7)
        if child.returncode:
            raise SystemExit(child.returncode)
        if peak == 0:
            raise RuntimeError("No browser processes available for memory sampling")
        print(json.dumps({"peakSummedRssMiB":round(peak/1048576)}))


if __name__ == "__main__":
    main()
