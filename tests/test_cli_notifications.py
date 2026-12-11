"""Tests for the `memogarden notifications` surface.

list/show ride POST /mg (op=query on Notification entities; op=get plus
an EntityDelta fact query keyed by the PLAIN uuid), withdraw is the one
api_v1 REST verb (POST /api/v1/notifications/<uuid>/withdraw). Auth rides
the shared _resolve_flexible_auth machinery untouched: an explicit
--api-key forces X-API-Key even over a saved JWT session (shared-box
rule); JWT rides Bearer.
"""

import json
from unittest.mock import Mock, patch

import httpx
import pytest

from mg_client.auth import AuthManager
from mg_client.cli import build_parser, main
from mg_client.operators import NotificationsAPI
from mg_client.session import save_session

NOTIF_UUID = "core_1f0e3d2c-0000-4000-8000-000000000001"
NOTIF_PLAIN = NOTIF_UUID.removeprefix("core_")

NOTIF_ENTITY = {
    "uuid": NOTIF_UUID,
    "type": "Notification",
    "data": {
        "origin": "mirrored",
        "status": "active",
        "package": "com.whatsapp",
        "title": "Payment received",
        "text": "You received $420.00",
        "content_state": "full",
    },
}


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


def _wire(calls, mg_results, rest=None):
    """Patch httpx.AsyncClient.request; answer /mg per-op and REST per
    (method, url suffix). Routes map to (status, body). Every call is
    recorded into `calls`; unmatched calls fail loud."""
    rest = rest or {}

    def make_request():
        async def request(self, method, url=None, json=None, headers=None, **kwargs):
            calls.append({"method": method, "url": url, "json": json,
                          "headers": headers})
            if str(url).endswith("/mg") and json is not None:
                op = json.get("op")
                if op not in mg_results:
                    raise AssertionError(f"no /mg route for op={op}")
                status, body = mg_results[op]
                response = _mock_response(status, {
                    "ok": status < 400, "result": body,
                    "actor": "test",
                    "timestamp": "2026-12-11T00:00:00.000+00:00",
                })
                _raise_if_error(response)
                return response
            for (m, suffix), (status, body) in rest.items():
                if method == m and str(url).endswith(suffix):
                    response = _mock_response(status, body)
                    _raise_if_error(response)
                    return response
            raise AssertionError(f"no route for {method} {url}")

        return request

    return calls, patch("httpx.AsyncClient.request", new=make_request())


@pytest.fixture
def agent_env(monkeypatch, tmp_path):
    """Hermetic base: agent-key env fallback (the flag-less chain's
    terminal credential), fixed URL, isolated session dir."""
    monkeypatch.delenv("MEMOGARDEN_JWT", raising=False)
    monkeypatch.setenv("MEMOGARDEN_API_KEY", "mg_sk_agent_test000000")
    monkeypatch.setenv("MEMOGARDEN_URL", "http://localhost:8600")
    monkeypatch.setenv("MEMOGARDEN_CONFIG_DIR", str(tmp_path / "cfg"))
    return tmp_path / "cfg"


# ============================================================================
# Parser structure
# ============================================================================


class TestNotificationsParser:
    def test_list_defaults(self):
        args = build_parser().parse_args(["notifications", "list"])
        assert args.command == "notifications"
        assert args.subcommand == "list"
        assert args.status is None
        assert args.origin is None
        assert args.package is None
        assert args.emitter is None
        assert args.audience is None
        assert args.limit == 20

    def test_list_flags_parse(self):
        args = build_parser().parse_args([
            "notifications", "list",
            "--status", "withdrawn", "--origin", "mirrored",
            "--package", "com.whatsapp", "--emitter", "fin-watch",
            "--audience", "agent", "--limit", "50",
        ])
        assert (args.status, args.origin, args.package, args.emitter,
                args.audience, args.limit) == (
            "withdrawn", "mirrored", "com.whatsapp", "fin-watch", "agent", 50)

    def test_list_rejects_bad_status_choice(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["notifications", "list", "--status", "stale"])

    def test_list_rejects_bad_origin_choice(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["notifications", "list", "--origin", "hybrid"])

    def test_show_positional_uuid(self):
        args = build_parser().parse_args(["notifications", "show", NOTIF_UUID])
        assert args.uuid == NOTIF_UUID

    def test_withdraw_requires_reason(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["notifications", "withdraw", NOTIF_UUID])

    def test_withdraw_reason_choices_enforced(self):
        args = build_parser().parse_args(
            ["notifications", "withdraw", NOTIF_UUID, "--reason", "expired"])
        assert args.reason == "expired"
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["notifications", "withdraw", NOTIF_UUID, "--reason", "because"])

    def test_subcommand_required(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["notifications"])


# ============================================================================
# `notifications list` — query payload shape and dispatch
# ============================================================================


class TestNotificationsList:
    def test_default_query_payload(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {"query": (200, {"results": [], "total": 0})})
        with patcher:
            code = main(["notifications", "list"])
        assert code == 0
        queries = [c["json"] for c in calls
                   if c["json"] and c["json"].get("op") == "query"]
        assert len(queries) == 1
        assert queries[0] == {
            "op": "query",
            "target_type": "entity",
            "type": "Notification",
            "filters": None,
            "start_index": 0,
            "count": 20,
        }
        out = json.loads(capsys.readouterr().out)
        assert out["results"] == []

    def test_flagged_query_payload(self, agent_env):
        calls: list = []
        _, patcher = _wire(calls, {"query": (200, {"results": [], "total": 0})})
        with patcher:
            code = main([
                "notifications", "list",
                "--status", "withdrawn", "--origin", "mirrored",
                "--package", "com.whatsapp", "--audience", "operator",
                "--limit", "5",
            ])
        assert code == 0
        body = [c["json"] for c in calls
                if c["json"] and c["json"].get("op") == "query"][0]
        assert body["filters"] == {
            "status": "withdrawn",
            "origin": "mirrored",
            "package": "com.whatsapp",
            "audience": "operator",
        }
        assert body["type"] == "Notification"
        assert body["count"] == 5
        # House gotcha: never pair filters._type with type= (conflict raises).
        assert "_type" not in (body["filters"] or {})

    def test_limit_out_of_range_fails_before_any_call(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {"query": (200, {"results": [], "total": 0})})
        with patcher:
            assert main(["notifications", "list", "--limit", "0"]) == 1
            assert "between 1 and 100" in capsys.readouterr().err
            assert main(["notifications", "list", "--limit", "101"]) == 1
        assert calls == []

    def test_rows_render_as_json(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {"query": (200, {
            "results": [NOTIF_ENTITY], "total": 1, "start_index": 0, "count": 20})})
        with patcher:
            code = main(["notifications", "list"])
        assert code == 0
        out = json.loads(capsys.readouterr().out)
        assert out["total"] == 1
        assert out["results"][0]["uuid"] == NOTIF_UUID
        assert out["results"][0]["data"]["origin"] == "mirrored"


# ============================================================================
# `notifications show` — get + EntityDelta query, rendering
# ============================================================================


def _delta_rows(count, start_minute=0):
    """EntityDelta fixtures with ascending realized_at (00:00:00 + i minutes)."""
    rows = []
    for i in range(start_minute, start_minute + count):
        rows.append({
            "uuid": f"soil_{i:04d}",
            "_type": "EntityDelta",
            "realized_at": f"2026-12-01T00:{i // 60:02d}:{i % 60:02d}+00:00",
            "entity_uuid": NOTIF_UUID,
            "entity_type": "Notification",
            "ops": {"changed": {"text": {"from": f"v{i - 1}", "to": f"v{i}"}}},
        })
    return rows


class TestNotificationsShow:
    def test_payloads_get_then_delta_query(self, agent_env):
        calls: list = []
        _, patcher = _wire(calls, {
            "get": (200, NOTIF_ENTITY),
            "query": (200, {"results": _delta_rows(2), "total": 2}),
        })
        with patcher:
            code = main(["notifications", "show", NOTIF_UUID])
        assert code == 0
        gets = [c["json"] for c in calls if c["json"].get("op") == "get"]
        assert gets == [{"op": "get", "target": NOTIF_UUID}]
        queries = [c["json"] for c in calls if c["json"].get("op") == "query"]
        assert queries == [{
            "op": "query",
            "target_type": "fact",
            "type": "EntityDelta",
            "filters": {"entity_id": NOTIF_PLAIN},  # PLAIN uuid, no core_ prefix
            "start_index": 0,
            "count": 100,
        }]

    def test_plain_uuid_filter_unchanged(self, agent_env):
        calls: list = []
        _, patcher = _wire(calls, {
            "get": (200, NOTIF_ENTITY),
            "query": (200, {"results": [], "total": 0}),
        })
        with patcher:
            code = main(["notifications", "show", NOTIF_PLAIN])
        assert code == 0
        query = [c["json"] for c in calls if c["json"].get("op") == "query"][0]
        assert query["filters"] == {"entity_id": NOTIF_PLAIN}

    def test_deltas_newest_first_capped_at_20(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {
            "get": (200, NOTIF_ENTITY),
            "query": (200, {"results": _delta_rows(25), "total": 25}),
        })
        with patcher:
            code = main(["notifications", "show", NOTIF_UUID])
        assert code == 0
        out = capsys.readouterr().out
        lines = [ln for ln in out.splitlines() if ln.startswith("  2026-")]
        assert len(lines) == 20  # 25 available, output capped at last 20
        assert "00:00:24" in lines[0]   # newest (i=24)
        assert "v23→v24" in lines[0]
        assert "00:00:05" in lines[-1]  # last shown = the 20th newest (i=5)
        assert "v4→v5" in lines[-1]
        # newest first: strictly descending realized_at down the list
        second_of = lambda ln: int(ln.split("T00:00:")[1][:2])
        seconds = [second_of(ln) for ln in lines]
        assert seconds == sorted(seconds, reverse=True)

    def test_delta_line_carries_realized_at_and_field_summary(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {
            "get": (200, NOTIF_ENTITY),
            "query": (200, {"results": [_delta_rows(1)[0]], "total": 1}),
        })
        with patcher:
            code = main(["notifications", "show", NOTIF_UUID])
        assert code == 0
        out = capsys.readouterr().out
        assert '"uuid": "core_1f0e3d2c-0000-4000-8000-000000000001"' in out
        assert '"origin": "mirrored"' in out
        assert "deltas (newest first, 1 shown):" in out
        delta_line = [ln for ln in out.splitlines() if ln.startswith("  2026-")][0]
        assert "2026-12-01T00:00:00+00:00" in delta_line
        assert "text: v-1→v0" in delta_line

    def test_no_deltas_note(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {
            "get": (200, NOTIF_ENTITY),
            "query": (200, {"results": [], "total": 0}),
        })
        with patcher:
            code = main(["notifications", "show", NOTIF_UUID])
        assert code == 0
        out = capsys.readouterr().out
        assert "deltas (newest first, 0 shown):" in out
        assert "(none)" in out


# ============================================================================
# `notifications withdraw` — api_v1 REST verb
# ============================================================================


class TestNotificationsWithdraw:
    def test_rest_call_method_path_body(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {}, rest={
            ("POST", f"/api/v1/notifications/{NOTIF_UUID}/withdraw"): (
                200, {
                    "uuid": NOTIF_UUID,
                    "status": "withdrawn",
                    "status_reason": "dismissed",
                    "withdrawn_at": "2026-12-11T12:00:00Z",
                }),
        })
        with patcher:
            code = main(["notifications", "withdraw", NOTIF_UUID,
                         "--reason", "dismissed"])
        assert code == 0
        assert len(calls) == 1  # REST only — no /mg hop for withdraw
        call = calls[0]
        assert call["method"] == "POST"
        assert call["url"] == (
            f"http://localhost:8600/api/v1/notifications/{NOTIF_UUID}/withdraw")
        assert call["json"] == {"reason": "dismissed"}
        out = json.loads(capsys.readouterr().out)
        assert out["status"] == "withdrawn"
        assert out["status_reason"] == "dismissed"
        assert out["withdrawn_at"] == "2026-12-11T12:00:00Z"

    def test_reason_passes_through_choice(self, agent_env):
        calls: list = []
        _, patcher = _wire(calls, {}, rest={
            ("POST", f"/api/v1/notifications/{NOTIF_UUID}/withdraw"): (
                200, {"uuid": NOTIF_UUID, "status": "withdrawn",
                      "status_reason": "expired"}),
        })
        with patcher:
            code = main(["notifications", "withdraw", NOTIF_UUID,
                         "--reason", "expired"])
        assert code == 0
        assert calls[0]["json"] == {"reason": "expired"}

    def test_server_error_maps_to_exit_1(self, agent_env, capsys):
        calls: list = []
        _, patcher = _wire(calls, {}, rest={
            ("POST", f"/api/v1/notifications/{NOTIF_UUID}/withdraw"): (
                404, {"error": {"type": "ResourceNotFoundError",
                                "message": "no such notification"}}),
        })
        with patcher:
            code = main(["notifications", "withdraw", NOTIF_UUID,
                         "--reason", "resolved"])
        assert code == 1
        assert "no such notification" in capsys.readouterr().err


# ============================================================================
# Auth selection — explicit --api-key beats a saved JWT session
# ============================================================================


class TestNotificationsAuth:
    def test_explicit_api_key_beats_saved_session_on_query(self, agent_env):
        save_session("http://localhost:8600", "session-jwt-token")
        calls: list = []
        _, patcher = _wire(calls, {"query": (200, {"results": [], "total": 0})})
        with patcher:
            code = main(["--api-key", "mg_sk_agent_explicit00",
                         "notifications", "list"])
        assert code == 0
        headers = calls[0]["headers"]
        assert headers.get("X-API-Key") == "mg_sk_agent_explicit00"
        assert "Authorization" not in headers

    def test_jwt_env_rides_bearer_on_query(self, agent_env, monkeypatch):
        monkeypatch.setenv("MEMOGARDEN_JWT", "env-jwt-token")
        calls: list = []
        _, patcher = _wire(calls, {"query": (200, {"results": [], "total": 0})})
        with patcher:
            code = main(["notifications", "list"])
        assert code == 0
        headers = calls[0]["headers"]
        assert headers.get("Authorization") == "Bearer env-jwt-token"
        assert "X-API-Key" not in headers

    def test_explicit_api_key_beats_saved_session_on_withdraw(self, agent_env):
        save_session("http://localhost:8600", "session-jwt-token")
        calls: list = []
        _, patcher = _wire(calls, {}, rest={
            ("POST", f"/api/v1/notifications/{NOTIF_UUID}/withdraw"): (
                200, {"uuid": NOTIF_UUID, "status": "withdrawn",
                      "status_reason": "handled"}),
        })
        with patcher:
            code = main(["--api-key", "mg_sk_agent_explicit00",
                         "notifications", "withdraw", NOTIF_UUID,
                         "--reason", "handled"])
        assert code == 0
        headers = calls[0]["headers"]
        assert headers.get("X-API-Key") == "mg_sk_agent_explicit00"
        assert "Authorization" not in headers


# ============================================================================
# NotificationsAPI wrapper (SDK convenience, same house style)
# ============================================================================


class TestNotificationsAPIWrapper:
    async def test_withdraw_notification_posts_reason(self):
        captured = {}

        async def fake_request(base_url, auth, method, path, payload, timeout):
            captured.update(method=method, path=path, payload=payload)
            return {"uuid": "x", "status": "withdrawn",
                    "status_reason": "handled"}

        with patch("mg_client.operators.request_json", side_effect=fake_request):
            result = await NotificationsAPI(
                "http://x", AuthManager(jwt="t")
            ).withdraw_notification(NOTIF_UUID, "handled")
        assert result["status"] == "withdrawn"
        assert captured["method"] == "POST"
        assert captured["path"] == f"/api/v1/notifications/{NOTIF_UUID}/withdraw"
        assert captured["payload"] == {"reason": "handled"}
