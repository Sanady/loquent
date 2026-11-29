"""GET/PUT /api/prefs: owner scoping, CSRF in both auth modes, validation and filtering."""

import json

from srv import add_user, login, make_client, new_client, password_settings

from loquent.prefs import RULES_VERSION
from loquent.settings import Settings

PREFS = {"theme": "midnight", "accent": "#e11d48", "text": "l", "density": "compact", "css": "a{}"}


async def test_prefs_put_get_roundtrip():
    async with make_client() as c:
        r = await c.get("/api/prefs")
        assert r.status_code == 200
        assert r.json() == {}
        r = await c.put("/api/prefs", json=PREFS)
        assert r.status_code == 200, r.text
        assert r.json() == PREFS
        assert (await c.get("/api/prefs")).json() == PREFS
        # Replace semantics: a PUT is the whole set, and {} clears it (Reset).
        r = await c.put("/api/prefs", json={"text": "s"})
        assert r.json() == {"text": "s"}
        assert (await c.get("/api/prefs")).json() == {"text": "s"}
        assert (await c.put("/api/prefs", json={})).json() == {}
        assert (await c.get("/api/prefs")).json() == {}


async def test_prefs_none_mode_belong_to_the_local_user():
    async with make_client() as c:
        await c.put("/api/prefs", json={"text": "l"})
        local = await c.store.get_user_by_username("local")
        assert local is not None
        assert await c.store.get_user_prefs(local.id) == {"text": "l"}


async def test_prefs_owner_scoped():
    async with make_client(settings=password_settings()) as a:
        await add_user(a, "alice")
        await add_user(a, "bob")
        csrf_a = await login(a, "alice")
        async with new_client(a.app) as b:
            csrf_b = await login(b, "bob")
            r = await a.put("/api/prefs", json=PREFS, headers={"X-Loquent-CSRF": csrf_a})
            assert r.status_code == 200
            assert (await b.get("/api/prefs")).json() == {}
            r = await b.put("/api/prefs", json={"text": "s"}, headers={"X-Loquent-CSRF": csrf_b})
            assert r.status_code == 200
            assert (await a.get("/api/prefs")).json() == PREFS
            assert (await b.get("/api/prefs")).json() == {"text": "s"}
        async with new_client(a.app) as anon:
            assert (await anon.get("/api/prefs")).status_code == 401
            r = await anon.put("/api/prefs", json={}, headers={"X-Loquent-CSRF": csrf_a})
            assert r.status_code == 401


async def test_prefs_csrf_required_in_both_modes():
    # auth none: the header must be present (any value), as for every non-GET route.
    async with make_client() as c:
        async with new_client(c.app) as bare:
            r = await bare.put("/api/prefs", json={"text": "l"})
            assert r.status_code == 403
            assert r.json() == {"error": "csrf"}
            assert (await bare.get("/api/prefs")).status_code == 200  # GET is unaffected
        assert (await c.get("/api/prefs")).json() == {}
        # A cross-site form can't send JSON without a preflight.
        r = await c.put(
            "/api/prefs", content=b'{"text":"l"}', headers={"content-type": "text/plain"}
        )
        assert r.status_code == 415
        assert (await c.put("/api/prefs", json={"text": "l"})).status_code == 200

    # auth password: the session's token is required.
    async with make_client(settings=password_settings()) as c:
        await add_user(c, "alice")
        csrf = await login(c, "alice")
        r = await c.put("/api/prefs", json={"text": "l"})
        assert r.status_code == 403
        assert r.json() == {"error": "csrf"}
        r = await c.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": "nope"})
        assert r.status_code == 403
        assert (await c.get("/api/prefs")).json() == {}
        r = await c.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": csrf})
        assert r.status_code == 200
        assert (await c.get("/api/prefs")).json() == {"text": "l"}


async def test_prefs_put_validation_errors_are_400_with_a_reason():
    settings = Settings(themes=["graphite", "midnight"], lock_tokens=["accent"])
    async with make_client(settings=settings) as c:
        await c.put("/api/prefs", json={"text": "l"})
        cases = [
            ({"theme": "editorial"}, "theme_not_allowed"),
            ({"css": "a{}</style>"}, "css_forbidden"),
            ({"css": "@\\69mport url(x.css);"}, "css_forbidden"),
            ({"css": "@layer lq.lock { :root { --lq-bg: red !important } }"}, "css_forbidden"),
            ({"css": "a" * (64 * 1024 + 1)}, "css_too_large"),
            ({"accent": "#e11d48"}, "accent_locked"),
            ({"text": "xl"}, "invalid"),
            ({"nope": 1}, "invalid"),
        ]
        for body, reason in cases:
            r = await c.put("/api/prefs", json=body)
            assert r.status_code == 400, body
            assert r.json() == {"error": "invalid_prefs", "reason": reason}, body
        # A refused PUT stores nothing.
        assert (await c.get("/api/prefs")).json() == {"text": "l"}
        r = await c.put("/api/prefs", content=b"[1]", headers={"content-type": "application/json"})
        assert r.status_code == 400
        assert r.json() == {"error": "invalid_prefs", "reason": "invalid"}
        r = await c.put("/api/prefs", content=b"{", headers={"content-type": "application/json"})
        assert r.status_code == 400
        assert r.json() == {"error": "invalid_input"}


async def test_prefs_disabled():
    async with make_client(settings=Settings(allow_user_prefs=False)) as c:
        r = await c.put("/api/prefs", json={"text": "l"})
        assert r.status_code == 400
        assert r.json() == {"error": "invalid_prefs", "reason": "prefs_disabled"}
        assert (await c.put("/api/prefs", json={})).status_code == 200


async def test_get_drops_theme_no_longer_allowed():
    """Review Focus 2: a theme the developer removed later is dropped silently on GET."""
    stored = {"theme": "editorial", "accent": "#e11d48", "text": "l", "css": "a{}"}
    settings = Settings(themes=["graphite", "midnight"])
    async with make_client(settings=settings) as c:
        await c.put("/api/prefs", json={"text": "l"})
        local = await c.store.get_user_by_username("local")
        await c.store.set_user_prefs(local.id, stored)
        r = await c.get("/api/prefs")
        assert r.status_code == 200
        assert r.json() == {"accent": "#e11d48", "text": "l", "css": "a{}"}
        # The row is untouched: allowing the theme again brings it back.
        assert await c.store.get_user_prefs(local.id) == stored


async def test_get_filters_by_current_settings():
    stored = {"theme": "editorial", "accent": "#e11d48", "text": "l", "css": "a{}"}
    variants = [
        (Settings(allow_user_css=False), {"theme": "editorial", "accent": "#e11d48", "text": "l"}),
        (Settings(lock_tokens=["accent"]), {"theme": "editorial", "text": "l", "css": "a{}"}),
        (Settings(allow_user_prefs=False), {}),
    ]
    for settings, expected in variants:
        async with make_client(settings=settings) as c:
            await c.get("/api/prefs")
            local = await c.store.get_user_by_username("local")
            await c.store.set_user_prefs(local.id, stored)
            assert (await c.get("/api/prefs")).json() == expected


async def test_cors_allows_put_for_prefs():
    preflight = {
        "Origin": "https://embed.example",
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "content-type,x-loquent-csrf",
    }
    async with make_client(settings=Settings(cors_origins=["https://embed.example"])) as c:
        r = await c.options("/api/prefs", headers=preflight)
        assert r.status_code == 200
        assert "PUT" in r.headers["access-control-allow-methods"]


async def test_deeply_nested_json_is_invalid_input():
    async with make_client() as c:
        body = b"[" * 200_000 + b"]" * 200_000
        r = await c.put("/api/prefs", content=body, headers={"content-type": "application/json"})
        assert r.status_code == 400
        assert r.json() == {"error": "invalid_input"}
        r = await c.patch(
            "/api/threads/x", content=body, headers={"content-type": "application/json"}
        )
        assert r.status_code in (400, 404)


async def test_property_css_is_refused():
    async with make_client() as c:
        css = "@property --lq-accent { syntax: 'red'; inherits: true; initial-value: red }"
        r = await c.put("/api/prefs", json={"css": css})
        assert r.json() == {"error": "invalid_prefs", "reason": "css_forbidden"}


async def test_responses_name_their_owner():
    async with make_client(settings=password_settings()) as a:
        alice = await add_user(a, "alice")
        csrf = await login(a, "alice")
        r = await a.get("/api/prefs")
        assert r.headers["x-loquent-user"] == alice.id
        r = await a.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": csrf})
        assert r.headers["x-loquent-user"] == alice.id
        r = await a.put("/api/prefs", json={"text": "xl"}, headers={"X-Loquent-CSRF": csrf})
        assert r.status_code == 400
        assert r.headers["x-loquent-user"] == alice.id
    async with make_client() as c:  # auth none: the local user
        r = await c.get("/api/prefs")
        local = await c.store.get_user_by_username("local")
        assert r.headers["x-loquent-user"] == local.id


async def test_cors_exposes_the_owner_header():
    async with make_client(settings=Settings(cors_origins=["https://embed.example"])) as c:
        r = await c.get("/api/prefs", headers={"Origin": "https://embed.example"})
        assert "x-loquent-user" in r.headers["access-control-expose-headers"].lower()


async def test_put_stores_the_rules_version_and_get_skips_the_scan(monkeypatch):
    from loquent import prefs as prefs_mod

    async with make_client() as c:
        await c.put("/api/prefs", json={"css": "a{}", "text": "l"})
        local = await c.store.get_user_by_username("local")
        row = await c.store.get_user_prefs(local.id)
        assert row == {"css": "a{}", "text": "l", "rules_version": RULES_VERSION}
        # No CSS, no version.
        await c.put("/api/prefs", json={"text": "s"})
        assert await c.store.get_user_prefs(local.id) == {"text": "s"}
        await c.put("/api/prefs", json={"css": "@media x { a{} }"})

        calls = []
        real = prefs_mod.forbidden_css
        monkeypatch.setattr(prefs_mod, "forbidden_css", lambda css: calls.append(css) or real(css))
        for _ in range(3):
            assert (await c.get("/api/prefs")).json() == {"css": "@media x { a{} }"}
        assert calls == []


async def test_get_never_writes_the_row(monkeypatch):
    """Q29: a GET is read-only, for current, old and unversioned rows alike (a write-back
    could overwrite a concurrent PUT)."""
    async with make_client() as c:
        await c.get("/api/prefs")
        local = await c.store.get_user_by_username("local")
        writes = []
        real_set = c.store.set_user_prefs

        async def spy(user_id, prefs):
            writes.append(prefs)
            await real_set(user_id, prefs)

        rows = [
            {"css": "@media x { a{} }", "text": "l"},  # before rules_version
            {"css": "@media x { a{} }", "rules_version": RULES_VERSION - 1},
            {"css": "@property --x { syntax: '*'; inherits: false }", "text": "l"},
            {"css": "a{}", "rules_version": RULES_VERSION},
            {"theme": "neon", "junk": [1, {"a": None}], "text": "s"},
        ]
        for row in rows:
            await real_set(local.id, row)
            before = json.dumps(await c.store.get_user_prefs(local.id), sort_keys=True)
            monkeypatch.setattr(c.store, "set_user_prefs", spy)
            for _ in range(2):
                assert (await c.get("/api/prefs")).status_code == 200
            monkeypatch.setattr(c.store, "set_user_prefs", real_set)
            after = json.dumps(await c.store.get_user_prefs(local.id), sort_keys=True)
            assert after == before, row
        assert writes == []


async def test_get_scans_old_rows_every_time_until_a_put():
    from loquent import prefs as prefs_mod

    async with make_client() as c:
        await c.get("/api/prefs")
        local = await c.store.get_user_by_username("local")
        old = {"css": "@media x { a{} }", "text": "l"}
        await c.store.set_user_prefs(local.id, old)
        calls = []
        real = prefs_mod.forbidden_css
        prefs_mod.forbidden_css = lambda css: calls.append(css) or real(css)
        try:
            for _ in range(2):
                assert (await c.get("/api/prefs")).json() == old
            assert len(calls) == 2  # once per GET, never twice in one
            # Refused under today's rules: left out of the answer, kept in the store.
            bad = {"css": "@property --x { syntax: '*'; inherits: false }", "text": "l"}
            await c.store.set_user_prefs(local.id, bad)
            assert (await c.get("/api/prefs")).json() == {"text": "l"}
            assert await c.store.get_user_prefs(local.id) == bad
            # A PUT rewrites the row with the current version: GETs stop scanning.
            await c.put("/api/prefs", json=old)
            calls.clear()
            assert (await c.get("/api/prefs")).json() == old
            assert calls == []
        finally:
            prefs_mod.forbidden_css = real
        # A row claiming the current version still gets the cheap checks on every GET.
        await c.store.set_user_prefs(
            local.id, {"css": "a{}</style>", "rules_version": RULES_VERSION}
        )
        assert (await c.get("/api/prefs")).json() == {}


async def test_put_prefs_is_rate_limited_like_sends_and_uploads():
    seen = []

    async def limiter(request, user):
        seen.append((request.method, request.url.path))
        return False

    async with make_client(rate_limiter=limiter) as c:
        r = await c.put("/api/prefs", json={"css": "a{}"})
        assert r.status_code == 429
        assert r.json() == {"error": "rate_limited"}
        assert seen == [("PUT", "/api/prefs")]
        assert (await c.get("/api/prefs")).json() == {}  # nothing stored; GET not limited
        assert seen == [("PUT", "/api/prefs")]


async def test_stale_csrf_from_another_session_cannot_write_prefs():
    """Password mode: a tab still holding A's CSRF token, under B's session cookie (B signed
    in in another tab), is refused: the token is bound to the session. A cross-user PUT can
    only happen in auth none, which has one identity."""
    async with make_client(settings=password_settings()) as c:
        await add_user(c, "alice")
        await add_user(c, "bob")
        csrf_a = await login(c, "alice")
        csrf_b = await login(c, "bob")  # same cookie jar: the session is now bob's
        assert csrf_a != csrf_b
        r = await c.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": csrf_a})
        assert r.status_code == 403
        assert r.json() == {"error": "csrf"}
        bob = await c.store.get_user_by_username("bob")
        alice = await c.store.get_user_by_username("alice")
        assert await c.store.get_user_prefs(bob.id) == {}
        assert await c.store.get_user_prefs(alice.id) == {}
        r = await c.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": csrf_b})
        assert r.status_code == 200
        assert r.headers["x-loquent-user"] == bob.id


async def test_large_css_put_and_get_are_fast():
    """Q28: 512 KB of plain CSS validates and serves well within 2 s."""
    import time

    rule = '[data-lq-part~="message"] .x-1 > p { margin: 0 0 4px; color: #333; }\n'
    css = (rule * (512 * 1024 // len(rule)))[: 512 * 1024]
    async with make_client(settings=Settings(max_user_css_kb=512)) as c:
        start = time.perf_counter()
        r = await c.put("/api/prefs", json={"css": css})
        assert r.status_code == 200, r.text[:200]
        assert time.perf_counter() - start < 2.0
        start = time.perf_counter()
        assert (await c.get("/api/prefs")).json()["css"] == css
        assert time.perf_counter() - start < 2.0


async def _health_while_scanning(monkeypatch, request_scan):
    """Start a request whose CSS scan blocks until released, wait (without blocking the loop)
    until the scan has started, then time /healthz while the scan is still running.

    If the scan ran on the event loop, the loop would be stuck inside it: the health check
    could only start after the scan finished, and `finished` would already be set.
    """
    import asyncio
    import threading
    import time

    from loquent import prefs as prefs_mod

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    real = prefs_mod.forbidden_css

    def slow_scan(css):
        started.set()
        release.wait(timeout=3)  # "the scan is still running" until the test releases it
        try:
            return real(css)
        finally:
            finished.set()

    monkeypatch.setattr(prefs_mod, "forbidden_css", slow_scan)
    task = asyncio.create_task(request_scan())
    try:
        deadline = time.perf_counter() + 5
        while not started.is_set():
            assert time.perf_counter() < deadline, "the scan never started"
            await asyncio.sleep(0.005)
        t = time.perf_counter()
        health = await request_scan.client.get("/healthz")
        elapsed = time.perf_counter() - t
        assert not finished.is_set(), "the scan ran on the event loop (it blocked until done)"
        assert health.status_code == 200
        assert elapsed < 0.5
    finally:
        release.set()
    return await task


async def test_put_scan_leaves_the_event_loop_free(monkeypatch):
    """Q30: PUT validation runs in the threadpool, so other requests are served meanwhile."""
    async with make_client() as c:

        async def put():
            return await c.put("/api/prefs", json={"css": "@media x { a{} }"})

        put.client = c
        r = await _health_while_scanning(monkeypatch, put)
        assert r.status_code == 200


async def test_get_scan_leaves_the_event_loop_free(monkeypatch):
    """Q30: the GET-time scan of a row from older rules runs in the threadpool too."""
    async with make_client() as c:
        await c.get("/api/prefs")
        local = await c.store.get_user_by_username("local")
        await c.store.set_user_prefs(local.id, {"css": "@media x { a{} }"})  # unversioned

        async def get():
            return await c.get("/api/prefs")

        get.client = c
        r = await _health_while_scanning(monkeypatch, get)
        assert r.json() == {"css": "@media x { a{} }"}


async def test_get_does_not_scan_css_it_would_drop_anyway(monkeypatch):
    """Q30: stale CSS that today's settings filter out (off, or over the size limit) is
    dropped without a scan."""
    from loquent import prefs as prefs_mod

    calls = []
    real = prefs_mod.forbidden_css
    monkeypatch.setattr(prefs_mod, "forbidden_css", lambda css: calls.append(css) or real(css))
    row = {"css": "@media x { a{} }" + " " * 2000, "text": "l"}
    for settings, expected in [
        (Settings(allow_user_css=False), {"text": "l"}),
        (Settings(allow_user_prefs=False), {}),
        (Settings(max_user_css_kb=1), {"text": "l"}),
    ]:
        async with make_client(settings=settings) as c:
            await c.get("/api/prefs")
            local = await c.store.get_user_by_username("local")
            await c.store.set_user_prefs(local.id, row)
            assert (await c.get("/api/prefs")).json() == expected
    assert calls == []


async def test_delete_prefs_resets():
    async with make_client() as c:
        await c.put("/api/prefs", json=PREFS)
        r = await c.delete("/api/prefs")
        assert r.status_code == 200
        assert r.json() == {}
        local = await c.store.get_user_by_username("local")
        assert r.headers["x-loquent-user"] == local.id
        assert await c.store.get_user_prefs(local.id) == {}
        assert (await c.delete("/api/prefs")).status_code == 200  # idempotent
        # PUT {} still clears too.
        await c.put("/api/prefs", json={"text": "l"})
        assert (await c.put("/api/prefs", json={})).json() == {}
        assert (await c.get("/api/prefs")).json() == {}


async def test_delete_prefs_needs_auth_and_csrf():
    async with make_client() as c:  # auth none: the header must be present
        await c.put("/api/prefs", json={"text": "l"})
        async with new_client(c.app) as bare:
            r = await bare.delete("/api/prefs")
            assert r.status_code == 403
            assert r.json() == {"error": "csrf"}
        assert (await c.get("/api/prefs")).json() == {"text": "l"}
    async with make_client(settings=password_settings()) as c:
        await add_user(c, "alice")
        async with new_client(c.app) as anon:
            assert (
                await anon.delete("/api/prefs", headers={"X-Loquent-CSRF": "x"})
            ).status_code == 401
        csrf = await login(c, "alice")
        await c.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": csrf})
        r = await c.delete("/api/prefs")
        assert r.status_code == 403
        r = await c.delete("/api/prefs", headers={"X-Loquent-CSRF": "nope"})
        assert r.status_code == 403
        assert (await c.get("/api/prefs")).json() == {"text": "l"}
        assert (await c.delete("/api/prefs", headers={"X-Loquent-CSRF": csrf})).status_code == 200
        assert (await c.get("/api/prefs")).json() == {}


async def test_delete_prefs_is_owner_scoped():
    async with make_client(settings=password_settings()) as a:
        await add_user(a, "alice")
        await add_user(a, "bob")
        csrf_a = await login(a, "alice")
        async with new_client(a.app) as b:
            csrf_b = await login(b, "bob")
            await a.put("/api/prefs", json={"text": "l"}, headers={"X-Loquent-CSRF": csrf_a})
            await b.put("/api/prefs", json={"text": "s"}, headers={"X-Loquent-CSRF": csrf_b})
            assert (
                await b.delete("/api/prefs", headers={"X-Loquent-CSRF": csrf_b})
            ).status_code == 200
            assert (await b.get("/api/prefs")).json() == {}
            assert (await a.get("/api/prefs")).json() == {"text": "l"}


async def test_delete_prefs_works_when_the_rate_limiter_refuses():
    async def refuse(request, user):
        return False

    async with make_client(rate_limiter=refuse) as c:
        await c.get("/api/prefs")
        local = await c.store.get_user_by_username("local")
        await c.store.set_user_prefs(local.id, {"css": "a{}", "rules_version": RULES_VERSION})
        assert (await c.put("/api/prefs", json={})).status_code == 429
        r = await c.delete("/api/prefs")
        assert r.status_code == 200
        assert await c.store.get_user_prefs(local.id) == {}


# Q31: a PUT replaces what the client can see and keeps what the settings hide from it.


async def _local_with(c, stored: dict) -> str:
    await c.get("/api/prefs")
    local = await c.store.get_user_by_username("local")
    await c.store.set_user_prefs(local.id, stored)
    return local.id


async def test_put_keeps_a_locked_accent():
    async with make_client(settings=Settings(lock_tokens=["accent"])) as c:
        uid = await _local_with(c, {"accent": "#e11d48", "text": "l"})
        r = await c.put("/api/prefs", json={"density": "compact"})
        assert r.status_code == 200, r.text
        assert r.json() == {"density": "compact"}  # the answer is filtered like a GET
        assert await c.store.get_user_prefs(uid) == {"accent": "#e11d48", "density": "compact"}


async def test_put_keeps_css_while_user_css_is_off_with_its_rules_version():
    stored = {"css": "a{}", "rules_version": RULES_VERSION - 1, "theme": "midnight"}
    async with make_client(settings=Settings(allow_user_css=False)) as c:
        uid = await _local_with(c, stored)
        r = await c.put("/api/prefs", json={"text": "s"})
        assert r.status_code == 200, r.text
        assert r.json() == {"text": "s"}
        # The CSS comes back untouched, under the version it was checked with (so a later GET
        # with CSS allowed again re-scans it as an old row).
        assert await c.store.get_user_prefs(uid) == {
            "css": "a{}",
            "rules_version": RULES_VERSION - 1,
            "text": "s",
        }
    async with make_client(settings=Settings(allow_user_css=False)) as c:
        uid = await _local_with(c, {"css": "a{}"})  # a row from before rules_version
        await c.put("/api/prefs", json={})
        assert await c.store.get_user_prefs(uid) == {"css": "a{}"}


async def test_put_keeps_a_theme_no_longer_allowed_until_another_is_chosen():
    async with make_client(settings=Settings(themes=["graphite", "midnight"])) as c:
        uid = await _local_with(c, {"theme": "editorial", "text": "l"})
        r = await c.put("/api/prefs", json={"text": "s"})
        assert r.status_code == 200, r.text
        assert r.json() == {"text": "s"}
        assert await c.store.get_user_prefs(uid) == {"theme": "editorial", "text": "s"}
        # Choosing a visible theme replaces it.
        await c.put("/api/prefs", json={"theme": "midnight"})
        assert await c.store.get_user_prefs(uid) == {"theme": "midnight"}


async def test_put_clears_a_visible_key_it_omits_and_delete_clears_hidden_ones():
    async with make_client(settings=Settings(lock_tokens=["accent"])) as c:
        uid = await _local_with(c, {"accent": "#e11d48", "css": "a{}", "theme": "midnight"})
        await c.put("/api/prefs", json={"theme": "midnight"})
        # css is visible: omitted, so cleared. The locked accent is hidden: kept.
        assert await c.store.get_user_prefs(uid) == {"accent": "#e11d48", "theme": "midnight"}
        await c.delete("/api/prefs")
        assert await c.store.get_user_prefs(uid) == {}


async def test_put_with_prefs_disabled_keeps_nothing_hidden():
    # Everything is hidden then, and the only PUT allowed is {}: it still clears the row.
    async with make_client(settings=Settings(allow_user_prefs=False)) as c:
        uid = await _local_with(c, {"accent": "#e11d48", "text": "l"})
        assert (await c.put("/api/prefs", json={})).status_code == 200
        assert await c.store.get_user_prefs(uid) == {}


async def test_put_keeps_css_over_todays_size_limit_until_reset():
    # Stored under a larger limit; the limit was lowered since. GET hides it, so a PUT that
    # can't see it keeps it (with its rules version); only DELETE clears it.
    big = "a{}" + " " * 2000
    stored = {"css": big, "rules_version": RULES_VERSION, "text": "l"}
    async with make_client(settings=Settings(max_user_css_kb=1)) as c:
        uid = await _local_with(c, stored)
        assert (await c.get("/api/prefs")).json() == {"text": "l"}
        r = await c.put("/api/prefs", json={"density": "compact"})
        assert r.status_code == 200, r.text
        assert r.json() == {"density": "compact"}
        assert await c.store.get_user_prefs(uid) == {
            "css": big,
            "rules_version": RULES_VERSION,
            "density": "compact",
        }
        # New visible CSS replaces it.
        await c.put("/api/prefs", json={"css": "b{}"})
        assert await c.store.get_user_prefs(uid) == {"css": "b{}", "rules_version": RULES_VERSION}
        await _local_with(c, stored)
        await c.delete("/api/prefs")
        assert await c.store.get_user_prefs(uid) == {}


async def test_put_keeps_css_todays_rules_refuse_until_reset():
    # Accepted under older rules; today's rules refuse it, so GET hides it and PUT keeps it
    # under its old version (a GET goes on rescanning it).
    stored = {"css": "@layer x { a{} }", "rules_version": RULES_VERSION - 1, "theme": "midnight"}
    async with make_client() as c:
        uid = await _local_with(c, stored)
        assert (await c.get("/api/prefs")).json() == {"theme": "midnight"}
        r = await c.put("/api/prefs", json={"text": "s"})
        assert r.status_code == 200, r.text
        assert r.json() == {"text": "s"}
        assert await c.store.get_user_prefs(uid) == {
            "css": "@layer x { a{} }",
            "rules_version": RULES_VERSION - 1,
            "text": "s",
        }
        await c.delete("/api/prefs")
        assert await c.store.get_user_prefs(uid) == {}
