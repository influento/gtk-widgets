#!/usr/bin/env bash
# shellcheck disable=SC2329  # fmt, deps, cycles and tests are called through run
# py-gate: lint, format, types, the gate's own rules, dependencies, import
# cycles, tests. Modes: none (the whole project), --local (what the Stop hook
# runs: format on the branch's changed files, and the tests the change
# reaches), --fix (ruff's fixes and the formatter, nothing else), --legacy
# (the files that fail lint, format, types or the gate's own rules, for
# install's py-gate-legacy.txt). Every tool runs even when another fails.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
# HEAD as this run starts, for record_green (lib.sh).
SEEN=$(git rev-parse -q --verify HEAD 2>/dev/null)
# uv ignores an activated environment with a warning, and an absolute
# UV_PROJECT_ENVIRONMENT would share one between worktrees.
unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT
FAIL=0
MODE="${1:-}"
UV=(uv run --locked --exact --quiet)
# shellcheck source-path=SCRIPTDIR/../../../shared source=lib.sh
. py-gate/scripts/lib.sh
# shellcheck source-path=SCRIPTDIR/../../../shared source=test-lock.sh
. py-gate/scripts/test-lock.sh
run() { "$@" || FAIL=1; }
# A tool that prints a banner or a summary when it passes: its output only when it fails.
quiet() { local out; out=$("$@" 2>&1) && return; printf '%s\n' "$out"; return 1; }

mapfile -t EXCLUDE < <(python3 py-gate/conf.py exclude)
RUFF_X=(); [ ${#EXCLUDE[@]} -eq 0 ] || RUFF_X=(--extend-exclude "$(IFS=,; echo "${EXCLUDE[*]}")")
# Passed a --config, ruff stops reading requires-python and lints for an older
# Python: it then flags 3.14's lazy annotations (TC004) and misses UP040.
TARGET=$(python3 py-gate/conf.py target-version)
[ -z "$TARGET" ] || RUFF_X+=(--target-version "$TARGET")
# The legacy files: only pytest, deptry and import-linter report what is in them.
mapfile -t LEGACY < <(python3 py-gate/conf.py legacy)
[ ${#LEGACY[@]} -eq 0 ] || RUFF_X+=(--config "$(python3 py-gate/conf.py ruff-legacy)")

# A dependency enters through stack add, or by the user's hand: py-gate/deps.txt
# lists the approved ones, so one an agent got in another way fails here.
approved() {
  [ -f py-gate/deps.txt ] || return 0
  local bad
  bad=$(python3 py-gate/conf.py unapproved) || return 1
  [ -n "$bad" ] || return 0
  echo "pyproject.toml has dependencies that the user did not approve: ${bad//$'\n'/, }." \
    "If you added one, remove it (\`uv remove <name>\`). If you did not, ask the user to approve or remove it." \
    "After the user approves it, add its name on a new line in py-gate/deps.txt."
  return 1
}
# Before the first uv call: uv sync, and uv run, which syncs, would build and
# install an unapproved package, running its build scripts, so a failure here
# stops the gate.
approved || exit 1

if [ "$MODE" = "--fix" ]; then
  "${UV[@]}" ruff check --config ruff.toml --ignore-noqa --fix --quiet --force-exclude "${RUFF_X[@]}" .; c=$?
  "${UV[@]}" ruff format --config ruff.toml --quiet --force-exclude "${RUFF_X[@]}" .; f=$?
  exit $((c > f ? c : f))
fi

FILES=(.)
# The files whose change runs the project-wide checks with no Python file
# changed, and runs every test.
CONFIG='^(pyproject\.toml|uv\.lock|\.python-version|ruff\.toml|pyrightconfig\.json|pytest\.toml|py-gate/.*|py-gate-legacy\.txt|\.claude/workshop\.conf)$'
CHANGED=()
if [ "$MODE" = "--local" ]; then
  XPATH=()
  for g in "${EXCLUDE[@]}"; do XPATH+=(":(exclude,glob)$g"); done
  RANGE=$(local_base py-gate)
  # A deleted file is a change too: what imported it breaks. Only files that
  # exist get the format check.
  mapfile -t CHANGED < <(changed_files "$RANGE" "${XPATH[@]}")
  FILES=()
  for f in "${CHANGED[@]}"; do [[ "$f" =~ \.pyi?$ && -e "$f" ]] && FILES+=("$f"); done
  if [ ${#FILES[@]} -eq 0 ]; then
    printf '%s\n' "${CHANGED[@]}" \
      | grep -qE "\.pyi?\$|$CONFIG" \
      || { echo "no Python or config changes"; record_green py-gate "$SEEN"; exit 0; }
    echo "== no changed Python files; project-wide checks only =="
  fi
fi

# The first uv run syncs the worktree's own .venv from its lock; one that
# fails stops the gate, since no tool after it would run.
quiet jobgate_run uv sync --locked --exact --quiet || { echo "uv sync --locked failed: uv.lock and pyproject.toml disagree. Run uv lock."; exit 1; }

mapfile -t PYRIGHT_PATHS < <(python3 py-gate/conf.py pyright-paths)
# basedpyright skips every error in its baseline file, which
# `basedpyright --writebaseline --baselinefile <path>` writes: the gate names a
# path in a folder made for this run, so no baseline exists there. Without the
# flag it would read .basedpyright/baseline.json.
NO_BASELINE=$(mktemp -d) TESTS_TMP=$(mktemp -d)
trap 'rm -rf "$NO_BASELINE" "$TESTS_TMP"' EXIT
PYRIGHT=(basedpyright -p pyrightconfig.json --baselinefile "$NO_BASELINE/baseline.json")

if [ "$MODE" = "--legacy" ]; then
  {
    {
      "${UV[@]}" ruff check --config ruff.toml --ignore-noqa --output-format concise --quiet --force-exclude "${RUFF_X[@]}" .
      "${UV[@]}" ruff format --config ruff.toml --check --output-format concise --quiet --force-exclude "${RUFF_X[@]}" .
      "${UV[@]}" python py-gate/check.py
    } 2>&1 | python3 py-gate/scripts/legacy.py paths
    jobgate_run "${UV[@]}" "${PYRIGHT[@]}" --outputjson "${PYRIGHT_PATHS[@]}" | python3 py-gate/scripts/legacy.py paths
  } | "${UV[@]}" python py-gate/scripts/legacy.py order
  exit 0
fi

# The project's packages: the import names under src/.
mapfile -t PKGS < <(find src -mindepth 2 -maxdepth 2 -name __init__.py -printf '%h\n' 2>/dev/null | xargs -r -n1 basename | sort)

fmt() {
  [ ${#FILES[@]} -gt 0 ] || return 0
  "${UV[@]}" ruff format --config ruff.toml --check --output-format concise --quiet --force-exclude "${RUFF_X[@]}" "${FILES[@]}" && return
  echo "Run bash py-gate/scripts/gate.sh --fix to format these files."
  return 1
}
deps() {
  local args=(. --no-ansi --extend-exclude "py-gate/.*") p r
  for p in "${PKGS[@]}"; do args+=(--known-first-party "$p"); done
  # Added by stack before any code imports them: not reported as unused.
  [ ! -s py-gate/deptry.txt ] || args+=(--per-rule-ignores "DEP002=$(paste -sd'|' py-gate/deptry.txt)")
  while IFS= read -r r; do [ -z "$r" ] || args+=(--extend-exclude "$r"); done < <(python3 py-gate/conf.py exclude-regex)
  jobgate_run "${UV[@]}" deptry "${args[@]}"
}
cycles() {
  [ ${#PKGS[@]} -gt 0 ] || return 0
  local ini rc
  ini=$(mktemp)
  { echo "[importlinter]"; echo "root_packages ="; printf '    %s\n' "${PKGS[@]}"
    echo; echo "[importlinter:contract:acyclic]"; echo "name = No import cycles between sibling modules"
    echo "type = acyclic_siblings"; echo "ancestors ="; printf '    %s\n' "${PKGS[@]}"
    # The project's own contracts, its architecture record: kept by a re-install.
    [ ! -f py-gate/importlinter.ini ] || { echo; cat py-gate/importlinter.ini; }; } > "$ini"
  jobgate_run "${UV[@]}" lint-imports --config "$ini" --no-cache; rc=$?
  rm -f "$ini"
  return "$rc"
}
# reached: the test files the change reaches, from the import graph
# (reached.py); fails when every test runs: before the first commit, after a
# change to a config file, or when the graph cannot be built.
reached() {
  local f
  [ -n "$SEEN" ] || return 1
  for f in "${CHANGED[@]}"; do [[ ! "$f" =~ $CONFIG ]] || return 1; done
  printf '%s\n' "${CHANGED[@]}" | "${UV[@]}" python py-gate/scripts/reached.py
}
tests() {
  local log
  log=$(test_log py-gate); rm -f "$log"
  [ -d tests ] || { echo "no tests/ folder: no tests ran"; return 0; }
  local args=(-c pytest.toml -q --no-header) g rc f l out files=() left=() run=() all=1
  for g in "${EXCLUDE[@]}"; do args+=(--ignore-glob "$g"); done
  if [ "$MODE" = "--local" ]; then
    # The light run runs the test files the change reaches, named to pytest,
    # as vitest's --changed; a change it cannot follow runs every test.
    if out=$(reached); then
      all=0; mapfile -t files < <(printf '%s' "$out")
    elif light_skipping; then
      mapfile -t files < <(python3 py-gate/conf.py test-files)
    fi
    # It leaves out the test files of the types that light_skip names, each
    # matched by its path and its dotted module path, the file and classname
    # of pytest's xunit1 report (lib.sh, light_left_out).
    if light_skipping; then
      mapfile -t left < <(for f in "${files[@]}"; do l=${f%.py}; printf '%s\t%s\n' "$f" "${l//\//.}"; done | light_left_out)
      light_note py-gate "${left[@]}"
    fi
    if [ "$all" -eq 0 ]; then
      for f in "${files[@]}"; do
        for l in "${left[@]}"; do l=${l#*$'\t'}; [ "${l%%$'\t'*}" != "$f" ] || continue 2; done
        run+=("$f")
      done
      # Nothing reached, or only left-out types: no test runs, and none fails.
      [ ${#run[@]} -gt 0 ] || return 0
      args+=("${run[@]}")
    else
      for l in "${left[@]}"; do l=${l#*$'\t'}; args+=(--ignore="${l%%$'\t'*}"); done
    fi
  fi
  # The JUnit report: into the folder workbench names, else this run's own,
  # which failed-tests.py reads.
  local junit="$TESTS_TMP/py-gate.xml"
  [ -z "${WORKSHOP_TEST_REPORTS:-}" ] || junit="$WORKSHOP_TEST_REPORTS/py-gate.xml"
  args+=(--junit-xml="$junit" -o junit_family=xunit1)
  # pytest runs one test at a time: test_workers has nothing to bound. Its
  # output is written beside the log and renamed: a reader never sees half of it.
  # shellcheck disable=SC2016  # the inner shell's $0 and $@: pytest's output into the file
  test_locked py-gate "$MODE" sh -c 'exec "$@" > "$0" 2>&1' "$log.$$" "${UV[@]}" pytest "${args[@]}"; rc=$?
  [ "$rc" -ne "$TEST_LOCK_TIMED_OUT" ] || { rm -f "$log.$$"; return 1; }
  [ "$rc" -ne 0 ] || { rm -f "$log.$$"; return 0; }
  mv -f "$log.$$" "$log"
  # 5: no test collected. With test files in tests/, a conftest or a marker hid them.
  if [ "$rc" -eq 5 ]; then
    [ -n "$(python3 py-gate/conf.py test-files)" ] || { rm -f "$log"; return 0; }
    # The light run left out every test file: nothing was hidden.
    [ ${#left[@]} -eq 0 ] || [ ${#left[@]} -lt ${#files[@]} ] || { rm -f "$log"; return 0; }
    echo "pytest collected no test, though tests/ holds test files: something in a conftest.py hides them. Remove it; leave a path out with exclude in .claude/workshop.conf, which the user decides"
  else
    python3 -I py-gate/scripts/failed-tests.py "$junit" "$log"
  fi
  echo "full test output: $log"
  return "$rc"
}

run "${UV[@]}" ruff check --config ruff.toml --ignore-noqa --output-format concise --quiet --force-exclude "${RUFF_X[@]}" .
run fmt
# basedpyright has no flag to leave a file out, so with a legacy list its JSON report
# loses the listed files' findings.
types() {
  [ ${#LEGACY[@]} -gt 0 ] || { quiet jobgate_run "${UV[@]}" "${PYRIGHT[@]}" "${PYRIGHT_PATHS[@]}"; return; }
  local out rc=0
  out=$(jobgate_run "${UV[@]}" "${PYRIGHT[@]}" --outputjson "${PYRIGHT_PATHS[@]}") || rc=$?
  [ "$rc" -le 1 ] || { printf '%s\n' "$out"; return "$rc"; }
  printf '%s\n' "$out" | python3 py-gate/scripts/legacy.py pyright
}
run types
run "${UV[@]}" python py-gate/check.py
run quiet deps
run quiet cycles
run tests
[ -n "$MODE" ] || legacy_reminder py-gate "${LEGACY[@]}"
[ "$FAIL" -ne 0 ] || record_green py-gate "$SEEN"
exit $FAIL
