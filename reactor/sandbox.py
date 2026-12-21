# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Sandboxes: a timeout boundary for plugin operations, and a host's code sandbox.

:class:`SandboxExecutor` bounds a plugin operation in time.

:class:`LocalCodeSandbox` is the code sandbox a host started on a person's
machine gives the agent of its interface: a Jupyter kernel (the
``jupyter-server`` variant of ``code-sandboxes``) whose working directory is
the folder the host was started in, so the agent reads and computes on the
files there. The agent's loop runs in the page; the page reaches the kernel
through this host, at :data:`SANDBOX_ROUTE` (:func:`include_code_sandbox_routes`),
and answers the model's ``execute_code`` with it. The agent says it needs a
sandbox in its agentspec (``sandboxVariant``); the host says which one it
serves in its ``/config`` (:meth:`LocalCodeSandbox.describe`).

The kernel runs code as the person who started the host. So the sandbox is
only ever started on a loopback interface, and its routes answer only a page
of this host's own origin: the reactor's API allows every origin, which is
right for reading plugins and wrong for running code.
"""

from __future__ import annotations

import ipaddress
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field


class SandboxExecutor:
    """A light sandbox facade with timeout boundaries for plugin operations."""

    def __init__(self, max_workers: int = 8):
        self._executor = ThreadPoolExecutor(max_workers=max_workers)

    def run(self, fn: Callable[..., Any], *args: Any, timeout: float = 3.0, **kwargs: Any) -> Any:
        future = self._executor.submit(fn, *args, **kwargs)
        try:
            return future.result(timeout=timeout)
        except TimeoutError as exc:
            raise RuntimeError("Sandbox execution timeout") from exc

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)


#: Where a host serves its code sandbox: ``GET`` describes it, ``POST /execute`` runs code.
SANDBOX_ROUTE = "/sandbox"

#: The variant of ``code-sandboxes`` a local host runs: a Jupyter server and its kernel.
LOCAL_SANDBOX_VARIANT = "jupyter-server"

#: The tools an agent is given on this sandbox, as an agent runtime names them
#: for a sandbox without Codemode: ``execute_code``, and nothing beside it.
SANDBOX_TOOLS = ("execute_code",)

#: What to install when the sandbox cannot start.
SANDBOX_INSTALL_HINT = "pip install 'datalayer_reactor[sandbox]'"

#: The packages the local sandbox needs, by import name.
_REQUIRED_MODULES = ("code_sandboxes", "jupyter_server", "ipykernel", "jupyter_kernel_client")

#: Seconds a Jupyter server and its kernel get to start, and one execution by default.
STARTUP_TIMEOUT = 60.0
EXECUTION_TIMEOUT = 120.0


class SandboxUnavailable(RuntimeError):
    """The host's code sandbox cannot start; the message says why and what to do."""


def is_loopback(host: str) -> bool:
    """Whether ``host`` is an interface only this machine reaches."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _jupyter_sandbox(root: Path) -> Any:
    """A ``jupyter-server`` sandbox of ``code-sandboxes``, rooted at ``root``, not started."""
    from code_sandboxes import Sandbox, SandboxConfig

    config = SandboxConfig(
        timeout=STARTUP_TIMEOUT,
        working_dir=str(root),
        name=f"local-{root.name or 'root'}",
    )
    # Port 0: a free port, so two hosts on one machine each get a kernel.
    return Sandbox.create(variant=LOCAL_SANDBOX_VARIANT, config=config, host="127.0.0.1", port=0)


class LocalCodeSandbox:
    """A Jupyter kernel on this machine, working in ``root``, for a host's agent.

    :param root: the folder the kernel works in; the agent's files are there.
    :param factory: builds the ``code-sandboxes`` sandbox (tests pass their own).

    Start it before the host serves (:meth:`start`): a sandbox that cannot
    start stops the host with the reason, rather than leaving an agent that
    finds out at its first call.
    """

    variant = LOCAL_SANDBOX_VARIANT

    def __init__(self, root: str | Path, *, factory: Callable[[Path], Any] | None = None) -> None:
        self.root = Path(root).resolve()
        self._factory = factory
        self._sandbox: Any = None
        # One kernel: one execution at a time, in the order asked.
        self._lock = threading.Lock()

    @property
    def started(self) -> bool:
        return self._sandbox is not None

    def start(self) -> LocalCodeSandbox:
        """Start the Jupyter server and its kernel, or say why it cannot."""
        if self._sandbox is not None:
            return self
        if not self.root.is_dir():
            raise SandboxUnavailable(f"The code sandbox's folder {self.root} is not a directory.")
        factory = self._factory
        if factory is None:
            missing = [name for name in _REQUIRED_MODULES if not _importable(name)]
            if missing:
                raise SandboxUnavailable(
                    "The local code sandbox (a Jupyter kernel) needs "
                    + ", ".join(missing)
                    + f", which this Python environment does not have. Install them with: {SANDBOX_INSTALL_HINT}"
                )
            factory = _jupyter_sandbox
        sandbox = factory(self.root)
        try:
            sandbox.start()
        except Exception as error:
            try:
                sandbox.stop()
            except Exception:  # noqa: BLE001 — the start's failure is the one to say
                pass
            raise SandboxUnavailable(f"The local code sandbox (a Jupyter kernel) did not start: {error}") from error
        self._sandbox = sandbox
        return self

    def stop(self) -> None:
        """Stop the kernel and its server. Safe to call twice."""
        sandbox, self._sandbox = self._sandbox, None
        if sandbox is not None:
            sandbox.stop()

    def __enter__(self) -> LocalCodeSandbox:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()

    def describe(self, prefix: str = SANDBOX_ROUTE) -> dict[str, Any]:
        """What a host's ``/config`` says of it, for the page's agent."""
        return {
            "url": prefix,
            "variant": self.variant,
            "root": str(self.root),
            "tools": list(SANDBOX_TOOLS),
        }

    def execute(self, code: str, timeout: float = EXECUTION_TIMEOUT) -> dict[str, Any]:
        """Run Python in the kernel: what it printed, returned and raised.

        The shape is the one the page's sandbox answers with (``code``,
        ``success``, ``stdout``, ``stderr``, ``error``, ``outputs``,
        ``startedAt``, ``finishedAt``), so the agent reads both alike.
        """
        if self._sandbox is None:
            raise SandboxUnavailable("The local code sandbox is not started.")
        started = time.time()
        with self._lock:
            result = self._sandbox.run_code(code, timeout=timeout)
        error = None
        if not result.execution_ok:
            error = result.execution_error or "The sandbox could not run the code."
        elif result.code_error is not None:
            error = f"{result.code_error.name}: {result.code_error.value}"
            if result.code_error.traceback:
                error = f"{error}\n{result.code_error.traceback}"
        elif result.interrupted:
            error = "The execution was interrupted."
        outputs = [
            {
                "output_type": "execute_result" if item.is_main_result else "display_data",
                "data": item.data,
            }
            for item in result.results
        ]
        return {
            "code": code,
            "success": bool(result.success),
            "stdout": result.stdout,
            "stderr": result.stderr,
            **({"error": error} if error else {}),
            "outputs": outputs,
            "startedAt": int(started * 1000),
            "finishedAt": int(time.time() * 1000),
        }


def start_local_sandbox(
    root: str | Path, *, host: str, factory: Callable[[Path], Any] | None = None
) -> LocalCodeSandbox:
    """The code sandbox of a host about to serve on ``host``, started.

    What a ``serve`` command calls before it listens. A host bound to an
    interface other machines reach is refused one: anybody who reached it
    would run code as the person who started it.

    :raises SandboxUnavailable: with the reason, and what to do about it.
    """
    if not is_loopback(host):
        raise SandboxUnavailable(
            f"The agent's code sandbox runs code as you, so it is served on a loopback interface only, "
            f"and {host} is not one: serve on 127.0.0.1 (the default) or localhost."
        )
    return LocalCodeSandbox(root, factory=factory).start()


@contextmanager
def serving_sandbox(
    host: str, root: str | Path | None = None, *, factory: Callable[[Path], Any] | None = None
) -> Iterator[LocalCodeSandbox]:
    """A ``serve`` command's code sandbox, for as long as it serves.

    Started in ``root`` (the folder the command runs in, by default) and
    said on the terminal; stopped when the block ends. A sandbox that cannot
    start ends the command with the reason (exit code 1): the agent is
    never served without the sandbox its agentspec asks for.
    """
    import typer

    try:
        sandbox = start_local_sandbox(Path(root) if root is not None else Path.cwd(), host=host, factory=factory)
    except SandboxUnavailable as error:
        typer.secho(str(error), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from error
    typer.secho(
        f"The agent's code sandbox: a Jupyter kernel in {sandbox.root} (tools: {', '.join(SANDBOX_TOOLS)})",
        fg=typer.colors.GREEN,
        err=True,
    )
    try:
        yield sandbox
    finally:
        sandbox.stop()


def _importable(name: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(name) is not None


class ExecuteRequest(BaseModel):
    """What ``POST /sandbox/execute`` is sent: the Python, and how long it may run."""

    code: str = Field(min_length=1)
    timeout: float = Field(default=EXECUTION_TIMEOUT, gt=0, le=3600)


def _same_origin(origin: str | None, host_header: str | None) -> bool:
    """Whether a request comes from a page of this host (or from no page at all)."""
    if origin is None:
        # Not a browser's cross-origin request: a browser names the origin of
        # every POST it sends from a page.
        return True
    return bool(host_header) and urlsplit(origin).netloc == host_header


def include_code_sandbox_routes(app: FastAPI, sandbox: LocalCodeSandbox, *, prefix: str = SANDBOX_ROUTE) -> None:
    """Serve ``sandbox`` at ``prefix``: ``GET`` describes it, ``POST /execute`` runs code.

    Mount it before the UI's catch-all. A request whose ``Origin`` is another
    site, or whose ``Host`` is not a loopback name (a rebound DNS name), is
    refused: running code is for this host's own page.
    """
    def guard(request: Request) -> None:
        host_header = request.headers.get("host")
        hostname = urlsplit(f"//{host_header}").hostname if host_header else None
        if not hostname or not is_loopback(hostname):
            raise HTTPException(status_code=403, detail="The code sandbox answers this machine only.")
        if not _same_origin(request.headers.get("origin"), host_header):
            raise HTTPException(status_code=403, detail="The code sandbox answers this host's own page only.")

    base = prefix.rstrip("/")

    @app.get(base, tags=["sandbox"])
    def describe_sandbox(request: Request) -> dict[str, Any]:
        """The code sandbox this host serves its agent."""
        guard(request)
        return sandbox.describe(base)

    @app.post(f"{base}/execute", tags=["sandbox"])
    def execute_in_sandbox(body: ExecuteRequest, request: Request) -> dict[str, Any]:
        """Run Python in the sandbox's kernel."""
        guard(request)
        try:
            return sandbox.execute(body.code, timeout=body.timeout)
        except SandboxUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
