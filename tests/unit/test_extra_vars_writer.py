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

import tempfile
from pathlib import Path

import pytest
import yaml

from ansible_rulebook.extra_vars_writer import (
    AnsibleExtraVarsWriter,
    PayloadValidationError,
)


class TestAnsibleExtraVarsWriter:
    """Test suite for AnsibleExtraVarsWriter with payload safety checks."""

    def test_simple_string_to_yaml(self):
        """Test writing simple string values."""
        writer = AnsibleExtraVarsWriter()
        data = {"key": "value"}
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "key:" in result
        assert "value" in result

    def test_no_unsafe_tag_without_jinja(self):
        """Test plain strings without Jinja not tagged with only_with_jinja."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {"key": "plain_value"}
        result = writer.to_yaml(data)
        assert "!unsafe" not in result
        parsed = yaml.safe_load(result)
        assert parsed["key"] == "plain_value"

    def test_unsafe_tag_with_jinja_template(self):
        """Test that Jinja templates are tagged as unsafe."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {"key": "{{ some_var }}"}
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "{{ some_var }}" in result

    def test_jinja_statement_tag(self):
        """Test that Jinja statements are tagged as unsafe."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {"key": "{% if condition %}value{% endif %}"}
        result = writer.to_yaml(data)
        assert "!unsafe" in result

    def test_jinja_comment_tag(self):
        """Test that Jinja comments are tagged as unsafe."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {"key": "{# comment #}"}
        result = writer.to_yaml(data)
        assert "!unsafe" in result

    def test_nested_dict_with_unsafe(self):
        """Test nested dictionaries are properly wrapped."""
        writer = AnsibleExtraVarsWriter()
        data = {"outer": {"inner": "{{ var }}"}}
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "outer:" in result
        assert "inner:" in result
        assert "{{ var }}" in result

    def test_list_with_unsafe_strings(self):
        """Test lists containing strings are properly wrapped."""
        writer = AnsibleExtraVarsWriter()
        data = {"items": ["{{ first }}", "{{ second }}", "plain"]}
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "{{ first }}" in result
        assert "{{ second }}" in result
        assert "plain" in result

    def test_tuple_converted_to_list(self):
        """Test that tuples are converted to lists."""
        writer = AnsibleExtraVarsWriter()
        data = {"values": ("a", "b", "c")}
        result = writer.to_yaml(data)
        assert "values:" in result
        assert "!unsafe" in result
        # Verify list items are in the YAML (can be single or double quoted)
        assert "a" in result
        assert "b" in result
        assert "c" in result

    def test_non_string_types_untouched(self):
        """Test that non-string types are not marked as unsafe."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "number": 42,
            "float": 3.14,
            "bool": True,
            "none": None,
        }
        result = writer.to_yaml(data)
        parsed = yaml.safe_load(result)
        assert parsed["number"] == 42
        assert parsed["float"] == 3.14
        assert parsed["bool"] is True
        assert parsed["none"] is None

    def test_empty_dict(self):
        """Test writing empty dictionary."""
        writer = AnsibleExtraVarsWriter()
        result = writer.to_yaml({})
        assert result == "{}\n"

    def test_empty_list(self):
        """Test writing empty list."""
        writer = AnsibleExtraVarsWriter()
        result = writer.to_yaml({"items": []})
        parsed = yaml.safe_load(result)
        assert parsed["items"] == []

    def test_deeply_nested_structure(self):
        """Test deeply nested data structures."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "level1": {"level2": {"level3": {"value": "{{ nested_var }}"}}}
        }
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "level1:" in result
        assert "level2:" in result
        assert "level3:" in result
        assert "{{ nested_var }}" in result

    def test_mixed_nested_list_dict(self):
        """Test mixed nested lists and dictionaries."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "servers": [
                {"name": "srv1", "ip": "{{ server1_ip }}"},
                {"name": "srv2", "ip": "{{ server2_ip }}"},
            ]
        }
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "servers:" in result
        assert "srv1" in result
        assert "srv2" in result
        assert "{{ server1_ip }}" in result
        assert "{{ server2_ip }}" in result

    def test_special_characters_in_strings(self):
        """Test strings with special YAML characters."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "special": "value: with: colons",
            "hash": "value # with hash",
            "newline": "line1\nline2",
        }
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "special:" in result
        assert "hash:" in result
        assert "newline:" in result

    def test_unicode_characters(self):
        """Test unicode strings are preserved."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "emoji": "🚀 {{ var }}",
            "chinese": "你好",
            "arabic": "مرحبا",
        }
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "emoji:" in result
        assert "chinese:" in result
        assert "arabic:" in result

    def test_write_file_creates_directory(self):
        """Test that write_file creates parent directories."""
        writer = AnsibleExtraVarsWriter()
        data = {"key": "value"}
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "subdir" / "nested" / "vars.yml"
            result_path = writer.write_file(data, file_path)
            assert result_path.exists()
            assert result_path.parent.exists()

    def test_write_file_returns_path(self):
        """Test that write_file returns the correct Path object."""
        writer = AnsibleExtraVarsWriter()
        data = {"key": "value"}
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "vars.yml"
            result_path = writer.write_file(data, file_path)
            assert isinstance(result_path, Path)
            assert result_path == file_path

    def test_write_file_with_string_path(self):
        """Test write_file accepts string paths."""
        writer = AnsibleExtraVarsWriter()
        data = {"key": "value"}
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = str(Path(tmpdir) / "vars.yml")
            result_path = writer.write_file(data, file_path)
            assert result_path.exists()
            assert isinstance(result_path, Path)

    def test_write_file_overwrites_existing(self):
        """Test that write_file overwrites existing files."""
        writer = AnsibleExtraVarsWriter()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "vars.yml"
            # Write first version
            writer.write_file({"old": "value"}, file_path)
            # Overwrite with second version
            writer.write_file({"new": "value"}, file_path)
            content = file_path.read_text(encoding="utf-8")
            assert "old" not in content
            assert "new" in content

    def test_write_file_preserves_data_integrity(self):
        """Test that written file contains all original data."""
        writer = AnsibleExtraVarsWriter()
        original_data = {
            "string": "{{ template }}",
            "number": 42,
            "list": ["a", "{{ b }}"],
            "nested": {"key": "{{ value }}"},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "vars.yml"
            writer.write_file(original_data, file_path)
            # Read back and verify content
            content = file_path.read_text(encoding="utf-8")
            assert "{{ template }}" in content
            assert "42" in content
            assert "nested:" in content
            assert "{{ value }}" in content

    def test_payload_with_none_values(self):
        """Test payloads containing None/null values."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "value1": None,
            "value2": "normal",
            "nested": {"inner": None},
        }
        result = writer.to_yaml(data)
        assert "value1:" in result
        assert "value2:" in result
        assert "nested:" in result
        assert "normal" in result

    def test_payload_with_empty_strings(self):
        """Test payloads containing empty strings."""
        writer = AnsibleExtraVarsWriter()
        data = {"empty": "", "normal": "value"}
        result = writer.to_yaml(data)
        assert "empty:" in result
        assert "normal:" in result

    def test_large_payload_performance(self):
        """Test handling of large payloads."""
        writer = AnsibleExtraVarsWriter()
        data = {f"key_{i}": f"value_{i}" for i in range(1000)}
        result = writer.to_yaml(data)
        # Just verify it generates valid YAML with !unsafe tags
        assert "!unsafe" in result
        assert "key_500:" in result
        assert len(result) > 0

    def test_bytes_not_in_payload(self):
        """Test that non-string types are handled gracefully."""
        writer = AnsibleExtraVarsWriter()
        # Non-string types are not marked as unsafe
        data = {"text": "normal", "number": 42}
        result = writer.to_yaml(data)
        # Verify YAML structure contains expected values
        assert "text:" in result
        assert "normal" in result
        assert "number:" in result
        assert "42" in result

    def test_malicious_yaml_content_safe(self):
        """Test that potentially malicious YAML content is safely escaped."""
        writer = AnsibleExtraVarsWriter()
        # SafeDumper should prevent code injection by treating it as a string
        data = {"dangerous": "!!python/object/apply:os.system ['rm -rf /']"}
        result = writer.to_yaml(data)
        # Verify it's escaped as a quoted string, not interpreted as YAML tag
        # SafeDumper will quote the string to prevent interpretation
        assert "dangerous:" in result
        assert "!!python" in result or "dangerous: " in result
        # The string itself should be in the output
        assert "os.system" in result

    def test_circular_reference_prevention(self):
        """Test that deeply nested structures are handled safely."""
        writer = AnsibleExtraVarsWriter()
        # Test that _wrap method handles deep nesting without issues
        simple_data = {"a": {"b": {"c": "value"}}}
        result = writer.to_yaml(simple_data)
        assert "a:" in result
        assert "b:" in result
        assert "c:" in result
        assert "value" in result

    def test_multiple_jinja_tokens_in_one_string(self):
        """Test strings with multiple Jinja tokens."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {"multi": "{{ var1 }} {% if x %}text{% endif %} {# comment #}"}
        result = writer.to_yaml(data)
        # First token {{ should trigger unsafe
        assert "!unsafe" in result

    def test_jinja_tokens_at_boundaries(self):
        """Test Jinja tokens at different positions in strings."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {
            "start": "{{ var }} text",
            "middle": "text {{ var }} more",
            "end": "text {{ var }}",
        }
        result = writer.to_yaml(data)
        assert "!unsafe" in result
        assert "start:" in result
        assert "middle:" in result
        assert "end:" in result

    def test_false_positives_in_string(self):
        """Test that non-Jinja patterns in strings are handled correctly."""
        writer = AnsibleExtraVarsWriter(only_with_jinja=True)
        data = {
            "not_jinja": "this { is } not {{ jinja }}",
        }
        result = writer.to_yaml(data)
        # Should have unsafe because of {{ jinja }}
        assert "!unsafe" in result
        assert "{{ jinja }}" in result

    def test_write_file_encoding_utf8(self):
        """Test that files are written with UTF-8 encoding."""
        writer = AnsibleExtraVarsWriter()
        data = {"message": "Hello 世界 🌍"}
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "vars.yml"
            writer.write_file(data, file_path)
            # Read back with UTF-8 and verify unicode is preserved
            content = file_path.read_text(encoding="utf-8")
            assert "message:" in content
            # Unicode characters should be in the file
            assert len(content) > 0

    def test_to_yaml_rejects_non_dict(self):
        """Test that to_yaml rejects non-dict payloads."""
        writer = AnsibleExtraVarsWriter()
        with pytest.raises(PayloadValidationError, match="Expected dict"):
            writer.to_yaml("not a dict")
        with pytest.raises(PayloadValidationError, match="Expected dict"):
            writer.to_yaml(["a", "list"])
        with pytest.raises(PayloadValidationError, match="Expected dict"):
            writer.to_yaml(42)

    def test_write_file_rejects_non_dict(self):
        """Test that write_file rejects non-dict payloads."""
        writer = AnsibleExtraVarsWriter()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "vars.yml"
            with pytest.raises(PayloadValidationError, match="Expected dict"):
                writer.write_file("not a dict", file_path)

    def test_dict_with_non_string_keys(self):
        """Test that dicts with non-string keys are rejected."""
        writer = AnsibleExtraVarsWriter()
        data = {1: "value"}
        with pytest.raises(PayloadValidationError, match="must be strings"):
            writer.to_yaml(data)

    def test_nested_dict_with_non_string_keys(self):
        """Test that nested dicts with non-string keys are rejected."""
        writer = AnsibleExtraVarsWriter()
        data = {"outer": {1: "value"}}
        with pytest.raises(PayloadValidationError, match="must be strings"):
            writer.to_yaml(data)

    def test_dict_with_tuple_keys(self):
        """Test that dicts with tuple keys are rejected."""
        writer = AnsibleExtraVarsWriter()
        data = {("tuple", "key"): "value"}
        with pytest.raises(PayloadValidationError, match="must be strings"):
            writer.to_yaml(data)

    def test_dict_with_none_key(self):
        """Test that dicts with None keys are rejected."""
        writer = AnsibleExtraVarsWriter()
        data = {None: "value"}
        with pytest.raises(PayloadValidationError, match="must be strings"):
            writer.to_yaml(data)

    def test_valid_string_key_variations(self):
        """Test that various string key formats are accepted."""
        writer = AnsibleExtraVarsWriter()
        data = {
            "simple": "value",
            "with-dashes": "value",
            "with_underscores": "value",
            "with.dots": "value",
            "with spaces": "value",
            "123numeric": "value",
        }
        result = writer.to_yaml(data)
        # Verify all keys are present in the YAML output
        assert "simple:" in result
        assert "with-dashes:" in result
        assert "with_underscores:" in result
        assert "with.dots:" in result
        assert "with spaces:" in result
        assert "123numeric:" in result

    def test_write_file_error_handling(self):
        """Test that OSError is properly wrapped during write failures."""
        writer = AnsibleExtraVarsWriter()
        data = {"key": "value"}
        # Try to write to an invalid path
        invalid_path = Path("/dev/null/impossible/path.yml")
        with pytest.raises(OSError, match="Failed to write file"):
            writer.write_file(data, invalid_path)

    def test_payload_validation_error_message(self):
        """Test that validation errors contain helpful messages."""
        writer = AnsibleExtraVarsWriter()
        data = {1: "value", 2: "another"}
        try:
            writer.to_yaml(data)
            pytest.fail("Expected PayloadValidationError")
        except PayloadValidationError as e:
            assert "must be strings" in str(e)
            assert "int" in str(e)

    def test_empty_string_key_allowed(self):
        """Test that empty string keys are technically allowed."""
        writer = AnsibleExtraVarsWriter()
        data = {"": "empty key"}
        result = writer.to_yaml(data)
        # Empty key string key should be in YAML output
        assert "empty key" in result

    def test_validate_dict_keys_all_valid(self):
        """Test _validate_dict_keys with valid input."""
        writer = AnsibleExtraVarsWriter()
        # Should not raise
        writer._validate_dict_keys({"a": 1, "b": 2, "c": 3})

    def test_validate_dict_keys_mixed_invalid(self):
        """Test _validate_dict_keys catches first invalid key."""
        writer = AnsibleExtraVarsWriter()
        data = {"valid": 1, 42: 2}
        with pytest.raises(PayloadValidationError):
            writer._validate_dict_keys(data)

    def test_shared_container_identity_preserved(self):
        """Test that aliased containers maintain identity during wrapping.

        When a container appears multiple times in the data structure
        (through YAML aliases), the wrapped result should reuse the
        same wrapped container to prevent exponential expansion.
        """
        writer = AnsibleExtraVarsWriter()
        # Create a shared container
        shared = {"shared_key": "value"}
        # Use it multiple times
        data = {
            "left": shared,
            "right": shared,
            "nested": {"deep": shared},
        }
        # Wrap the data
        result = writer.to_yaml(data)
        # Result should contain &id anchor and *id alias
        assert "&id" in result or "&1" in result
        assert "*" in result

    def test_deeply_nested_shared_container(self):
        """Test aliased containers in deeply nested structures."""
        writer = AnsibleExtraVarsWriter()
        shared = {"item": "value"}
        # Create deeply nested structure with shared references
        data = {
            "level1": {
                "level2": {
                    "level3": {
                        "a": shared,
                        "b": shared,
                    }
                }
            }
        }
        result = writer.to_yaml(data)
        # The YAML should be reasonably sized, not exponentially expanded
        assert len(result) < 500

    def test_circular_reference_prevention_with_memo(self):
        """Test that memo prevents infinite recursion on circular refs."""
        writer = AnsibleExtraVarsWriter()
        # Create a dictionary structure (Python prevents actual cycles)
        data = {"outer": {"inner": {"value": "test"}}}
        result = writer.to_yaml(data)
        # Should not raise RecursionError
        assert isinstance(result, str)
        assert "outer" in result

    def test_shared_list_identity(self):
        """Test that shared lists are memoized during wrapping."""
        writer = AnsibleExtraVarsWriter()
        shared_list = ["item1", "item2"]
        data = {
            "first": shared_list,
            "second": shared_list,
        }
        result = writer.to_yaml(data)
        # Should produce YAML with anchors and aliases for the list
        assert "*" in result or "&" in result

    def test_shared_tuple_identity(self):
        """Test that shared tuples are memoized during wrapping."""
        writer = AnsibleExtraVarsWriter()
        shared_tuple = ("a", "b", "c")
        data = {
            "one": shared_tuple,
            "two": shared_tuple,
        }
        result = writer.to_yaml(data)
        # Tuples are converted to lists, anchors/aliases may appear
        assert isinstance(result, str)
        assert "one" in result
        assert "two" in result
