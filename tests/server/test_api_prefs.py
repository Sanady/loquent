"""GET/PUT /api/prefs: owner scoping, CSRF in both auth modes, validation and filtering."""

from srv import add_user, login, make_client, new_client, password_settings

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
        # The stored row is untouched: allowing the theme again brings it back.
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
