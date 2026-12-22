import logging

import pytest

from app.core.logger import RedactingFormatter, redact
from app.core.secrets import SecretError, protect, unprotect
from app.core.settings import SettingsManager
from app.core.validation import (ScopeError, ValidationError, check_scope, normalize_mac, parse_ports, parse_ranges,
                                 safe_filename, validate_host)


@pytest.mark.parametrize("text,count,first,last", [
    ("192.168.1.0/24", 254, "192.168.1.1", "192.168.1.254"),
    ("192.168.1.77/24", 254, "192.168.1.1", "192.168.1.254"),
    ("10.0.0.4/30", 2, "10.0.0.5", "10.0.0.6"),
    ("10.0.0.0/31", 2, "10.0.0.0", "10.0.0.1"),
    ("10.0.0.9", 1, "10.0.0.9", "10.0.0.9"),
    ("2001:db8::/126", 3, "2001:db8::1", "2001:db8::3"),
])
def test_subnet_calculations(text, count, first, last):
    scan = parse_ranges(text)
    hosts = [str(h) for h in scan.hosts()]
    assert (scan.host_count, len(hosts), hosts[0], hosts[-1]) == (count, count, first, last)


def test_dash_range_covers_exactly_the_requested_addresses():
    expected = [f"192.168.1.{i}" for i in range(10, 21)]
    for text in ("192.168.1.10-20", "192.168.1.10 - 192.168.1.20"):
        assert sorted(map(str, parse_ranges(text).hosts())) == expected


def test_multiple_and_overlapping_ranges_are_merged():
    assert parse_ranges("10.0.0.0/25, 10.0.0.128/25\n10.0.0.0/26").networks[0].prefixlen == 24


@pytest.mark.parametrize("text", ["", "300.1.1.1", "10.0.0.0/33", "10.0.0.9-10.0.0.1", "abc", "224.0.0.0/24", "10.0.0.1-::1"])
def test_invalid_ranges(text):
    with pytest.raises(ValidationError):
        parse_ranges(text)


def test_range_limit():
    with pytest.raises(ValidationError, match="limit"):
        parse_ranges("10.0.0.0/8")


def test_scope_enforcement():
    scan = parse_ranges("192.168.1.0/25, 10.5.0.1")
    with pytest.raises(ScopeError) as error:
        check_scope(scan, ["192.168.1.0/24"])
    assert [str(n) for n in error.value.networks] == ["10.5.0.1/32"]
    check_scope(scan, ["192.168.1.0/24", "10.0.0.0/8"])
    check_scope(parse_ranges("127.0.0.1"), [])


@pytest.mark.parametrize("bad", ["", "a b", "x;calc", "-n", "host|dir", "1.2.3", "a..b", "$(x)", "&whoami"])
def test_hosts_that_could_be_injected_are_rejected(bad):
    with pytest.raises(ValidationError):
        validate_host(bad)


def test_valid_hosts():
    assert validate_host(" router.local. ") == "router.local"
    assert validate_host("fe80::1") == "fe80::1"
    assert validate_host("приклад.укр").startswith("xn--")


def test_ports_mac_and_filename():
    assert parse_ports("80, 22 8000-8002,80") == [22, 80, 8000, 8001, 8002]
    for bad in ("0", "70000", "90-80", "http", "", "1-65535"):
        with pytest.raises(ValidationError):
            parse_ports(bad)
    assert normalize_mac("aa-bb-cc-00-11-22") == "AA:BB:CC:00:11:22"
    assert safe_filename("..\\a:b*?") == "a_b"
    assert safe_filename("CON.txt") == "export"


def test_secrets_round_trip_and_reject_foreign_data():
    stored = protect("pässword")
    assert "pässword" not in stored and unprotect(stored) == "pässword"
    with pytest.raises(SecretError):
        unprotect("plain text")


def test_log_redaction_covers_messages_and_tracebacks():
    assert "hunter2" not in redact("password=hunter2 community: 'hunter2' webhook_url=https://x/hunter2")
    try:
        raise RuntimeError("token=hunter2")
    except RuntimeError:
        import sys
        record = logging.LogRecord("x", 40, "", 1, "failed", (), sys.exc_info())
    assert "hunter2" not in RedactingFormatter("%(message)s").format(record)


def test_settings_persist_and_invalid_values_change_nothing(repos):
    manager = SettingsManager(repos.settings)
    manager.update(scan_concurrency=5, authorized_scopes=["10.1.2.3/24"])
    with pytest.raises(ValueError):
        manager.update(scan_concurrency=9999, theme="light")
    reloaded = SettingsManager(repos.settings).current
    assert (reloaded.scan_concurrency, reloaded.theme, reloaded.authorized_scopes) == (5, "dark", ["10.1.2.0/24"])


def test_corrupt_stored_setting_falls_back_to_default(repos):
    repos.settings.save({"scan_concurrency": "\"many\"", "theme": "{bad"})
    assert SettingsManager(repos.settings).current.scan_concurrency == 32
