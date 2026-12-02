"""File contract for release translation sources."""

from contextlib import contextmanager
import gzip
import io

SUFFIX = ".metadata-translations.csv.gz"
LEGACY_SUFFIX = ".metadata-translations.csv"
SUFFIXES = (SUFFIX, LEGACY_SUFFIX)
CONTENT_TYPE = "application/gzip"
FORMAT = "csv_gzip"


def open_csv(path, *, encoding="utf-8"):
    opener = gzip.open if path.suffix == ".gz" else open
    return opener(path, "rt", encoding=encoding, newline="")


def gzip_writer(raw):
    return gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=6, mtime=0)


@contextmanager
def write_csv(path, *, mode="w"):
    if path.suffix != ".gz":
        with path.open(mode, encoding="utf-8", newline="") as handle:
            yield handle
        return
    with path.open(mode + "b") as raw, gzip_writer(raw) as zipped:
        with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as handle:
            yield handle
