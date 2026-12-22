"""Runs every test file at the same time: python3 -m tests"""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def run(name):
    return subprocess.run([sys.executable, "-m", "unittest", f"tests.{name}"], capture_output=True, text=True, errors="replace")


if __name__ == "__main__":
    names = sorted(path.stem for path in Path(__file__).parent.glob("test_*.py"))
    with ThreadPoolExecutor(4) as pool:
        results = list(zip(names, pool.map(run, names)))
    for name, result in results:
        print(f"== {name}: {result.stderr.strip().splitlines()[-1]}" if result.returncode == 0 else f"== {name}\n{result.stderr}")
    sys.exit(any(result.returncode for _, result in results))
