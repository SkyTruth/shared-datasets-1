"""Exercise the installer with only the source files its Docker layer receives."""

from __future__ import annotations


import pytest
from scripts import ci_install_tools as installer


@pytest.mark.parametrize('architecture', ['x86_64', 'aarch64'])
@pytest.mark.parametrize('corrupt', [False, True])
def test_shellcheck_install_verifies_the_pinned_archive_before_writing(tmp_path, monkeypatch, architecture, corrupt):
    import hashlib
    import io
    import tarfile
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w:gz') as archive:
        member = tarfile.TarInfo('shellcheck-v0.11.0/shellcheck')
        member.size = len(b'tested binary')
        archive.addfile(member, io.BytesIO(b'tested binary'))
    raw = payload.getvalue()
    monkeypatch.setattr(installer.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(installer.platform, 'machine', lambda: architecture)
    monkeypatch.setattr(installer, 'download', lambda _: raw + (b'corruption' if corrupt else b''))
    monkeypatch.setattr(installer, 'SHELLCHECK_SHA256', dict.fromkeys(('amd64','arm64'), hashlib.sha256(raw).hexdigest()))
    if corrupt:
        with pytest.raises(ValueError, match='checksum mismatch'):
            installer.install(tmp_path, ['shellcheck'])
        assert not (tmp_path/'bin/shellcheck').exists()
    else:
        installer.install(tmp_path, ['shellcheck'])
        assert (tmp_path/'bin/shellcheck').read_bytes() == b'tested binary'
