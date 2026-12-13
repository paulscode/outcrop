"""outcrop pair: open, list, approve by the whole code, reject, close, against the real gateway's control socket."""
from __future__ import annotations

import httpx
import pytest

from outcrop import cli
from outcrop.common import db


@pytest.fixture
def run(stack, monkeypatch, capsys):
    monkeypatch.setattr(cli.LC, "GATEWAY_SOCK", stack.sock_path)

    def go(*argv):
        try:
            cli.main(["pair", *argv])
            code = 0
        except SystemExit as e:
            code = e.code
        out = capsys.readouterr()
        return code, out.out + out.err
    return go


def ask(stack, name):
    return httpx.post(stack.url + "/v1/outcrop/pair", json={"name": name}).json()


def test_open_list_approve(run, stack):
    assert run("open", "11m")[0] == 1
    code, out = run("open", "5m")
    assert code == 0 and "open" in out and "closes once one computer is approved" in out
    assert run("list")[1].count("no computer has asked yet") == 1
    d = ask(stack, "my-laptop")
    code, out = run("list")
    assert d["code"][:4] + "-····" in out and "my-laptop" in out and d["code"][5:] not in out.replace(d["code"][:4], "")
    # the first half is not enough to approve
    assert run("approve", d["code"][:4])[0] == 1
    code, out = run("approve", d["code"], "--expires", "30d", "--address-only")
    assert code == 0 and "approved" in out and "127.0.0.1/32" in out
    assert "lls_" not in out                        # the token goes to the computer, never to the screen here
    got = httpx.post(stack.url + "/v1/outcrop/pair/collect", json={"id": d["id"], "secret": d["secret"]}).json()
    assert got["status"] == "approved"
    ap = db.events(stack.con, 20, ["pair.approve"])[0]
    assert ap["actor"] == "cli"


def test_reject_by_half_and_close(run, stack):
    run("open", "--multi")
    d = ask(stack, "stranger")
    assert run("reject", d["code"][:4])[0] == 0
    assert run("reject", d["code"][:4])[0] == 1
    code, out = run("close")
    assert code == 0 and "closed" in out
    assert "closed" in run("list")[1]


def test_without_the_gateway(run, monkeypatch, tmp_path):
    monkeypatch.setattr(cli.LC, "GATEWAY_SOCK", tmp_path / "none.sock")
    code, out = run("list")
    assert code == 1 and "gateway is not running" in out


def test_an_expiry_under_an_hour_is_refused(run, stack):
    run("open")
    d = ask(stack, "brief")
    code, out = run("approve", d["code"], "--expires", "30m")
    assert code == 1 and "an hour" in out
    assert run("approve", d["code"], "--expires", "1h")[0] == 0


def test_auth_open_with_a_mistyped_duration_says_so(stack, monkeypatch, capsys):
    """`outcrop auth open 2hours`: the duration's own message and exit 1, not a traceback."""
    monkeypatch.setattr(cli.LC, "GATEWAY_SOCK", stack.sock_path)
    with pytest.raises(SystemExit) as e:
        cli.main(["auth", "open", "2hours"])
    err = capsys.readouterr().err
    assert e.value.code == 1 and "Traceback" not in err and err.strip()
