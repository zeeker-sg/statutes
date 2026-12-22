"""Bounded reads of private inputs relative to a batch manifest."""

import json

from scripts import first_50_offline as gate


def read_bytes(path, root, limit):
    gate.require(
        path.resolve().is_relative_to(root) and path.resolve() == path, "unsafe-input-path"
    )
    gate.require(path.is_file(), "missing-input-file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    gate.require(len(data) <= limit, "input-size-limit")
    return data


def object_pairs(pairs):
    result = dict(pairs)
    gate.require(len(result) == len(pairs), "duplicate-json-key")
    return result


def read_json(path, root):
    obj = json.loads(read_bytes(path, root, 64 * 1024 * 1024), object_pairs_hook=object_pairs)
    gate.require(isinstance(obj, dict), "invalid-json-object")
    return obj
