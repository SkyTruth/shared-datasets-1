"""Catalog collection preserves stored generations and exposes actual outages."""
from unittest.mock import Mock

import pytest

from scripts.collect_release_indexes import collect

BUCKET = 'skytruth-shared-datasets-1'


@pytest.mark.parametrize('name,generation,size', [('_catalog/releases/../attack.json', 1, 2), ('_catalog/releases/wdpa.json', None, 2), ('_catalog/releases/wdpa.json', 0, 2), ('_catalog/releases/wdpa.json', 1, 0), ('_catalog/releases/wdpa.json', 1, 30 * 1024 * 1024)])
def test_malformed_or_unbounded_listing_fails_before_download(tmp_path, name, generation, size):
    client = Mock()
    blob = Mock()
    blob.name, blob.generation, blob.size = name, generation, size
    client.list_blobs.return_value = [blob]
    with pytest.raises(ValueError):
        collect(client, BUCKET, tmp_path)
    client.bucket.assert_not_called()
