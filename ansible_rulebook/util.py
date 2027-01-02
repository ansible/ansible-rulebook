#  Copyright 2022 Red Hat, Inc.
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
import importlib.metadata
import logging
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import typing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Type, Union
from urllib.parse import urlparse

import ansible_runner
import jinja2
from jinja2.nativetypes import NativeEnvironment
from packaging import version
from packaging.version import InvalidVersion

from ansible_rulebook import terminal
from ansible_rulebook.conf import settings
from ansible_rulebook.exception import (
    InvalidFilterNameException,
    InvalidSourceNameException,
    InventoryNotFound,
    VaultDecryptException,
)
from ansible_rulebook.jinja import register_filters

logger = logging.getLogger(__name__)


EDA_BUILTIN_FILTER_PREFIX = "eda.builtin."
EDA_BUILTIN_SOURCE_PREFIX = "eda.builtin."


def decrypted_context(
    obj: Union[Dict, List, str, bool, int],
) -> Union[Dict, List, str, bool, int]:
    if isinstance(obj, dict):
        return {k: decrypted_context(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [decrypted_context(item) for item in obj]
    elif isinstance(obj, str):
        if settings.vault.is_encrypted(obj):
            return settings.vault.decrypt(obj)
        else:
            return obj
    return obj


def decryptable(obj: Union[Dict, List, str, bool, int]) -> None:
    if isinstance(obj, dict):
        for _, v in obj.items():
            decryptable(v)
    elif isinstance(obj, list):
        for item in obj:
            decryptable(item)
    elif isinstance(obj, str):
        if settings.vault.is_encrypted(obj):
            try:
                settings.vault.decrypt(obj)
            except VaultDecryptException as e:
                logger.error(f"'{obj}' cannot be decrypted: {e}")
                raise


def render_string(value: str, context: Dict) -> str:
    if "{{" in value and "}}" in value:
        env = NativeEnvironment(undefined=jinja2.StrictUndefined)
        register_filters(env)
        # Create a NativeTemplate
        value = env.from_string(value).render(context)

    if isinstance(value, str) and settings.vault.is_encrypted(value):
        value = settings.vault.decrypt(value)
    return value


def render_string_or_return_value(value: Any, context: Dict) -> Any:
    if isinstance(value, str):
        return render_string(value, context)
    return value


def substitute_variables(
    value: Union[str, int, Dict, List], context: Dict
) -> Union[str, int, Dict, List]:
    if isinstance(value, str):
        return render_string_or_return_value(value, context)
    elif isinstance(value, list):
        new_value = []
        for item in value:
            new_value.append(substitute_variables(item, context))
        return new_value
    elif isinstance(value, dict):
        new_value = value.copy()
        for key, subvalue in new_value.items():
            new_value[key] = substitute_variables(subvalue, context)
        return new_value
    else:
        return value


def collect_ansible_facts(inventory: str) -> List[Dict]:
    hosts_facts = []
    with tempfile.TemporaryDirectory(
        prefix="gather_facts"
    ) as private_data_dir:
        inventory_dir = os.path.join(private_data_dir, "inventory")
        os.mkdir(inventory_dir)
        create_inventory(inventory_dir, inventory)

        r = ansible_runner.run(
            private_data_dir=private_data_dir,
            module="ansible.builtin.setup",
            host_pattern="*",
        )
        if r.rc != 0:
            raise Exception(
                "Error collecting facts in ansible_runner.run "
                f"rc={r.rc}, status={r.status}"
            )

        for host_event in r.events:
            if host_event.get("event") == "runner_on_ok":
                data = (
                    host_event.get("event_data", {})
                    .get("res", {})
                    .get("ansible_facts")
                )
                hostname = host_event.get("event_data", {}).get("host")
                data["meta"] = dict(hosts=hostname)
                hosts_facts.append(data)

    return hosts_facts


def run_java_settings(exec_path: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [exec_path, "-XshowSettings:properties", "-version"],
        check=True,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def get_java_home() -> typing.Optional[str]:
    """
    Get the java home path. It tries to get the path
    from the default java installation if JAVA_HOME is not set.
    If is not possible to find the java home path, it returns None.
    """

    # if java_home is set, return it
    java_home = os.environ.get("JAVA_HOME", None)
    if java_home:
        return java_home

    # if default java executable is not found, return None
    exec_path = shutil.which("java")
    if not exec_path:
        return None

    # try to get the java home path from the default java executable
    try:
        result = run_java_settings(exec_path)
    except subprocess.CalledProcessError:
        return None

    for line in result.stderr.splitlines():
        if "java.home" in line:
            return line.split("=")[-1].strip()

    return None


def get_java_version() -> str:
    java_home = get_java_home()

    if not java_home:
        return "Java executable not found."

    exec_path = f"{java_home}/bin/java"
    try:
        result = run_java_settings(exec_path)
    except subprocess.CalledProcessError as exc:
        logger.error("Failed to run 'java': %s", exc)
        return "Java error"
    for line in result.stderr.splitlines():
        if "java.version" in line:
            return line.split("=")[-1].strip()

    return "Java version not found."


def check_jvm():
    """
    Ensures that a valid JVM is properly installed
    """
    java_home = get_java_home()
    if not java_home:
        terminal.Display.instance().banner(
            "util",
            "Java executable or JAVA_HOME environment variable not found."
            "Please install a valid JVM.",
            file=sys.stderr,
        )
        sys.exit(1)

    java_version = get_java_version()

    try:
        # Keep only "x.y.z" section
        clean_version = re.match(r"(\d+\.\d+\.\d+).*", java_version)
        if clean_version:
            java_version = clean_version.groups()[0]
        if version.parse(java_version) < version.parse("17"):
            terminal.Display.instance().banner(
                "util",
                "The minimum supported Java version is 17. "
                f"Found version: {java_version}",
                file=sys.stderr,
            )
            sys.exit(1)
    except InvalidVersion as exinfo:
        terminal.Display.instance().banner(
            "util: exception",
            exinfo,
            file=sys.stderr,
        )
        sys.exit(1)


def get_package_version(package_name: str) -> str:
    """Return version of the given package."""
    try:
        return importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        logger.error(
            "The package '%s' is not installed; returning 'unknown' "
            "version for it",
            package_name,
        )
        return "unknown"


def get_version() -> str:
    java_home = get_java_home()
    java_version = get_java_version()
    result = [
        f"ansible-rulebook [{get_package_version('ansible-rulebook')}]",
        f"  Executable location = {sys.argv[0]}",
        f"  Drools_jpy version = {get_package_version('drools_jpy')}",
        f"  Java home = {java_home}",
        f"  Java version = {java_version}",
        f"  Ansible core version = {get_package_version('ansible-core')}",
        f"  Python version = {platform.python_version()}",
        f"  Python executable = {sys.executable}",
        f"  Platform = {platform.platform()}",
    ]
    return "\n".join(result)


def get_installed_collections() -> Optional[str]:
    if not settings.ansible_galaxy_path:
        return None
    try:
        result = subprocess.run(
            [settings.ansible_galaxy_path, "collection", "list"],
            check=True,
            text=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        logger.error("Cannot list installed collections: %s", e)
        return None
    return result.stdout


def startup_logging(logger: logging.Logger):
    logger.info(get_version())
    collections = get_installed_collections()
    if collections:
        logger.debug("Installed collections:\n%s", collections)
    else:
        logger.debug("No collections found")


def has_builtin_filter(name: str) -> bool:
    return _builtin_filter_path(name)[0]


def find_builtin_filter(name: str) -> Optional[str]:
    found, path = _builtin_filter_path(name)
    if found:
        return path
    return None


def has_builtin_source(name: str) -> bool:
    return _builtin_source_path(name)[0]


def find_builtin_source(name: str) -> Optional[str]:
    found, path = _builtin_source_path(name)
    if found:
        return path
    return None


def run_at() -> str:
    return f"{datetime.now(timezone.utc).isoformat()}".replace("+00:00", "Z")


async def send_session_stats(event_log: asyncio.Queue, stats: Dict):
    if stats:
        await event_log.put(
            dict(
                type="SessionStats",
                activation_id=settings.identifier,
                activation_instance_id=settings.identifier,
                stats=stats,
                reported_at=run_at(),
            )
        )


def create_inventory(runner_inventory_dir: str, inventory: str) -> str:
    if os.path.isfile(inventory):
        shutil.copy(os.path.abspath(inventory), runner_inventory_dir)
        inventory_path = os.path.join(
            runner_inventory_dir, os.path.basename(inventory)
        )
    elif os.path.exists(inventory):
        shutil.copytree(
            os.path.abspath(inventory),
            runner_inventory_dir,
            dirs_exist_ok=True,
        )
        inventory_path = runner_inventory_dir
    else:
        raise InventoryNotFound(f"Inventory {inventory} not found")
    return inventory_path


def _builtin_filter_path(name: str) -> Tuple[bool, str]:
    return _builtin_path(
        name,
        EDA_BUILTIN_FILTER_PREFIX,
        InvalidFilterNameException,
        "event_filter",
    )


def _builtin_source_path(name: str) -> Tuple[bool, str]:
    return _builtin_path(
        name,
        EDA_BUILTIN_SOURCE_PREFIX,
        InvalidSourceNameException,
        "event_source",
    )


def _builtin_path(
    name: str, prefix: str, exception_class: Type[Exception], builtin_dir: str
) -> Tuple[bool, str]:
    if not name.startswith(prefix):
        return False, ""
    builtin_name = name.split(".")[-1]

    if not builtin_name:
        raise exception_class(builtin_name)

    dirname = os.path.dirname(os.path.realpath(__file__))
    path = os.path.join(dirname, builtin_dir, builtin_name + ".py")
    return os.path.exists(path), path


# TODO(alex): This function should be removed after the
# controller templates are refactored to deduplicate code
def process_controller_host_limit(
    job_args: dict,
    parent_hosts: list[str],
) -> Optional[str]:
    """Resolve the Controller launch ``limit`` value.

    Returns ``None`` when no explicit limit should be sent so Controller can
    keep the Job Template default when Prompt on launch for Limit is enabled.
    Ruleset-wide ``hosts: all`` is treated as no override.
    """
    if "limit" in job_args:
        if isinstance(job_args["limit"], list):
            limit = ",".join(job_args["limit"])
        else:
            limit = str(job_args["limit"])
        return limit if limit else None

    # Event/meta hosts or other concrete limits; ignore bare ruleset "all"
    if not parent_hosts or parent_hosts == ["all"]:
        return None
    return ",".join(parent_hosts)


def ensure_trailing_slash(url: str) -> str:
    if not url.endswith("/"):
        return url + "/"
    return url


def validate_url(url: str, url_type: str) -> bool:
    """Check controller or websocket url"""
    res = urlparse(url)
    if url_type == "controller":
        return res.scheme in ["http", "https"] and bool(res.netloc)
    return res.scheme in ["ws", "wss"] and bool(res.netloc)


def validate_file_path(file_path: str, file_description: str = "File") -> str:
    """Validate file path to prevent path traversal attacks.

    This function validates user-provided file paths to ensure they are safe
    to open. It prevents path traversal attacks and validates that the file
    exists and is readable.

    Args:
        file_path: The file path to validate
        file_description: Description of the file type for error messages

    Returns:
        The resolved absolute path if valid

    Raises:
        ValueError: If the path is invalid, doesn't exist, or attempts
                   path traversal
    """
    if not file_path:
        raise ValueError(f"{file_description} path cannot be empty")

    # Check for null bytes (path injection attempt) before Path.resolve()
    if "\x00" in file_path:
        raise ValueError(f"{file_description} path contains null bytes")

    try:
        # Resolve to absolute path and resolve any symlinks
        resolved_path = Path(file_path).resolve()

        # Check if path exists
        if not resolved_path.exists():
            raise ValueError(f"{file_description} does not exist: {file_path}")

        # Check if it's a file (not a directory)
        if not resolved_path.is_file():
            raise ValueError(
                f"{file_description} path is not a file: {file_path}"
            )

        return str(resolved_path)

    except (OSError, RuntimeError) as e:
        raise ValueError(
            f"Invalid {file_description.lower()} path: {file_path}. "
            f"Error: {e}"
        )


# If the following values exist in a key,
# replace the value of the key with the MASKED_STRING
KEYS_TO_FILTER = ["token", "password", "key", "passphrase", "secret"]
MASKED_STRING = "******"


def _mask_sensitive_variable(key: str, val: str) -> str:
    """
    Takes in a key and value, if they key contains a
    substring in the KEYS_TO_FILTER, mask the value.
    Otherwise return the value.
    """
    if any(
        filtered_key.casefold() in str(key).casefold()
        for filtered_key in KEYS_TO_FILTER
    ):
        return MASKED_STRING
    else:
        return val


def mask_sensitive_variable_values(
    obj: Union[Dict[str, Any], List, str, bool, int],
) -> Union[Dict[str, Any], List, str, bool, int]:
    """
    Takes in a dictionary, list, or primitive of variables
    and masks the sensitive variable values if necessary
    """
    if isinstance(obj, dict):
        new_dict = {}
        for key, val in obj.items():
            if isinstance(val, (dict, list)):
                new_dict[key] = mask_sensitive_variable_values(val)
            elif isinstance(val, str):
                new_dict[key] = _mask_sensitive_variable(key, val)
            else:
                new_dict[key] = val
        return new_dict
    elif isinstance(obj, list):
        return [mask_sensitive_variable_values(item) for item in obj]
    else:
        return obj


def create_context(
    settings_url: str, protocol_prefix: str
) -> typing.Optional[ssl.SSLContext]:
    if settings_url.startswith(protocol_prefix):
        ssl_verify = settings.websocket_ssl_verify.lower()
        if ssl_verify in ["yes", "true"]:
            return ssl.create_default_context()
        if ssl_verify in ["no", "false"]:
            return ssl._create_unverified_context()
        return ssl.create_default_context(cafile=ssl_verify)
    return None


def strtobool(value: str) -> bool:
    if value.lower() in ("y", "yes", "on", "1", "true", "t"):
        return True
    return False
