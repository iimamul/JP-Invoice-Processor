import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen


def api_is_running():
    try:
        with urlopen("http://localhost:8080/health", timeout=2) as response:
            body = json.load(response)
    except URLError:
        return False
    if not isinstance(body, dict) or not body.get("success") or body.get("data", {}).get("status") != "ok":
        raise RuntimeError("Port 8080 did not return the expected accounting API health response.")
    return True


def main():
    folder = Path(__file__).resolve().parent
    api = None
    ui = None
    try:
        if not api_is_running():
            api = subprocess.Popen(
                [sys.executable, str(folder / "mock_api" / "accounting_api.py")], cwd=folder,
            )
            deadline = monotonic() + 10
            while not api_is_running():
                if api.poll() is not None:
                    raise RuntimeError("Accounting API exited during startup. Check port 8080.")
                if monotonic() >= deadline:
                    raise RuntimeError("Accounting API did not become ready.")
                sleep(0.2)
        ui = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", str(folder / "app.py"),
             "--server.address", "127.0.0.1"],
            cwd=folder,
        )
        return ui.wait()
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Startup failed: {exc}", file=sys.stderr)
        return 1
    finally:
        for process in (ui, api):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
