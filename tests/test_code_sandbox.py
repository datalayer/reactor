# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""A host's code sandbox: started before the host serves, or the reason it cannot.

The kernel is stood in for: what is tested is what a host does with one —
where it works, what its routes answer, and whom they refuse.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reactor.sandbox import (
    LOCAL_SANDBOX_VARIANT,
    SANDBOX_TOOLS,
    LocalCodeSandbox,
    SandboxUnavailable,
    include_code_sandbox_routes,
    is_loopback,
    start_local_sandbox,
)


class FakeKernel:
    """What `code-sandboxes` hands back: start, run_code, stop."""

    def __init__(self, root: Path, *, fails: bool = False) -> None:
        self.root = root
        self.fails = fails
        self.running = False
        self.stopped = 0
        self.ran: list[str] = []

    def start(self) -> None:
        if self.fails:
            raise RuntimeError("No module named ipykernel")
        self.running = True

    def stop(self) -> None:
        self.stopped += 1
        self.running = False

    def run_code(self, code: str, timeout: float) -> SimpleNamespace:
        self.ran.append(code)
        if "raise" in code:
            return SimpleNamespace(
                execution_ok=True,
                execution_error=None,
                code_error=SimpleNamespace(name="ValueError", value="no", traceback=""),
                interrupted=False,
                success=False,
                stdout="",
                stderr="",
                results=[],
            )
        return SimpleNamespace(
            execution_ok=True,
            execution_error=None,
            code_error=None,
            interrupted=False,
            success=True,
            stdout="notes.txt\n",
            stderr="",
            results=[SimpleNamespace(is_main_result=True, data={"text/plain": "42"})],
        )


def started(tmp_path: Path, **kwargs) -> tuple[LocalCodeSandbox, list[FakeKernel]]:
    kernels: list[FakeKernel] = []

    def factory(root: Path) -> FakeKernel:
        kernels.append(FakeKernel(root, **kwargs))
        return kernels[-1]

    return start_local_sandbox(tmp_path, host="127.0.0.1", factory=factory), kernels


def test_the_kernel_works_in_the_folder_the_host_was_started_in(tmp_path: Path) -> None:
    sandbox, kernels = started(tmp_path)
    assert kernels[0].root == tmp_path.resolve() and kernels[0].running
    assert sandbox.describe() == {
        "url": "/sandbox",
        "variant": LOCAL_SANDBOX_VARIANT,
        "root": str(tmp_path.resolve()),
        "tools": ["execute_code"],
    }
    sandbox.stop()
    sandbox.stop()
    assert kernels[0].stopped == 1


def test_execute_answers_as_the_page_sandbox_does(tmp_path: Path) -> None:
    sandbox, _ = started(tmp_path)
    ok = sandbox.execute("import os; print(os.listdir())")
    assert ok["success"] is True and ok["stdout"] == "notes.txt\n"
    assert ok["outputs"] == [{"output_type": "execute_result", "data": {"text/plain": "42"}}]
    assert "error" not in ok and ok["finishedAt"] >= ok["startedAt"]
    failed = sandbox.execute("raise ValueError('no')")
    assert failed["success"] is False and failed["error"] == "ValueError: no"


def test_a_kernel_that_does_not_start_stops_the_host_with_the_reason(tmp_path: Path) -> None:
    with pytest.raises(SandboxUnavailable, match="did not start: No module named ipykernel"):
        started(tmp_path, fails=True)


def test_a_host_on_a_reachable_interface_gets_no_sandbox(tmp_path: Path) -> None:
    with pytest.raises(SandboxUnavailable, match="loopback"):
        start_local_sandbox(tmp_path, host="0.0.0.0", factory=FakeKernel)
    assert is_loopback("localhost") and is_loopback("::1") and is_loopback("127.0.0.1")
    assert not is_loopback("0.0.0.0") and not is_loopback("example.org")


def test_missing_packages_are_named_with_what_to_install(tmp_path: Path, monkeypatch) -> None:
    import reactor.sandbox as module

    monkeypatch.setattr(module, "_importable", lambda name: name != "ipykernel")
    with pytest.raises(SandboxUnavailable, match=r"needs ipykernel.*datalayer_reactor\[sandbox\]"):
        LocalCodeSandbox(tmp_path).start()


def test_the_routes_answer_this_hosts_own_page_only(tmp_path: Path) -> None:
    sandbox, kernels = started(tmp_path)
    app = FastAPI()
    include_code_sandbox_routes(app, sandbox)
    client = TestClient(app, base_url="http://127.0.0.1:8797")

    assert client.get("/sandbox").json()["tools"] == list(SANDBOX_TOOLS)
    same = client.post(
        "/sandbox/execute", json={"code": "print(1)"}, headers={"Origin": "http://127.0.0.1:8797"}
    )
    assert same.status_code == 200 and same.json()["success"] is True

    other = client.post("/sandbox/execute", json={"code": "print(2)"}, headers={"Origin": "https://example.org"})
    assert other.status_code == 403
    rebound = client.post("/sandbox/execute", json={"code": "print(3)"}, headers={"Host": "attacker.example"})
    assert rebound.status_code == 403
    assert client.post("/sandbox/execute", json={"code": ""}).status_code == 422
    assert kernels[0].ran == ["print(1)"]


def test_serve_holds_the_sandbox_while_it_serves_or_exits_with_the_reason(tmp_path: Path) -> None:
    import typer

    from reactor.sandbox import serving_sandbox

    kernels: list[FakeKernel] = []

    def factory(root: Path) -> FakeKernel:
        kernels.append(FakeKernel(root))
        return kernels[-1]

    with serving_sandbox("127.0.0.1", tmp_path, factory=factory) as sandbox:
        assert sandbox.started and kernels[0].running
    assert kernels[0].stopped == 1 and not sandbox.started

    with pytest.raises(typer.Exit):
        with serving_sandbox("0.0.0.0", tmp_path, factory=factory):
            pass  # pragma: no cover — never reached
