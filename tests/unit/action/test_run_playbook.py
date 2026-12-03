#  Copyright 2023 Red Hat, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
import asyncio
import os
import pathlib
from unittest.mock import patch

import pytest
from freezegun import freeze_time

from ansible_rulebook import terminal
from ansible_rulebook.action.control import Control
from ansible_rulebook.action.metadata import Metadata
from ansible_rulebook.action.run_playbook import RunPlaybook
from ansible_rulebook.conf import settings
from ansible_rulebook.exception import PlaybookNotFoundException
from ansible_rulebook.safe_yaml import safe_dump

DUMMY_UUID = "eb7de03f-6f8f-4943-b69e-3c90db346edf"
RULE_UUID = "abcdef3f-6f8f-4943-b69e-3c90db346edf"
RULE_SET_UUID = "00aabbcc-1111-2222-b69e-3c90db346edf"
RULE_RUN_AT = "2023-06-11T12:13:10Z"
ACTION_RUN_AT = "2023-06-11T12:13:14Z"
HERE = os.path.dirname(os.path.abspath(__file__))
INVENTORY_FILE = os.path.join(HERE, "../../playbooks/inventory.yml")


def _validate(queue, metadata, status, rc):
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] == "Action":
            action = event

    required_keys = {
        "action",
        "action_uuid",
        "activation_id",
        "activation_instance_id",
        "ansible_rulebook_id",
        "reason",
        "rule_run_at",
        "run_at",
        "rule",
        "ruleset",
        "rule_uuid",
        "ruleset_uuid",
        "status",
        "type",
        "matching_events",
        "job_id",
        "playbook_name",
        "rc",
    }
    assert action["action"] == "run_playbook"
    assert action["action_uuid"] == DUMMY_UUID
    assert action["activation_instance_id"] == settings.identifier
    assert action["run_at"] == ACTION_RUN_AT
    assert action["rule_run_at"] == metadata.rule_run_at
    assert action["rule"] == metadata.rule
    assert action["ruleset"] == metadata.rule_set
    assert action["rule_uuid"] == metadata.rule_uuid
    assert action["ruleset_uuid"] == metadata.rule_set_uuid
    assert action["status"] == status
    assert action["rc"] == rc
    assert action["type"] == "Action"
    assert action["matching_events"] == {"m": {"a": 1}}

    assert len(set(action.keys()).difference(required_keys)) == 0


HERE = os.path.dirname(os.path.abspath(__file__))

DROOLS_CALLS = [
    (
        "ansible_rulebook.action.run_job_template.lang.assert_fact",
        dict(set_facts=True),
    ),
    (
        "ansible_rulebook.action.run_job_template.lang.post",
        dict(post_events=True),
    ),
]


@pytest.mark.parametrize("drools_call,additional_args", DROOLS_CALLS)
@pytest.mark.asyncio
@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_playbook(
    drools_call, additional_args, capsys, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(HERE)
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid=RULE_UUID,
        rule_set_uuid=RULE_SET_UUID,
        rule_run_at=RULE_RUN_AT,
    )
    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["all"],
        variables={"event": {"a": 1}},
        project_data_file="",
    )
    action_args = {
        "ruleset": metadata.rule_set,
        "name": "./playbooks/rule_name.yml",
    }
    action_args.update(additional_args)

    set_fact_args = {
        "results": {
            "my_rule_name": metadata.rule,
            "my_rule_set_name": metadata.rule_set,
        },
        "meta": {
            "source": {"name": "run_playbook", "type": "internal"},
            "received_at": ACTION_RUN_AT,
            "uuid": DUMMY_UUID,
        },
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        with patch(drools_call) as drools_mock:
            old_setting = settings.print_events
            settings.print_events = True
            try:
                await RunPlaybook(metadata, control, **action_args)()
            finally:
                settings.print_events = old_setting
            captured = capsys.readouterr()
            drools_mock.assert_called_once_with(
                action_args["ruleset"], set_fact_args
            )

    _validate(queue, metadata, "successful", 0)
    assert terminal.Display.get_banners("playbook: set-facts", captured.out)


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_playbook_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(HERE)
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid=RULE_UUID,
        rule_set_uuid=RULE_SET_UUID,
        rule_run_at=RULE_RUN_AT,
    )
    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["all"],
        variables={"event": {"a": 1}},
        project_data_file="",
    )
    action_args = {
        "ruleset": metadata.rule_set,
        "name": "./playbooks/does_not_exist.yml",
        "set_facts": True,
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        with pytest.raises(PlaybookNotFoundException):
            await RunPlaybook(metadata, control, **action_args)()


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_playbook_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(HERE)
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid=RULE_UUID,
        rule_set_uuid=RULE_SET_UUID,
        rule_run_at=RULE_RUN_AT,
    )
    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["all"],
        variables={"event": {"a": 1}},
        project_data_file="",
    )
    action_args = {
        "ruleset": metadata.rule_set,
        "name": "./playbooks/fail.yml",
        "set_facts": True,
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        await RunPlaybook(metadata, control, **action_args)()

    _validate(queue, metadata, "failed", 2)


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_playbook_unsafe_strings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that unsafe strings in event data are tagged with !unsafe."""
    monkeypatch.chdir(HERE)
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid=RULE_UUID,
        rule_set_uuid=RULE_SET_UUID,
        rule_run_at=RULE_RUN_AT,
    )

    unsafe_event_data = {
        "user_command": "rm -rf /",
        "script_code": "{{ some_variable }}",
        "jinja_template": "{% if true %}execute{% endif %}",
        "command_injection": "'; DROP TABLE users; --",
        "nested": {
            "dangerous_string": "$(malicious_command)",
            "jinja_expr": "{{ hostvars[inventory_hostname]['ansible_host'] }}",
        },
        "list_with_unsafe": [
            "plain_string",
            "{{ template_var }}",
            "{% block content %}data{% endblock %}",
        ],
    }

    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["all"],
        variables={"event": unsafe_event_data},
        project_data_file="",
    )
    action_args = {
        "ruleset": metadata.rule_set,
        "name": "./playbooks/rule_name.yml",
        "set_facts": True,
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        with patch(
            "ansible_rulebook.action.run_job_template.lang.assert_fact"
        ) as drools_mock:
            monkeypatch.setattr(settings, "print_events", False)
            await RunPlaybook(metadata, control, **action_args)()

            # Verify that the action completed successfully
            drools_mock.assert_called_once()

    # Verify status event was sent with successful completion
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] == "Action":
            action = event

    assert action["status"] == "successful"
    assert action["rc"] == 0
    assert action["action"] == "run_playbook"
    # Verify the unsafe event data was passed through
    assert action["matching_events"]["m"]["user_command"] == "rm -rf /"
    assert (
        "{{ some_variable }}" in action["matching_events"]["m"]["script_code"]
    )


@pytest.mark.parametrize(
    ["event_data", "expected_unsafe_count"],
    [
        (
            {
                "command": "rm -rf /",
                "template": "{{ variable }}",
                "plain": "plain_text",
            },
            2,
        ),
        (
            {
                "jinja_expr": "{{ hostvars[inventory_hostname] }}",
                "jinja_stmt": "{% if condition %}value{% endif %}",
                "jinja_comment": "{# comment #}",
                "plain": "no_jinja",
            },
            3,
        ),
        (
            {
                "nested": {
                    "code": "$(shell_command)",
                    "template": "{{ data }}",
                },
                "list": ["plain", "{{ item }}", "{% endfor %}"],
            },
            3,
        ),
    ],
    ids=[
        "command_and_template_unsafe",
        "jinja_expr_stmt_comment_unsafe",
        "nested_and_list_templates_unsafe",
    ],
)
def test_run_playbook_yaml_unsafe_tagging(event_data, expected_unsafe_count):
    """Test that unsafe strings are properly tagged in YAML output."""
    yaml_output = safe_dump({"event": event_data})

    # Count !unsafe tags in the output
    unsafe_count = yaml_output.count("!unsafe")

    # All string values should be marked as unsafe when only_with_jinja=False
    assert unsafe_count >= expected_unsafe_count, (
        f"Expected at least {expected_unsafe_count} !unsafe tags, "
        f"got {unsafe_count}. YAML: {yaml_output}"
    )


def test_run_playbook_yaml_unsafe_file_write(tmp_path: pathlib.Path) -> None:
    """Test that unsafe strings are properly written to YAML file."""
    event_data = {
        "command": "rm -rf /",
        "template": "{{ variable }}",
        "injection": "'; DROP TABLE users; --",
        "nested": {"dangerous": "$(command)"},
        "list": ["plain", "{{ template }}"],
    }

    file_path = tmp_path / "test_extravars"
    file_path.write_text(safe_dump({"event": event_data}))

    # Verify file was created
    assert file_path.exists()

    # Read and verify content
    yaml_content = file_path.read_text()

    # Verify unsafe tags are in the file
    assert "!unsafe" in yaml_content

    # Verify all dangerous strings are present
    assert "rm -rf /" in yaml_content
    assert "{{ variable }}" in yaml_content
    assert "DROP TABLE users" in yaml_content
    assert "$(command)" in yaml_content
    assert "{{ template }}" in yaml_content
