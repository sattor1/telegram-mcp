from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from telethon.sessions import StringSession

from tg_mcp import access


@pytest.fixture
def terminal(monkeypatch):
    tty = NS(isatty=lambda: True)
    monkeypatch.setattr(access, "sys", NS(stdin=tty, stdout=tty))
    store = {}
    keychain = Mock()
    keychain.get_password.side_effect = lambda service, user: store.get((service, user))
    keychain.set_password.side_effect = lambda service, user, value: store.update(
        {(service, user): value}
    )
    keychain.delete_password.side_effect = lambda service, user: store.pop((service, user))
    monkeypatch.setattr(access, "Keyring", lambda: keychain)
    client = AsyncMock()
    client.get_me.return_value = NS(id=11, bot=False)
    client.is_connected = Mock(return_value=True)
    client.session = NS(save=lambda: "fake-test-session")
    monkeypatch.setattr(access, "new_client", lambda *args: client)
    answers = iter(["42", "test-api-hash"])
    monkeypatch.setattr(access, "getpass", lambda prompt: next(answers))
    return client


async def test_profile_round_trip_and_logout(terminal, monkeypatch, capsys):
    grant = access.Grant(23, 123, True)
    monkeypatch.setattr(access, "permissions", AsyncMock(return_value=[grant]))
    await access.setup()
    assert access.load() == access.Profile(
        42, "test-api-hash", "fake-test-session", 11, [grant]
    )
    output = capsys.readouterr().out
    assert "fake-test-session" not in output and "test-api-hash" not in output
    terminal.log_out.assert_not_called()
    terminal.log_out.return_value = True
    await access.logout()
    assert access.load() is None
    terminal.log_out.assert_awaited_once()


async def test_aborted_new_login_does_not_leave_grants(terminal, monkeypatch):
    monkeypatch.setattr(access, "permissions", AsyncMock(side_effect=access.Refused("cancel")))
    terminal.is_user_authorized.return_value = True
    with pytest.raises(access.Refused):
        await access.setup()
    terminal.log_out.assert_awaited_once()
    assert access.load() is None


async def test_wrong_owner_disconnected(terminal):
    with pytest.raises(access.Refused):
        await access.connect(access.Profile(1, "test", "fake", 22, []))
    terminal.disconnect.assert_awaited_once()


def test_new_client_has_only_in_memory_session():
    client = access.new_client(42, "fake")
    assert isinstance(client.session, StringSession)
