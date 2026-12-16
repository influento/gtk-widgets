# Run as <gate>/scripts/failed-tests.py from the project root, after a test
# run that failed: the short report of its failed tests, from the runner's
# JUnit report (vitest's, or pytest's in the xunit1 family).
#   python3 -I <gate>/scripts/failed-tests.py <report.xml> <log>
# Each failed test: a FAIL line with its file and name, and its assertion. A
# failure that names no test (a collection error, an unhandled error): its
# first lines. A report with no failure, or none at all: the log's first lines.
import os
import re
import sys
import xml.etree.ElementTree as ET

# The report's bounds, the same in every gate (go-gate's check/tests.go).
MAX_TESTS = 10  # failed tests that get a block
ASSERTION_LINES = 3  # lines of a test's assertion
LINE_WIDTH = 200  # characters of a report line
NO_TEST_LINES = 20  # lines of a failure that names no test


def cut(line: str) -> str:
    return line[:LINE_WIDTH]


def head(text: str) -> list[str]:
    return [cut(line) for line in text.splitlines() if line.strip()][:NO_TEST_LINES]


def test_name(case: ET.Element) -> tuple[str, str] | None:
    """The test's file and name, or None for a failure that names no test."""
    classname, name = case.get("classname", ""), case.get("name", "")
    path = case.get("file")
    if path is None:
        # vitest: the classname is the test file's path.
        if not os.path.isfile(classname) or name == classname:
            return None
        return classname, name
    # pytest: the classname is the file's module path, then the test's class.
    if not classname:
        return None
    module = path.removesuffix(".py").replace("/", ".")
    cls = classname.removeprefix(module).lstrip(".")
    return path, "::".join([*filter(None, cls.split(".")), name])


def assertion(path: str, failure: ET.Element) -> list[str]:
    text = failure.text or ""
    message = [line.strip() for line in (failure.get("message") or text).splitlines() if line.strip()]
    # The test's own line: the first frame in its file.
    at = re.search(r"(?<![\w./-])" + re.escape(path) + r":(\d+)", text)
    if at:
        where = f"{path}:{at.group(1)}"
        message = [f"{where}: {message[0]}", *message[1:]] if message else [where]
    return [cut("  " + line) for line in message[:ASSERTION_LINES]]


def report(xml: str, log: str) -> list[str]:
    try:
        cases = ET.parse(xml).getroot().iter("testcase")
    except (OSError, ET.ParseError):
        cases = iter(())
    no_test: list[str] = []
    failed: list[tuple[str, str, list[str]]] = []
    for case in cases:
        failure = case.find("failure")
        if failure is None:
            failure = case.find("error")
        if failure is None:
            continue
        named = test_name(case)
        if named is None:
            no_test += head(failure.text or failure.get("message") or "")
            continue
        failed.append((*named, assertion(named[0], failure)))
    if not failed and not no_test:
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                return head(f.read())
        except OSError:
            return []
    out = list(no_test)
    failed.sort(key=lambda t: (t[0], t[1]))
    for path, name, lines in failed[:MAX_TESTS]:
        out += [cut(f"FAIL {path} {name}"), *lines]
    if len(failed) > MAX_TESTS:
        out.append(f"… {len(failed) - MAX_TESTS} more failed tests")
    return out


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: python3 -I failed-tests.py <report.xml> <log>", file=sys.stderr)
        return 2
    for line in report(sys.argv[1], sys.argv[2]):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
