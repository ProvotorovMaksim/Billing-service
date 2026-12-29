import pytest
from models import minor, transition
from auth import authenticate
from fastapi import HTTPException


def test_money():
    assert minor("1.01") == 101
    for bad in ["0", "-1", "1.001", "NaN", "1e20"]:
        with pytest.raises(ValueError):
            minor(bad)


def test_state():
    assert not transition("SUCCEEDED", "PENDING")
    assert not transition("AUTHORIZED", "PENDING")
    assert transition("UNKNOWN", "SUCCEEDED")


def test_denied():
    with pytest.raises(HTTPException):
        authenticate("")


def test_config(monkeypatch):
    from settings import validate

    monkeypatch.setenv("KAFKA_BROKER_URL", "wrong")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "different")
    with pytest.raises(RuntimeError):
        validate()
    monkeypatch.delenv("KAFKA_BROKER_URL")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BANK_MODE", "live")
    with pytest.raises(RuntimeError):
        validate()
