"""Own and reuse one loopback-only Streamlit process per project."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler
from uuid import uuid4
import webbrowser

_CHILDREN = {}


def ensure_dashboard_support():
    try:
        import streamlit
        import plotly
        import psutil
    except ImportError as error:
        raise RuntimeError('Dashboard support requires: python -m pip install -e ".[research,reports,dashboard]". Use --no-dashboard to skip automatic launch.') from error


def _cache(paths):
    folder = paths.data / "cache/dashboard"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextmanager
def _launch_lock(folder):
    with (folder / "launch.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + 12
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Another dashboard launch is still active; retry shortly.")
                time.sleep(.1)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_state(folder):
    try:
        return json.loads((folder / "server.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _managed_process(state, paths):
    import psutil
    if state.get("root") != str(paths.root.resolve()) or state.get("platform") != sys.platform:
        return None
    try:
        process = psutil.Process(state["pid"])
        arguments = process.cmdline()
        if (abs(process.create_time() - state["create_time"]) > .01
                or state["instance_id"] not in arguments
                or state["entrypoint"] not in arguments
                or str(paths.root.resolve()) not in arguments):
            return None
        return process
    except (KeyError, TypeError, ValueError, psutil.Error):
        return None


def _healthy(port):
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/_stcore/health", timeout=.6) as response:
            return response.status == 200 and response.read(20).strip() == b"ok"
    except OSError:
        return False


def _free_port(preferred):
    choices = [preferred] if preferred is not None else range(8501, 8512)
    for port in choices:
        if not 1 <= port <= 65535:
            raise ValueError("Dashboard port must be between 1 and 65535.")
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                pass
    raise RuntimeError("No requested local dashboard port is available; choose another --port.")


def _open_browser(url):
    # WSL may have no Linux desktop browser. Use an existing WSL helper or the
    # Windows URL handler directly, with argument arrays and no shell quoting.
    if os.name != "nt" and (os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")):
        helper = shutil.which("wslview")
        handler = shutil.which("rundll32.exe")
        if handler is None and Path("/mnt/c/Windows/System32/rundll32.exe").is_file():
            handler = "/mnt/c/Windows/System32/rundll32.exe"
        if helper or handler:
            command = [helper, url] if helper else [handler, "url.dll,FileProtocolHandler", url]
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return webbrowser.open(url, new=2)


def launch_dashboard(paths, snapshot=None, run=None, *, port=None, open_browser=True, emit=print):
    ensure_dashboard_support()
    folder = _cache(paths)
    with _launch_lock(folder):
        state = _read_state(folder)
        process = _managed_process(state, paths)
        if process is not None:
            if port is not None and port != state["port"]:
                raise RuntimeError(f"This project's dashboard already uses port {state['port']}; stop it before changing ports.")
            if not _healthy(state["port"]):
                raise RuntimeError("The managed dashboard is not responding. Use shiny-alpha dashboard --stop, then retry.")
            selected_port = state["port"]
            emit("Reusing the project's running dashboard")
        else:
            import psutil
            selected_port, instance = _free_port(port), uuid4().hex
            entrypoint = Path(__file__).resolve().parents[1] / "interfaces/streamlit_app.py"
            command = [sys.executable, "-m", "streamlit", "run", str(entrypoint),
                "--global.developmentMode=false",
                "--server.address=127.0.0.1", f"--server.port={selected_port}",
                "--server.headless=true", "--server.fileWatcherType=none", "--browser.gatherUsageStats=false",
                "--browser.serverAddress=localhost", "--", "--project-root", str(paths.root.resolve()), "--instance-id", instance]
            options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            with (folder / "server.log").open("ab") as log:
                child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                         cwd=folder, close_fds=True, **options)
            try:
                deadline = time.monotonic() + 25
                while not _healthy(selected_port):
                    if child.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError(f"Dashboard failed to start; inspect {paths.get_display_uri(folder / 'server.log')}.")
                    time.sleep(.2)
                state = {"pid": child.pid, "create_time": psutil.Process(child.pid).create_time(),
                    "instance_id": instance, "port": selected_port, "entrypoint": str(entrypoint),
                    "root": str(paths.root.resolve()), "platform": sys.platform}
                descriptor, temporary = tempfile.mkstemp(dir=folder, suffix=".json")
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(state, handle)
                os.replace(temporary, folder / "server.json")
                _CHILDREN[child.pid] = child
            except BaseException:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)
                raise
    query = urlencode({key: value for key, value in (("snapshot", snapshot), ("run", run)) if value})
    url = f"http://localhost:{selected_port}/" + ("?" + query if query else "")
    emit(f"Research dashboard: {url}")
    if open_browser:
        try:
            if not _open_browser(url):
                emit("Open the dashboard URL in your browser")
        except OSError:
            emit("Open the dashboard URL in your browser")
    return url


def stop_dashboard(paths, emit=print):
    ensure_dashboard_support()
    folder = _cache(paths)
    with _launch_lock(folder):
        state = _read_state(folder)
        process = _managed_process(state, paths)
        if process is None:
            emit("No managed dashboard is running for this project")
            return False
        import psutil
        process.terminate()
        try:
            process.wait(timeout=5)
        except psutil.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        child = _CHILDREN.pop(process.pid, None)
        if child is not None:
            child.wait(timeout=5)
        (folder / "server.json").unlink(missing_ok=True)
        emit("Stopped this project's dashboard")
        return True
