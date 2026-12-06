"""Proxy rules by executable path or folder: the popup's request through
polkit/proxy-helper's dry run (`--check apply`) into sing-box's route rules,
and the Add app list over a fake /proc. No root, no sing-box run.

  uv run pytest -c pytest.toml tests/integration/network_proxy_paths_test.py
"""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from gtk_widgets.lib.parse import is_array, is_object
from gtk_widgets.lib.ui.widget_base import Gtk
from gtk_widgets.widgets.network import proxy as px
from gtk_widgets.widgets.network import proxypage
from gtk_widgets.widgets.network.parse import DIRECT, Proxy, Rule, State

HELPER = Path(__file__).parents[2] / "polkit" / "proxy-helper"
REFUSED = 2
PROXY = "p1"
CHROME = "/opt/google/chrome/chrome"
SHARDX = "/home/u/.cache/shardx-engines/1.4.2/ShardX-Linux/chrome"
ENGINES = "/home/u/.cache/shardx-engines/"
CHROMIUM = "/usr/lib/chromium/chrome"


def dry_run(
    rules: list[Rule], default: str = DIRECT
) -> subprocess.CompletedProcess[str]:
    state = State(
        proxies=[Proxy("203.0.113.5", 1080, "", "", PROXY)],
        rules=rules,
        default=default,
    )
    return subprocess.run(
        [str(HELPER), "--check", "apply"],
        input=json.dumps(px.helper_request(state, [])),
        capture_output=True,
        text=True,
        check=False,
    )


def route_rules(rules: list[Rule], default: str = DIRECT) -> list[object]:
    r = dry_run(rules, default)
    assert r.returncode == 0, r.stderr
    cfg: object = json.loads(r.stdout)
    assert is_object(cfg)
    route = cfg["route"]
    assert is_object(route)
    found = route["rules"]
    assert is_array(found)
    return found


def test_path_rule_comes_before_the_name_rule() -> None:
    rules = route_rules([Rule("chrome", DIRECT), Rule(CHROME, PROXY)])
    by_path = {"process_path": [CHROME], "action": "route", "outbound": PROXY}
    by_name = {"process_name": ["chrome"], "action": "route", "outbound": DIRECT}
    assert rules.index(by_path) < rules.index(by_name)


def test_folder_rule_matches_everything_under_it_only() -> None:
    rules = route_rules([Rule(ENGINES, PROXY)])
    folder = [
        r
        for r in rules
        if is_object(r) and "process_path_regex" in r and r.get("action") == "route"
    ]
    assert len(folder) == 1
    assert folder[0]["outbound"] == PROXY
    patterns = folder[0]["process_path_regex"]
    assert is_array(patterns)
    assert len(patterns) == 1
    pattern = patterns[0]
    assert isinstance(pattern, str)
    # RE2 and Python agree on an anchored, escaped literal
    match = re.compile(pattern).search
    assert match(SHARDX)
    assert match(ENGINES + "chrome")
    assert not match("/home/u/.cache/shardx-engines-old/chrome")
    assert not match("/home/u/Xcache/shardx-engines/1/chrome")
    assert not match("/opt" + ENGINES + "chrome")
    assert not match(CHROME)


def test_home_folder_is_expanded() -> None:
    req = px.request(State(rules=[Rule("~/.cache/shardx-engines/", PROXY)]))
    assert req["rules"] == [
        {"app": str(Path.home()) + "/.cache/shardx-engines/", "exit": PROXY}
    ]


@pytest.mark.parametrize(
    "app",
    ["bin/chrome", "/opt/../usr/bin/curl", "/opt/google/chrome/./chrome", "/opt/a\nb"],
)
def test_bad_paths_are_refused(app: str) -> None:
    r = dry_run([Rule(app, PROXY)])
    assert r.returncode == REFUSED
    assert r.stderr.startswith("proxy-helper: ")
    assert len(r.stderr.strip().splitlines()) == 1


class Host:
    """The popup as ProxyPage sees it."""

    def __init__(self, state: State) -> None:
        self.state = state
        self.saved: list[list[Rule]] = []

    @property
    def proxy_state(self) -> State:
        return self.state

    @property
    def proxy_watch(self) -> px.ServiceWatch | None:
        return None

    def queue_sync(self) -> None:
        pass

    def vpn_names(self) -> dict[str, str]:
        return {}

    def save_proxy_state(self) -> None:
        self.saved.append(list(self.state.rules))

    def apply_proxy(self, on_done: Callable[[str | None], None]) -> None:
        on_done(None)


def fake_proc(root: Path, exes: list[str]) -> str:
    for pid, exe in enumerate(exes, start=100):
        (root / str(pid)).mkdir()
        (root / str(pid) / "exe").symlink_to(exe)
    return str(root)


def test_add_app_lists_each_path_of_a_shared_name(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    curl = "/usr/bin/curl"
    paths = px.running_paths(fake_proc(proc, [CHROME, CHROMIUM, curl]))
    state = State(proxies=[Proxy("203.0.113.5", 1080, "", "", PROXY)])
    host = Host(state)
    page = proxypage.ProxyPage(host, lambda: None)
    page.picker.open(set(), paths, set())
    rows: dict[str, Gtk.ListBoxRow] = {}
    i = 0
    while (row := page.picker.list.get_row_at_index(i)) is not None:
        assert isinstance(row, proxypage.AppRow)
        rows[row.app] = row
        i += 1
    assert set(rows) == {CHROME, CHROMIUM, "curl"}
    page.picker.list.emit("row-activated", rows[CHROMIUM])
    assert state.rules == [Rule(CHROMIUM, PROXY)]
    assert host.saved == [[Rule(CHROMIUM, PROXY)]]


def list_rows(page: proxypage.ProxyPage) -> dict[str, Gtk.ListBoxRow]:
    """The Add app rows that the filter shows, by the rule they add."""
    page.picker.list.invalidate_filter()
    rows: dict[str, Gtk.ListBoxRow] = {}
    i = 0
    while (row := page.picker.list.get_row_at_index(i)) is not None:
        assert isinstance(row, proxypage.AppRow)
        if row.get_child_visible():
            rows[row.app] = row
        i += 1
    return rows


def test_a_typed_word_picks_every_version(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    home = str(Path.home())
    shardx = home + "/.cache/shardx-engines/158.0.8127.88/ShardX-Linux/chrome"
    paths = px.running_paths(fake_proc(proc, [CHROME, shardx]))
    state = State(proxies=[Proxy("203.0.113.5", 1080, "", "", PROXY)])
    host = Host(state)
    page = proxypage.ProxyPage(host, lambda: None)
    page.picker.open(set(), paths, set())
    page.picker.search.set_text("shardx")
    rows = list_rows(page)
    assert list(rows) == ["~/.cache/shardx-engines/"]
    page.picker.list.emit("row-activated", rows["~/.cache/shardx-engines/"])
    assert state.rules == [Rule("~/.cache/shardx-engines/", PROXY)]


def test_rule_rows_show_a_short_name() -> None:
    folder = "~/.cache/shardx-engines/"
    state = State(
        proxies=[Proxy("203.0.113.5", 1080, "", "", PROXY)],
        rules=[Rule(folder, DIRECT), Rule(CHROME, PROXY)],
    )
    page = proxypage.ProxyPage(Host(state), lambda: None)
    page.sync()
    shown = {}
    for app, row in page.rules.rows.items():
        assert isinstance(row, proxypage.RuleRow)
        shown[app] = (row.name.get_text(), row.name.get_tooltip_text())
    assert shown == {folder: ("shardx-engines", folder), CHROME: ("chrome", CHROME)}
