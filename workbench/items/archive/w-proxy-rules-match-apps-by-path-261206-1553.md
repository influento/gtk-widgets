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
   Test: tests/integration/network_proxy_paths_test.py::test_path_rule_comes_before_the_name_rule
   pass 2026-12-06 2d8b49c
2. `proxy-helper --check apply` with a folder rule ending in `/` prints a route
   rule that matches every executable under that folder and none outside it (a
   sibling folder whose name starts the same does not match).
   Test: tests/integration/network_proxy_paths_test.py::test_folder_rule_matches_everything_under_it_only
   pass 2026-12-06 2d8b49c
3. `proxy-helper --check apply` with a relative path, a path holding `..`, or a
   path holding a control character exits 2 with one line `proxy-helper: …`.
   Test: tests/integration/network_proxy_paths_test.py::test_bad_paths_are_refused
   pass 2026-12-06 2d8b49c
   Passed before the change too (the old helper refused every path); raised with the user.
4. With two running programs of the same name at different paths (a fake
   `/proc`), the Add app list shows a row for each path, and picking one adds a
   rule for that path.
   Test: tests/integration/network_proxy_paths_test.py::test_add_app_lists_each_path_of_a_shared_name
   pass 2026-12-06 2d8b49c
5. (person)
   a) Everything else → nl-ams, `~/.cache/shardx-engines/` → direct, Proxy rules
      on: https://ipinfo.io in a ShardX profile shows the home country, in Google
      Chrome NL.
   b) Everything else → direct, `~/.cache/shardx-engines/` → nl-ams: ShardX
      shows NL, Google Chrome the home country.

Failed before:
- check 1: `proxy-helper: app '/opt/google/chrome/chrome': expected an executable name`
- check 2: `proxy-helper: app '/home/u/.cache/shardx-engines/': expected an executable name`
- check 4: `AttributeError: module 'gtk_widgets.widgets.network.proxy' has no attribute 'running_paths'`
- test_home_folder_is_expanded: `{'app': '~/.cache/shardx-engines/', ...} != {'app': '/home/crisp/.cache/shardx-engines/', ...}`

Decision: `~` is expanded by the popup when it builds the request (the helper runs as root and takes only absolute paths); the state file keeps `~` as typed.
Decision: among folder rules the deeper folder wins; `/` alone is refused (it is what "Everything else" is for).
Decision: a proxy's Block QUIC applies only to processes that the proxy's rule actually routes (a path or folder rule that wins over the name excludes them).
Decision: a VPN exit's resolve rule sits right before its route rule, so a process routed by an earlier rule is never resolved through a later rule's VPN.
Decision: the page saves the state through its host (the popup), which already loads it.
Outside: the root helper is a copy in /usr/lib/gtk-widgets/; `./install.sh` (sudo) installs the new one before Proxy rules can use path rules.

### feature: pick an app by a word; the rule covers every version

User: approved the entry and its checks (2026-12-06), after asking: "would it be possible to simplify that? coz looks like I need to remember magic string. for me instead it would be easier to just type shardx chrome etc"; "I understand that we could hard code matching here but that's something Id prefer to avoid". Picked "pick by word" over also listing installed app entries.

What changes: in Add app, typing a word filters the running programs by name
and path. Picking a program whose path holds a version folder (only digits and
dots, like `158.0.8127.88`) adds a folder rule for the folder above it, written
with `~` under the home folder; else picking works as before. The rule list
shows a folder rule by its folder's name and a path rule by the program's
name, the full path in the tooltip.

Checks:

1. With ShardX `~/.cache/shardx-engines/158.0.8127.88/ShardX-Linux/chrome` and
   `/opt/google/chrome/chrome` running (a fake `/proc`), typing `shardx` in Add
   app leaves only the ShardX row, and picking it adds the rule
   `~/.cache/shardx-engines/`.
   Test: tests/integration/network_proxy_paths_test.py::test_a_typed_word_picks_every_version
   pass 2026-12-06 2d8b49c
2. That rule's row shows `shardx-engines` and a rule for
   `/opt/google/chrome/chrome` shows `chrome`, each with its full path as the
   tooltip.
   Test: tests/integration/network_proxy_paths_test.py::test_rule_rows_show_a_short_name
   pass 2026-12-06 2d8b49c
3. (person) Add app: type `shardx`, pick the row, set it to direct, Everything
   else → nl-ams, Proxy rules on: https://ipinfo.io shows the home country in
   ShardX and NL in Google Chrome.

Failed before:
- check 1: `At index 0 diff: '/home/crisp/.cache/shardx-engines/158.0.8127.88/ShardX-Linux/chrome' != '~/.cache/shardx-engines/'`
- check 2: `{'/opt/google/chrome/chrome': ('/opt/google/chrome/chrome', ...)} != {'/opt/google/chrome/chrome': ('chrome', ...)}`

Decision: the first entry's check 4 test now uses a second `chrome` without a version folder (`/usr/lib/chromium/chrome`): a versioned path now picks its folder (this entry), so the test keeps showing check 4 as written.
Decision: rule names do not come from installed app entries: Google Chrome's entry starts a script (`/usr/bin/google-chrome-stable`), not the program that connects, and ShardX has none.

## Review

Review 1 (542c8c3): no findings. The reviewer also checked the real ShardX and Chrome paths on this machine against the folder rule.
The second entry (pick by word) came after review 1; an item gets one review, so it had none.

## Notes

User: "all good merge I test it at main" (2026-12-06). The person checks (5 of the first entry, 3 of the second) are not run yet: the user tests them on main. Check 3 of the first entry stays as written.
