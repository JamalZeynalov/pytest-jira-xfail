import builtins
import importlib
from typing import List

import pytest
from jira import JIRA
from singleton_decorator import singleton

from pytest_jira_xfail.xfail_plugin import (
    MATCHERS_ATTR,
    register_error_contains_plugin,
)

# Where to look for an exception given by name only (a marker written by hand or by
# an older version of the plugin). Built-ins first, so "TimeoutError" and
# "ConnectionError" mean the built-in classes. Libraries are optional.
_EXCEPTION_MODULES = (
    "selenium.common.exceptions",
    "playwright.sync_api",
    "requests.exceptions",
)


@singleton
class PytestJiraHelper:
    def __init__(
        self,
        jira_url: str,
        jira_username: str,
        jira_api_token: str,
        resolved_statuses: list = None,
    ):
        """

        :param jira_url: Specify your Jira URL
        :param jira_username:
        :param jira_api_token:
        :param resolved_statuses:
        """
        self.__jira_url = jira_url
        self.__jira_username = jira_username
        self.__jira_api_token = jira_api_token
        self.__custom_resolved_statuses = resolved_statuses
        self.parsed_issues: set = set()
        self.open_issues: set = set()
        self.__jira_client = None

    @property
    def _resolved_statuses(self):
        statuses = ["Done", "Closed"]
        if self.__custom_resolved_statuses:
            statuses = self.__custom_resolved_statuses

        return statuses

    @property
    def _client(self):
        # One client per session: creating it also requests the server info.
        if self.__jira_client is None:
            self.__jira_client = JIRA(
                {"server": self.__jira_url},
                basic_auth=(self.__jira_username, self.__jira_api_token),
            )
        return self.__jira_client

    def __is_issue_resolved(self, issue_key: str) -> bool:
        status = self._client.issue(issue_key).fields.status.name
        return status in self._resolved_statuses

    def __process_issue(self, issue_key: str):
        if issue_key not in self.parsed_issues:
            self.parsed_issues.add(issue_key)

            if not self.__is_issue_resolved(issue_key):
                self.open_issues.add(issue_key)

    def _check_if_issue_open(self, issue_key: str) -> bool:
        """Check if JIRA issue is actual/open

        Parameters
        ----------
        issue_key: Jira issue key including a project (e.g. "AP-123")
        """
        self.__process_issue(issue_key)
        return issue_key in self.open_issues

    def _get_issue_link(self, issue_key: str) -> str:
        """Get the issue full link

        Parameters
        ----------
        issue_key: Jira issue key including a project (e.g. "AP-123")
        """
        return f"{self.__jira_url}/browse/{issue_key}"

    def process_linked_jira_issues(self, items):
        """Process all Jira issues linked to tests (items) selected to run.
        Issues statuses will be defined and recorded.

        :param items: Current PyTest session items (tests)
        """

        for item in items:
            _add_allure_issue_labels(item)
            matchers = _get_bug_matchers(item)
            open_issues = []
            # The test is executed unless at least one open bug is marked run=False.
            run = True
            for mark in _get_bug_markers(item):
                key = mark.args[0]
                if self._check_if_issue_open(key):
                    open_issues.append(key)
                    if not mark.kwargs.get("run", True):
                        run = False

            if open_issues:
                links = "\n".join(self._get_issue_link(x) for x in open_issues)
                xfail_message = (
                    f"The test is skipped because of open issues:\n{links}\n"
                )

                # NOTE: we deliberately do NOT pass ``raises=`` here. Doing so
                # makes pytest-check classify soft-assertion failures by string
                # matching the rendered traceback for the exception name, which is
                # environment/xdist-dependent and thus non-deterministic (see
                # issue #3). Instead the expected exception type is enforced by our
                # own runtime refiner via real ``isinstance`` checks.
                mark = pytest.mark.xfail(reason=xfail_message, run=run)
                item.add_marker(mark)
                # Registered first, so runs with --strict-markers don't fail on it.
                item.session.config.addinivalue_line(
                    "markers", "issue: the test is linked to an open Jira issue"
                )
                item.add_marker(pytest.mark.issue)

                # Always enforce the expected exception type(s) (and any
                # ``error_contains`` substrings) in the runtime refiner.
                setattr(item, MATCHERS_ATTR, matchers)
                register_error_contains_plugin(item.session.config)

    @staticmethod
    def get_all_linked_issues(items) -> List[str]:
        """Get keys of all Jira issues linked to tests  selected to run (as @bug or @issue)

        Parameters
        ----------
        :param items: Current PyTest session items (tests)
        """
        all_linked_issues = set()
        for item in items:
            bugs_labels = _get_bug_markers(item)
            issues_labels = list(
                filter(
                    lambda x: x.kwargs.get("label_type") == "issue", item.own_markers
                )
            )
            issues_keys = [x.args[0] for x in bugs_labels + issues_labels]
            all_linked_issues.update(issues_keys)

        return list(all_linked_issues)


def _get_bug_markers(item):
    """Get all @bug markers attached to the current test"""
    return list(
        filter(lambda x: x.kwargs.get("label_type") == "bug", item.own_markers)
    )


def _add_allure_issue_labels(item):
    """Add 'issue' label to the Allure report"""
    issues_labels = _get_bug_markers(item)
    issues_keys = [x.args[0] for x in issues_labels]
    for issue_key in issues_keys:
        item.own_markers.append(
            pytest.mark.allure_label(issue_key, label_type="issue").mark
        )

    return issues_keys


def _normalize_error_contains(value):
    """Normalize the ``error_contains`` value to a list of substrings or None"""
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    return list(value)


def _get_bug_matchers(item):
    """Get the error matchers attached to the current test.

    Returns a list of ``(exception_type, substrings_or_None, case_sensitive)``
    tuples, one per @bug marker, where ``substrings`` is a list of expected
    message substrings (or None when only the exception type should be matched).
    """
    matchers = []
    for mark in _get_bug_markers(item):
        exc_type = mark.kwargs.get("raises")
        if not (isinstance(exc_type, type) and issubclass(exc_type, BaseException)):
            exc_type = _exception_by_name(mark.args[1], mark.args[0])
        substrings = _normalize_error_contains(mark.kwargs.get("error_contains"))
        case_sensitive = mark.kwargs.get("case_sensitive", True)
        matchers.append((exc_type, substrings, case_sensitive))
    return matchers


def _exception_by_name(name: str, issue_key: str) -> type:
    """Find an exception class by its name: built-ins first, then optional libraries."""
    candidates = [builtins]
    for module_name in _EXCEPTION_MODULES:
        try:
            candidates.append(importlib.import_module(module_name))
        except ImportError:
            continue
    for module in candidates:
        found = getattr(module, name, None)
        if isinstance(found, type) and issubclass(found, BaseException):
            return found
    raise ValueError(
        f'Unknown exception "{name}" in the bug marker of {issue_key}. '
        f'Pass the class itself: @bug("{issue_key}", raises={name})'
    )
