"""Reject missing cases, skips, expected failures and empty JUnit reports."""
import re
import sys
from pathlib import Path

from defusedxml.ElementTree import parse

root = parse(sys.argv[1])
if re.search(r"\bskipped\b", Path(sys.argv[2]).read_text(), re.IGNORECASE):
    sys.exit("Skipped tests in the real-targets log")
for suite in root.iter("testsuite"):
    if any(int(suite.get(k, "0")) for k in ("errors", "failures", "skipped")):
        sys.exit("Real target suite did not pass cleanly")

cases = list(root.iter("testcase"))
if any(node.tag in {"skipped", "failure", "error"} for case in cases for node in case):
    sys.exit("Non-passing real target case")


def names(*modules):
    return {case.get("name") for case in cases if case.get("classname", "").endswith(modules)}


ssh = names("test_real_openssh")
expected = {"test_standard_shell[" + case + "]" for case in ("01-bash", "02-dash", "03-motd", "04-color")}
expected.update({"test_05_command_output_attribution_sequence", "test_06_raw_pty_and_release",
                 "test_07_unreachable_host_bounded_failure", "test_08_auth_failure_bounded_and_redacted"})
if expected - ssh or "test_keycloak_signed_assertion_login" not in names("test_real_keycloak"):
    sys.exit("Missing F2 or IdP tests")
if len(names("test_saml_keycloak_acceptance", "test_saml_xsw_defense")) < 24:
    sys.exit("Missing S1 tests")
if len(names("test_w4_grant_usage_policy", "test_w4_session_grant_consumption", "test_w4_graphical_grant_usage")) < 12:
    sys.exit("Missing F1/S6 tests")
if len(names("test_real_openssh_proxy_gateway")) < 4:
    sys.exit("Missing W6-01 native SSH gateway tests")
