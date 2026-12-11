#  Copyright 2024 Red Hat, Inc.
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
from unittest.mock import AsyncMock, Mock, patch

import pytest

from ansible_rulebook.action.control import Control
from ansible_rulebook.action.metadata import ActionPersistence, Metadata
from ansible_rulebook.action.run_ao_workflow import RunAOWorkflow
from ansible_rulebook.ao_workflow_runner import (
    AOWorkflowNotFoundException,
    AOWorkflowRunnerException,
)


def _validate_action_event(queue, success, reason=None):
    """Helper to validate action event in queue."""
    action = None
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] == "Action":
            action = event

    assert action is not None
    assert action["action"] == "run_ao_workflow"

    if reason:
        assert action["reason"] == reason

    required_keys = {
        "action",
        "action_uuid",
        "activation_id",
        "activation_instance_id",
        "rule_run_at",
        "run_at",
        "rule",
        "ruleset",
        "rule_uuid",
        "ruleset_uuid",
        "matching_events",
        "execution_id",
        "status",
        "type",
    }

    if not success:
        required_keys.add("message")
        required_keys.add("reason")

    assert required_keys.issubset(set(action.keys()))
    return action


@pytest.mark.asyncio
async def test_run_ao_workflow_webhook_path():
    """Test run_ao_workflow with direct webhook path."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={"event": {"hostname": "test-host"}},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "ops/test-workflow",
        "payload": {"hostname": "{{ event.hostname }}"},
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={
                "id": "exec-123",
                "status": "completed",
                "workflow_name": "Test Workflow",
                "created_at": "2024-01-01T00:00:00Z",
                "completed_at": "2024-01-01T00:05:00Z",
            }
        )
        mock_runner.is_execution_successful = lambda x, y: True

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

        # Verify workflow was triggered
        mock_runner.trigger_workflow.assert_called_once()
        call_args = mock_runner.trigger_workflow.call_args
        assert call_args[0][0] == "ops/test-workflow"
        # Payload should have variable substituted
        assert "hostname" in call_args[0][1]

        # Verify execution was monitored
        mock_runner.wait_for_execution.assert_called_once_with("exec-123", 5)

    # Validate action event
    action_event = _validate_action_event(queue, success=True)
    assert action_event["execution_id"] == "exec-123"
    assert action_event["status"] == "successful"
    assert action_event["ao_status"] == "completed"
    assert action_event["url"] == ""


@pytest.mark.asyncio
async def test_run_ao_workflow_workflow_name_lookup():
    """Test run_ao_workflow with workflow name lookup."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "workflow_name": "Certificate Renewal",
        "project": "IT Operations",
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.lookup_webhook_path = AsyncMock(
            return_value="ops/cert-renewal"
        )
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-456")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={
                "id": "exec-456",
                "status": "completed",
                "workflow_name": "Certificate Renewal",
                "created_at": "2024-01-01T00:00:00Z",
                "completed_at": "2024-01-01T00:02:00Z",
            }
        )
        mock_runner.is_execution_successful = lambda x, y: True

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

        # Verify webhook path was looked up
        mock_runner.lookup_webhook_path.assert_called_once_with(
            "Certificate Renewal", "IT Operations"
        )

        # Verify workflow was triggered with resolved path
        mock_runner.trigger_workflow.assert_called_once()
        assert (
            mock_runner.trigger_workflow.call_args[0][0] == "ops/cert-renewal"
        )

    action_event = _validate_action_event(queue, success=True)
    assert action_event["workflow_name"] == "Certificate Renewal"


@pytest.mark.asyncio
async def test_run_ao_workflow_no_path_or_name():
    """Test run_ao_workflow fails without webhook_path or workflow_name."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {"post_facts": False}

    action = RunAOWorkflow(metadata, control, **action_args)

    with pytest.raises(
        ValueError, match="Either 'webhook_path' or 'workflow_name'"
    ):
        await action()


@pytest.mark.asyncio
async def test_run_ao_workflow_execution_failed():
    """Test run_ao_workflow handles execution failure."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "ops/test-workflow",
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-789")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={
                "id": "exec-789",
                "status": "failed",
                "workflow_name": "Test Workflow",
                "created_at": "2024-01-01T00:00:00Z",
                "error_details": {"message": "Execution error"},
            }
        )
        mock_runner.is_execution_successful = lambda x, y: False

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    # Should have error in action event
    expected_error = (
        "AO workflow execution exec-789 failed with status: failed, "
        "details: {'message': 'Execution error'}"
    )
    action_event = _validate_action_event(
        queue, success=False, reason={"error": expected_error}
    )
    assert action_event["status"] == "failed"
    assert action_event["ao_status"] == "failed"
    assert "error" in action_event


@pytest.mark.asyncio
async def test_run_ao_workflow_not_found():
    """Test run_ao_workflow handles workflow not found error."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "workflow_name": "Nonexistent Workflow",
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.lookup_webhook_path = AsyncMock(
            side_effect=AOWorkflowNotFoundException(
                "Workflow 'Nonexistent Workflow' not found"
            )
        )

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    # Should have error in action event
    action_event = _validate_action_event(queue, success=False)
    assert "error" in action_event
    assert "Nonexistent Workflow" in action_event["error"]


@pytest.mark.asyncio
async def test_run_ao_workflow_with_timeout_and_poll():
    """Test run_ao_workflow with custom timeout and poll interval."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "ops/test-workflow",
        "timeout": 300,
        "poll_interval": 10,
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-999")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={
                "id": "exec-999",
                "status": "completed",
                "workflow_name": "Test Workflow",
                "created_at": "2024-01-01T00:00:00Z",
                "completed_at": "2024-01-01T00:03:00Z",
            }
        )
        mock_runner.is_execution_successful = lambda x, y: True

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

        # Verify the custom poll interval was used
        mock_runner.wait_for_execution.assert_called_once_with("exec-999", 10)

    _validate_action_event(queue, success=True)


@pytest.mark.asyncio
async def test_run_ao_workflow_timeout_fails_the_action():
    """The action fails when the execution does not finish in time."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "ops/test-workflow",
        "timeout": 0.05,
        "post_facts": False,
    }

    async def never_finishes(execution_id, poll_interval):
        await asyncio.sleep(60)

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-777")
        mock_runner.wait_for_execution = never_finishes

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    action_event = _validate_action_event(queue, success=False)
    assert action_event["execution_id"] == "exec-777"
    assert action_event["status"] == "failed"
    assert "timed out after 0.05s" in action_event["error"]


@pytest.mark.asyncio
async def test_run_ao_workflow_completed_with_errors_as_failure():
    """Test completed_with_errors treated as failure by default."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "ops/test-workflow",
        "treat_errors_as_failure": True,
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-111")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={
                "id": "exec-111",
                "status": "completed_with_errors",
                "workflow_name": "Test Workflow",
                "created_at": "2024-01-01T00:00:00Z",
                "completed_at": "2024-01-01T00:01:00Z",
                "error_details": {"warning": "Some steps failed"},
            }
        )
        mock_runner.is_execution_successful = lambda x, y: False

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    # Should have error in action event
    action_event = _validate_action_event(queue, success=False)
    assert action_event["status"] == "failed"
    assert action_event["ao_status"] == "completed_with_errors"


@pytest.mark.asyncio
async def test_run_ao_workflow_completed_with_errors_as_success():
    """Test completed_with_errors treated as success when configured."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "ops/test-workflow",
        "treat_errors_as_failure": False,
        "post_facts": False,
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-222")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={
                "id": "exec-222",
                "status": "completed_with_errors",
                "workflow_name": "Test Workflow",
                "created_at": "2024-01-01T00:00:00Z",
                "completed_at": "2024-01-01T00:01:00Z",
            }
        )
        mock_runner.is_execution_successful = lambda x, y: True

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    # Should succeed
    action_event = _validate_action_event(queue, success=True)
    assert action_event["status"] == "successful"
    assert action_event["ao_status"] == "completed_with_errors"


def _own_runner_mock(execution_id):
    """Build a runner mock as returned by with_overrides()."""
    own_runner = Mock()
    own_runner.trigger_workflow = AsyncMock(return_value=execution_id)
    own_runner.wait_for_execution = AsyncMock(
        return_value={
            "id": execution_id,
            "status": "completed",
            "workflow_name": "Test Workflow",
            "created_at": "2024-01-01T00:00:00Z",
            "completed_at": "2024-01-01T00:01:00Z",
        }
    )
    own_runner.is_execution_successful = lambda x, y: True
    own_runner.close_session = AsyncMock()
    return own_runner


@pytest.mark.asyncio
async def test_run_ao_workflow_connection_args_use_own_runner():
    """Connection args of an action must not change the shared runner."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "test-workflow",
        "post_facts": False,
        "ao_host": "https://other-ao.example.com",
        "ao_client_id": "own-id",
        "ao_client_secret": "own-secret",
        "ao_verify_ssl": "no",
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        own_runner = _own_runner_mock("exec-333")
        mock_runner.with_overrides = Mock(return_value=own_runner)
        mock_runner.trigger_workflow = AsyncMock()

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

        mock_runner.with_overrides.assert_called_once_with(
            host="https://other-ao.example.com",
            client_id="own-id",
            client_secret="own-secret",
            verify_ssl="no",
        )
        # The workflow runs on the runner of the action, which is closed
        own_runner.trigger_workflow.assert_called_once()
        own_runner.close_session.assert_awaited_once()
        # The shared runner is neither used nor closed
        mock_runner.trigger_workflow.assert_not_called()
        mock_runner.close_session.assert_not_called()

    action_event = _validate_action_event(queue, success=True)
    assert action_event["execution_id"] == "exec-333"


@pytest.mark.asyncio
async def test_run_ao_workflow_own_runner_closed_on_failure():
    """The runner of the action is closed even when the action fails."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {
        "webhook_path": "test-workflow",
        "post_facts": False,
        "ao_verify_ssl": "no",
    }

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        own_runner = _own_runner_mock("exec-444")
        own_runner.trigger_workflow = AsyncMock(
            side_effect=AOWorkflowRunnerException("boom")
        )
        mock_runner.with_overrides = Mock(return_value=own_runner)

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

        mock_runner.with_overrides.assert_called_once_with(verify_ssl="no")
        own_runner.close_session.assert_awaited_once()

    _validate_action_event(queue, success=False)


@pytest.mark.asyncio
async def test_run_ao_workflow_without_connection_args_uses_shared_runner():
    """Without connection args the action uses the shared runner."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {"webhook_path": "test-workflow", "post_facts": False}

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-555")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={"id": "exec-555", "status": "completed"}
        )
        mock_runner.is_execution_successful = lambda x, y: True
        mock_runner.close_session = AsyncMock()

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

        mock_runner.with_overrides.assert_not_called()
        mock_runner.trigger_workflow.assert_called_once()
        mock_runner.close_session.assert_not_called()

    _validate_action_event(queue, success=True)


@pytest.mark.asyncio
async def test_run_ao_workflow_audit_url_points_to_the_execution():
    """The audit record links to the execution in the AO user interface."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {"webhook_path": "ops/test-workflow", "post_facts": False}

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.host = "https://ao.example.com/"
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value={"id": "exec-123", "status": "completed"}
        )
        mock_runner.is_execution_successful = lambda x, y: True

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    action_event = _validate_action_event(queue, success=True)
    assert action_event["status"] == "successful"
    assert action_event["url"] == "https://ao.example.com/executions/exec-123"


@pytest.mark.asyncio
async def test_run_ao_workflow_audit_url_empty_when_not_triggered():
    """No link when the workflow could not be triggered."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    action_args = {"webhook_path": "ops/test-workflow", "post_facts": False}

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.host = "https://ao.example.com/"
        mock_runner.trigger_workflow = AsyncMock(
            side_effect=AOWorkflowRunnerException("boom")
        )

        action = RunAOWorkflow(metadata, control, **action_args)
        await action()

    action_event = _validate_action_event(queue, success=False)
    assert action_event["status"] == "failed"
    assert action_event["url"] == ""


def _new_action(**action_args):
    """Action and event queue for a rule that runs an AO workflow."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    return RunAOWorkflow(metadata, control, **action_args), queue


def _finished_execution(**extra):
    execution = {
        "id": "exec-123",
        "status": "completed",
        "workflow_name": "Test Workflow",
        "created_at": "2024-01-01T00:00:00Z",
        "completed_at": "2024-01-01T00:05:00Z",
    }
    execution.update(extra)
    return execution


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "post_facts, post_events", [(True, False), (False, True), (True, True)]
)
async def test_run_ao_workflow_posts_results(post_facts, post_events):
    """The result is asserted as a fact and or posted as an event."""
    action, _ = _new_action(
        webhook_path="ops/test-workflow",
        post_facts=post_facts,
        post_events=post_events,
    )

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner, patch(
        "ansible_rulebook.action.run_ao_workflow.lang.assert_fact"
    ) as mock_assert_fact, patch(
        "ansible_rulebook.action.run_ao_workflow.lang.post"
    ) as mock_post_event:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution()
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    for posted, mock_post in (
        (post_facts, mock_assert_fact),
        (post_events, mock_post_event),
    ):
        if not posted:
            mock_post.assert_not_called()
            continue
        mock_post.assert_called_once()
        ruleset, data = mock_post.call_args[0]
        assert ruleset == "rs1"
        assert data["ao_execution_id"] == "exec-123"
        assert data["ao_workflow_name"] == "Test Workflow"
        assert data["ao_status"] == "completed"
        assert data["ao_webhook_path"] == "ops/test-workflow"
        assert data["ao_created_at"] == "2024-01-01T00:00:00Z"
        assert data["ao_completed_at"] == "2024-01-01T00:05:00Z"
        assert data["ao_duration_seconds"] == 300.0
        assert "ao_error_details" not in data


@pytest.mark.asyncio
async def test_run_ao_workflow_posts_error_details_of_partial_success():
    """completed_with_errors accepted as success keeps its error details."""
    action, _ = _new_action(
        webhook_path="ops/test-workflow",
        treat_errors_as_failure=False,
        ruleset="other-rs",
    )

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner, patch(
        "ansible_rulebook.action.run_ao_workflow.lang.assert_fact"
    ) as mock_assert_fact, patch(
        "ansible_rulebook.action.run_ao_workflow.lang.post"
    ) as mock_post_event:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution(
                status="completed_with_errors",
                error_details={"warning": "Some steps failed"},
            )
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    mock_post_event.assert_not_called()
    ruleset, data = mock_assert_fact.call_args[0]
    assert ruleset == "other-rs"
    assert data["ao_status"] == "completed_with_errors"
    assert data["ao_error_details"] == {"warning": "Some steps failed"}


@pytest.mark.asyncio
async def test_run_ao_workflow_ignores_unusable_timestamps():
    """Timestamps that cannot be parsed only leave out the duration."""
    action, _ = _new_action(webhook_path="ops/test-workflow", post_facts=False)

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution(
                created_at="yesterday", completed_at="today"
            )
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    assert action.execution_result["status"] == "completed"
    assert "duration_seconds" not in action.execution_result


def _new_persistent_action(a_priori, **action_args):
    """Action of a rule that runs with persistence enabled."""
    queue = asyncio.Queue()
    metadata = Metadata(
        rule="r1",
        rule_set="rs1",
        rule_uuid="u1",
        rule_set_uuid="u2",
        rule_run_at="abc",
        persistent_info=ActionPersistence(
            matching_uuid="match-1",
            action_index=0,
            last_action=True,
            a_priori=a_priori,
        ),
    )
    control = Control(
        queue=queue,
        inventory="",
        hosts=["all"],
        variables={},
        project_data_file="",
    )
    return RunAOWorkflow(metadata, control, **action_args), queue


@pytest.mark.asyncio
async def test_run_ao_workflow_stores_the_execution_it_triggers():
    """With persistence the triggered execution is kept for a later run."""
    action, _ = _new_persistent_action(
        None, workflow_name="Test Workflow", post_facts=False
    )

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner, patch(
        "ansible_rulebook.action.helper.update_action_info"
    ) as mock_update:
        mock_runner.host = "https://ao.example.com/"
        mock_runner.lookup_webhook_path = AsyncMock(
            return_value="ops/test-workflow"
        )
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution()
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    mock_update.assert_called_once_with(
        "rs1",
        "match-1",
        0,
        {
            "ao_execution_id": "exec-123",
            "ao_webhook_path": "ops/test-workflow",
        },
    )


@pytest.mark.asyncio
async def test_run_ao_workflow_keeps_no_state_without_persistence():
    """Without persistence nothing is written to the store."""
    action, _ = _new_action(webhook_path="ops/test-workflow", post_facts=False)

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner, patch(
        "ansible_rulebook.action.helper.update_action_info"
    ) as mock_update:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-123")
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution()
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    mock_runner.trigger_workflow.assert_called_once()
    mock_update.assert_not_called()


@pytest.mark.asyncio
async def test_run_ao_workflow_resumes_the_execution_of_an_earlier_run():
    """After a restart the stored execution is monitored, not repeated."""
    action, queue = _new_persistent_action(
        {
            "status": "started",
            "ao_execution_id": "exec-123",
            "ao_webhook_path": "ops/test-workflow",
        },
        workflow_name="Test Workflow",
        post_facts=False,
    )

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner, patch(
        "ansible_rulebook.action.helper.update_action_info"
    ) as mock_update:
        mock_runner.host = "https://ao.example.com/"
        mock_runner.lookup_webhook_path = AsyncMock()
        mock_runner.trigger_workflow = AsyncMock()
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution()
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    mock_runner.lookup_webhook_path.assert_not_called()
    mock_runner.trigger_workflow.assert_not_called()
    mock_runner.wait_for_execution.assert_called_once_with("exec-123", 5)
    mock_update.assert_not_called()

    event = _validate_action_event(queue, True)
    assert event["execution_id"] == "exec-123"
    assert event["webhook_path"] == "ops/test-workflow"
    assert event["status"] == "successful"
    assert event["url"] == "https://ao.example.com/executions/exec-123"


@pytest.mark.asyncio
async def test_run_ao_workflow_resumed_execution_can_fail_the_action():
    """A resumed execution that failed fails the action, with no new run."""
    action, queue = _new_persistent_action(
        {"status": "started", "ao_execution_id": "exec-123"},
        webhook_path="ops/test-workflow",
        post_facts=False,
    )

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner:
        mock_runner.host = "https://ao.example.com/"
        mock_runner.trigger_workflow = AsyncMock()
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution(status="failed")
        )
        mock_runner.is_execution_successful = lambda x, y: False

        await action()

    mock_runner.trigger_workflow.assert_not_called()
    event = _validate_action_event(queue, False)
    assert event["execution_id"] == "exec-123"
    assert event["webhook_path"] == "ops/test-workflow"
    assert event["status"] == "failed"
    assert event["ao_status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "a_priori",
    [{}, {"status": "started"}, {"status": "started", "ao_execution_id": ""}],
)
async def test_run_ao_workflow_triggers_when_no_execution_was_stored(
    a_priori,
):
    """An earlier run that stored no execution triggers the workflow."""
    action, _ = _new_persistent_action(
        a_priori, webhook_path="ops/test-workflow", post_facts=False
    )

    with patch(
        "ansible_rulebook.action.run_ao_workflow.ao_workflow_runner"
    ) as mock_runner, patch(
        "ansible_rulebook.action.helper.update_action_info"
    ) as mock_update:
        mock_runner.trigger_workflow = AsyncMock(return_value="exec-456")
        mock_runner.wait_for_execution = AsyncMock(
            return_value=_finished_execution(id="exec-456")
        )
        mock_runner.is_execution_successful = lambda x, y: True

        await action()

    mock_runner.trigger_workflow.assert_called_once()
    mock_runner.wait_for_execution.assert_called_once_with("exec-456", 5)
    mock_update.assert_called_once()
