"""MongoStore.get_user_prefs reads a malformed row as no prefs (no mongo server needed)."""

from types import SimpleNamespace

import pytest

from loquent.store.mongo import MongoStore


def _store_with_row(row):
    async def find_one(query):
        return row

    s = MongoStore("mongodb://unused")
    s._db = SimpleNamespace(user_prefs=SimpleNamespace(find_one=find_one))
    return s


@pytest.mark.parametrize("row", [{"_id": "u"}, {"_id": "u", "prefs": None}])
async def test_a_row_without_prefs_reads_as_empty(row):
    assert await _store_with_row(row).get_user_prefs("u") == {}


async def test_a_row_with_prefs_reads_them():
    assert await _store_with_row({"_id": "u", "prefs": {"text": "l"}}).get_user_prefs("u") == {
        "text": "l"
    }
