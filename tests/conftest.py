import pytest

from studio.room import Studio
from tests.fakes import fake_factory


@pytest.fixture
def make_studio(tmp_path):
    def _make(script, registry=None, **attrs):
        return Studio(tmp_path, adapter_factory=fake_factory(script, registry, **attrs))
    return _make
