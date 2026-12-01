from types import SimpleNamespace

import pytest

from ansible_rulebook.ao_workflow_runner import AOWorkflowRunner
from ansible_rulebook.app import validate_actions, validate_ao_params
from ansible_rulebook.common import StartupArgs
from ansible_rulebook.exception import InvalidUrlException


@pytest.fixture
def ao_runner(monkeypatch):
    """Runner of the app that does not pick up EDA_AO_* from the env."""
    for name in (
        "EDA_AO_URL",
        "EDA_AO_CLIENT_ID",
        "EDA_AO_CLIENT_SECRET",
        "EDA_AO_SSL_VERIFY",
    ):
        monkeypatch.delenv(name, raising=False)
    runner = AOWorkflowRunner()
    monkeypatch.setattr("ansible_rulebook.app.ao_workflow_runner", runner)
    return runner


def test_validate_ao_params_configures_the_runner(ao_runner):
    validate_ao_params(
        StartupArgs(
            ao_url="https://ao.example.com",
            ao_ssl_verify="no",
            ao_client_id="the-id",
            ao_client_secret="the-secret",
        )
    )

    assert ao_runner.host == "https://ao.example.com/"
    assert ao_runner.verify_ssl == "no"
    assert ao_runner.client_id == "the-id"
    assert ao_runner.client_secret == "the-secret"


def test_validate_ao_params_keeps_defaults_when_not_given(ao_runner):
    validate_ao_params(
        StartupArgs(ao_url="https://ao.example.com", ao_client_id="only-id")
    )

    assert ao_runner.host == "https://ao.example.com/"
    assert ao_runner.verify_ssl == "yes"
    assert ao_runner.client_id == ""
    assert ao_runner.client_secret == ""


@pytest.mark.parametrize(
    "url", ["ao.example.com", "ftp://ao.example.com", "https://"]
)
def test_validate_ao_params_rejects_an_invalid_url(ao_runner, url):
    startup_args = StartupArgs(ao_url=url)
    with pytest.raises(InvalidUrlException):
        validate_ao_params(startup_args)

    assert ao_runner.host == "/"


def test_validate_ao_params_without_url_changes_nothing(ao_runner):
    validate_ao_params(StartupArgs(ao_client_id="id", ao_client_secret="s"))

    assert ao_runner.host == "/"
    assert ao_runner.client_id == ""


def _startup_args_with_actions(*action_names):
    actions = [
        SimpleNamespace(action=name, action_args={}) for name in action_names
    ]
    rule = SimpleNamespace(name="r1", actions=actions)
    return StartupArgs(rulesets=[SimpleNamespace(rules=[rule])])


def test_validate_actions_requires_ao_check_for_ao_actions():
    startup_args = _startup_args_with_actions("run_ao_workflow")

    validate_actions(startup_args)

    assert startup_args.check_ao_connection is True
    assert startup_args.check_controller_connection is False


def test_validate_actions_skips_ao_check_for_other_actions():
    startup_args = _startup_args_with_actions("debug", "print_event")

    validate_actions(startup_args)

    assert startup_args.check_ao_connection is False
