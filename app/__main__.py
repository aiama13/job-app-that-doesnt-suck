"""python -m app run | stop | serve"""
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import httpx

PORT = 8321
URL = f"http://127.0.0.1:{PORT}"


def is_up():
    try:
        r = httpx.get(URL + "/api/run", timeout=3, trust_env=False)
        return r.status_code == 200 and "running" in r.json()
    except (httpx.HTTPError, ValueError):
        return False


def wait_until(up, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if is_up() == up:
            return True
        time.sleep(.3)
    return False


def run():
    if not is_up():
        print("Starting...")
        from . import db
        db.DATA.mkdir(parents=True, exist_ok=True)
        log = db.DATA / "app.log"
        with open(log, "w", encoding="utf8") as out:  # started fresh each time, so it stays small
            subprocess.Popen([sys.executable, "-u", "-m", "app", "serve"], cwd=Path(__file__).parent.parent,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=sys.platform != "win32")
        if not wait_until(True, 60):
            print(f"It didn't start. Details: {log}")
            return 1
    webbrowser.open(URL)
    print(rf"Running at {URL}" "\n" r"To quit, type: .\stop")
    return 0


def stop():
    if not is_up():
        print("It isn't running.")
        return 0
    httpx.post(URL + "/api/quit", timeout=30, trust_env=False)
    if not wait_until(False, 20):
        print("It didn't stop. Try again.")
        return 1
    print("Stopped. Everything is saved.")
    return 0


def serve():
    import uvicorn

    from . import drip
    from .main import app, settings
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning", timeout_graceful_shutdown=5))
    app.state.quit = lambda: setattr(server, "should_exit", True)
    drip.start(settings)
    server.run()
    return 0


if __name__ == "__main__":
    todo = {"run": run, "stop": stop, "serve": serve}.get(sys.argv[1] if len(sys.argv) > 1 else "run")
    sys.exit(todo() if todo else "Use: run or stop")
