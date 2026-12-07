"""Windows-safe Uvicorn --reload launcher.

Runs `uvicorn --reload` inside its own hidden console (`CREATE_NEW_CONSOLE` + `SW_HIDE`)
while forwarding stdout/stderr back to the caller. This prevents Uvicorn's Windows
reloader (`os.kill(pid, signal.CTRL_C_EVENT)`) from broadcasting Ctrl+C into a shared
parent terminal or CLI harness.
"""

from __future__ import annotations

import subprocess
import sys


def main() -> int:
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--reload", *sys.argv[1:]]
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "bufsize": 1,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
        kwargs["startupinfo"] = si

    proc = subprocess.Popen(cmd, **kwargs)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
        return proc.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if proc.poll() is None:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
