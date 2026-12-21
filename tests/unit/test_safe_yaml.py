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
#
# -*- coding: utf-8 -*-
# Cloned from awx/awx/main/tests/unit/utils/test_safe_yaml.py

import re
from copy import deepcopy

import pytest
import yaml

from ansible_rulebook.safe_yaml import SafeLoader, safe_dump, sanitize_jinja


@pytest.mark.parametrize("value", [None, 1, 1.5, []])
def test_native_types(value):
    # Native non-string types dump the same way as `yaml.safe_dump`
    assert safe_dump(value) == yaml.safe_dump(value)


def test_empty():
    assert safe_dump({}) == ""


def test_raw_string():
    assert safe_dump("foo") == "!unsafe 'foo'\n"


def test_kv_null():
    assert safe_dump({"a": None}) == "!unsafe 'a': null\n"


def test_kv_null_safe():
    assert safe_dump({"a": None}, {"a": None}) == "a: null\n"


def test_kv_null_unsafe():
    # "" is type-ambiguous (Ansible's `!unsafe` loads it back as None), so
    # it's dumped as an ordinary (untagged) string instead of `!unsafe`.
    assert safe_dump({"a": ""}, {"a": None}) == "!unsafe 'a': ''\n"


def test_kv_int():
    assert safe_dump({"a": 1}) == "!unsafe 'a': 1\n"


def test_kv_float():
    assert safe_dump({"a": 1.5}) == "!unsafe 'a': 1.5\n"


def test_kv_unsafe():
    assert safe_dump({"a": "b"}) == "!unsafe 'a': !unsafe 'b'\n"


def test_kv_unsafe_unicode():
    assert safe_dump({"a": "🐉"}) == "!unsafe 'a': !unsafe \"\\U0001F409\"\n"


def test_kv_unsafe_in_list():
    assert safe_dump({"a": ["b"]}) == "!unsafe 'a':\n- !unsafe 'b'\n"


def test_kv_unsafe_in_mixed_list():
    assert safe_dump({"a": [1, "b"]}) == "!unsafe 'a':\n- 1\n- !unsafe 'b'\n"


def test_kv_unsafe_deep_nesting():
    yaml = safe_dump({"a": [1, [{"b": {"c": [{"d": "e"}]}}]]})
    for x in ("a", "b", "c", "d", "e"):
        assert "!unsafe '{}'".format(x) in yaml


def test_kv_unsafe_in_set():
    dumped = safe_dump({"a": {"{{ 7 * 7 }}"}})
    assert "!unsafe 'a'" in dumped
    assert "!unsafe '{{ 7 * 7 }}'" in dumped
    loaded = yaml.load(dumped, Loader=SafeLoader)
    member = next(iter(loaded["a"]))
    assert member == "{{ 7 * 7 }}"
    assert getattr(member, "__UNSAFE__", False) is True


def test_safe_marking_set():
    trusted = {"a", "b"}
    dumped = safe_dump({"values": trusted}, safe_dict={"values": trusted})
    assert "!unsafe" not in dumped


def test_repeated_set_reference_uses_single_anchor():
    shared = {"b"}
    dumped = safe_dump({"a": [shared, shared]})
    assert dumped.count("&id") == 1
    assert "*id" in dumped
    loaded = yaml.load(dumped, Loader=SafeLoader)
    assert loaded["a"][0] is loaded["a"][1]


def test_kv_unsafe_multiple():
    assert safe_dump({"a": "b", "c": "d"}) == "\n".join(
        ["!unsafe 'a': !unsafe 'b'", "!unsafe 'c': !unsafe 'd'", ""]
    )


def test_safe_marking():
    assert safe_dump({"a": "b"}, safe_dict={"a": "b"}) == "a: b\n"


def test_safe_marking_mixed():
    assert safe_dump({"a": "b", "c": "d"}, safe_dict={"a": "b"}) == "\n".join(
        ["a: b", "!unsafe 'c': !unsafe 'd'", ""]
    )


def test_safe_marking_deep_nesting():
    deep = {"a": [1, [{"b": {"c": [{"d": "e"}]}}]]}
    yaml = safe_dump(deep, deepcopy(deep))
    for x in ("a", "b", "c", "d", "e"):
        assert "!unsafe '{}'".format(x) not in yaml


def test_deep_diff_unsafe_marking():
    deep = {"a": [1, [{"b": {"c": [{"d": "e"}]}}]]}
    jt_vars = deepcopy(deep)
    deep["a"][1][0]["b"]["z"] = "not safe"
    yaml = safe_dump(deep, jt_vars)
    assert "!unsafe 'z'" in yaml


def test_repeated_list_reference_uses_single_anchor():
    shared = ["b"]
    dumped = safe_dump({"a": [shared, shared]})
    assert dumped.count("&id") == 1
    assert "*id" in dumped
    loaded = yaml.load(dumped, Loader=SafeLoader)
    assert loaded["a"][0] is loaded["a"][1]


def test_repeated_dict_reference_uses_single_anchor():
    shared = {"x": "y"}
    dumped = safe_dump({"a": [shared, shared]})
    assert dumped.count("&id") == 1
    assert "*id" in dumped
    loaded = yaml.load(dumped, Loader=SafeLoader)
    assert loaded["a"][0] is loaded["a"][1]


def test_distinct_aliased_values_get_unique_anchors_in_one_document():
    # Regression test: dumping each top-level key separately (and
    # concatenating the fragments) made every fragment restart its own
    # anchor counter at "id001", producing duplicate anchor names once
    # the fragments were parsed back as a single YAML document.
    shared_a = ["s"]
    shared_b = ["t"]
    dumped = safe_dump({"a": [shared_a, shared_a], "b": [shared_b, shared_b]})

    anchors = re.findall(r"&(id\d+)", dumped)
    assert len(anchors) == len(set(anchors))

    loaded = yaml.load(dumped, Loader=SafeLoader)
    assert loaded["a"][0] is loaded["a"][1]
    assert loaded["b"][0] is loaded["b"][1]
    assert loaded["a"][0] is not loaded["b"][0]


def test_self_referencing_mapping_aliases_back_to_document_root():
    # Regression test: the memo wasn't seeded with the document itself
    # before its entries were processed, so an entry aliasing back to the
    # input mapping resolved to a second, disconnected copy instead of the
    # actual document root.
    data = {}
    data["self"] = data

    root = yaml.compose(safe_dump(data))
    assert root.value[0][1] is root


def test_safe_loader_marks_unsafe_string():
    loaded = yaml.load("foo: !unsafe 'bar'", Loader=SafeLoader)
    assert loaded["foo"] == "bar"
    assert getattr(loaded["foo"], "__UNSAFE__", False) is True


def test_safe_loader_round_trip_with_safe_dump():
    dumped = safe_dump({"a": "b"})
    loaded = yaml.load(dumped, Loader=SafeLoader)
    assert loaded["a"] == "b"
    assert getattr(loaded["a"], "__UNSAFE__", False) is True


def test_safe_loader_leaves_plain_strings_alone():
    loaded = yaml.load("foo: bar", Loader=SafeLoader)
    assert loaded["foo"] == "bar"
    assert getattr(loaded["foo"], "__UNSAFE__", False) is False


def test_safe_loader_rejects_python_object_tags():
    # SafeLoader must inherit from yaml.SafeLoader, not yaml.Loader, so
    # that arbitrary Python object/callable tags stay unconstructable.
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.load(
            "!!python/object/apply:builtins.str [123]", Loader=SafeLoader
        )


def test_sanitize_jinja_plain_string():
    assert sanitize_jinja("plain text") == "plain text"


@pytest.mark.parametrize("value", [None, 1, 1.5, ["a"], {"a": "b"}])
def test_sanitize_jinja_non_string_passthrough(value):
    assert sanitize_jinja(value) == value


def test_sanitize_jinja_expression_raises():
    with pytest.raises(
        ValueError, match="Inline Jinja variables are not allowed."
    ):
        sanitize_jinja("{{ foo }}")


def test_sanitize_jinja_statement_raises():
    with pytest.raises(
        ValueError, match="Inline Jinja variables are not allowed."
    ):
        sanitize_jinja("{% if x %}y{% endif %}")


def test_sanitize_jinja_comment_is_not_checked():
    # sanitize_jinja only guards against {{ }} and {% %}, not {# #}
    assert sanitize_jinja("{# comment #}") == "{# comment #}"


ansible_dataloader = pytest.importorskip("ansible.parsing.dataloader")


def _load_as_ansible_extra_vars(tmp_path, data, safe_dict=None):
    """Round-trip `data` through `safe_dump` and Ansible's real `-e @file.yml`
    loader, i.e. `ansible.utils.vars.load_extra_vars`'s `@file` branch:
    `loader.load_from_file(path)`.

    This repo's own `SafeLoader` just returns `!unsafe` scalars as literal
    text, so it can't catch divergence from Ansible's real `!unsafe`
    constructor, which re-resolves the scalar's implicit type.

    `trusted_as_template` is deliberately omitted: it's only accepted by
    `DataLoader.load_from_file()` on newer Ansible Core (it doesn't exist
    at all on Core 2.15/2.16), and it has no bearing on what these tests
    check -- type/key preservation for `!unsafe`-tagged scalars, which is
    unaffected by it either way.
    """
    path = tmp_path / "extra_vars.yml"
    path.write_text(safe_dump(data, safe_dict))
    return ansible_dataloader.DataLoader().load_from_file(str(path))


@pytest.mark.parametrize(
    "raw_value", ["001", "yes", "no", "", "1.50", "null", "~"]
)
def test_ansible_extra_vars_loader_preserves_numeric_looking_strings(
    tmp_path, raw_value
):
    # Regression test: Ansible's `!unsafe` constructor re-derives the
    # scalar's type via implicit resolution instead of trusting that it's
    # a string, so `!unsafe '001'` loads back as the int 1, `!unsafe 'yes'`
    # as True, `!unsafe ''` as None, etc. `safe_dump` must round-trip these
    # values as the original strings through Ansible's actual extra-vars
    # loader, not just this repo's `SafeLoader`.
    loaded = _load_as_ansible_extra_vars(tmp_path, {"a": raw_value})
    assert isinstance(loaded["a"], str)
    assert loaded["a"] == raw_value


def test_ansible_extra_vars_loader_preserves_distinct_lookalike_keys(tmp_path):
    # Regression test: tagging string keys as `!unsafe` means a string key
    # like "001" loads back as the int 1 via the same type-coercion as
    # above. If the mapping also has a literal int key 1, both collide and
    # Ansible's loader warns about a duplicate key and keeps only one,
    # silently dropping an entry.
    loaded = _load_as_ansible_extra_vars(
        tmp_path, {"001": "string-key-value", 1: "int-key-value"}
    )
    assert len(loaded) == 2
    assert loaded["001"] == "string-key-value"
    assert loaded[1] == "int-key-value"
