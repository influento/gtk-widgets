# w-proxy-rules-match-apps-by-path-261206-1553 — Proxy rules: match apps by path

## Why

Proxy rules matches an app by its executable's name only, so programs that share
a name get the same exit: Google Chrome (`/opt/google/chrome/chrome`) and the
ShardX browsers (`~/.cache/shardx-engines/<version>/ShardX-Linux/chrome`) are
both `chrome`. A rule by exact path, or by a folder that holds the program,
routes them apart, and a folder rule still matches after an engine update
changes the version in the path. The user's use: everything else through a VPN
except the ShardX profiles, and sometimes the other way round.

User: approved the Why, the entry and its checks (2026-12-06). "honestly for now Id be fine just to differentiate shardx profile from chrome ones"; "I usually would like to enable VPN for everything except shardx profiles". Telling the two ShardX profiles apart is out of scope.

## Entries

### feature: a rule matches an executable path or a folder

What changes: an app rule's app can be an executable name (as now), an absolute
executable path (that file only), or an absolute folder ending in `/` (every
executable under it, at any depth). `~` at the start is the user's home. A path or
folder rule wins over a name rule for the same process. When two running
programs share a name, the Add app list shows each by its path, and picking one
adds a rule for that path; a path or folder can also be typed. The root helper
validates every path.

Checks:

1. `proxy-helper --check apply` with a request holding a path rule and a name
   rule for the same name prints a config whose route rule for that exact path
   comes before the name rule's, and routes to the path rule's exit.
2. `proxy-helper --check apply` with a folder rule ending in `/` prints a route
   rule that matches every executable under that folder and none outside it (a
   sibling folder whose name starts the same does not match).
3. `proxy-helper --check apply` with a relative path, a path holding `..`, or a
   path holding a control character exits 2 with one line `proxy-helper: …`.
4. With two running programs of the same name at different paths (a fake
   `/proc`), the Add app list shows a row for each path, and picking one adds a
   rule for that path.
5. (person)
   a) Everything else → nl-ams, `~/.cache/shardx-engines/` → direct, Proxy rules
      on: https://ipinfo.io in a ShardX profile shows the home country, in Google
      Chrome NL.
   b) Everything else → direct, `~/.cache/shardx-engines/` → nl-ams: ShardX
      shows NL, Google Chrome the home country.

## Review

<each finding and its fix, or 'Review skipped: <the user's words>, <date>'>

## Notes
