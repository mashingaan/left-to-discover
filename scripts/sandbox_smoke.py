"""Check the release image's isolation on a clean Linux Docker runner."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from ltd.sandbox import MAX_OUTPUT, run

CHECK_ISOLATION = """
import os
from pathlib import Path

import astropy

assert os.getuid() == 10001
assert os.statvfs("/").f_flag & os.ST_RDONLY
assert os.statvfs("/input").f_flag & os.ST_RDONLY
assert sorted(item.name for item in Path("/input").iterdir()) == ["analysis.py", "fixture.fits"]
assert Path("/input/fixture.fits").read_bytes() == b"SIMPLE  = disposable fixture"
assert {item.name for item in Path("/sys/class/net").iterdir()} == {"lo"}
assert "LTD_DATABASE" not in os.environ and "LTD_SANDBOX_CANARY" not in os.environ
assert not Path("/var/run/docker.sock").exists() and not Path("/state/network.sqlite").exists()
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
assert int(status["CapEff"], 16) == 0 and int(status["NoNewPrivs"]) == 1
print("Offline read-only inputs verified")
"""


def main():
    os.environ["LTD_SANDBOX_CANARY"] = "test-only"
    with TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "code.py"
        fits = root / "fixture.fits"
        output = root / "diagnostic.txt"
        fits.write_bytes(b"SIMPLE  = disposable fixture")
        source.write_text(CHECK_ISOLATION, encoding="utf-8")
        run(source, [fits], output, 25)
        assert output.read_text(encoding="utf-8").strip() == "Offline read-only inputs verified"
        output.unlink()
        for program, expected in (
            ("import time\ntime.sleep(120)\n", "time limit"),
            (f'print("x" * {MAX_OUTPUT + 1}, flush=True)\n', "output exceeded"),
            ("raise SystemExit(7)\n", "status 7"),
        ):
            source.write_text(program, encoding="utf-8")
            try:
                run(source, [fits], output, 5)
            except ValueError as error:
                assert expected in str(error), str(error)
            else:
                raise AssertionError(f"Expected sandbox to reject {expected}")
            assert not output.exists()
            containers = subprocess.check_output(
                ["docker", "ps", "--all", "--filter", "label=org.left-to-discover.sandbox", "--quiet"],
                text=True, timeout=15,
            )
            assert not containers.strip(), "Test left a sandbox container behind"
    print("Sandbox isolation, time and output limits, exit status and cleanup passed.")


if __name__ == "__main__":
    main()
