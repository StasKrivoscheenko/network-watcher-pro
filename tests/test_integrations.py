import asyncio
import socket
import threading

import pytest

from app.integrations.mikrotik.routeros_client import RouterOsClient, RouterOsConfig, RouterOsError, encode_length
from app.integrations.snmp.snmp_client import SnmpConfig, SnmpError, SnmpInterface, SnmpSnapshot, poll, rates
from app.integrations.ssh import ssh_client
from app.integrations.ssh.ssh_client import SshConfig, SshError, UnknownHostKeyError, run_preset, trust_host


# --- MikroTik ----------------------------------------------------------------------------------

@pytest.fixture
def router():
    server = socket.create_server(("127.0.0.1", 0))

    def sentence(*words):
        return b"".join(encode_length(len(w.encode())) + w.encode() for w in words) + b"\0"

    def serve():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            with client:
                data = b""
                while chunk := client.recv(4096):
                    data += chunk
                    if not data.endswith(b"\0"):
                        continue
                    if b"/login" in data:
                        client.sendall(sentence("!done") if b"=password=good" in data else sentence("!trap", "=message=invalid user name or password") + sentence("!done"))
                    elif b"/interface/print" in data:
                        client.sendall(sentence("!re", "=name=ether1", "=comment=" + "x" * 300) + sentence("!re", "=name=a=b") + sentence("!done"))
                    data = b""

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


def config(port, password="good"):
    return RouterOsConfig("127.0.0.1", "admin", password, port, use_tls=False)


def test_routeros_read(router):
    with RouterOsClient(config(router)) as client:
        rows = client.read("/interface/print")
        assert [r["name"] for r in rows] == ["ether1", "a=b"] and len(rows[0]["comment"]) == 300
        with pytest.raises(RouterOsError, match="read-only"):
            client.read("/system/reboot")


def test_routeros_login_failure_hides_the_password(router):
    with pytest.raises(RouterOsError, match="invalid user") as error, RouterOsClient(config(router, "s3cret")):
        pass
    assert "s3cret" not in str(error.value) and "s3cret" not in repr(config(router, "s3cret"))


# --- SNMP --------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def agent():
    """Local SNMP agent serving a small fixed table; v2c community 'lab' and v3 user 'monitor'."""
    pytest.importorskip("pysnmp")
    from pysnmp.carrier.asyncio.dgram import udp
    from pysnmp.entity import config as cfg
    from pysnmp.entity import engine
    from pysnmp.entity.rfc3413 import cmdrsp, context
    from pysnmp.proto.api import v2c
    from pysnmp.smi import instrum

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ready, state = threading.Event(), {}

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        snmp = engine.SnmpEngine()
        cfg.add_transport(snmp, udp.DOMAIN_NAME, udp.UdpAsyncioTransport().open_server_mode(("127.0.0.1", port)))
        cfg.add_v1_system(snmp, "area", "lab")
        cfg.add_vacm_user(snmp, 2, "area", "noAuthNoPriv", (1, 3, 6), (1, 3, 6))
        cfg.add_v3_user(snmp, "monitor", cfg.USM_AUTH_HMAC192_SHA256, "authpass123", cfg.USM_PRIV_CFB128_AES, "privpass123")
        cfg.add_vacm_user(snmp, 3, "monitor", "authPriv", (1, 3, 6), (1, 3, 6))
        ctx = context.SnmpContext(snmp)
        base, table = (1, 3, 6, 1, 2, 1), (1, 3, 6, 1, 2, 1, 2, 2, 1)
        text, number, counter = v2c.OctetString, v2c.Integer, v2c.Counter32
        data = {(*base, 1, 1, 0): text("Mock router"), (*base, 1, 3, 0): v2c.TimeTicks(12345), (*base, 1, 5, 0): text("lab")}
        for column, kind, values in ((2, text, ("eth0", "eth1")), (8, number, (1, 2)), (10, counter, (1000, 5)), (16, counter, (2000, 6))):
            data |= {(*table, column, i): kind(v) for i, v in enumerate(values, 1)}
        data |= {(*base, 25, 3, 3, 1, 2, i): number(v) for i, v in enumerate((10, 30), 1)}
        order = sorted(data)

        class Tree(instrum.AbstractMibInstrumController):
            def read_variables(self, *binds, **_context):
                return [(oid, data.get(tuple(oid), v2c.NoSuchObject())) for oid, _value in binds]

            def read_next_variables(self, *binds, **_context):
                following = [next((o for o in order if o > tuple(oid)), None) for oid, _value in binds]
                return [(v2c.ObjectIdentifier(o), data[o]) if o else (oid, v2c.EndOfMibView())
                        for o, (oid, _value) in zip(following, binds, strict=True)]

        ctx.unregister_context_name(v2c.OctetString(""))
        ctx.register_context_name(v2c.OctetString(""), Tree())
        cmdrsp.GetCommandResponder(snmp, ctx)
        cmdrsp.NextCommandResponder(snmp, ctx)
        cmdrsp.BulkCommandResponder(snmp, ctx)
        state["loop"] = loop
        loop.call_soon(ready.set)
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()
    assert ready.wait(20)
    yield port
    state["loop"].call_soon_threadsafe(state["loop"].stop)


def check(snapshot):
    assert snapshot.system == {"description": "Mock router", "name": "lab"} and snapshot.uptime_s == 123.45
    assert [(i.name, i.status, i.in_octets) for i in snapshot.interfaces] == [("eth0", "Up", 1000), ("eth1", "Down", 5)]
    assert snapshot.cpu_pct == 20 and snapshot.memory_total is None  # memory is not offered by this agent


def test_snmp_v2c(agent):
    check(poll(SnmpConfig("127.0.0.1", agent, community="lab")))


def test_snmp_v3(agent):
    check(poll(SnmpConfig("127.0.0.1", agent, "3", username="monitor", auth_key="authpass123", priv_key="privpass123")))


def test_snmp_errors_do_not_expose_credentials(agent):
    with pytest.raises(SnmpError) as error:
        poll(SnmpConfig("127.0.0.1", agent, community="wrong-secret", timeout_s=0.3, retries=0))
    assert "wrong-secret" not in str(error.value) and "wrong-secret" not in repr(SnmpConfig("h", community="wrong-secret"))
    with pytest.raises(SnmpError, match="community"):
        poll(SnmpConfig("127.0.0.1", agent))


def test_snmp_rates_handle_wrap_and_restart():
    def snap(at, uptime, value):
        return SnmpSnapshot(at, {}, uptime, [SnmpInterface(1, "e", "Up", None, value, 0, 0, 0, 32)], None, None, None)
    assert rates(snap(0, 100, 2**32 - 100), snap(10, 110, 900))[1][0] == 100
    assert rates(snap(0, 100, 5000), snap(10, 3, 10)) == {}


# --- SSH ---------------------------------------------------------------------------------------

@pytest.fixture
def ssh_server():
    paramiko = pytest.importorskip("paramiko")
    from cryptography.hazmat.primitives.asymmetric import ec
    key = paramiko.ECDSAKey(vals=(lambda k: (k, k.public_key()))(ec.generate_private_key(ec.SECP256R1())))
    server = socket.create_server(("127.0.0.1", 0))
    commands = []

    class Handler(paramiko.ServerInterface):
        def check_auth_password(self, _user, password):
            return paramiko.AUTH_SUCCESSFUL if password == "good" else paramiko.AUTH_FAILED

        def get_allowed_auths(self, _user):
            return "password"

        def check_channel_request(self, *_a):
            return paramiko.OPEN_SUCCEEDED

        def check_channel_exec_request(self, channel, command):
            commands.append(command.decode())

            def reply():
                channel.sendall(b"output\n")
                channel.send_exit_status(0)
                channel.close()
            threading.Timer(0.05, reply).start()
            return True

    def serve():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            transport = paramiko.Transport(client)
            transport.add_server_key(key)
            try:
                transport.start_server(server=Handler())
            except (paramiko.SSHException, EOFError, OSError):  # the client hangs up when it rejects the host key
                pass

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], commands
    server.close()


def test_ssh_requires_a_confirmed_host_key(ssh_server, tmp_path):
    port, commands = ssh_server
    cfg, hosts = SshConfig("127.0.0.1", "admin", "good", port=port), tmp_path / "hosts"
    with pytest.raises(UnknownHostKeyError) as error:
        run_preset(cfg, "Cisco IOS: version", hosts)
    assert error.value.fingerprint.startswith("SHA256:") and commands == []
    trust_host(cfg, hosts, error.value)
    assert run_preset(cfg, "Cisco IOS: version", hosts) == "output\n" and commands == ["show version"]
    with pytest.raises(SshError, match="Authentication"):
        run_preset(SshConfig("127.0.0.1", "admin", "bad", port=port), "Cisco IOS: version", hosts)


def test_ssh_only_runs_presets_and_explains_missing_package(tmp_path, monkeypatch):
    with pytest.raises(SshError, match="read-only"):
        run_preset(SshConfig("127.0.0.1", "a"), "reboot", tmp_path / "h")
    monkeypatch.setattr(ssh_client, "has", lambda _k: False)
    with pytest.raises(SshError, match="paramiko"):
        run_preset(SshConfig("127.0.0.1", "a"), "Cisco IOS: version", tmp_path / "h")
