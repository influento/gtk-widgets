# w-proxy-rules-vpn-profiles-as-exits-261206-1244 — Proxy rules: VPN profiles as exits

## Why

Proxy rules can send an app only through a SOCKS5 proxy or direct, and the
NetworkManager VPN chips take all traffic. The user wants a WireGuard VPN profile
(the Surfshark profiles in NetworkManager) as a Proxy rules exit, so that one app
uses the VPN for a moment while the rest goes direct, or all traffic uses the VPN
except some apps.

User: "typical usecase for me is that I want enable VPN but for specific app for a moment and not redirect traffic from my other apps through it. and vice verca sometime I want to redirect all my traffic through VPN excpet specific app/apps" (2026-12-06)

Draft from the main session, not yet approved: the entries and checks are to be
proposed to the user in the item's session.

## Entries

<one '### <bug|feature|spike>: <title>' for each thing that the work does, with the lines of its kind>

## Review

<each finding and its fix, or 'Review skipped: <the user's words>, <date>'>

## Notes
