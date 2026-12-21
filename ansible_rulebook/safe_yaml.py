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
# Cloned from awx/awx/main/utils/safe_yaml.py
import re

import yaml

__all__ = ["safe_dump", "SafeLoader"]


class _UnsafeStr(str):
    """Marker subclass flagging a string for `!unsafe` tagging."""


_STR_TAG = "tag:yaml.org,2002:str"
_RESOLVER = yaml.resolver.Resolver()


def _is_type_ambiguous(value):
    """True if, written as an ordinary YAML scalar, `value` would not
    resolve back to a string (e.g. "001", "yes", "no", "", "null", "~").

    Ansible's `!unsafe` constructor re-derives a tagged scalar's type via
    plain-style implicit resolution instead of honoring how it was quoted,
    so `!unsafe '001'` loads back as the int 1, `!unsafe ''` as None, etc.
    These values can't carry Jinja delimiters anyway (the int/float/bool
    /null/timestamp resolvers never match a string containing `{`), so
    there's nothing for `!unsafe` to protect against. Leaving them as
    ordinary (quoted) strings lets normal YAML quoting rules -- which
    `!unsafe` bypasses, but regular string construction does not --
    preserve them on every Ansible version.
    """
    return _RESOLVER.resolve(yaml.ScalarNode, value, (True, False)) != _STR_TAG


class SafeStringDumper(yaml.SafeDumper):
    pass


SafeStringDumper.add_representer(
    _UnsafeStr,
    lambda dumper, value: dumper.represent_scalar("!unsafe", str(value)),
)


def _wrap_container(obj, memo, empty_factory, populate):
    """Build (or reuse) the wrapped copy of a container, via `memo`.

    Container identity is preserved via `memo` (keyed by id()) so that
    shared/aliased structures keep their shared identity and PyYAML can
    emit anchors/aliases for them instead of duplicating the content.
    """
    obj_id = id(obj)
    if obj_id in memo:
        return memo[obj_id]
    wrapped = empty_factory()
    memo[obj_id] = wrapped
    populate(wrapped, memo)
    return wrapped


def _populate_dict(obj, wrapped, memo):
    for key, value in obj.items():
        wrapped_key = _mark_unsafe(key, memo) if isinstance(key, str) else key
        wrapped[wrapped_key] = _mark_unsafe(value, memo)


def _populate_sequence(obj, wrapped, memo):
    for item in obj:
        wrapped.append(_mark_unsafe(item, memo))


def _populate_set(obj, wrapped, memo):
    for item in obj:
        wrapped.add(_mark_unsafe(item, memo))


def _mark_unsafe(obj, memo):
    """Recursively wrap strings as `_UnsafeStr`, preserving identity."""
    if isinstance(obj, dict):
        return _wrap_container(
            obj, memo, dict, lambda w, m: _populate_dict(obj, w, m)
        )
    if isinstance(obj, (list, tuple)):
        return _wrap_container(
            obj, memo, list, lambda w, m: _populate_sequence(obj, w, m)
        )
    if isinstance(obj, set):
        return _wrap_container(
            obj, memo, set, lambda w, m: _populate_set(obj, w, m)
        )
    if isinstance(obj, str):
        if _is_type_ambiguous(obj):
            return obj
        return _UnsafeStr(obj)
    return obj


def _is_trusted(key, value, safe_dict):
    return key in safe_dict and safe_dict.get(key) == value


def _tag_entry(key, value, safe_dict, memo):
    """Return the (possibly unsafe-tagged) key/value pair for one entry."""
    if _is_trusted(key, value, safe_dict):
        return key, value
    tagged_key = _mark_unsafe(key, memo) if isinstance(key, str) else key
    return tagged_key, _mark_unsafe(value, memo)


def _tagged_entries(x, safe_dict, memo):
    for key, value in x.items():
        yield _tag_entry(key, value, safe_dict, memo)


class SafeLoader(yaml.SafeLoader):
    def construct_yaml_unsafe(self, node):
        class UnsafeText(str):
            __UNSAFE__ = True

        node = UnsafeText(self.construct_scalar(node))
        return node


SafeLoader.add_constructor("!unsafe", SafeLoader.construct_yaml_unsafe)


def safe_dump(x, safe_dict=None):
    """
    Used to serialize an extra_vars dict to YAML

    By default, extra vars are marked as `!unsafe` in the generated yaml
    _unless_ they've been deemed "trusted" (meaning, they likely were set/added
    by a user with a high level of privilege).

    This function allows you to pass in a trusted `safe_dict` to allow
    certain extra vars so that they are _not_ marked as `!unsafe` in the
    resulting YAML.  Anything _not_ in this dict will automatically be
    `!unsafe`, except for strings that are type-ambiguous (e.g. "001",
    "yes", ""): those are dumped as ordinary strings instead, since
    `!unsafe` would cause Ansible to load them back as a different type
    (see `_is_type_ambiguous`).

    safe_dump({'a': 'b', 'c': 'd'}) ->
    !unsafe 'a': !unsafe 'b'
    !unsafe 'c': !unsafe 'd'

    safe_dump({'a': 'b', 'c': 'd'}, safe_dict={'a': 'b'})
    a: b
    !unsafe 'c': !unsafe 'd'
    """
    if not isinstance(x, dict):
        return yaml.dump_all(
            [_mark_unsafe(x, {})],
            None,
            Dumper=SafeStringDumper,
            default_flow_style=False,
        )

    if not x:
        return ""

    # Compare the top level keys so that we can find values that have
    # equality matches (and consider those branches safe)
    safe_dict = safe_dict or {}
    memo = {}
    # Seed the memo with the document itself before processing its
    # entries, so that an entry aliasing back to `x` resolves to this
    # same document (via _wrap_container's memo lookup) instead of
    # _mark_unsafe building a second, disconnected copy of it.
    document = {}
    memo[id(x)] = document
    document.update(_tagged_entries(x, safe_dict, memo))

    # Dump the whole document in a single call so that PyYAML
    # allocates anchor names (id001, id002, ...) once, document-wide.
    # Dumping each top-level key separately and concatenating the
    # fragments would let each call restart its own anchor counter,
    # producing duplicate anchor names when the fragments are later
    # parsed back as a single document.
    return yaml.dump_all(
        [document],
        None,
        Dumper=SafeStringDumper,
        default_flow_style=False,
        sort_keys=False,
    )


def sanitize_jinja(arg):
    """
    For some string, prevent usage of Jinja-like flags
    """
    if isinstance(arg, str):
        # If the argument looks like it contains Jinja expressions
        # {{ x }} ...
        if re.search(r"\{\{[^}]+}}", arg) is not None:
            raise ValueError("Inline Jinja variables are not allowed.")
        # If the argument looks like it contains Jinja statements/control
        # flow... {% if x.foo() %} ...
        if re.search(r"\{%[^%]+%}", arg) is not None:
            raise ValueError("Inline Jinja variables are not allowed.")
    return arg
