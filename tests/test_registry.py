import pytest

from app.worker.registry import TaskRegistry


def test_register_and_get():
    reg = TaskRegistry()

    @reg.register("hello")
    def hello(ctx, payload):
        return {"ok": True}

    assert reg.get("hello") is hello
    assert reg.names() == ["hello"]


def test_unknown_task_returns_none():
    assert TaskRegistry().get("nope") is None


def test_duplicate_registration_is_rejected():
    reg = TaskRegistry()
    reg.register("a")(lambda ctx, payload: None)
    with pytest.raises(ValueError):
        reg.register("a")(lambda ctx, payload: None)