"""Translate protocol-specific representations without changing source evidence."""
import json


def decode_value(value):
    """Decode an attribute that can hold a JSON scalar as well as an object."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def decode_json(value):
    """Preserve literal text in message fields, including strings like 'null'."""
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        return decode_value(value)
    return value
