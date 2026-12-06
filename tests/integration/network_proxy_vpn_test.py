"""A WireGuard profile as a Proxy rules exit: the popup's request for a libnm
profile, through polkit/proxy-helper's dry run (`--check apply`), into the
sing-box config. No NetworkManager daemon, no root, no sing-box run.

  uv run pytest -c pytest.toml tests/integration/network_proxy_vpn_test.py
"""

import base64
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path

from gi.repository import NM

from gtk_widgets.lib.parse import is_array, is_object
from gtk_widgets.widgets.network import proxy as px
from gtk_widgets.widgets.network.parse import DIRECT, Rule, State

HELPER = Path(__file__).parents[2] / "polkit" / "proxy-helper"
KEY = base64.b64encode(bytes(range(32))).decode()
PEER_KEY = base64.b64encode(bytes(range(32, 64))).decode()
UUID = "041cfe70-dcd9-4d6b-962a-69068e1df738"
EXIT = px.VPN_PREFIX + UUID
VPN_DNS = "162.252.172.57"
FALLBACK_DNS = "1.1.1.1"
REFUSED = 2


def profile(*, dns: list[str], key: str = KEY, peers: int = 1) -> NM.Connection:
    conn = NM.SimpleConnection.new()
    s_con = NM.SettingConnection.new()
    s_con.set_property(NM.SETTING_CONNECTION_ID, "nl-ams")
    s_con.set_property(NM.SETTING_CONNECTION_UUID, UUID)
    s_con.set_property(NM.SETTING_CONNECTION_TYPE, "wireguard")
    s_con.set_property(NM.SETTING_CONNECTION_INTERFACE_NAME, "nl-ams")
    conn.add_setting(s_con)
    s_wg = NM.SettingWireGuard.new()
    s_wg.set_property(NM.SETTING_WIREGUARD_PRIVATE_KEY, key)
    for _ in range(peers):
        peer = NM.WireGuardPeer.new()
        _ = peer.set_public_key(PEER_KEY, accept_invalid=True)
        _ = peer.set_endpoint("nl-ams.prod.surfshark.com:51820", allow_invalid=True)
        _ = peer.append_allowed_ip("0.0.0.0/0", accept_invalid=True)
        peer.set_persistent_keepalive(25)
        peer.seal()
        s_wg.append_peer(peer)
    conn.add_setting(s_wg)
    s_ip4 = NM.SettingIP4Config.new()
    s_ip4.set_property(NM.SETTING_IP_CONFIG_METHOD, "manual")
    s_ip4.add_address(NM.IPAddress.new(2, "10.14.0.2", 16))
    for d in dns:
        _ = s_ip4.add_dns(d)
    conn.add_setting(s_ip4)
    return conn


def dry_run(conn: NM.Connection, state: State) -> subprocess.CompletedProcess[str]:
    vpn = px.vpn_exit(conn)
    assert not isinstance(vpn, px.VpnProblem), vpn
    req = px.helper_request(state, [vpn])
    return subprocess.run(
        [str(HELPER), "--check", "apply"],
        input=json.dumps(req),
        capture_output=True,
        text=True,
        check=False,
    )


type Obj = Mapping[str, object]


def config(
    conn: NM.Connection, state: State
) -> tuple[Obj, Obj, list[object], list[object]]:
    """The config, its route, its route rules and its DNS servers."""
    r = dry_run(conn, state)
    assert r.returncode == 0, r.stderr
    cfg: object = json.loads(r.stdout)
    assert is_object(cfg)
    route, dns = cfg["route"], cfg["dns"]
    assert is_object(route)
    assert is_object(dns)
    rules, servers = route["rules"], dns["servers"]
    assert is_array(rules)
    assert is_array(servers)
    return cfg, route, rules, servers


def test_app_rule_through_a_vpn_profile() -> None:
    state = State(rules=[Rule("curl", EXIT)], default=DIRECT)
    cfg, route, rules, servers = config(profile(dns=[VPN_DNS]), state)
    endpoints = cfg["endpoints"]
    assert endpoints == [
        {
            "type": "wireguard",
            "tag": EXIT,
            "system": False,
            "address": ["10.14.0.2/16"],
            "private_key": KEY,
            "peers": [
                {
                    "address": "nl-ams.prod.surfshark.com",
                    "port": 51820,
                    "public_key": PEER_KEY,
                    "allowed_ips": ["0.0.0.0/0"],
                    "persistent_keepalive_interval": 25,
                }
            ],
        }
    ]
    assert {"process_name": ["curl"], "action": "route", "outbound": EXIT} in rules
    resolve = [r for r in rules if is_object(r) and r.get("action") == "resolve"]
    assert resolve == [
        {
            "process_name": ["curl"],
            "action": "resolve",
            "server": "dns-" + EXIT,
            "strategy": "ipv4_only",
        }
    ]
    assert {
        "type": "udp",
        "tag": "dns-" + EXIT,
        "server": VPN_DNS,
        "detour": EXIT,
    } in servers
    assert route["final"] == DIRECT


def test_everything_else_through_a_vpn_profile_without_dns() -> None:
    state = State(rules=[Rule("curl", DIRECT)], default=EXIT)
    _, route, rules, servers = config(profile(dns=[]), state)
    assert {
        "type": "udp",
        "tag": "dns-" + EXIT,
        "server": FALLBACK_DNS,
        "detour": EXIT,
    } in servers
    curl_direct = rules.index(
        {"process_name": ["curl"], "action": "route", "outbound": DIRECT}
    )
    catch_all = rules.index(
        {"action": "resolve", "server": "dns-" + EXIT, "strategy": "ipv4_only"}
    )
    assert curl_direct < catch_all
    assert route["final"] == EXIT


def test_bad_key_is_refused() -> None:
    state = State(rules=[Rule("curl", EXIT)])
    r = dry_run(profile(dns=[VPN_DNS], key="bm90IGEga2V5"), state)
    assert r.returncode == REFUSED
    assert r.stderr.startswith(f"proxy-helper: vpn {EXIT}: ")
    assert len(r.stderr.strip().splitlines()) == 1


def test_profile_without_peer_is_refused() -> None:
    state = State(rules=[Rule("curl", EXIT)])
    r = dry_run(profile(dns=[VPN_DNS], peers=0), state)
    assert r.returncode == REFUSED
    assert r.stderr.startswith(f"proxy-helper: vpn {EXIT}: ")
    assert len(r.stderr.strip().splitlines()) == 1
