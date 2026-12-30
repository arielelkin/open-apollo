# SPDX-License-Identifier: GPL-2.0-only
import os
import socket
import stat
import struct
from unittest.mock import Mock

import pytest

from vst3_1176 import ControlPort, NO_NEEDLE, published_session


SESSION = 'insert-0123456789abcdef01234567'
TEST_SESSION = 'test-0123456789abcdef01234567'
PEER_UID = 12345


@pytest.fixture
def runtime(tmp_path):
    if not os.getuid() or os.getuid() != os.geteuid():
        pytest.skip('publication requires an unprivileged desktop user')
    path = tmp_path / 'runtime'
    path.mkdir(mode=0o700)
    return path


def test_title_specific_locator(runtime):
    with published_session(runtime, SESSION, PEER_UID, key="gray"):
        folder = runtime / "open-apollo"
        assert (folder / "gray.active").read_text() == f"{PEER_UID} {SESSION}\n"
        assert not (folder / "1176.active").exists()
    assert not (folder / "gray.active").exists()
    with pytest.raises(ValueError), published_session(runtime, SESSION, PEER_UID, key="../bad"):
        pytest.fail("accepted a path as a title")


@pytest.mark.parametrize("width", (5, 38, 39, 64))
def test_title_stamp_precedes_all_device_work(width):
    controls = Mock(meter=None, values=(0,) * width)
    controls.service.return_value = (1, True)
    ticket, values = (2, 4, 8), (7602, 9380, 0, 32768, 0) + (1,) * (width - 5)
    app, owner = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with app, owner:
        port = ControlPort(owner, controls, code=2)
        body = struct.pack(f'={3 + width}I', *ticket, *values)
        for invalid in (body, struct.pack('=I', 3) + body, struct.pack('=I', 2) + body + b'x'):
            app.send(invalid)
            with pytest.raises(ValueError):
                port.service()
        controls.service.assert_not_called()
        app.send(struct.pack('=I', 2) + body)
        assert port.service() == (ticket, 1, True, None)
        assert controls.service.call_args.args == (values,)
        assert app.recv(32) == struct.pack('=5I', *ticket, 1, NO_NEEDLE)


@pytest.mark.parametrize('session, peer_uid', [(SESSION, PEER_UID), (TEST_SESSION, 0xfffffffe)])
def test_published_only_within_context(runtime, session, peer_uid):
    marker = runtime / 'open-apollo' / '1176.active'
    with published_session(runtime, session, peer_uid) as path:
        assert path == marker
        assert marker.read_bytes() == f'{peer_uid} {session}\n'.encode('ascii')
        info = marker.lstat()
        assert stat.S_ISREG(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o600
        assert info.st_uid == os.getuid()
        assert list(marker.parent.iterdir()) == [marker]
    assert list(marker.parent.iterdir()) == []


def test_exception_removes_marker(runtime):
    with pytest.raises(RuntimeError, match='session failed'):
        with published_session(runtime, SESSION, PEER_UID):
            raise RuntimeError('session failed')
    assert list((runtime / 'open-apollo').iterdir()) == []


def test_second_publisher_cannot_replace_marker(runtime):
    with published_session(runtime, SESSION, PEER_UID) as marker:
        original = marker.stat()
        with pytest.raises(FileExistsError):
            with published_session(runtime, TEST_SESSION, PEER_UID):
                pytest.fail('published over an existing session')
        assert os.path.samestat(marker.stat(), original)
        assert list(marker.parent.iterdir()) == [marker]


def test_existing_symlink_is_preserved(runtime):
    folder = runtime / 'open-apollo'
    folder.mkdir(mode=0o700)
    marker = folder / '1176.active'
    marker.symlink_to('missing')
    with pytest.raises(FileExistsError):
        with published_session(runtime, SESSION, PEER_UID):
            pytest.fail('published over a symlink')
    assert os.readlink(marker) == 'missing'
    assert list(folder.iterdir()) == [marker]


def test_replacement_is_preserved_on_exit(runtime):
    with published_session(runtime, SESSION, PEER_UID) as marker:
        payload = marker.read_bytes()
        marker.unlink()
        marker.write_bytes(payload)
        replacement = marker.stat()
    assert os.path.samestat(marker.stat(), replacement)


@pytest.mark.parametrize('session', ['default', SESSION[:-1], SESSION + '0',
                                     SESSION.upper(), SESSION + '\n', 'insert-' + 'é' * 24])
def test_rejects_malformed_session(runtime, session):
    with pytest.raises(ValueError, match='session name'):
        with published_session(runtime, session, PEER_UID):
            pytest.fail('published a malformed session')
    assert list(runtime.iterdir()) == []


@pytest.mark.parametrize('peer_uid', [0, -1, 0xffffffff, 0x100000000, True, '12345'])
def test_rejects_invalid_worker_uid(runtime, peer_uid):
    with pytest.raises(ValueError, match='worker UID'):
        with published_session(runtime, SESSION, peer_uid):
            pytest.fail('published an invalid worker UID')
    assert list(runtime.iterdir()) == []


@pytest.mark.parametrize('real_uid, effective_uid', [(0, 0), (1000, 0), (1000, 1001)])
def test_requires_unprivileged_desktop_user(tmp_path, monkeypatch, real_uid, effective_uid):
    monkeypatch.setattr(os, 'getuid', lambda: real_uid)
    monkeypatch.setattr(os, 'geteuid', lambda: effective_uid)
    with pytest.raises(PermissionError, match='unprivileged desktop account'):
        with published_session(tmp_path, SESSION, PEER_UID):
            pytest.fail('published from an unsuitable account')
    assert list(tmp_path.iterdir()) == []


def test_rejects_relative_runtime(runtime, monkeypatch):
    monkeypatch.chdir(runtime.parent)
    with pytest.raises(ValueError, match='must be absolute'):
        with published_session(runtime.name, SESSION, PEER_UID):
            pytest.fail('published under a relative runtime directory')
    assert list(runtime.iterdir()) == []


@pytest.mark.parametrize('subfolder', [False, True])
def test_rejects_runtime_directory_with_public_mode(runtime, subfolder):
    path = runtime
    if subfolder:
        path /= 'open-apollo'
        path.mkdir(mode=0o700)
    path.chmod(0o755)
    with pytest.raises(PermissionError, match='private'):
        with published_session(runtime, SESSION, PEER_UID):
            pytest.fail('published under a public runtime directory')
    assert list(path.iterdir()) == []


@pytest.mark.parametrize('subfolder', [False, True])
def test_rejects_symlinked_runtime_directory(runtime, subfolder):
    target = runtime.parent / 'target'
    target.mkdir(mode=0o700)
    alias = runtime / 'open-apollo' if subfolder else runtime.parent / 'alias'
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(OSError):
        with published_session(runtime if subfolder else alias, SESSION, PEER_UID):
            pytest.fail('published through a directory symlink')
    assert list(target.iterdir()) == []


def test_short_write_never_publishes_marker(runtime, monkeypatch):
    folder = runtime / 'open-apollo'
    original_write = os.write

    def short_write(fd, data):
        count = original_write(fd, data[:-1])
        assert not (folder / '1176.active').exists()
        return count

    monkeypatch.setattr(os, 'write', short_write)
    with pytest.raises(OSError, match='short 1176 locator write'):
        with published_session(runtime, SESSION, PEER_UID):
            pytest.fail('published an incomplete marker')
    assert list(folder.iterdir()) == []
