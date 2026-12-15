"""Validate Bench observations against host-selected tests. Cell-authored XML is not attestation."""

import re
from xml.etree import ElementTree as ET
from xml.parsers import expat


MAX_XML_BYTES = 1024 * 1024
_COUNTS = {"tests", "errors", "failures", "skipped"}
_SUITE_ATTRS = _COUNTS | {"disabled", "name", "time", "timestamp"}
# For each element, its legal parents and attributes. No descendant searches or ignored wrappers.
_SCHEMA = {
    "testsuites": ((None,), _SUITE_ATTRS),
    "testsuite": ((None, "testsuites"), _SUITE_ATTRS | {"file"}),
    "testcase": (("testsuite",), {"classname", "name", "file", "line", "time", "timestamp"}),
    "failure": (("testcase",), {"type", "message"}),
    "system-out": (("testsuite", "testcase"), set()),
    "system-err": (("testsuite", "testcase"), set()),
}
_CLASS = re.compile(r"(?:[A-Za-z_]\w*\.)+(?:test_\w+|[A-Za-z_]\w*_test)\.[A-Za-z_]\w*", re.ASCII)
_METHOD = re.compile(r"test_\w+", re.ASCII)
_FRAME = re.compile(r'  File "([^"\n]+)", line [1-9][0-9]*, in (\w+)', re.ASCII)


def junit_documents(xml_bytes: bytes, *, limit: int = MAX_XML_BYTES) -> list[bytes]:
    """Split one bounded Bench output file into complete, nonempty category reports."""
    if type(xml_bytes) is not bytes or not 0 < len(xml_bytes) <= limit:
        raise ValueError("empty or oversized Bench XML")
    reports = []
    remaining = xml_bytes

    def element(name, _attrs):
        nonlocal root, has_case
        if root is None:
            root = name
        if name == "testcase":
            has_case = True

    def reject_dtd(*_):
        raise ValueError("unsupported Bench XML doctype")

    # Pinned discovery classifies an app's tests as unit, integration, legacy or unspecified.
    while remaining:
        if len(reports) == 4:
            raise ValueError("too many Bench category reports")
        root, has_case = None, False
        parser = expat.ParserCreate("UTF-8")
        parser.StartElementHandler, parser.StartDoctypeDeclHandler = element, reject_dtd
        end = len(remaining)
        try:
            parser.Parse(remaining, True)
        except expat.ExpatError as exc:
            # Only a new reporter declaration *after* a complete root starts a category.
            # Expat locates it, so declaration-like text in a comment or CDATA cannot split a report.
            end = parser.ErrorByteIndex
            if (exc.code != expat.errors.codes[expat.errors.XML_ERROR_JUNK_AFTER_DOC_ELEMENT]
                    or remaining[end:end + 6] != b"<?xml "):
                raise ValueError("malformed Bench XML") from None
        if root not in ("testsuite", "testsuites") or not has_case:
            raise ValueError("missing Bench suite or testcase")
        reports.append(remaining[:end])
        remaining = remaining[end:]
    return reports


def _read(xml_bytes: bytes) -> ET.Element:
    if type(xml_bytes) is not bytes or not 0 < len(xml_bytes) <= MAX_XML_BYTES:
        raise ValueError("empty or oversized Bench XML")
    tree = ET.TreeBuilder()
    stack = []

    def reject(*_):
        raise ValueError("unsupported Bench XML markup")

    def declaration(version, encoding, _):
        if version != "1.0" or (encoding and encoding.upper() != "UTF-8"):
            reject()

    def start(tag, attrs):
        rule = _SCHEMA.get(tag)
        if not rule or (stack[-1] if stack else None) not in rule[0] or not attrs.keys() <= rule[1]:
            reject()
        tree.start(tag, attrs)
        stack.append(tag)

    def end(tag):
        stack.pop()
        tree.end(tag)

    def text(data):
        if stack and stack[-1] == "failure":
            tree.data(data)
        elif data.strip() and (not stack or stack[-1] not in ("system-out", "system-err")):
            reject()

    # Reject DTDs before entity expansion or external resolution; keep ordinary XML escapes/CDATA.
    parser = expat.ParserCreate("UTF-8")
    parser.XmlDeclHandler = declaration
    parser.StartDoctypeDeclHandler = parser.ProcessingInstructionHandler = reject
    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, text
    try:
        parser.Parse(xml_bytes, True)
    except expat.ExpatError:
        raise ValueError("malformed Bench XML") from None
    return tree.close()


def _counts(node: ET.Element, tests: int, failures: int) -> None:
    for key, n in {"tests": tests, "failures": failures, "errors": 0, "skipped": 0, "disabled": 0}.items():
        # Bench emits all four counts per suite, but no rollup on its testsuites envelope.
        if (key in node.attrib or (node.tag == "testsuite" and key in _COUNTS)) and node.get(key) != str(n):
            raise ValueError("inconsistent Bench summary")


def _module_path(path: str, relative: str) -> bool:
    # Bench mounts the app checkout under apps/<app>, not just any directory with this basename.
    installed = "apps/" + relative.partition("/")[0] + "/" + relative
    return path in (relative, installed) or (path.startswith("/") and path.endswith("/" + installed)
                                            and not {"", ".", ".."}.intersection(path[1:].split("/")))


def _assertion(failure: ET.Element, case: ET.Element, relative: str) -> None:
    # xmlrunner trims unittest internals. Require the selected method as the sole reported
    # frame; a helper, setup/teardown, import or chained exception is not this red witness.
    lines = (failure.text or "").strip("\n").splitlines()
    frame = _FRAME.fullmatch(lines[1]) if len(lines) >= 3 else None
    if (failure.get("type") != "AssertionError" or not frame or lines[0] != "Traceback (most recent call last):"
            or frame[2] != case.get("name") or not _module_path(frame[1], relative)
            or (case.get("file", "").startswith("/") and frame[1] != case.get("file"))
            or any(line.lstrip().startswith(('File "', "Traceback (")) for line in lines[2:])):
        raise ValueError("expected an assertion traceback from the selected Bench test")
    i = 2
    while i < len(lines) and (not lines[i] or lines[i].startswith("    ")):
        i += 1
    kind, sep, detail = "\n".join(lines[i:]).partition(": ")
    message = failure.get("message")
    if (kind != "AssertionError" or (sep and not detail)
            or (message != detail if message is not None else "\n" in detail)):
        raise ValueError("inconsistent Bench assertion result")


def _verify_document(root: ET.Element, expected: set[str], seen: set[str], *, red: bool) -> None:
    count = 0
    for suite in (root if root.tag == "testsuites" else [root]):
        cases = suite.findall("testcase")
        if not cases:
            raise ValueError("empty Bench suite")
        count += len(cases)
        _counts(suite, len(cases), len(cases) if red else 0)
        # Bench labels class suites with their dotted class and a timestamp. An opaque
        # suite label supplies no case identity, but a qualified label must not contradict it.
        label = re.sub(r"-[0-9]{14}\Z", "", suite.get("name", ""))
        declared_class = label if "." in label else None
        for case in cases:
            cls, name = case.get("classname", ""), case.get("name", "")
            node_id = f"{cls}.{name}"
            if (not _CLASS.fullmatch(cls) or not _METHOD.fullmatch(name)
                    or node_id not in expected or node_id in seen):
                raise ValueError("unexpected or duplicate Bench test")
            seen.add(node_id)
            relative = cls.rsplit(".", 1)[0].replace(".", "/") + ".py"
            if ((declared_class is not None and declared_class != cls)
                    or suite.get("file", relative) != relative
                    or not _module_path(case.get("file", relative), relative)):
                raise ValueError("inconsistent Bench class or file")
            failures = case.findall("failure")
            if len(failures) != int(red):
                raise ValueError("unexpected Bench test outcome")
            if red:
                _assertion(failures[0], case, relative)
    if root.tag == "testsuites":
        _counts(root, count, count if red else 0)


def _verify(xml_bytes: bytes, exit_code: int, expected: set[str], *, red: bool) -> None:
    if type(exit_code) is not int or exit_code != int(red):
        raise ValueError("unexpected Bench exit code")
    if not expected:
        raise ValueError("empty expected Bench test inventory")
    seen = set()
    for doc in junit_documents(xml_bytes):
        _verify_document(_read(doc), expected, seen, red=red)
    if seen != expected:
        raise ValueError("incomplete Bench test inventory")


def passing_suite(xml_bytes: bytes, exit_code: int, expected: set[str]) -> None:
    """Require one clean pass per expected dotted test ID, and no other cases."""
    _verify(xml_bytes, exit_code, expected, red=False)


def failing_witness(xml_bytes: bytes, exit_code: int, expected_id: str) -> None:
    """Require one selected test's assertion failure, not a missing app or infrastructure error."""
    _verify(xml_bytes, exit_code, {expected_id}, red=True)
