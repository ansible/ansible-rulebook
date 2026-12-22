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
from unittest.mock import patch

import pytest
from freezegun import freeze_time

from ansible_rulebook.action.control import Control
from ansible_rulebook.action.metadata import Metadata
from ansible_rulebook.action.run_module import RunModule
from ansible_rulebook.conf import settings

DUMMY_UUID = "eb7de03f-6f8f-4943-b69e-3c90db346edf"
RULE_UUID = "abcdef3f-6f8f-4943-b69e-3c90db346edf"
RULE_SET_UUID = "00aabbcc-1111-2222-b69e-3c90db346edf"
RULE_RUN_AT = "2023-06-11T12:13:10Z"
ACTION_RUN_AT = "2023-06-11T12:13:14Z"
HERE = os.path.dirname(os.path.abspath(__file__))
INVENTORY_FILE = os.path.join(HERE, "../../playbooks/inventory.yml")


def _drain_module_wrapper_result(queue):
    """Drain the queue, returning the Action event and the "Module wrapper"
    task's debug message from the structured runner_on_ok event data.

    Reading `res.msg` from the structured event is stable across
    verbosity levels; scraping it out of the rendered `stdout` text (or
    picking a fixed event `counter`) is not -- both the text and the
    position of the debug event shift as ANSIBLE_VERBOSITY increases.
    """
    action = None
    message = None
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] == "Action":
            action = event
        elif event["type"] == "AnsibleEvent":
            runner_event = event["event"]
            event_data = runner_event.get("event_data", {})
            if (
                runner_event.get("event") == "runner_on_ok"
                and event_data.get("task") == "Module wrapper"
            ):
                message = event_data["res"]["msg"]

    return action, message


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
    assert action["action"] == "run_module"
    assert action["action_uuid"] == DUMMY_UUID
    assert action["activation_id"] == settings.identifier
    assert action["run_at"] == ACTION_RUN_AT
    assert action["rule_run_at"] == metadata.rule_run_at
    assert action["rule"] == metadata.rule
    assert action["ruleset"] == metadata.rule_set
    assert action["rule_uuid"] == metadata.rule_uuid
    assert action["ruleset_uuid"] == metadata.rule_set_uuid
    assert action["status"] == status
    assert action["rc"] == rc
    assert action["type"] == "Action"
    assert action["matching_events"] == {"m_0": {"a": 1}, "m_1": {"b": 2}}

    assert len(set(action.keys()).difference(required_keys)) == 0


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_module():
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
        hosts=["localhost"],
        variables={"events": {"m_0": {"a": 1}, "m_1": {"b": 2}}},
        project_data_file="",
    )
    action_args = {
        "module_args": {"msg": "I am Malenia"},
        "name": "ansible.builtin.debug",
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        await RunModule(metadata, control, **action_args)()

    _validate(queue, metadata, "successful", 0)


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_module_unsafe_strings():
    """Test that unsafe strings in module args are tagged with !unsafe."""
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
    }

    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["localhost"],
        variables={"events": unsafe_event_data},
        project_data_file="",
    )
    action_args = {
        "module_args": {"msg": "Module with unsafe data handling"},
        "name": "ansible.builtin.debug",
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        await RunModule(metadata, control, **action_args)()

    # Verify status event was sent with successful completion
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] == "Action":
            action = event

    assert action["status"] == "successful"
    assert action["rc"] == 0
    assert action["action"] == "run_module"
    # Verify the unsafe event data was passed through
    assert action["matching_events"]["user_command"] == "rm -rf /"
    assert "{{ some_variable }}" in action["matching_events"]["script_code"]


@pytest.mark.parametrize(
    "event_data",
    [
        {
            "user_command": "rm -rf /",
            "script_code": "{{ some_variable }}",
            "plain": "plain_text",
        },
        {
            "jinja_expr": "{{ hostvars[inventory_hostname] }}",
            "jinja_stmt": "{% if condition %}value{% endif %}",
            "jinja_comment": "{# comment #}",
            "plain": "no_jinja",
        },
        {
            "nested": {
                "code": "$(shell_command)",
                "template": "{{ data }}",
            },
            "list": ["plain", "{{ item }}", "{% endfor %}"],
        },
    ],
    ids=[
        "command_and_template_unsafe",
        "jinja_expr_stmt_comment_unsafe",
        "nested_and_list_templates_unsafe",
    ],
)
@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_module_with_unsafe_event_data(event_data):
    """Test that RunModule executes successfully with unsafe event data."""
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
        hosts=["localhost"],
        variables={"events": event_data},
        project_data_file="",
    )
    action_args = {
        "module_args": {"msg": "Testing unsafe data"},
        "name": "ansible.builtin.debug",
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        await RunModule(metadata, control, **action_args)()

    # Verify status event was sent with successful completion
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] == "Action":
            action = event

    assert action["status"] == "successful"
    assert action["rc"] == 0
    assert action["action"] == "run_module"
    # Verify the unsafe event data was passed through
    assert action["matching_events"] == event_data


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_module_with_nested_unsafe_data():
    """Test that RunModule handles deeply nested unsafe data structures."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid=RULE_UUID,
        rule_set_uuid=RULE_SET_UUID,
        rule_run_at=RULE_RUN_AT,
    )

    complex_event_data = {
        "command_injection": "'; DROP TABLE users; --",
        "nested": {
            "dangerous": "$(malicious_command)",
            "jinja_expr": "{{ hostvars[inventory_hostname]['ansible_host'] }}",
            "lookup": (
                "{{ 7 * 7 }} env={{ "
                "lookup('ansible.builtin.env', 'PROBE_MARK') }}"
            ),
            "deeply_nested": {
                "code": "rm -rf /",
                "template": "{{ variable }}",
            },
        },
        "list_data": ["plain", "{{ template }}", "{% endfor %}"],
    }

    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["localhost"],
        variables={"events": complex_event_data},
        project_data_file="",
    )
    action_args = {
        "module_args": {
            "msg": "Complex {{ ansible_eda.events.nested.lookup }} test"
        },
        "name": "ansible.builtin.debug",
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        await RunModule(metadata, control, **action_args)()

    # Verify status event was sent with successful completion
    action, message = _drain_module_wrapper_result(queue)

    assert message == (
        "Complex {{ 7 * 7 }} env={{ "
        "lookup('ansible.builtin.env', 'PROBE_MARK') }} test"
    )
    assert action["status"] == "successful"
    assert action["rc"] == 0
    # Verify nested unsafe data is preserved
    assert (
        action["matching_events"]["command_injection"]
        == "'; DROP TABLE users; --"
    )
    assert (
        action["matching_events"]["nested"]["jinja_expr"]
        == "{{ hostvars[inventory_hostname]['ansible_host'] }}"
    )
    assert (
        action["matching_events"]["nested"]["deeply_nested"]["code"]
        == "rm -rf /"
    )


@freeze_time("2023-06-11 12:13:14")
@pytest.mark.asyncio
async def test_run_module_with_jinja2_delimiter_override_unsafe_data():
    """Test that a jinja2 delimiter-override header is not templated.

    Jinja2 lets a template override its own delimiters via a leading
    ``#jinja2:`` comment, e.g. switching ``{{ }}`` to ``[[ ]]``. This
    verifies that such a payload stored in event data stays inert when
    referenced from module_args, i.e. it is never evaluated as Jinja.
    """
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid=RULE_UUID,
        rule_set_uuid=RULE_SET_UUID,
        rule_run_at=RULE_RUN_AT,
    )

    header_value = (
        "#jinja2:variable_start_string:'[[',"
        "variable_end_string:']]'\n[[ 7 * 7 ]]"
    )
    event_data = {"header": header_value}

    control = Control(
        queue=queue,
        inventory=INVENTORY_FILE,
        hosts=["localhost"],
        variables={"events": event_data},
        project_data_file="",
    )
    action_args = {
        "module_args": {"msg": "Header: {{ ansible_eda.events.header }}"},
        "name": "ansible.builtin.debug",
    }

    with patch("uuid.uuid4", return_value=DUMMY_UUID):
        await RunModule(metadata, control, **action_args)()

    # Verify status event was sent with successful completion
    action, message = _drain_module_wrapper_result(queue)

    assert message == f"Header: {header_value}"
    assert action["status"] == "successful"
    assert action["rc"] == 0
    # Verify the raw unsafe header is preserved, untemplated
    assert action["matching_events"]["header"] == header_value
