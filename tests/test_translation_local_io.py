
import pytest

from scripts import translation_local_io as local_io


@pytest.mark.parametrize("kind", ["same", "symlink", "hardlink"])
def test_protected_aliases_preserve_input(tmp_path, kind):
    source = tmp_path / "source"
    source.write_bytes(b"original")
    output = tmp_path / "output"
    if kind == "same":
        output = source
    elif kind == "symlink":
        output.symlink_to(source)
    else:
        output.hardlink_to(source)
    with pytest.raises(local_io.TranslationLocalIOError, match="alias|symlink"):
        with local_io.candidate_output(output, protected=[source]):
            pytest.fail("alias reached writer")
    assert source.read_bytes() == b"original"
