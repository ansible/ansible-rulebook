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

from pathlib import Path
from typing import Any

import yaml


class PayloadValidationError(Exception):
    """Raised when payload validation fails."""

    pass


class AnsibleExtraVarsWriter:
    """Serializes nested Python data structures to Ansible extra-vars YAML

    with localized !unsafe tagging.
    """

    class _UnsafeString(str):
        """Internal marker subclass for strings needing the !unsafe tag."""

    class _UnsafeDumper(yaml.SafeDumper):
        """Isolated SafeDumper subclass so global PyYAML state stays clean."""

    def __init__(self, only_with_jinja: bool = False) -> None:
        self.only_with_jinja = only_with_jinja
        self._UnsafeDumper.add_representer(
            self._UnsafeString, self._represent_unsafe
        )

    @staticmethod
    def _represent_unsafe(dumper: yaml.Dumper, data: str) -> yaml.Node:
        return dumper.represent_scalar("!unsafe", str(data))

    def _validate_dict_keys(self, obj: dict) -> None:
        """Validate that dict keys are strings."""
        for key in obj.keys():
            if not isinstance(key, str):
                raise PayloadValidationError(
                    f"Dictionary keys must be strings, got "
                    f"{type(key).__name__}: {key!r}"
                )

    def _wrap(self, obj: Any, memo: dict[int, Any] | None = None) -> Any:
        """Wrap object, preserving container identity via memoization.

        Args:
            obj: Object to wrap
            memo: Cache mapping id(container) to wrapped result.
                  Prevents exponential expansion of aliased containers.
        """
        if memo is None:
            memo = {}

        if isinstance(obj, dict):
            obj_id = id(obj)
            if obj_id in memo:
                return memo[obj_id]

            self._validate_dict_keys(obj)
            wrapped = {}
            memo[obj_id] = wrapped
            for k, v in obj.items():
                wrapped[k] = self._wrap(v, memo)
            return wrapped

        if isinstance(obj, list):
            obj_id = id(obj)
            if obj_id in memo:
                return memo[obj_id]

            wrapped = []
            memo[obj_id] = wrapped
            for item in obj:
                wrapped.append(self._wrap(item, memo))
            return wrapped

        if isinstance(obj, tuple):
            obj_id = id(obj)
            if obj_id in memo:
                return memo[obj_id]

            wrapped = []
            memo[obj_id] = wrapped
            for item in obj:
                wrapped.append(self._wrap(item, memo))
            return wrapped

        if isinstance(obj, str):
            if not self.only_with_jinja or any(
                token in obj for token in ("{{", "{%", "{#")
            ):
                return self._UnsafeString(obj)
        return obj

    def to_yaml(self, data: dict[str, Any]) -> str:
        """Returns the YAML string with !unsafe tags embedded.

        Args:
            data: Dictionary to serialize. Must have string keys.

        Returns:
            YAML string with !unsafe tags for string values.

        Raises:
            PayloadValidationError: If payload contains invalid structures.
        """
        if not isinstance(data, dict):
            raise PayloadValidationError(
                f"Expected dict, got {type(data).__name__}"
            )
        wrapped = self._wrap(data)
        return yaml.dump(
            wrapped,
            Dumper=self._UnsafeDumper,
            default_flow_style=False,
            sort_keys=False,
        )

    def write_file(self, data: dict[str, Any], file_path: str | Path) -> Path:
        """Writes the tagged extra vars directly to a YAML file.

        Args:
            data: Dictionary to serialize. Must have string keys.
            file_path: Path where YAML file will be written.

        Returns:
            Path object pointing to the written file.

        Raises:
            PayloadValidationError: If payload contains invalid structures.
            OSError: If file cannot be written.
        """
        if not isinstance(data, dict):
            raise PayloadValidationError(
                f"Expected dict, got {type(data).__name__}"
            )
        path = Path(file_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.to_yaml(data), encoding="utf-8")
        except OSError as e:
            raise OSError(f"Failed to write file {path}: {e}") from e
        return path
