"""Offline tests only. Inject simulated storage and HTTP under the production worker."""
from pathlib import Path
import fcntl
import time
import json
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import subject_worker as worker
import requests
from google.auth.transport.requests import AuthorizedSession

home = Path(sys.argv[1])
scenario = json.loads((home / "scenario").read_text())
trace = home / "test-events"
def event(*parts):
    with trace.open("a") as f:
        f.write(json.dumps(parts) + "\n")


def read_slot(service, username):
    event("slot", service)
    if scenario.get("missing"):
        return None
    return json.dumps(dict(token="synthetic", refresh_token="test", client_id="test",
                           client_secret="test", expiry="2099-01-01T00:00:00Z"))


def send(session, request, **kwargs):
    assert isinstance(session, AuthorizedSession)
    resp = requests.Response()
    resp.request = request
    resp.status_code = 200
    if request.url == worker.subject_auth.USERINFO:
        event("identity", id(session))
        body = {"sub": scenario["sub"]}
    elif request.url.split("?")[0].endswith("/tun/m/ccu-info"):
        event("usage", id(session))
        body = dict(currentBalance=3, consumptionRateHourly=0, assignmentsCount=0)
    elif request.url.startswith("https://colab.research.google.com/tun/m/credentials-propagation/"):
        from urllib.parse import parse_qs, urlsplit
        event("consent-endpoint", request.url.split("/")[-1].split("?")[0], kwargs.get("timeout"))

        if request.method == "GET":
            body = {"token": "fixture-token"}
        else:
            dryrun = parse_qs(urlsplit(request.url).query)["dryrun"] == ["true"]
            event("drive-consent-check" if dryrun else "drive-propagate", id(session))
            body = {"success": not dryrun, "unauthorized_redirect_uri": scenario["drive_url"]}
        resp._content = b")]}'\n" + json.dumps(body).encode()
        return resp
    else:
        raise AssertionError("unexpected simulated URL")
    resp._content = json.dumps(body).encode()
    return resp


def allocation(client, *args, **kwargs):
    event("new", id(client.session))
    if "allocation_status" in scenario:
        from colab_cli.client import ColabRequestError, TooManyAssignmentsError

        response = requests.Response()
        response.status_code = scenario["allocation_status"]
        failure = ColabRequestError("private-diagnostic", None, response)
        if response.status_code == 412:
            raise TooManyAssignmentsError("private-diagnostic") from failure
        raise failure
    raise RuntimeError("HTTP 503 private-diagnostic")


def inventory(client):
    event("sessions", id(client.session))
    return []


def stop(client, endpoint):
    event("stop", id(client.session), endpoint)


from colab_cli.client import Client
from colab_cli.commands import session as session_commands
with patch.object(worker.subject_auth, "mac_storage", return_value=Mock(get_password=read_slot)), \
     patch.object(requests.Session, "send", send), patch.object(Client, "assign", allocation), \
     patch.object(Client, "list_assignments", inventory), patch.object(Client, "unassign", stop), \
     patch.object(session_commands, "ColabRuntime"):
    if "drive_url" in scenario:
        from colab_cli.commands import automation

        def drive_run(runtime, *_args, **_kwargs):
            socket = Mock()
            runtime.colab_request_hook({"content": {"request": {"authType": "dfs_ephemeral"}},
                                        "metadata": {"colab_msg_id": "fixture"}}, socket)
            socket.stdin_channel.send.assert_called_once()
            return [{"text": "mounted fixture\n"}]

        runtime = Mock()
        runtime.execute_code.side_effect = lambda *args, **kwargs: drive_run(runtime, *args, **kwargs)
        with patch.object(automation, "ColabRuntime", return_value=runtime):
            sys.exit(worker.main(sys.argv[1:]))
    if scenario.get("block_exec"):
        from colab_cli import cli, common
        original_app = cli.app
        original_flock = fcntl.flock
        def app(*args, **kwargs):
            if sys.argv[3] != "exec":
                return original_app(*args, **kwargs)
            session = common.state.client.session
            event("exec-start", id(session))
            (home / "exec-started").touch()
            deadline = time.monotonic() + 15
            while not (home / "release-exec").exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError("test gate")
                time.sleep(0.02)
            event("exec-end", id(common.state.client.session))
            return 0

        def flock(fd, operation):
            if (sys.argv[3] == "usage" and operation == fcntl.LOCK_EX
                    and os.fstat(fd).st_ino == home.stat().st_ino):
                try:
                    return original_flock(fd, operation | fcntl.LOCK_NB)
                except BlockingIOError:
                    (home / "lease-contended").touch()
            return original_flock(fd, operation)

        import os
        with patch.object(cli, "app", app), patch.object(fcntl, "flock", flock):
            sys.exit(worker.main(sys.argv[1:]))
    sys.exit(worker.main(sys.argv[1:]))
