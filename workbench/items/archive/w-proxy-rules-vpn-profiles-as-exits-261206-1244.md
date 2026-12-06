# w-proxy-rules-vpn-profiles-as-exits-261206-1244 — Proxy rules: VPN profiles as exits

## Why

Proxy rules can send an app only through a SOCKS5 proxy or direct, and the
NetworkManager VPN chips take all traffic. The user wants a WireGuard VPN profile
(the Surfshark profiles in NetworkManager) as a Proxy rules exit, so that one app
uses the VPN for a moment while the rest goes direct, or all traffic uses the VPN
except some apps.

User: "typical usecase for me is that I want enable VPN but for specific app for a moment and not redirect traffic from my other apps through it. and vice verca sometime I want to redirect all my traffic through VPN excpet specific app/apps" (2026-12-06)

User: approved the entry and its checks; a VPN profile without DNS servers resolves through 1.1.1.1 in the tunnel ("Use 1.1.1.1 in tunnel"); "Id expect changes to be applied once I saved them" (a profile edit in the widget) (2026-12-06)

## Entries

### feature: a WireGuard profile as a Proxy rules exit

What changes: every app rule's exit and "Everything else" offer each WireGuard
profile of NetworkManager by name, beside direct and the proxies. sing-box
connects to the VPN server itself (NetworkManager never activates the profile,
so its VPN chip stays off). An app on a VPN exit sends all its TCP and UDP
through the tunnel and resolves names with the profile's DNS servers through the
tunnel (1.1.1.1 through the tunnel when the profile has none). Proxy rules can be
on with only VPN exits. Saving a profile in the widget's Edit page while Proxy
rules is on and uses it applies it at once.

Checks:

1. `proxy-helper --check apply` with a request built by the popup's code from a
   WireGuard profile prints a config with a wireguard endpoint carrying the
   profile's key, address and peer, a route rule that sends the app to it, and a
   DNS server through it with the profile's DNS (1.1.1.1 for a profile without
   DNS). Test: tests/integration/network_proxy_vpn_test.py
   pass 2026-12-06 5c33b0c
2. `proxy-helper --check apply` with a VPN exit with a bad key or no peer exits 2
   with one line `proxy-helper: vpn …`. Test: same file
   pass 2026-12-06 5c33b0c
3. (person) The exit lists show the Surfshark profiles. With `curl` → nl-ams and
   everything else direct, after turning Proxy rules on,
   `curl -s https://ipinfo.io/country` prints NL and
   `wget -qO- https://ipinfo.io/country` prints the home country; with everything
   else → nl-ams and `curl` → direct, the other way round. Saving nl-ams in Edit
   while on restarts Proxy rules (starting…, then on).
   User: "dont want do that. merge to main I test it there. tell gtk-widgets-claude instructions how to test" (2026-12-06); not run before the merge

Failed before: E   AttributeError: module 'gtk_widgets.widgets.network.proxy' has no attribute 'VPN_PREFIX'
Old test: tests/conftest.py — pins NM 1.0 beside Gtk/Gdk/layer-shell, so the new test can import NM; no old check changes
Decision: the private key is read from NetworkManager at each apply; it is never in network-proxy.json.
Decision: a VPN profile with no IPv6 address resolves names IPv4 only.
Decision: a rule whose VPN profile was deleted: turning on or Apply refuses and names the apps.

## Review

Review 1 (e679eba): no bugs. The reviewer ran the user's real nl-ams/pl-waw profiles through the helper and sing-box check, and an unprivileged sing-box run printed NL through nl-ams. The live root path is left to check 3. The conftest NM pin was judged a right change; it now has an Old test line.

## Notes
