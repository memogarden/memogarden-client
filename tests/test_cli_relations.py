"""Tests for the relation verbs: `memogarden link`, `memogarden unlink`,
and `memogarden query --op query_relation` (RFC-002 surface + the
Terrarium session↔task linkage convention).

The refs are UUIDs by design (schema-independent); `--session-name` is
strict natural-key sugar over the `query` op — no create-on-spot (Session
entities are provider-derived config, not agent-creatable).
"""

import json
from unittest.mock import Mock, patch

import httpx
import pytest

from mg_client.cli import CliError, _session_created_in_window, main


def _mock_response(status=200, body=None):
    response = Mock()
    response.status_code = status
    response.json.return_value = body if body is not None else {}
    response.content = b"{}"
    return response


def _raise_if_error(response):
    """raise_for_status that actually raises (real transport behavior)."""
    if response.status_code >= 400:
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {response.status_code}", request=Mock(), response=response)
    else:
        response.raise_for_status = Mock()


def _mg_routes(routes):
    """Patch httpx.AsyncClient.request, routed on the /mg op field.

    routes maps op name -> (status, result body). Non-/mg calls fail loud.
    Records every /mg body into `calls` (attached as routes attribute via
    return tuple pattern — use `calls` list captured in closure).
    """
    calls = []

    def make_request():
        async def request(self, method, url=None, json=None, headers=None, **kwargs):
            calls.append((method, url, json))
            if url.endswith("/mg") and json is not None:
                op = json.get("op")
                if op in routes:
                    status, body = routes[op]
                    response = _mock_response(status, {
                        "ok": status < 400, "result": body,
                        "actor": "test", "timestamp": "2026-11-29T00:00:00.000+00:00",
                    })
                    _raise_if_error(response)
                    return response
            raise AssertionError(f"no route for {method} {url} op={json.get('op') if json else None}")

        return request

    return calls, patch("httpx.AsyncClient.request", new=make_request())


@pytest.fixture
def agent_env(monkeypatch, tmp_path):
    monkeypatch.delenv("MEMOGARDEN_JWT", raising=False)
    monkeypatch.setenv("MEMOGARDEN_API_KEY", "mg_sk_agent_test000000")
    monkeypatch.setenv("MEMOGARDEN_URL", "http://localhost:8600")
    monkeypatch.setenv("MEMOGARDEN_CONFIG_DIR", str(tmp_path / "cfg"))
    return tmp_path / "cfg"


class TestLink:
    def test_link_posts_uuids_with_defaults(self, agent_env, capsys):
        calls, patcher = _mg_routes({"link": (200, {"relation_uuid": "core_r1"})})
        with patcher:
            code = main(["link", "entity_s1", "entity_t1"])
        assert code == 0
        link_bodies = [b for _, _, b in calls if b and b.get("op") == "link"]
        assert len(link_bodies) == 1
        body = link_bodies[0]
        assert body["source"] == "entity_s1"
        assert body["target"] == "entity_t1"
        assert body["source_type"] == "entity"
        assert body["target_type"] == "entity"
        assert body["kind"] == "explicit_link"
        assert body["initial_horizon_days"] == 7

    def test_link_metadata_kv_and_horizon(self, agent_env):
        calls, patcher = _mg_routes({"link": (200, {"relation_uuid": "core_r1"})})
        with patcher:
            code = main([
                "link", "entity_s1", "entity_t1",
                "--horizon", "30",
                "--metadata", "link_purpose=session_for_task",
                "--target-type", "entity",
            ])
        assert code == 0
        body = [b for _, _, b in calls if b and b.get("op") == "link"][0]
        assert body["initial_horizon_days"] == 30
        assert body["metadata"] == {"link_purpose": "session_for_task"}

    def test_link_session_name_resolves_then_links(self, agent_env):
        calls, patcher = _mg_routes({
            "query": (200, {"results": [
                {"uuid": "entity_sess9", "data": {
                    "source": "memogarden-sessions", "session": "carousell-scooter",
                    "machine": "js-xiaomi", "created_at": "2026-11-29T10:00:00.000+00:00",
                }},
            ], "total": 1}),
            "link": (200, {"relation_uuid": "core_r2"}),
        })
        with patcher:
            code = main([
                "link", "--session-name", "carousell-scooter", "--machine", "js-xiaomi",
                "entity_task1",
            ])
        assert code == 0
        query_bodies = [b for _, _, b in calls if b and b.get("op") == "query"]
        assert len(query_bodies) == 1
        assert query_bodies[0]["type"] == "Session"
        assert query_bodies[0]["filters"] == {
            "source": "memogarden-sessions", "session": "carousell-scooter",
            "machine": "js-xiaomi",
        }
        assert query_bodies[0]["target_type"] == "entity"
        link_body = [b for _, _, b in calls if b and b.get("op") == "link"][0]
        assert link_body["source"] == "entity_sess9"
        assert link_body["target"] == "entity_task1"

    def test_link_session_name_missing_errors_before_link(self, agent_env, capsys):
        calls, patcher = _mg_routes({"query": (200, {"results": [], "total": 0})})
        with patcher:
            code = main([
                "link", "--session-name", "ghost", "--machine", "js-xiaomi", "entity_t1",
            ])
        assert code == 1
        assert "first drain" in capsys.readouterr().err
        assert not any(b and b.get("op") == "link" for _, _, b in calls)

    def test_link_session_name_ambiguous_errors(self, agent_env, capsys):
        rows = [
            {"uuid": f"entity_s{i}", "data": {"created_at": f"2026-11-2{ i }T10:00:00.000+00:00"}}
            for i in (8, 9)
        ]
        calls, patcher = _mg_routes({"query": (200, {"results": rows, "total": 2})})
        with patcher:
            code = main([
                "link", "--session-name", "dup", "--machine", "js-xiaomi", "entity_t1",
            ])
        assert code == 1
        assert "narrow" in capsys.readouterr().err
        assert not any(b and b.get("op") == "link" for _, _, b in calls)

    def test_link_created_window_narrows_to_one(self, agent_env):
        rows = [
            {"uuid": "entity_s8", "data": {"created_at": "2026-11-28T10:00:00.000+00:00"}},
            {"uuid": "entity_s9", "data": {"created_at": "2026-11-29T10:00:00.000+00:00"}},
        ]
        calls, patcher = _mg_routes({
            "query": (200, {"results": rows, "total": 2}),
            "link": (200, {"relation_uuid": "core_r3"}),
        })
        with patcher:
            code = main([
                "link", "--session-name", "s", "--machine", "js-xiaomi",
                "--created-after", "2026-11-29T00:00:00.000+00:00", "entity_t1",
            ])
        assert code == 0
        link_body = [b for _, _, b in calls if b and b.get("op") == "link"][0]
        assert link_body["source"] == "entity_s9"

    def test_link_rejects_session_name_with_both_positionals(self, agent_env, capsys):
        code = main(["link", "entity_s1", "--session-name", "x", "entity_t1"])
        assert code == 1
        assert "exactly one positional" in capsys.readouterr().err

    def test_link_requires_target(self, agent_env, capsys):
        code = main(["link", "entity_s1"])
        assert code == 1
        assert "SOURCE and TARGET" in capsys.readouterr().err

    def test_link_session_name_requires_target(self, agent_env, capsys):
        code = main(["link", "--session-name", "x"])
        assert code == 1
        assert "TARGET" in capsys.readouterr().err


class TestUnlink:
    def test_unlink_posts_relation_uuid(self, agent_env, capsys):
        calls, patcher = _mg_routes({"unlink": (200, {"removed": "core_r1"})})
        with patcher:
            code = main(["unlink", "core_r1"])
        assert code == 0
        body = [b for _, _, b in calls if b and b.get("op") == "unlink"][0]
        assert body == {"op": "unlink", "target": "core_r1"}


class TestQueryRelation:
    def test_query_op_relation_posts_filters(self, agent_env):
        calls, patcher = _mg_routes({
            "query_relation": (200, {"results": [], "count": 0}),
        })
        with patcher:
            code = main([
                "query", "--op", "query_relation",
                "--source", "entity_s1", "--kind", "explicit_link",
            ])
        assert code == 0
        body = [b for _, _, b in calls if b and b.get("op") == "query_relation"][0]
        assert body["source"] == "entity_s1"
        assert body["kind"] == "explicit_link"
        assert body["alive_only"] is True

    def test_query_op_relation_all_includes_expired(self, agent_env):
        calls, patcher = _mg_routes({"query_relation": (200, {"results": [], "count": 0})})
        with patcher:
            code = main(["query", "--op", "query_relation", "--all"])
        assert code == 0
        body = [b for _, _, b in calls if b and b.get("op") == "query_relation"][0]
        assert body["alive_only"] is False

    def test_query_op_query_requires_type(self, agent_env, capsys):
        code = main(["query"])
        assert code == 1
        assert "--type" in capsys.readouterr().err

    def test_query_relation_rejects_query_only_flags(self, agent_env, capsys):
        code = main(["query", "--op", "query_relation", "--type", "Session"])
        assert code == 1
        assert "--op query only" in capsys.readouterr().err


class TestLinkErrors:
    def test_server_error_surfaces_as_cli_error(self, agent_env, capsys):
        calls, patcher = _mg_routes({
            "link": (403, {"error": {"type": "PermissionDenied", "message": "no grant"}},
            ),
        })
        with patcher:
            code = main(["link", "entity_s1", "entity_t1"])
        assert code == 1
        assert capsys.readouterr().err.strip(), "error message printed"

    def test_invalid_window_bound_fails_fast(self, agent_env, capsys):
        code = main([
            "link", "--session-name", "x", "--created-after", "banana", "entity_t1",
        ])
        assert code == 1
        assert "invalid --created-after" in capsys.readouterr().err

    def test_session_name_defaults_machine_to_host(self, agent_env):
        import platform as _platform

        calls, patcher = _mg_routes({"query": (200, {"results": [], "total": 0})})
        with patcher:
            main(["link", "--session-name", "s", "entity_t1"])
        body = [b for _, _, b in calls if b and b.get("op") == "query"][0]
        assert body["filters"]["machine"] == _platform.node()


class TestEnsureDrained:
    """--ensure-drained: the GENERIC association flow — resolution that can
    summon the drain for a fresh session. No per-type nouns; the target
    side stays a plain uuid."""

    def _patch_transport(self, query_results, ran):
        """query_results: FIRST body is served until the sessions-provider
        run fires, then the LAST body; the run POST is intercepted and
        recorded into `ran`."""

        def make_request():
            async def request(self, method, url=None, json=None, headers=None, **kwargs):
                if method == "POST" and url.endswith("/providers/sessions/run"):
                    ran.append(url)
                    response = _mock_response(202, {"name": "sessions", "run_id": "r1"})
                    response.raise_for_status = Mock()
                    return response
                if url.endswith("/mg") and json is not None and json.get("op") == "link":
                    response = _mock_response(200, {
                        "ok": True, "result": {"relation_uuid": "core_r1"},
                        "actor": "test",
                        "timestamp": "2026-11-30T00:00:00.000+00:00",
                    })
                    response.raise_for_status = Mock()
                    return response
                if url.endswith("/mg") and json is not None and json.get("op") == "query":
                    body = query_results[0] if not ran else query_results[-1]
                    response = _mock_response(200, {
                        "ok": True, "result": body, "actor": "test",
                        "timestamp": "2026-11-30T00:00:00.000+00:00",
                    })
                    response.raise_for_status = Mock()
                    return response
                raise AssertionError(f"no route for {method} {url}")

            return request

        return patch("httpx.AsyncClient.request", new=make_request())

    def test_ensure_triggers_run_and_retries(self, agent_env, capsys):
        from unittest.mock import AsyncMock

        empty = {"results": [], "total": 0}
        hit = {"results": [{"uuid": "entity_sess1", "data": {
            "source": "memogarden-sessions", "session": "fresh",
            "machine": "js-xiaomi", "created_at": "2026-11-30T00:00:00.000+00:00",
        }}], "total": 1}
        ran = []
        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            with self._patch_transport([empty, hit], ran):
                code = main([
                    "link", "--session-name", "fresh", "--machine", "js-xiaomi",
                    "--ensure-drained", "entity_task1",
                ])
        assert code == 0, capsys.readouterr().err
        assert ran, "provider run was triggered"
        assert "triggering one sessions-provider run" in capsys.readouterr().err

    def test_ensure_still_missing_errors_after_polling(self, agent_env, capsys):
        from unittest.mock import AsyncMock

        ran = []

        def make_request():
            async def request(self, method, url=None, json=None, headers=None, **kwargs):
                if method == "POST" and url.endswith("/providers/sessions/run"):
                    ran.append(url)
                    response = _mock_response(202, {"name": "sessions", "run_id": "r1"})
                    response.raise_for_status = Mock()
                    return response
                if url.endswith("/mg") and json is not None and json.get("op") == "query":
                    response = _mock_response(200, {
                        "ok": True, "result": {"results": [], "total": 0},
                        "actor": "test",
                        "timestamp": "2026-11-30T00:00:00.000+00:00",
                    })
                    response.raise_for_status = Mock()
                    return response
                raise AssertionError(f"no route for {method} {url}")

            return request

        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            with patch("httpx.AsyncClient.request", new=make_request()):
                code = main([
                    "link", "--session-name", "ghost", "--machine", "js-xiaomi",
                    "--ensure-drained", "entity_task1",
                ])
        assert code == 1
        assert "still missing after the triggered drain" in capsys.readouterr().err
        assert ran, "the run was attempted"

    def test_ensure_requires_session_name(self, agent_env, capsys):
        code = main(["link", "--ensure-drained", "entity_s1", "entity_t1"])
        assert code == 1
        assert "only applies to --session-name" in capsys.readouterr().err


class TestSessionWindow:
    def test_window_filters_iso_datetimes(self):
        row = {"data": {"created_at": "2026-11-29T10:00:00.000+00:00"}}
        assert _session_created_in_window(row, "2026-11-29T00:00:00.000+00:00", None)
        assert not _session_created_in_window(row, "2026-11-30T00:00:00.000+00:00", None)
        assert not _session_created_in_window(row, None, "2026-11-28T00:00:00.000+00:00")

    def test_window_handles_z_suffix_and_naive_stamps(self):
        z = {"data": {"created_at": "2026-11-29T10:00:00Z"}}
        assert _session_created_in_window(z, "2026-11-29T00:00:00+00:00", None)
        naive = {"data": {"created_at": "2026-11-29 10:00:00"}}  # manifest writers are UTC
        assert _session_created_in_window(naive, None, "2030-01-01T00:00:00+00:00")
        assert not _session_created_in_window(naive, "2026-11-30T00:00:00+00:00", None)

    def test_missing_created_at_conservatively_excluded_from_window(self):
        # Can't date-match → excluded when a window narrows the field
        assert not _session_created_in_window({"data": {}}, "2026-01-01", "2030-01-01")
        assert _session_created_in_window({"data": {}}, None, None)
