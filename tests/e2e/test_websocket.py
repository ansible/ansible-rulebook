"""
Module with tests for websockets
"""

import asyncio
import logging
import subprocess
import time
from functools import partial

import pytest
import websockets.asyncio.server as ws_server

from . import utils

LOGGER = logging.getLogger(__name__)
DEFAULT_TIMEOUT = 15


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("test_retry", [True, False])
async def test_websocket_messages(test_retry):
    """
    Verify that ansible-rulebook can correctly
    send event messages to a websocket server.

    When test_retry is True, verifies that ansible-rulebook
    automatically retries when the websocket connection fails
    with transient errors (e.g., server handler crash with 1011).
    """
    # variables
    host = "127.0.0.1"
    endpoint = "/api/ws2"
    proc_id = "42"
    port = utils.get_safe_port()
    rulebook = (
        utils.BASE_DATA_PATH / "rulebooks/websockets/test_websocket_range.yml"
    )
    websocket_address = f"ws://127.0.0.1:{port}{endpoint}"
    cmd = utils.Command(
        rulebook=rulebook,
        websocket=websocket_address,
        proc_id=proc_id,
        heartbeat=2,
    )

    # run server and ansible-rulebook
    queue = asyncio.Queue()
    connection_attempts = [] if test_retry else None
    handler = partial(
        utils.msg_handler,
        queue=queue,
        disconnect=False,
        force_error=test_retry,
        connection_attempts=connection_attempts,
    )
    async with ws_server.serve(handler, host, port):
        LOGGER.info(f"Running command: {cmd}")
        proc = await asyncio.create_subprocess_shell(
            str(cmd),
            cwd=utils.BASE_DATA_PATH,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        await asyncio.wait_for(proc.wait(), timeout=DEFAULT_TIMEOUT)
        assert proc.returncode == 0

        if test_retry:
            # Verify that retry happened
            assert len(connection_attempts) >= 2, (
                f"Expected at least 2 connection attempts for retry test, "
                f"but got {len(connection_attempts)}"
            )

    # Verify data
    assert not queue.empty()

    # Collect all messages first (to handle any ordering from retries)
    messages = []
    while not queue.empty():
        data = await queue.get()
        assert data["path"] == endpoint
        messages.append(data["payload"])

    # Find job_id from Job messages
    job_id = None
    for msg in messages:
        if msg["type"] == "Job":
            job_id = msg["job_id"]
            break

    # Now validate all messages
    ansible_event_counter = 0
    job_counter = 0
    action_counter = 0
    session_stats_counter = 0
    stats = None

    for data in messages:
        if data["type"] == "Action":
            action_counter += 1
            assert data["action"] == "run_playbook"
            assert data["action_uuid"] is not None
            assert data["ruleset_uuid"] is not None
            assert data["rule_uuid"] is not None
            matching_events = data["matching_events"]
            del matching_events["m"]["meta"]
            assert matching_events == {"m": {"i": 700}}
            assert data["status"] == "successful"

        if data["type"] == "Job":
            job_counter += 1
            assert data["job_id"] == job_id
            assert data["ansible_rulebook_id"] == proc_id
            assert data["action"] == "run_playbook"
            assert data["name"] == "print_event.yml"
            assert data["rule"] == "match the event"
            assert data["ruleset"] == "Test websocket range events"

        if data["type"] == "AnsibleEvent":
            ansible_event_counter += 1
            event = data["event"]
            assert event["job_id"] == job_id
            assert event["event_data"]["playbook"] == "print_event.yml"
            assert event["ansible_rulebook_id"] == proc_id
            assert data["run_at"]

        if data["type"] == "SessionStats":
            session_stats_counter += 1
            stats = data["stats"]
            assert stats["ruleSetName"] == "Test websocket range events"
            assert stats["numberOfRules"] == 1
            assert stats["numberOfDisabledRules"] == 0
            assert data["activation_id"] == proc_id

    assert stats["rulesTriggered"] == 1
    assert stats["eventsProcessed"] == 2000
    assert stats["eventsMatched"] == 1
    assert stats["eventsSuppressed"] == 1999

    assert ansible_event_counter == 9
    assert session_stats_counter >= 2
    assert job_counter == 1
    assert action_counter == 1


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_websocket_server_starts_after_ansible_rulebook():
    """
    Verify that ansible-rulebook retries a refused websocket
    connection and sends its event log once the server is up.
    """
    # variables
    host = "127.0.0.1"
    endpoint = "/api/ws2"
    proc_id = "42"
    port = utils.get_safe_port()
    rulebook = (
        utils.BASE_DATA_PATH / "rulebooks/websockets/test_websocket_range.yml"
    )
    websocket_address = f"ws://{host}:{port}{endpoint}"
    cmd = utils.Command(
        rulebook=rulebook,
        websocket=websocket_address,
        proc_id=proc_id,
        heartbeat=2,
    )

    # nothing listens on the port yet
    LOGGER.info(f"Running command: {cmd}")
    proc = await asyncio.create_subprocess_shell(
        str(cmd),
        cwd=utils.BASE_DATA_PATH,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.sleep(2)
    assert proc.returncode is None, "ansible-rulebook gave up before retrying"

    queue = asyncio.Queue()
    handler = partial(utils.msg_handler, queue=queue)
    async with ws_server.serve(handler, host, port):
        await asyncio.wait_for(proc.wait(), timeout=DEFAULT_TIMEOUT)
    assert proc.returncode == 0

    messages = []
    while not queue.empty():
        data = await queue.get()
        assert data["path"] == endpoint
        messages.append(data["payload"])

    stats = [msg["stats"] for msg in messages if msg["type"] == "SessionStats"]
    assert stats, "no SessionStats reached the websocket server"
    assert stats[-1]["eventsProcessed"] == 2000
    assert stats[-1]["rulesTriggered"] == 1


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("verbosity", [1, 2])
async def test_worker_startup_output(verbosity):
    """
    Verify that ansible-rulebook produces the expected log messages
    when starting in worker mode
    """
    # variables
    timeout = 5
    host = "127.0.0.1"
    endpoint = "/api/ws2"
    proc_id = "42"
    port = utils.get_safe_port()
    websocket_address = f"ws://127.0.0.1:{port}{endpoint}"
    cmd = utils.Command(
        rulebook=None,
        inventory=None,
        worker_mode=True,
        verbosity=verbosity,
        websocket=websocket_address,
        proc_id=proc_id,
        sources=None,
    )
    # run server and ansible-rulebook
    queue = asyncio.Queue()
    handler = partial(utils.msg_handler, queue=queue)
    async with ws_server.serve(handler, host, port):
        LOGGER.info(f"Running command: {cmd}")
        process = subprocess.Popen(
            cmd,
            cwd=utils.BASE_DATA_PATH,
            text=True,
            stdout=subprocess.PIPE,
        )
        lines = []
        start = time.time()
        while line := process.stdout.readline():
            lines.append(line)
            if "Starting worker mode" in line:
                break
            if time.time() - start > timeout:
                break
            time.sleep(0.1)

        process.kill()

    assert lines, "No output from ansible-rulebook"
    info_messages = [
        "ansible-rulebook",
        "Python version",
    ]

    for expected in info_messages:
        assert any(
            expected in line for line in lines
        ), f"Missing expected output: {expected}"

    if verbosity == 1:
        assert not any(
            "Installed collections" in line for line in lines
        ), "Unexpected output"
    elif verbosity == 2:
        assert any(
            "Installed collections" in line for line in lines
        ), "Missing expected output"
