"""One verified official OAuth session and one official CLI command per process."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import subject_auth
import subject_dispatch as bridge


def sessions_listing(client, store):
    """Preserve the executor's text contract for official structured CLI 0.8 data."""
    sessions, assignments = store.list(), client.list_assignments()
    names = {session.endpoint: name for name, session in sessions.items()}
    if not assignments:
        return "[colab] No active sessions found on server.\n"
    return "\n".join(
        f"[{names.get(item.endpoint, '?')}] {item.endpoint} | Hardware: {item.accelerator.value} | "
        f"Shape: {item.machine_shape.name} | Variant: {item.variant.name}"
        for item in assignments) + "\n"


def safe_sessions_reply(reply):
    """Return only public inventory, retaining the official client's return envelope."""
    if not isinstance(reply, dict) or set(reply) != {"result"} or not isinstance(reply["result"], list):
        raise subject_auth.Refused("unexpected_session_listing")
    names = {session.endpoint: name for name, session in reply.get("sessions", {}).items()}
    lines = []
    for item in reply["result"]:
        if not isinstance(item, dict) or not isinstance(item.get("endpoint"), str) or not isinstance(
                item.get("accelerator"), str) or not isinstance(item.get("variant"), str):
            raise subject_auth.Refused("unexpected_session_listing")
        lines.append(f"[{item.get('name', '?')}] {item['endpoint']} | Hardware: {item['accelerator']} | "
                     f"Shape: {item.get('machine_shape', 'STANDARD')} | Variant: {item['variant']}")
    return "\n".join(lines) + "\n" if lines else "[colab] No active sessions found on server.\n"


def rebind_assignment(client, store, name, endpoint):
    """Rehydrate proxy state only after the locked lease accepts this exact orphan."""
    from colab_cli.state import SessionState
    assignments = client.list_assignments()
    if len(assignments) != 1 or assignments[0].endpoint != endpoint or store.list():
        raise subject_auth.Refused("assignment_rebind_ambiguous")
    item = assignments[0]
    store.add(SessionState(name=name, token=item.runtime_proxy_info.token,
                           url=item.runtime_proxy_info.url, endpoint=item.endpoint,
                           token_expires_at=item.runtime_proxy_info.expires_at(),
                           variant=item.variant.name, accelerator=item.accelerator.value,
                           machine_shape=item.machine_shape.name))


def refuse_drive(*args, **kwargs):
    raise subject_auth.Refused("official Drive authorization required")


def publish_drive_consent(home, uri):
    """Hand the provider's current request to the controller without logging it."""
    if not isinstance(uri, str) or not re.fullmatch(r"[!-~]{1,16384}", uri):
        return refuse_drive()
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return refuse_drive()
    if (parsed.scheme != "https" or parsed.netloc != "accounts.google.com" or parsed.fragment
            or parsed.path not in ("/o/oauth2/v2/auth", "/o/oauth2/auth") or not parsed.query):
        return refuse_drive()
    path = home / "drive-authorization.url"
    fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(uri + "\n")
    return False

CONSENT_PARAMS = {"authuser": "0", "authtype": "dfs_ephemeral", "version": "2", "dryrun": "true",
                  "propagate": "true", "record": "false"}
CONSENT_MARKER = "drive-consent-observed"
WATCH_RESULT = "drive-consent-watch.json"


def mark_consent(home, polls):
    """Atomically publish a credential-free marker that the owner's Google consent is visible."""
    import json
    import tempfile
    home = Path(home)
    fd, temp = tempfile.mkstemp(prefix=".consent-", dir=home)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            json.dump({"lease": home.name, "observed": True, "observed_unix": round(time.time(), 3),
                       "polls": int(polls)}, stream)
        os.chmod(temp, 0o600)
        try:
            os.link(temp, home / CONSENT_MARKER)
        except FileExistsError:
            pass
    finally:
        os.unlink(temp)


def record_watch(home, **fields):
    """Credential-free watcher diagnostics: counters, exception class names and HTTP status codes only."""
    import json
    import tempfile
    home = Path(home)
    fd, temp = tempfile.mkstemp(prefix=".watch-", dir=home)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            json.dump(dict(fields, lease=home.name, written_unix=round(time.time(), 3)), stream)
        os.chmod(temp, 0o600)
        os.replace(temp, home / WATCH_RESULT)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def watch_drive_consent(home, creds, url, stop, *, interval=6, limit=900, max_errors=5,
                        clock=time.monotonic, wait=None, status_code=None):
    """Repeat only the official read-only dry-run until it reports success.

    Field note (lease 3cc4ad4b, 2026-12-09): the dry-run stayed success=false after the owner's
    Google consent and turned true only 3.3 s after the official dryrun=false propagation, so it
    cannot forward before propagation. The owner-page button remains the primary path.
    """
    import json
    diag = {"result": "start_failed", "polls": 0, "poll_errors": 0, "consecutive_errors": 0,
            "success_false": 0, "last_success_false_unix": None, "last_exception": None,
            "get_status": None, "post_status": None, "started_unix": round(time.time(), 3)}
    try:
        if status_code is None:
            from colab_cli.utils import get_status_code as status_code
        wait = wait or stop.wait
        end = clock() + limit
        diag["result"] = "stopped"
        while not stop.is_set() and clock() < end:
            if wait(interval):
                break
            diag["polls"] += 1
            try:
                params = dict(CONSENT_PARAMS)
                resp = creds.request("GET", url, params=params, timeout=15)
                diag["get_status"] = status_code(resp)
                token = json.loads(resp.text.split("\n", 1)[-1]).get("token") if diag["get_status"] == 200 else None
                resp = creds.request("POST", url, params=params, headers={"x-goog-colab-token": token},
                                     files={"file_id": (None, "empty.ipynb")}, timeout=15)
                diag["post_status"] = status_code(resp)
                data = json.loads(resp.text.split("\n", 1)[-1])
            except Exception as exc:
                diag["poll_errors"] += 1
                diag["consecutive_errors"] += 1
                diag["last_exception"] = type(exc).__name__
                if diag["consecutive_errors"] >= max_errors:
                    diag["result"] = "poll_errors"
                    break
                continue
            diag["consecutive_errors"] = 0
            if isinstance(data, dict) and data.get("success") is True:
                mark_consent(home, diag["polls"])
                diag.update(result="observed", observed_poll=diag["polls"])
                break
            diag["success_false"] += 1
            diag["last_success_false_unix"] = round(time.time(), 3)
    except Exception as exc:
        diag["last_exception"] = type(exc).__name__
        if diag["result"] != "start_failed":
            diag["result"] = "watch_crashed"
    finally:
        diag.update(stop_set=stop.is_set(), ended_unix=round(time.time(), 3))
        try:
            record_watch(home, **diag)
        except Exception:
            pass
    return diag["result"]


def publish_and_watch(home, start_watch, uri):
    result = publish_drive_consent(home, uri)
    try:
        start_watch()
    except Exception as exc:  # the owner-page button still works; keep only the class name
        try:
            record_watch(home, result="start_failed", last_exception=type(exc).__name__,
                         started_unix=round(time.time(), 3))
        except Exception:
            pass
    return result


def handled_allocation_status(argv, diagnostics):
    """Recover the status represented by Colab CLI 0.8.0's handled exits."""
    command = argv[2:]
    if not command or command[0] != "new":
        return None
    lines = diagnostics.splitlines()
    if any(line.startswith("[colab] Allocation refused (precondition failed). ") for line in lines):
        return 412
    if "--gpu" in command:
        accelerator = command[command.index("--gpu") + 1].upper()
        prefix = f"[colab] Backend rejected accelerator '{accelerator}'. "
        if any(line.startswith(prefix) for line in lines):
            return 400
    return None


def dispatch(home, expected_digest, argv):
    from colab_cli import auth, cli, common
    from colab_cli.commands import automation
    from colab_cli.client import Client, Prod

    subject_auth.compatible()
    with bridge.profiles.directory_lock(home) as fd:
        row = bridge.read_route(fd, home)
        if bridge.fingerprint(row) != expected_digest:
            raise subject_auth.Refused("lease_route_changed")
        bridge.check_args(row["name"], argv)
        with ExitStack() as stack, open(os.devnull, "w") as quiet:
            # Keep the verified session in the lease scope after releasing the registry.
            with bridge.profiles.directory_lock(row["registry"]), redirect_stdout(quiet), redirect_stderr(quiet):
                session = stack.enter_context(subject_auth.official_session(row))
                if bridge.subject_digest(row["iss"], subject_auth.observed_subject(session)) != row["subject_key"]:
                    raise subject_auth.Refused("identity_mismatch")
            if common.state._client is not None:
                raise subject_auth.Refused("unexpected_client")
            stack.enter_context(patch.object(common.state, "_client", Client(Prod(), session)))
            # automation imports the credential function separately for Drive propagation.
            def same_session(*args, provider, **kwargs):
                if provider != auth.AuthProvider.OAUTH2:
                    raise subject_auth.Refused("unexpected_auth")
                return session
            for module in (auth, common, automation):
                stack.enter_context(patch.object(module, "get_credentials", same_session))
            show_consent = refuse_drive
            if argv[0] == "drivemount" and os.environ.get("STUDIO_INTERACTIVE_DRIVE") == "1":
                from functools import partial

                watch_stop = threading.Event()
                stack.callback(watch_stop.set)

                def start_watch(endpoint=os.environ.get("STUDIO_WORKSPACE_ENDPOINT")):
                    if not endpoint:
                        raise subject_auth.Refused("workspace_endpoint_unavailable")
                    url = f"{common.state.client.colab_domain}/tun/m/credentials-propagation/{endpoint}"
                    threading.Thread(target=watch_drive_consent, args=(home, session, url, watch_stop),
                                     daemon=True).start()

                show_consent = partial(publish_and_watch, home, start_watch)
                import native_mount_window
                native_mount_window.validate_cli(automation)
                stack.enter_context(patch.object(automation.typer, 'echo', native_mount_window.guarded_echo(automation.typer.echo,subject_auth.Refused)))
                stack.enter_context(patch.object(automation, 'run_automation', retry_pre_prompt(native_mount_window.wrap(automation.run_automation, home.name))))
                history = common.state.history
                log_event = history.log_event

                def log_mount_event(name, event, data):
                    _DRIVE_TRACE["last_history_event"] = event
                    if event != "drive_auth_needed":
                        log_event(name, event, data)
                    if native_mount_window.kernel_failed(event, data):
                        raise subject_auth.Refused('native_drive_kernel_mount_failed')

                stack.enter_context(patch.object(history, "log_event", log_mount_event))
            stack.enter_context(patch.object(automation, "show_drive_auth_url", show_consent))
            stack.enter_context(patch.object(cli.auto_update, "run_background_check", lambda: None))
            from colab_cli import runtime as colab_runtime
            stack.enter_context(patch.object(colab_runtime.ColabRuntime, "execute_code",
                                             retry_preamble(colab_runtime.ColabRuntime.execute_code)))
            config = home / "cli-home" / "sessions.json"
            common.state.config_path = str(config)
            if common.state._store is not None:
                raise subject_auth.Refused("unexpected_session_store")
            if argv[0] == "sessions":
                # Click/Typer serializes return values. Access the official client directly
                # so the executor receives its established line-oriented text contract.
                return sessions_listing(common.state.client, common.state.store)
            if argv[0] == "rebind" and argv[1:] == ["-s", row["name"], os.environ["STUDIO_RECOVER_ENDPOINT"]]:
                return rebind_assignment(common.state.client, common.state.store, row["name"], argv[3])
            return cli.app(args=["--auth=oauth2", "--config", str(config), *argv],
                           prog_name="colab", standalone_mode=False)


DRIVE_FAILURE = "drive-cli-failure.json"
EXEC_FAILURE = "exec-cli-failure.json"
USAGE_FAILURE = "usage-cli-failure.json"
SESSIONS_FAILURE = "sessions-cli-failure.json"
NEW_FAILURE = "allocation-cli-failure.json"
CLI_FAILURES = {"usage": USAGE_FAILURE, "sessions": SESSIONS_FAILURE, "new": NEW_FAILURE}
EXEC_PREAMBLE = "import os; os.makedirs('/content', exist_ok=True); os.chdir('/content')"
DRIVE_CLI_FAILURES = (
    "native_drive_cli_connection_lost", "native_drive_cli_stdin_unavailable",
    "native_drive_cli_iopub_unavailable", "native_drive_cli_kernel_gone",
    "native_drive_cli_kernel_start_timeout", "native_drive_cli_timeout",
    "native_drive_cli_websocket_error", "native_drive_cli_http_connection_error",
    "native_drive_cli_session_not_found", "native_drive_cli_no_session",
    "native_drive_cli_unclassified")
_DRIVE_TRACE = {"last_history_event": None}
_TRACE_ROOTS = ("colab_cli", "jupyter_kernel_client", "websocket", "requests", "urllib3", "native_mount_window")
_ORIGINS = _TRACE_ROOTS + ("builtins", "click", "typer", "queue", "ssl", "socket", "http")


def classify_drive_failure(exc, text):
    """Map an official CLI Drive failure to one fixed public code. No message text leaves this function."""
    names = {c.__name__ for c in type(exc).__mro__} if exc is not None else set()
    message = str(exc) if exc is not None else ""
    text = text or ""
    if message == "Connection was lost.":
        return "native_drive_cli_connection_lost"
    if message.startswith("stdin channel must be running"):
        return "native_drive_cli_stdin_unavailable"
    if message.startswith("IOPub channel must be running"):
        return "native_drive_cli_iopub_unavailable"
    if message.startswith("Kernel ") and message.endswith(" before the code finished."):
        return "native_drive_cli_kernel_gone"
    if names & {"ReadTimeout", "ConnectTimeout"}:
        return "native_drive_cli_kernel_start_timeout"
    if names & {"TimeoutError", "Empty", "WebSocketTimeoutException"}:
        return "native_drive_cli_timeout"
    if "WebSocketException" in names:
        return "native_drive_cli_websocket_error"
    if "ConnectionError" in names:
        return "native_drive_cli_http_connection_error"
    if "[colab] Session '" in text and "' not found." in text:
        return "native_drive_cli_session_not_found"
    if "[colab] Error: No active sessions found." in text:
        return "native_drive_cli_no_session"
    return "native_drive_cli_unclassified"


def _drive_frames(exc):
    frames = []
    tb = getattr(exc, "__traceback__", None)
    while tb is not None:
        module = str(tb.tb_frame.f_globals.get("__name__", ""))
        func = tb.tb_frame.f_code.co_name
        if (module.split(".")[0] in _TRACE_ROOTS and re.fullmatch("[A-Za-z0-9_.]{1,80}", module)
                and re.fullmatch("[A-Za-z0-9_<>]{1,60}", func)):
            frames.append(module + ":" + func + ":" + str(int(tb.tb_lineno)))
        tb = tb.tb_next
    return frames[-8:]


def record_drive_failure(home, category, exc, http_status, started, receipt=None):
    """Best-effort credential-free receipt: fixed codes, class names, code locations and timings only."""
    import json
    import tempfile
    try:
        home = Path(home)
        last = _DRIVE_TRACE["last_history_event"]
        kind = type(exc).__name__ if exc is not None else None
        origin = type(exc).__module__.split(".")[0] if exc is not None else None
        data = {
            "lease": home.name if re.fullmatch("studio-[0-9a-f]{32}", home.name) else None,
            "category": category if re.fullmatch("[A-Za-z0-9_ ]{1,60}", category or "") else "unlisted",
            "exc_class": kind if kind and re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,63}", kind) else None,
            "exc_origin": origin if origin in _ORIGINS else ("other" if origin else None),
            "http_status": http_status if type(http_status) is int and 400 <= http_status <= 599 else None,
            "last_history_event": last if isinstance(last, str) and re.fullmatch("[a-z_]{1,40}", last) else None,
            "frames": _drive_frames(exc),
            "op": {EXEC_FAILURE: "exec", USAGE_FAILURE: "usage", SESSIONS_FAILURE: "sessions", NEW_FAILURE: "new"}.get(receipt, "drivemount"),
            "preamble_retry": _DRIVE_TRACE.get("preamble_retry") if _DRIVE_TRACE.get("preamble_retry") in DRIVE_CLI_FAILURES else None,
            "pre_prompt_retry": _DRIVE_TRACE.get("pre_prompt_retry") if _DRIVE_TRACE.get("pre_prompt_retry") in DRIVE_CLI_FAILURES else None,
            "elapsed_s": round(time.monotonic() - started, 2),
            "written_unix": round(time.time(), 3),
        }
        fd, temp = tempfile.mkstemp(prefix=".drive-fail-", dir=home)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                json.dump(data, stream)
            os.chmod(temp, 0o600)
            os.replace(temp, home / (receipt or DRIVE_FAILURE))
        finally:
            if os.path.lexists(temp):
                os.unlink(temp)
    except Exception:
        pass


PRE_PROMPT_RETRYABLE = (
    "native_drive_cli_connection_lost", "native_drive_cli_stdin_unavailable",
    "native_drive_cli_iopub_unavailable", "native_drive_cli_websocket_error",
    "native_drive_cli_kernel_start_timeout", "native_drive_cli_http_connection_error")


def retry_pre_prompt(invoke, *, budget=28.0, pause=3.0, clock=time.monotonic, sleep=time.sleep):
    """Retry the official mount once, only if it failed on the kernel connection before Google issued
    any Drive request (no consent shown, nothing to repeat for the owner). Never a second retry."""
    started = clock()

    def run(*args, **kwargs):
        try:
            return invoke(*args, **kwargs)
        except Exception as exc:
            code = classify_drive_failure(exc, "")
            if (_DRIVE_TRACE.get("last_history_event") != "automation" or code not in PRE_PROMPT_RETRYABLE
                    or _DRIVE_TRACE.get("pre_prompt_retry") or clock() - started > budget):
                raise
            _DRIVE_TRACE["pre_prompt_retry"] = code
            sleep(pause)
            return invoke(*args, **kwargs)
    return run


def retry_preamble(original, *, sleep=time.sleep):
    """Official exec first runs an idempotent /content preamble on a fresh kernel websocket. If only that
    preamble fails on the connection (user code not yet sent), rebuild the socket once. User code is never retried."""
    def execute_code(self, code, *args, **kwargs):
        try:
            return original(self, code, *args, **kwargs)
        except Exception as exc:
            reason = classify_drive_failure(exc, "")
            if code != EXEC_PREAMBLE or reason not in PRE_PROMPT_RETRYABLE or _DRIVE_TRACE.get("preamble_retry"):
                raise
            _DRIVE_TRACE["preamble_retry"] = reason
            try:
                self.stop()
            except Exception:
                pass
            self._kernel_client = None
            sleep(3)
            return original(self, code, *args, **kwargs)
    return execute_code


def main(argv):
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    started = time.monotonic()
    drive = argv[2:3] == ["drivemount"] and os.environ.get("STUDIO_INTERACTIVE_DRIVE") == "1"
    failure = None
    out, err = io.StringIO(), io.StringIO()
    category = "provider operation failed"
    try:
        with redirect_stdout(out), redirect_stderr(err):
            status = dispatch(Path(argv[0]), argv[1], argv[2:])
        if argv[2:3] == ["sessions"]:
            sys.stdout.write(status)
            return 0
        if status in (None, 0):
            if argv[2:3] != ["drivemount"] or os.environ.get("STUDIO_INTERACTIVE_DRIVE") != "1":
                sys.stdout.write(out.getvalue())
            if drive and _DRIVE_TRACE.get("pre_prompt_retry"):
                record_drive_failure(argv[0], "recovered_after_pre_prompt_retry", None, None, started)
            if argv[2:3] == ["exec"] and _DRIVE_TRACE.get("preamble_retry"):
                record_drive_failure(argv[0], "recovered_after_preamble_retry", None, None, started, receipt=EXEC_FAILURE)
            return 0
        diagnostic = err.getvalue() + "\n" + out.getvalue()
    except subject_auth.Refused as exc:
        # All public codes in the dependency are fixed strings.
        print(str(exc), file=sys.stderr)
        if drive:
            record_drive_failure(argv[0], str(exc), exc, None, started)
        elif argv[2:3] and argv[2] in CLI_FAILURES:
            record_drive_failure(argv[0], str(exc), exc, None, started, receipt=CLI_FAILURES[argv[2]])
        return 1
    except (Exception, SystemExit) as exc:
        failure = exc
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        if type(status_code) is int and 400 <= status_code <= 599:
            print(f"HTTP {status_code}", file=sys.stderr)
            if drive:
                record_drive_failure(argv[0], f"HTTP {status_code}", exc, status_code, started)
            elif argv[2:3] and argv[2] in CLI_FAILURES:
                record_drive_failure(argv[0], f"HTTP {status_code}", exc, status_code, started, receipt=CLI_FAILURES[argv[2]])
            return 1
        diagnostic = str(exc) + "\n" + err.getvalue() + "\n" + out.getvalue()
    statuses = set(re.findall(r"\b(?:HTTP(?: error)?\s+|status(?: code)?\s*[:=]\s*)([45]\d\d)\b", diagnostic, re.I))
    statuses.update(re.findall(r"\b([45]\d\d) (?:Server Error|Client Error|Service Unavailable)\b", diagnostic, re.I))
    statuses.update(re.findall(r"<Response \[([45]\d\d)\]>", diagnostic, re.I))
    if len(statuses) == 1:
        category = "HTTP " + statuses.pop()
    elif not statuses:
        handled = handled_allocation_status(argv, err.getvalue())
        if handled is not None:
            category = f"HTTP {handled}"
        elif "service unavailable" in diagnostic.lower():
            category = "service unavailable"
    if drive:
        status = int(category[5:]) if category.startswith("HTTP ") else None
        if category == "provider operation failed":
            category = classify_drive_failure(failure, diagnostic)
        record_drive_failure(argv[0], category, failure, status, started)
    elif argv[2:3] == ["exec"]:
        record_drive_failure(argv[0], classify_drive_failure(failure, diagnostic) if category == "provider operation failed" else category,
                             failure, int(category[5:]) if category.startswith("HTTP ") else None, started, receipt=EXEC_FAILURE)
    elif argv[2:3] == ["new"]:
        if category == "provider operation failed" and isinstance(failure, TimeoutError):
            category = "allocation_timeout"
        elif category == "provider operation failed" and type(failure).__name__ in ("ReadTimeout", "ConnectTimeout"):
            category = "allocation_" + type(failure).__name__
        record_drive_failure(argv[0], category, failure,
                             int(category[5:]) if category.startswith("HTTP ") else None, started, receipt=NEW_FAILURE)
    elif argv[2:3] and argv[2] in CLI_FAILURES:
        record_drive_failure(argv[0], classify_drive_failure(failure, diagnostic) if category == "provider operation failed" else category,
                             failure, int(category[5:]) if category.startswith("HTTP ") else None, started, receipt=CLI_FAILURES[argv[2]])
    print(category, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
