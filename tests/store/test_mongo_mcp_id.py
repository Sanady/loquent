"""The Mongo ``_id`` of an MCP secret row is unambiguous (runs without a MongoDB)."""

from loquent.store.mongo import MongoStore


def test_mongo_secret_id_is_unambiguous():
    sid = MongoStore._sid
    assert sid("as:https://a|b", "c", "k") != sid("as:https://a", "b|c", "k")
    assert sid('a", "b', "c", "k") != sid("a", 'b", "c', "k")
    assert sid("a", "b", "c") == sid("a", "b", "c")
