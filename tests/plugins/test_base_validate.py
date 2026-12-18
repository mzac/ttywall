"""validate_options keeps its per-schema validator between calls and still reports every bad value."""
import jsonschema
import pytest

from ttywall.plugins.base import load_registry, validate_options


def test_validate_options_repeats_and_still_refuses():
    cls = load_registry().get("homeassistant")
    good = {"id": "x", "type": "homeassistant", "url": "http://ha.example.net:8123", "token_env": "T"}
    for _ in range(3):
        validate_options(cls, good)
        with pytest.raises(jsonschema.ValidationError):
            validate_options(cls, {**good, "verify": "soon"})
