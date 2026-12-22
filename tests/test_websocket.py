import asyncio
import base64
import errno
import hashlib
import json
import os
from typing import Dict, List, Optional
from unittest import mock
from unittest.mock import AsyncMock, patch

import pytest
import websockets

from ansible_rulebook.conf import settings
from ansible_rulebook.websocket import (
    request_workload,
    send_event_log_to_websocket,
)


def prepare_settings() -> None:
    settings.websocket_url = "wss://dummy.org/ws"
    settings.websocket_token_url = "https://dummy.org/token"
    settings.websocket_access_token = "dummy"
    settings.websocket_refresh_token = "dummy"


def file_sha256(filename: str) -> str:
    sha256_hash = hashlib.sha256()
    with open(filename, "rb") as f:
        while filedata := f.read(4096):
            sha256_hash.update(filedata)
    return sha256_hash.hexdigest()


def dict2json(data: Dict) -> str:
    return json.dumps(data).encode("utf-8")


def load_file(
    filename: str,
    data_type: str,
    data_list: List,
    whole_file=False,
    block_size: int = 1024,
    additional_attributes: Optional[dict] = None,
) -> None:
    with open(filename, "rb") as f:
        if whole_file:
            payload = {
                "type": data_type,
                "data": base64.b64encode(f.read()).decode("ascii"),
            }
            if additional_attributes:
                payload.update(additional_attributes)
            data_list.append(json.dumps(payload).encode("utf-8"))
        else:
            while filedata := f.read(block_size):
                data_list.append(
                    json.dumps(
                        {
                            "type": data_type,
                            "data": base64.b64encode(filedata).decode("ascii"),
                            "more": True,
                        }
                    ).encode("utf-8")
                )
            data_list.append(dict2json({"type": data_type}))


HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.parametrize(
    ("file_contents", "checks", "single"),
    [
        (
            [
                ("./data/test_cert.pem", "template.cert_file"),
                ("./data/test_key.pem", "template.key_file"),
            ],
            [
                ("cert_file", "./data/test_cert.pem"),
                ("key_file", "./data/test_key.pem"),
            ],
            False,
        ),
        (
            [("./data/test_cert.pem", "template")],
            [("filename", "./data/test_cert.pem")],
            True,
        ),
    ],
)
@pytest.mark.asyncio
async def test_request_workload(file_contents, checks, single):
    prepare_settings()
    os.chdir(HERE)
    controller_url = "https://www.example.com"
    controller_token = "abc"
    controller_ssl_verify = "no"
    test_data = []
    tar_file = "./data/test.tar"
    sha1 = "9691bc9ed954cb3302240fb83ccb60dc2dd999ee24ab2bf5af7427433f9ce2ca"
    test_data.append(
        dict2json(
            dict(
                type="ControllerInfo",
                url=controller_url,
                token=controller_token,
                ssl_verify=controller_ssl_verify,
            )
        )
    )
    load_file(tar_file, "ProjectData", test_data, False)
    load_file("./rules/rules.yml", "Rulebook", test_data, True)
    load_file("./playbooks/inventory.yml", "Inventory", test_data, True)
    load_file("./data/test_vars.yml", "ExtraVars", test_data, True)
    load_file("./data/test_env.yml", "EnvVars", test_data, True)
    for file_name, var_name in file_contents:
        load_file(
            file_name,
            "FileContents",
            test_data,
            True,
            1024,
            {"template_key": var_name},
        )
    test_data.append(dict2json({"type": "EndOfResponse"}))

    with patch("ansible_rulebook.websocket.websockets.connect") as mo:
        mo.return_value.__aenter__.return_value.recv.side_effect = test_data
        mo.return_value.__aenter__.return_value.send.return_value = None

        response = await request_workload("dummy")
        sha2 = file_sha256(response.project_data_file)
        assert sha1 == sha2
        assert response.controller_url == controller_url
        assert response.controller_token == controller_token
        assert response.controller_ssl_verify == controller_ssl_verify
        assert response.rulesets[0].name == "Demo rules"
        assert len(response.rulesets[0].rules) == 6
        assert response.env_vars["ENV1"] == "abc"
        assert response.env_vars["ENV2"] == "xyz"
        assert response.variables["ENV1"] == "abc"
        assert response.variables["ENV2"] == "xyz"
        for key, filename in checks:
            if single:
                with open(response.variables["eda"][key]) as f:
                    data = f.read()
            else:
                with open(response.variables["eda"]["filename"][key]) as f:
                    data = f.read()

            with open(filename) as f:
                original_data = f.read()
            assert data == original_data


@pytest.mark.asyncio
async def test_request_workload_jinja_rule_names():
    """Verify Jinja2 substitution works in rule names via worker mode.

    Previously, parse_rule_sets was called before ExtraVars were
    available, so Jinja2 expressions in rule names would raise
    UndefinedError.
    """
    prepare_settings()
    os.chdir(HERE)
    test_data = []
    test_data.append(
        dict2json(
            dict(
                type="ControllerInfo",
                url="https://www.example.com",
                token="abc",
                ssl_verify="no",
            )
        )
    )
    load_file(
        "./rules/rules_with_jinja_names.yml",
        "Rulebook",
        test_data,
        True,
    )
    load_file(
        "./data/test_vars_with_names.yml",
        "ExtraVars",
        test_data,
        True,
    )
    load_file("./data/test_env.yml", "EnvVars", test_data, True)
    test_data.append(dict2json({"type": "EndOfResponse"}))

    with patch("ansible_rulebook.websocket.websockets.connect") as mo:
        mo.return_value.__aenter__.return_value.recv.side_effect = test_data
        mo.return_value.__aenter__.return_value.send.return_value = None

        response = await request_workload("dummy")
        assert response.rulesets[0].name == "Demo rules"
        rules = response.rulesets[0].rules
        assert len(rules) == 2
        assert rules[0].name == "Handle httpd alert"
        assert rules[1].name == "Restart httpd on web-01"


@pytest.mark.asyncio
async def test_send_event_log_to_websocket():
    prepare_settings()
    queue = asyncio.Queue()
    queue.put_nowait({"a": 1})
    queue.put_nowait({"b": 1})
    queue.put_nowait(dict(type="Exit"))

    data_sent = []

    def my_func(data):
        data_sent.append(data)

    with patch("ansible_rulebook.websocket.websockets.connect") as mo:
        mock_object = AsyncMock()
        mo.return_value = mock_object
        mo.return_value.__aenter__.return_value = mock_object
        mo.return_value.__anext__.return_value = mock_object
        mo.return_value.__aiter__.side_effect = [mock_object]
        mo.return_value.send.side_effect = my_func
        await send_event_log_to_websocket(queue)
        assert data_sent == ['{"a": 1}', '{"b": 1}']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exception_class",
    [
        websockets.exceptions.ConnectionClosedError,
        websockets.exceptions.ConnectionClosedError,
    ],
)
@mock.patch("ansible_rulebook.websocket.websockets.connect")
async def test_send_event_log_to_websocket_with_exception(
    socket_mock: AsyncMock, exception_class
):
    prepare_settings()
    queue = asyncio.Queue()
    queue.put_nowait({"a": 1})
    queue.put_nowait({"b": 2})
    queue.put_nowait(dict(type="Exit"))

    data_sent = []

    mock_object = AsyncMock()
    socket_mock.return_value = mock_object
    socket_mock.return_value.__aenter__.return_value = mock_object
    socket_mock.return_value.__anext__.return_value = mock_object
    socket_mock.return_value.__aiter__.side_effect = [mock_object]

    socket_mock.return_value.send.side_effect = [
        exception_class(rcvd=None, sent=None),
        data_sent.append({"a": 1}),
        data_sent.append({"b": 2}),
    ]

    await send_event_log_to_websocket(queue)
    assert data_sent == [{"a": 1}, {"b": 2}]


@pytest.mark.asyncio
@mock.patch("ansible_rulebook.websocket.websockets.connect")
async def test_send_event_log_to_websocket_1011_retries_and_recovers(
    socket_mock: AsyncMock,
):
    """1011 (Internal Error) is transient and should be retried."""
    prepare_settings()
    queue = asyncio.Queue()
    queue.put_nowait({"a": 1})
    queue.put_nowait({"b": 2})
    queue.put_nowait(dict(type="Exit"))

    data_sent = []

    mock_object = AsyncMock()
    socket_mock.return_value = mock_object
    socket_mock.return_value.__aenter__.return_value = mock_object
    socket_mock.return_value.__anext__.return_value = mock_object
    socket_mock.return_value.__aiter__.side_effect = [mock_object]

    rcvd = mock.Mock()
    rcvd.code = 1011
    call_count = 0

    async def send_side_effect(payload):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise websockets.exceptions.ConnectionClosedError(
                rcvd=rcvd, sent=None
            )
        data_sent.append(json.loads(payload))

    socket_mock.return_value.send.side_effect = send_side_effect

    await send_event_log_to_websocket(queue)
    assert len(data_sent) == 2
    assert data_sent[0] == {"a": 1}
    assert data_sent[1] == {"b": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "connect_error",
    [
        ConnectionRefusedError(
            errno.ECONNREFUSED, "Connect call failed ('127.0.0.1', 8765)"
        ),
        OSError(
            f"Multiple exceptions: [Errno {errno.ECONNREFUSED}] Connect call "
            "failed ('::1', 8765, 0, 0), "
            f"[Errno {errno.ECONNREFUSED}] Connect call failed "
            "('127.0.0.1', 8765)"
        ),
    ],
)
@mock.patch("ansible_rulebook.websocket._wait_before_retry")
@mock.patch("ansible_rulebook.websocket.websockets.connect")
async def test_send_event_log_to_websocket_retries_refused_connection(
    socket_mock: AsyncMock, wait_mock: AsyncMock, connect_error
):
    """A refused connection is retried, as a single or combined error."""
    prepare_settings()
    queue = asyncio.Queue()
    queue.put_nowait({"a": 1})
    queue.put_nowait(dict(type="Exit"))

    data_sent = []

    mock_object = AsyncMock()
    mock_object.__aenter__.return_value = mock_object
    mock_object.send.side_effect = lambda payload: data_sent.append(
        json.loads(payload)
    )
    socket_mock.side_effect = [connect_error, mock_object]

    await send_event_log_to_websocket(queue)

    assert wait_mock.await_count == 1
    assert data_sent == [{"a": 1}]


@pytest.mark.asyncio
@mock.patch("ansible_rulebook.websocket._wait_before_retry")
@mock.patch("ansible_rulebook.websocket.websockets.connect")
async def test_send_event_log_to_websocket_aborts_on_other_os_error(
    socket_mock: AsyncMock, wait_mock: AsyncMock
):
    """An OSError that is not a refused connection is not retried."""
    prepare_settings()
    queue = asyncio.Queue()
    queue.put_nowait(dict(type="Exit"))

    socket_mock.side_effect = OSError(
        errno.EHOSTUNREACH, "Connect call failed ('10.0.0.1', 443)"
    )

    with pytest.raises(OSError):
        await send_event_log_to_websocket(queue)
    wait_mock.assert_not_awaited()
