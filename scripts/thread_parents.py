import json
from functools import lru_cache


def _walk(obj, found):
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(val, str) and 'parent' in key.lower() and 'thread' in key.lower() and len(val) == 36:
                found.add(val)
            else:
                _walk(val, found)
    elif isinstance(obj, list):
        for val in obj:
            _walk(val, found)


@lru_cache(maxsize=4096)
def _parent_ids_str(value):
    found = set()
    try:
        _walk(json.loads(value), found)
    except Exception:
        pass
    return frozenset(found)


def parent_ids(value):
    """Extract parent-thread UUIDs from a Codex source/thread_source value.

    Shared by Get-CodexT3Related.py and Get-CodexLeaves.py. String inputs
    (the DB case) are memoized: identical source JSON repeats across many
    threads, and this used to be re-parsed per row.
    """
    if isinstance(value, str) and value.startswith('{'):
        return set(_parent_ids_str(value))
    if isinstance(value, (dict, list)):
        found = set()
        _walk(value, found)
        return found
    return set()
