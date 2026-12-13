"""Alerts name this server as apps reach it: on StartOS the .local name StartOS published (the container's own hostname
is a GUID) and the console's port there; on Ubuntu the machine's name, with the console's port unless it is 443."""
import types

from outcrop.console import alerts as A


def test_alerts_name_the_server_and_its_console_as_reached(monkeypatch):
    net = types.SimpleNamespace(console_ports={"myserver.local": 62443}, console_proxied_port=8443, console_port=443)
    monkeypatch.setattr(A.config, "server_names", lambda net_=None: ("myserver.local", []))
    monkeypatch.setattr(A.config, "net", lambda: net)
    a = A.Alerts.__new__(A.Alerts)
    assert A.Alerts._local_name() == "myserver.local" and a.console_url() == "https://myserver.local:62443"
    net.console_proxied_port, net.console_port = 0, 443
    assert a.console_url() == "https://myserver.local"
    net.console_port = 8443
    assert a.console_url() == "https://myserver.local:8443"
    monkeypatch.setattr(A.config, "server_names", lambda net_=None: ("", []))    # StartOS has not published one yet
    monkeypatch.setattr(A.socket, "gethostname", lambda: "box")
    assert A.Alerts._local_name() == "box.local"
