"""``@bug(raises=...)`` must match the very class the test passed in.

The marker used to keep only the class *name* and evaluate it among names imported
from requests / selenium / playwright, so built-in ``ConnectionError`` and
``TimeoutError`` were replaced with the library classes of the same name, and
project-specific exceptions failed the whole collection with ``NameError``.
"""

import os
from pathlib import Path

import pytest
from _pytest.mark import Mark

from pytest_jira_xfail.annotations import bug
from pytest_jira_xfail.jira_helper import _get_bug_matchers
from pytest_jira_xfail.xfail_plugin import _hard_error_is_expected


class MyAppError(Exception):
    pass


class _FakeItem:
    def __init__(self, markers):
        self.own_markers = markers


def _matched_type(marker):
    [(exc_type, _, _)] = _get_bug_matchers(_FakeItem([marker]))
    return exc_type


@pytest.mark.parametrize("exc", [AssertionError, ConnectionError, TimeoutError, KeyError, MyAppError])
def test_marker_keeps_the_exception_class(exc):
    marker = bug("PN-1", raises=exc).mark
    assert _matched_type(marker) is exc
    assert _hard_error_is_expected(exc("boom"), _get_bug_matchers(_FakeItem([marker])))


def test_allure_still_gets_the_exception_name():
    marker = bug("PN-1", raises=MyAppError).mark
    assert marker.args == ("PN-1", "MyAppError")
    assert marker.kwargs["label_type"] == "bug"


def test_subclass_of_the_expected_error_matches():
    marker = bug("PN-1", raises=OSError).mark
    assert _hard_error_is_expected(ConnectionError("down"), _get_bug_matchers(_FakeItem([marker])))
    assert not _hard_error_is_expected(ValueError("x"), _get_bug_matchers(_FakeItem([marker])))


# ---------------------------------------------------------------- markers with a name only


def _legacy(name):
    """A marker written by hand: allure.label("bug", key, "<name>") / an older plugin version."""
    return Mark(name="allure_label", args=("PN-1", name), kwargs={"label_type": "bug"})


@pytest.mark.parametrize("exc", [AssertionError, ConnectionError, TimeoutError])
def test_name_only_marker_prefers_builtins(exc):
    assert _matched_type(_legacy(exc.__name__)) is exc


def test_name_only_marker_finds_library_exceptions():
    selenium = pytest.importorskip("selenium.common.exceptions")
    assert _matched_type(_legacy("NoSuchElementException")) is selenium.NoSuchElementException


def test_name_only_marker_with_an_unknown_name_explains_the_fix():
    with pytest.raises(ValueError, match=r'Unknown exception "NoSuchThing".*raises=NoSuchThing'):
        _matched_type(_legacy("NoSuchThing"))


# ---------------------------------------------------------------- end to end


@pytest.fixture
def importable(monkeypatch):
    import pytest_jira_xfail

    root = str(Path(pytest_jira_xfail.__file__).resolve().parent.parent)
    monkeypatch.setenv("PYTHONPATH", root + os.pathsep + os.environ.get("PYTHONPATH", ""))


def test_builtin_and_custom_errors_end_to_end(pytester, importable):
    pytester.makeconftest("""
import pytest
from pytest_jira_xfail.jira_helper import PytestJiraHelper


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    jira = PytestJiraHelper.__wrapped__("http://jira.test", "user", "token")
    jira._check_if_issue_open = lambda key: key == "PN-1"
    jira.process_linked_jira_issues(items)
""")
    pytester.makepyfile("""
from pytest_jira_xfail.annotations import bug


class MyAppError(Exception):
    pass


@bug("PN-1", raises=TimeoutError)
def test_builtin_timeout():
    raise TimeoutError("slow")


@bug("PN-1", raises=ConnectionError)
def test_builtin_connection_error():
    raise ConnectionError("refused")


@bug("PN-1", raises=MyAppError)
def test_custom_error():
    raise MyAppError("known bug")


@bug("PN-1", raises=MyAppError)
def test_other_error_is_a_real_failure():
    raise KeyError("new problem")
""")
    # --strict-markers: the "issue" marker the plugin adds must be registered
    result = pytester.runpytest_subprocess("-p", "no:playwright", "--strict-markers")
    result.assert_outcomes(xfailed=3, failed=1)
    result.stdout.fnmatch_lines(["*FAILED*test_other_error_is_a_real_failure*"])
