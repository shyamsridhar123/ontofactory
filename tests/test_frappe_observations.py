"""Bench evidence, with the expected inventory and process exit supplied by the host."""

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from ontofactory.adapters.frappe.frappe_observations import failing_witness, passing_suite


CLASS = "sample_app.setup.test_widgets.TestWidgets"
OTHER_CLASS = "sample_app.setup.test_stock.TestStock"
METHOD = "test_count"
SELECTED = f"{CLASS}.{METHOD}"
FILE = "/home/bench/apps/sample_app/sample_app/setup/test_widgets.py"
MESSAGE = "3 != 4"
FRAME = f'  File "{FILE}", line 17, in {METHOD}'
TRACE = f"Traceback (most recent call last):\n{FRAME}\n    self.assertEqual(\n        total, 4)\nAssertionError: {MESSAGE}\n"


def report(*suites, red=False):
    root = ET.Element("testsuites")
    for cls, methods in suites or [(CLASS, [METHOD])]:
        module = cls.rsplit(".", 1)[0].replace(".", "/") + ".py"
        suite = ET.SubElement(root, "testsuite", name=cls + "-20260102030405", file=module,
                              tests=str(len(methods)), errors="0", skipped="0", failures=str(int(red)))
        for name in methods:
            case = ET.SubElement(suite, "testcase", classname=cls, name=name,
                                 file="/home/bench/apps/sample_app/" + module, line="12", time="0.5",
                                 timestamp="2026-01-02T03:04:05")
            if red:
                ET.SubElement(case, "failure", type="AssertionError", message=MESSAGE).text = TRACE
    return root


def xml(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def green(root):
    passing_suite(xml(root), 0, {SELECTED})


def red(root):
    failing_witness(xml(root), 1, SELECTED)


def test_head_requires_all_and_only_expected_cases_across_suites():
    root = report((CLASS, ["test_price", METHOD]), (OTHER_CLASS, ["test_stock"]))
    expected = {SELECTED, f"{CLASS}.test_price", f"{OTHER_CLASS}.test_stock"}
    root.attrib.update(tests="3", errors="0", failures="0", skipped="0")
    # Captured text, including escaped markup, is data, never another observation.
    ET.SubElement(root[0][0], "system-out").text = "a < b & c; <failure/>"
    assert passing_suite(xml(root), 0, expected) is None
    assert expected == {SELECTED, f"{CLASS}.test_price", f"{OTHER_CLASS}.test_stock"}
    for wrong in (set(), expected - {SELECTED}, expected | {f"{CLASS}.test_extra"}):
        with pytest.raises(ValueError):
            passing_suite(xml(root), 0, wrong)


def test_stock_xmlrunner_documented_cases_across_bench_categories():
    # Captured from the pinned Frappe reporting loop with unittest-xml-reporting 3.2.0:
    # one UnitTestCase and one plain TestCase, same module and method, no database hooks.
    stream = (Path(__file__).parent / "fixtures/frappe_bench_categories.xml").read_bytes()
    expected = {f"sample_app.test_prices.{cls}.test_total" for cls in ("RetailPrices", "WholesalePrices")}
    passing_suite(stream, 0, expected)
    for wrong in (expected - {min(expected)}, expected | {SELECTED}):
        with pytest.raises(ValueError):
            passing_suite(stream, 0, wrong)


def test_rollups_are_local_to_each_document_but_ids_are_unique_across_documents():
    first, second = report(), report((OTHER_CLASS, [METHOD, "test_price"]))
    expected = {SELECTED, f"{OTHER_CLASS}.{METHOD}", f"{OTHER_CLASS}.test_price"}
    first.set("tests", "1")
    second.set("tests", "2")
    passing_suite(xml(first) + xml(second), 0, expected)
    for level in (second, second[0]):
        level.set("tests", "3")  # Stream total, not this category's count.
        with pytest.raises(ValueError):
            passing_suite(xml(first) + xml(second), 0, expected)
        level.set("tests", "2")
    with pytest.raises(ValueError):
        passing_suite(xml(first) + xml(second) + xml(first), 0, expected)


def test_comments_and_output_are_not_category_boundaries_or_witnesses():
    root = report()
    case = root[0][0]
    case.append(ET.Comment('Example: <?xml version="1.0"?><failure/>'))
    ET.SubElement(case, "system-out").text = "example-output"
    payload = xml(root).replace(b"example-output", b'<![CDATA[<?xml version="1.0"?><testsuites/>]]>')
    passing_suite(payload, 0, {SELECTED})
    root[0].set("failures", "1")
    with pytest.raises(ValueError):
        failing_witness(xml(root), 1, SELECTED)


@pytest.mark.parametrize("tail", [
    b"extra text", b'<?xml version="1.0"?><testsuites>',
    b'<?xml version="1.0"?><testsuites/>',
])
def test_valid_first_category_does_not_hide_trailing_data_or_an_empty_category(tail):
    with pytest.raises(ValueError):
        passing_suite(xml(report()) + tail, 0, {SELECTED})


@pytest.mark.parametrize("markup", [b'<!DOCTYPE testsuites>', b'<?unwanted instruction?>'])
def test_later_categories_do_not_bypass_markup_checks(markup):
    second = xml(report((OTHER_CLASS, [METHOD]))).replace(b"<testsuites>", markup + b"<testsuites>")
    with pytest.raises(ValueError):
        passing_suite(xml(report()) + second, 0, {SELECTED, f"{OTHER_CLASS}.{METHOD}"})


def test_pinned_category_and_total_byte_limits():
    docs = [xml(report((CLASS, [f"test_{i}"]))) for i in range(5)]
    expected = {f"{CLASS}.test_{i}" for i in range(4)}
    passing_suite(b"".join(docs[:4]), 0, expected)
    with pytest.raises(ValueError, match="too many"):
        passing_suite(b"".join(docs), 0, expected | {f"{CLASS}.test_4"})
    with pytest.raises(ValueError, match="oversized"):
        passing_suite(docs[0].ljust(1024 * 1024) + docs[1], 0, {f"{CLASS}.test_0", f"{CLASS}.test_1"})


def test_selected_is_red_only_on_base_and_green_only_on_head():
    base = xml(report(red=True)).replace(TRACE.encode(), b"<![CDATA[" + TRACE.encode() + b"]]>")
    head = xml(report())
    assert b"<![CDATA[" in base
    assert failing_witness(base, 1, SELECTED) is None
    assert passing_suite(head, 0, {SELECTED}) is None
    with pytest.raises(ValueError):
        passing_suite(base, 0, {SELECTED})
    with pytest.raises(ValueError):
        failing_witness(head, 1, SELECTED)
    with pytest.raises(ValueError):
        failing_witness(base + base, 1, SELECTED)


def test_module_and_method_bind_the_witness_even_without_optional_metadata():
    cls = "sample_app.widget_test.TestWidget"
    root = report((cls, [METHOD]), red=True)
    suite, case, failure = root[0], root[0][0], root[0][0][0]
    del suite.attrib["name"], suite.attrib["file"], case.attrib["file"], failure.attrib["message"]
    failure.text = TRACE.replace(FILE, "sample_app/widget_test.py").replace(": " + MESSAGE, "")
    assert failing_witness(xml(root), 1, f"{cls}.{METHOD}") is None


def test_standalone_suite_still_requires_matching_counts():
    suite = report()[0]
    assert green(suite) is None
    suite.set("tests", "2")
    with pytest.raises(ValueError):
        green(suite)


@pytest.mark.parametrize("wrong", [FILE.replace("/apps/sample_app/", "/apps/other_app/"),
                                   FILE.replace("/home/bench/apps/sample_app/", "/tmp/shadow/")])
def test_matching_absolute_file_and_frame_outside_installed_app_are_not_the_witness(wrong):
    root = report(red=True)
    root[0][0].set("file", wrong)
    root[0][0][0].text = TRACE.replace(FILE, wrong)
    with pytest.raises(ValueError):
        red(root)


def test_multiline_assertion_detail_must_match_the_failure_message():
    root = report(red=True)
    failure = root[0][0][0]
    detail = "counts differ:\n- 3\n+ 4"
    failure.set("message", detail)
    failure.text = TRACE.replace(MESSAGE, detail)
    assert red(root) is None
    del failure.attrib["message"]
    with pytest.raises(ValueError):
        red(root)


@pytest.mark.parametrize("exit_code", [1, 2, -1, 137, False, 0.0, None])
def test_head_requires_actual_integer_exit_zero(exit_code):
    with pytest.raises(ValueError):
        passing_suite(xml(report()), exit_code, {SELECTED})


@pytest.mark.parametrize("exit_code", [0, 2, -1, 137, True, 1.0, None])
def test_base_requires_actual_integer_exit_one(exit_code):
    with pytest.raises(ValueError):
        failing_witness(xml(report(red=True)), exit_code, SELECTED)


@pytest.mark.parametrize("across_suites", [False, True])
def test_duplicate_is_not_equivalent_to_one_pass(across_suites):
    root = report((CLASS, [METHOD]), (CLASS, [METHOD])) if across_suites else report((CLASS, [METHOD, METHOD]))
    with pytest.raises(ValueError):
        green(root)


@pytest.mark.parametrize(("classname", "name"), [
    (OTHER_CLASS, METHOD), (CLASS, "test_other"), ("", SELECTED),
    (CLASS.rsplit(".", 1)[0], "TestWidgets." + METHOD), (CLASS, "setUpClass"),
])
def test_wrong_or_ambiguously_split_case_id(classname, name):
    root = report()
    root[0][0].attrib.update(classname=classname, name=name)
    with pytest.raises(ValueError):
        green(root)


@pytest.mark.parametrize("field", ["tests", "errors", "failures", "skipped"])
def test_suite_requires_each_count(field):
    root = report()
    del root[0].attrib[field]
    with pytest.raises(ValueError):
        green(root)


@pytest.mark.parametrize("level", ["suite", "root"])
@pytest.mark.parametrize(("field", "value"), [
    ("tests", "2"), ("tests", "-1"), ("tests", "+1"), ("tests", "1.0"),
    ("errors", "1"), ("failures", "1"), ("skipped", "1"), ("disabled", "1"),
])
def test_each_summary_must_match_direct_observations(level, field, value):
    root = report()
    (root[0] if level == "suite" else root).set(field, value)
    with pytest.raises(ValueError):
        green(root)


@pytest.mark.parametrize(("parent", "tags"), [
    ("root", ["testcase"]), ("root", ["extension", "testsuite"]),
    ("suite", ["testsuite"]), ("suite", ["failure"]), ("suite", ["system-err", "testsuite"]),
    ("case", ["testcase"]), ("case", ["skipped"]), ("case", ["error"]), ("case", ["failure"]),
    ("case", ["system-out", "failure"]), ("case", ["extension", "skipped"]),
    ("failure", ["error"]), ("failure", ["failure"]), ("failure", ["system-out", "testcase"]),
])
def test_result_markup_cannot_hide_anywhere(parent, tags):
    is_red = parent == "failure"
    root = report(red=is_red)
    node = {"root": root, "suite": root[0], "case": root[0][0]}.get(parent)
    if node is None:
        node = root[0][0][0]
    for tag in tags:
        node = ET.SubElement(node, tag)
    with pytest.raises(ValueError):
        (red if is_red else green)(root)


@pytest.mark.parametrize("changes", ["extra-case", "extra-suite", "second-failure", "green-count",
                                     "error-count", "setup", "type", "wrong-method", "no-trace"])
def test_witness_is_one_failure_of_one_selected_case(changes):
    root = report(red=True)
    suite, case, failure = root[0], root[0][0], root[0][0][0]
    if changes == "extra-case":
        ET.SubElement(suite, "testcase", classname=CLASS, name="test_other")
        suite.set("tests", "2")
    elif changes == "extra-suite":
        root.append(report((OTHER_CLASS, ["test_other"]))[0])
    elif changes == "second-failure":
        case.append(failure)
        suite.set("failures", "2")
    elif changes == "green-count":
        suite.set("failures", "0")
    elif changes == "error-count":
        suite.set("errors", "1")
    elif changes == "setup":
        failure.tag = "error"
        failure.set("type", "ModuleNotFoundError")
        suite.attrib.update(errors="1", failures="0")
    elif changes == "type":
        failure.set("type", "ModuleNotFoundError")
    elif changes == "wrong-method":
        case.set("name", "test_other")
    else:
        failure.text = None
    with pytest.raises(ValueError):
        red(root)


@pytest.mark.parametrize("bad_trace", [
    "AssertionError: " + MESSAGE, TRACE.replace(METHOD, "setUp"), TRACE.replace(METHOD, "tearDownClass"),
    TRACE.replace(METHOD, "<module>"), TRACE.replace("test_widgets.py", "test_stock.py"),
    TRACE.replace("sample_app/setup", "other_app/setup"), TRACE.replace("/apps/", "/../apps/"),
    TRACE.replace(FRAME, FRAME + '\n  File "/tmp/framework.py", line 1, in boot'),
    TRACE.replace(FRAME, FRAME + '\n    File "/tmp/framework.py", line 1, in boot'),
    TRACE.replace(FRAME, '  File "/tmp/framework.py", line 1, in setUp\n' + FRAME),
    TRACE.replace("AssertionError: ", "ModuleNotFoundError: "),
    TRACE.replace("3 != 4", "different reason"),
    "ModuleNotFoundError: service\n\nDuring handling of the above exception:\n\n" + TRACE,
    TRACE + "\nTraceback (most recent call last):\n" + FRAME + "\nAssertionError: " + MESSAGE,
])
def test_failure_label_or_mention_of_the_test_does_not_establish_its_origin(bad_trace):
    root = report(red=True)
    root[0][0][0].text = bad_trace
    with pytest.raises(ValueError):
        red(root)


@pytest.mark.parametrize(("level", "field", "value"), [
    ("case", "status", "skipped"), ("case", "file", "/tmp/other.py"),
    ("suite", "file", "other_app/setup/test_widgets.py"),
    ("suite", "name", CLASS + "Other-20260102030405"),
    ("suite", "xmlns", "urn:sample-untrusted"),
])
def test_contradictory_or_unsupported_metadata_is_not_a_pass(level, field, value):
    root = report()
    (root[0][0] if level == "case" else root[0]).set(field, value)
    with pytest.raises(ValueError):
        green(root)


@pytest.mark.parametrize("payload", [
    b"", b"  ", b"<testsuites>", b"<testsuites/>",
    b'<testsuites><testsuite tests="0" errors="0" failures="0" skipped="0"/></testsuites>',
    b"<other/>",
])
def test_empty_malformed_and_unsupported_reports_are_not_evidence(payload):
    with pytest.raises(ValueError):
        passing_suite(payload, 0, {SELECTED})


def test_size_limit_applies_even_to_an_otherwise_valid_report():
    with pytest.raises(ValueError):
        passing_suite(xml(report()) + b" " * (1024 * 1024), 0, {SELECTED})


@pytest.mark.parametrize("prefix", [
    '<!DOCTYPE testsuites [<!ENTITY x "sensitive-marker">]>',
    '<!DOCTYPE testsuites SYSTEM "file:///sensitive-marker">',
    '<!DOCTYPE testsuites [<!ENTITY % secret SYSTEM "file:///sensitive-marker">%secret;]>',
    '<?hidden sensitive-marker?>', '<?xml version="1.0" encoding="other"?>',
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_declarations_cannot_hide_data_or_expand_entities(prefix, encoding):
    payload = (prefix + ET.tostring(report(), encoding="unicode")).encode(encoding)
    with pytest.raises(ValueError):
        passing_suite(payload, 0, {SELECTED})


def test_validation_never_echoes_report_data(capsys, caplog):
    root = report(red=True)
    root[0][0][0].text = "sensitive-marker"
    with pytest.raises(ValueError) as error:
        red(root)
    assert "sensitive-marker" not in str(error.value)
    assert capsys.readouterr() == ("", "")
    assert not caplog.records
