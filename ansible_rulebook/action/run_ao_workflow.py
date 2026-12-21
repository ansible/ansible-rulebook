#  Copyright 2026 Red Hat, Inc.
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
import logging
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin

from drools import ruleset as lang

from ansible_rulebook import terminal
from ansible_rulebook.ao_workflow_runner import (
    AOExecutionFailedException,
    AOExecutionTimeoutException,
    AOWorkflowRunnerException,
    ao_workflow_runner,
)
from ansible_rulebook.conf import settings
from ansible_rulebook.util import run_at

from .control import Control
from .helper import Helper
from .metadata import Metadata

logger = logging.getLogger(__name__)


class RunAOWorkflow:
    """run_ao_workflow action triggers an Automation Orchestrator workflow
    via webhook and optionally waits for completion.

    Parameters:
        webhook_path (str): Direct webhook path (e.g., "disk-cleanup")
        workflow_name (str): Workflow name for lookup (alternative to
            webhook_path)
        project (str): Project name for workflow lookup (optional)
        payload (dict): Data to send as webhook payload (optional)
        timeout (int): Max wait time in seconds (default: 600)
        poll_interval (int): Seconds between status checks (default: 5)
        post_facts (bool): Post execution results as facts (default: True)
        post_events (bool): Post execution results as events (default: False)
        treat_errors_as_failure (bool): Treat completed_with_errors as failure
            (default: True)
        ruleset (str): Ruleset name for posting facts/events (optional)
        ao_host (str): AO base URL (optional, can use env EDA_AO_URL)
        ao_client_id (str): OAuth2 client ID (optional, can use env
            EDA_AO_CLIENT_ID)
        ao_client_secret (str): OAuth2 client secret (optional, can use env
            EDA_AO_CLIENT_SECRET)
        ao_verify_ssl (str): SSL verification (optional, can use env
            EDA_AO_SSL_VERIFY)
    """

    def __init__(
        self,
        metadata: Metadata,
        control: Control,
        **action_args,
    ):
        self.helper = Helper(metadata, control, "run_ao_workflow")
        self.action_args = action_args
        self.execution_id = None
        self.execution_result = {}
        self.display = terminal.Display()

    # action argument -> AOWorkflowRunner setting
    CONNECTION_ARGS = {
        "ao_host": "host",
        "ao_client_id": "client_id",
        "ao_client_secret": "client_secret",
        "ao_verify_ssl": "verify_ssl",
    }

    def _get_runner(self):
        """Return the runner for this action and whether the action owns it.

        Connection settings passed as action args (for example from AAP
        credential extra_vars) apply to this action only. They are given to
        a runner of its own instead of being written to the shared runner,
        where they would be picked up by the other actions.
        """
        overrides = {
            setting: str(self.action_args[arg])
            for arg, setting in self.CONNECTION_ARGS.items()
            if self.action_args.get(arg)
        }
        if not overrides:
            return ao_workflow_runner, False

        logger.debug(
            "Using AO settings from action args: %s", sorted(overrides)
        )
        return ao_workflow_runner.with_overrides(**overrides), True

    async def __call__(self):
        """Execute the action."""
        # Validate parameters
        webhook_path = self.action_args.get("webhook_path")
        workflow_name = self.action_args.get("workflow_name")

        if not webhook_path and not workflow_name:
            raise ValueError(
                "Either 'webhook_path' or 'workflow_name' must be provided"
            )

        # Get configuration parameters
        project = self.action_args.get("project")
        payload = self.action_args.get("payload", {})
        poll_interval = self.action_args.get("poll_interval", 5)
        treat_errors_as_failure = self.action_args.get(
            "treat_errors_as_failure", True
        )

        logger.info(
            "Running AO workflow: webhook_path=%s, workflow_name=%s, "
            "project=%s",
            webhook_path,
            workflow_name,
            project,
        )
        logger.debug(
            "ruleset: %s, rule %s",
            self.helper.metadata.rule_set,
            self.helper.metadata.rule,
        )

        # Substitute variables in payload
        if payload:
            payload = self.helper.collect_extra_vars(
                payload, include_events=True
            )

        runner, owns_runner = self._get_runner()
        try:
            await self._run(
                runner,
                webhook_path,
                workflow_name,
                project,
                payload,
                poll_interval,
                treat_errors_as_failure,
            )
        finally:
            if owns_runner:
                await runner.close_session()

    async def _run(
        self,
        runner,
        webhook_path: Optional[str],
        workflow_name: Optional[str],
        project: Optional[str],
        payload: dict,
        poll_interval: int,
        treat_errors_as_failure: bool,
    ):
        """Execute workflow and handle results."""
        try:
            self.ao_host = runner.host
            previous = self._previous_execution()
            if previous:
                # The workflow was already triggered for this event before
                # a restart. Monitor that execution, do not start another.
                self.execution_id = previous[self.STATE_EXECUTION_ID]
                webhook_path = (
                    previous.get(self.STATE_WEBHOOK_PATH) or webhook_path
                )
                logger.info(
                    "Resuming AO workflow execution %s from an earlier run",
                    self.execution_id,
                )
            else:
                # Resolve webhook path if not provided directly
                if not webhook_path:
                    webhook_path = await self._lookup_webhook_path(
                        runner, workflow_name, project
                    )

                # Trigger workflow
                self.execution_id = await runner.trigger_workflow(
                    webhook_path, payload
                )
                self.helper.update_action_state(
                    {
                        self.STATE_EXECUTION_ID: self.execution_id,
                        self.STATE_WEBHOOK_PATH: webhook_path,
                    }
                )

            execution = await self._wait_for_execution(runner, poll_interval)
            self._record_execution(execution, webhook_path, workflow_name)

            if not runner.is_execution_successful(
                execution, treat_errors_as_failure
            ):
                error_msg = self._failure_message(execution)
                # Set error in execution_result before raising
                self.execution_result["error"] = error_msg
                raise AOExecutionFailedException(error_msg)

            logger.info(
                "AO workflow execution completed successfully: %s",
                self.execution_id,
            )

        except AOExecutionFailedException as ex:
            # Execution was triggered but failed - keep execution status
            logger.exception("AO workflow execution error: %s", ex)
            # execution_result should already be set with the actual status
        except AOWorkflowRunnerException as ex:
            # Workflow trigger/lookup/wait failed - set generic failed status
            logger.exception("AO workflow execution error: %s", ex)
            self._record_failure(ex, webhook_path, workflow_name)

        await self._post_process()

    # Keys of the action state kept in the persistence store
    STATE_EXECUTION_ID = "ao_execution_id"
    STATE_WEBHOOK_PATH = "ao_webhook_path"

    def _previous_execution(self) -> Optional[dict]:
        """Return the state of an execution triggered by an earlier run.

        With persistence enabled the action stores the execution it
        triggered. If ansible-rulebook restarts before that execution
        finishes, the action runs again for the same event and finds the
        stored state here, so that it resumes monitoring the execution
        instead of triggering the workflow a second time.
        """
        persistent_info = self.helper.metadata.persistent_info
        if not persistent_info or not persistent_info.a_priori:
            return None
        if not persistent_info.a_priori.get(self.STATE_EXECUTION_ID):
            return None
        return persistent_info.a_priori

    @staticmethod
    async def _lookup_webhook_path(
        runner,
        workflow_name: Optional[str],
        project: Optional[str],
    ) -> str:
        logger.info(
            "Looking up webhook path for workflow '%s'%s",
            workflow_name,
            f" in project '{project}'" if project else "",
        )
        webhook_path = await runner.lookup_webhook_path(workflow_name, project)
        logger.info("Resolved webhook path: %s", webhook_path)
        return webhook_path

    async def _wait_for_execution(self, runner, poll_interval: int) -> dict:
        """Wait for the execution to finish, for at most the timeout arg."""
        timeout = self.action_args.get("timeout", 600)
        try:
            return await asyncio.wait_for(
                runner.wait_for_execution(self.execution_id, poll_interval),
                timeout,
            )
        except asyncio.TimeoutError as e:
            raise AOExecutionTimeoutException(
                f"Execution {self.execution_id} timed out after {timeout}s"
            ) from e

    def _record_execution(
        self,
        execution: dict,
        webhook_path: str,
        workflow_name: Optional[str],
    ) -> None:
        self.execution_result = {
            "execution_id": execution.get("id", self.execution_id),
            "workflow_name": execution.get("workflow_name", workflow_name),
            "status": execution.get("status"),
            "created_at": execution.get("created_at"),
            "completed_at": execution.get("completed_at"),
            "webhook_path": webhook_path,
        }

        # Add error details if present
        if execution.get("error_details"):
            self.execution_result["error_details"] = execution["error_details"]

        duration = self._duration_seconds(execution)
        if duration is not None:
            self.execution_result["duration_seconds"] = duration

    @staticmethod
    def _duration_seconds(execution: dict) -> Optional[float]:
        """Duration of the execution, if both timestamps are available."""
        created_at = execution.get("created_at")
        completed_at = execution.get("completed_at")
        if not (created_at and completed_at):
            return None

        try:
            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            completed = datetime.fromisoformat(
                completed_at.replace("Z", "+00:00")
            )
        except (ValueError, AttributeError) as e:
            logger.debug("Could not calculate duration: %s", e)
            return None
        return (completed - created).total_seconds()

    def _failure_message(self, execution: dict) -> str:
        error_msg = (
            f"AO workflow execution {self.execution_id} failed "
            f"with status: {execution.get('status')}"
        )
        if execution.get("error_details"):
            error_msg += f", details: {execution['error_details']}"
        return error_msg

    def _record_failure(
        self,
        ex: Exception,
        webhook_path: Optional[str],
        workflow_name: Optional[str],
    ) -> None:
        self.execution_result = {
            "execution_id": self.execution_id,
            "status": "failed",
            "error": str(ex),
            "created_at": run_at(),
        }
        if webhook_path:
            self.execution_result["webhook_path"] = webhook_path
        if workflow_name:
            self.execution_result["workflow_name"] = workflow_name

    def _audit_status(self) -> str:
        """Status for the action audit record.

        The audit record follows the convention of the other actions,
        "successful" or "failed". The AO execution status is kept in
        ao_status and in the facts or events posted by the action.
        """
        if "error" in self.execution_result:
            return "failed"
        return "successful"

    def _execution_url(self) -> str:
        """URL of the execution in the AO user interface, if known."""
        execution_id = self.execution_result.get("execution_id")
        host = getattr(self, "ao_host", None)
        if not execution_id or not isinstance(host, str) or not host:
            return ""
        return urljoin(host, f"executions/{execution_id}")

    def _audit_log(self) -> dict:
        a_log = {
            "execution_id": self.execution_result.get("execution_id"),
            "workflow_name": self.execution_result.get("workflow_name"),
            "webhook_path": self.execution_result.get("webhook_path"),
            "status": self._audit_status(),
            "ao_status": self.execution_result.get("status"),
            "url": self._execution_url(),
            "run_at": self.execution_result.get("created_at", run_at()),
            "matching_events": self.helper.get_events(),
        }

        if "error" in self.execution_result:
            error_msg = self.execution_result["error"]
            a_log["message"] = error_msg
            a_log["reason"] = {"error": error_msg}
            a_log["error"] = error_msg
        else:
            logger.info(
                "AO execution ID: %s, status: %s",
                self.execution_result.get("execution_id"),
                self.execution_result.get("status"),
            )

        return a_log

    # execution_result key -> key in the posted facts or events
    OPTIONAL_RESULT_FIELDS = {
        "created_at": "ao_created_at",
        "completed_at": "ao_completed_at",
        "duration_seconds": "ao_duration_seconds",
        "error_details": "ao_error_details",
    }

    def _result_data(self) -> dict:
        result_data = {
            "ao_execution_id": self.execution_result.get("execution_id"),
            "ao_workflow_name": self.execution_result.get("workflow_name"),
            "ao_status": self.execution_result.get("status"),
            "ao_webhook_path": self.execution_result.get("webhook_path"),
        }

        # Add optional fields if present
        for key, name in self.OPTIONAL_RESULT_FIELDS.items():
            if key in self.execution_result:
                result_data[name] = self.execution_result[key]

        return self.helper.embellish_internal_event(result_data)

    def _post_results(self, post_facts: bool, post_events: bool) -> None:
        level = logging.DEBUG
        if settings.print_events:
            level = self.display.level

        self.display.banner("ao_workflow: post-results", level=level)

        ruleset = self.action_args.get(
            "ruleset", self.helper.metadata.rule_set
        )
        result_data = self._result_data()
        self.display.output(result_data, level=level, pretty=True)

        if post_facts:
            lang.assert_fact(ruleset, result_data)
            logger.debug("Posted AO execution results as facts")

        if post_events:
            lang.post(ruleset, result_data)
            logger.debug("Posted AO execution results as events")

        self.display.banner(level=level)

    async def _post_process(self) -> None:
        """Post-process execution results and send status."""
        await self.helper.send_status(self._audit_log())

        # Post facts or events if configured
        post_facts = self.action_args.get("post_facts", True)
        post_events = self.action_args.get("post_events", False)

        if (
            post_facts or post_events
        ) and "error" not in self.execution_result:
            self._post_results(post_facts, post_events)
