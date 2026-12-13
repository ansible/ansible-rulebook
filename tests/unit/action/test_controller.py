import asyncio

import pytest

from ansible_rulebook.action.control import Control
from ansible_rulebook.action.run_job_template import RunJobTemplate
from ansible_rulebook.action.run_workflow_template import RunWorkflowTemplate


@pytest.mark.parametrize(
    "template_class",
    [
        pytest.param(RunJobTemplate, id="job_template"),
        pytest.param(RunWorkflowTemplate, id="workflow_template"),
    ],
)
@pytest.mark.parametrize(
    "input,hosts,expected",
    [
        pytest.param(
            {"limit": "localhost"},
            ["all"],
            "localhost",
            id="single_host",
        ),
        pytest.param(
            {"limit": "localhost,localhost2"},
            ["all"],
            "localhost,localhost2",
            id="multiple_hosts_str",
        ),
        pytest.param(
            {"limit": ["localhost", "localhost2"]},
            ["all"],
            "localhost,localhost2",
            id="multiple_hosts",
        ),
        pytest.param(
            {},
            ["all"],
            None,
            id="default_all_omits_limit",
        ),
        pytest.param(
            {},
            ["web1", "web2"],
            "web1,web2",
            id="event_hosts_without_job_args_limit",
        ),
        pytest.param(
            {"limit": ""},
            ["all"],
            None,
            id="empty_string_limit_omitted",
        ),
    ],
)
@pytest.mark.asyncio
async def test_controller_custom_host_limit(
    input, hosts, expected, template_class, base_metadata
):
    """Test controller templates process the host limit in job_args."""
    action_args = {
        "name": "fred",
        "organization": "Default",
        "retries": 1,
        "retry": True,
        "delay": 1,
        "set_facts": True,
        "job_args": input,
    }
    base_control = Control(
        queue=asyncio.Queue(),
        inventory="abc",
        hosts=hosts,
        variables={"a": 1},
        project_data_file="",
    )
    template = template_class(base_metadata, base_control, **action_args)
    if expected is None:
        assert "limit" not in template.job_args
    else:
        assert template.job_args["limit"] == expected
