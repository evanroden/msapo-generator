"""CI failure annotations: what agents without a local test run can read."""
from conftest import github_failure_annotation


def test_annotation_names_file_line_test_and_last_failure_line():
    line = github_failure_annotation(
        "tests/test_example.py", 41, "tests/test_example.py::test_total (call)",
        "def test_total():\n>       assert total() == 3\nE       assert 2 == 3")
    assert line == ("::error file=tests/test_example.py,line=42,"
                    "title=tests/test_example.py%3A%3Atest_total (call)::assert 2 == 3")


def test_annotation_escapes_workflow_command_characters():
    line = github_failure_annotation("tests/a,b.py", None, "x: y, z", "100% sure\r\nwrong")
    assert line.startswith("::error file=tests/a%2Cb.py,line=1,title=x%3A y%2C z::")
    assert line.endswith("::wrong")
    assert "\n" not in line and "\r" not in line
    assert github_failure_annotation("t.py", 0, "t", "")[-len("::failed"):] == "::failed"
    several = github_failure_annotation("t.py", 0, "t", ">   assert f()\nE   AssertionError: why\nE   assert 1 == 2\nt.py:3: AssertionError")
    assert several.endswith("::AssertionError: why%0Aassert 1 == 2")
    assert "%25" in github_failure_annotation("t.py", 0, "t", "50% done")
