#!/usr/bin/env python3
"""A small in-memory Flagsmith API for tests and offline demos.

It implements the slice of the Admin API and SDK API that the official
Flagsmith CLI v2 calls for the commands this skill uses, so the tests drive the
real `flagsmith` binary end to end. State comes from a seed file
(demo-app/flagsmith-seed.json). Every write is recorded in `self.writes`, which
the gate tests read to prove that nothing changed.

Run standalone:  python3 tests/mock_flagsmith.py --seed demo-app/flagsmith-seed.json --port 18765
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

API_KEY = "mock.admin-key-not-a-secret"
ENV_KEYS = {
    "Development": "DevAcmeShopKey00000001",
    "Staging": "StgAcmeShopKey00000002",
    "Production": "PrdAcmeShopKey00000003",
}
MAX_BODY = 64 * 1024
LOG = False


def _iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class State:
    def __init__(self, seed: dict, now: dt.datetime | None = None):
        self.lock = threading.Lock()
        self.now = now or dt.datetime.now(dt.timezone.utc)
        self.writes: list[dict] = []
        self.requests: list[str] = []
        self.project = {"id": 101, "name": seed.get("project", "acme-shop"), "organisation": 7,
                        "uuid": "00000000-0000-0000-0000-000000000101", "stale_flags_limit_days": 30}
        self.envs = []
        for i, name in enumerate(seed["environments"]):
            self.envs.append({"id": 201 + i, "name": name, "api_key": ENV_KEYS.get(name, f"Env{i:019d}"),
                              "project": 101, "use_v2_feature_versioning": False,
                              "minimum_change_request_approvals": None})
        self.tags = []
        for i, t in enumerate(seed.get("tags", [])):
            self.tags.append({"id": 301 + i, "label": t["label"], "is_permanent": bool(t.get("is_permanent")),
                              "project": 101, "color": "#3d4db6", "type": "NONE", "is_system_tag": False})
        self.features = []
        self.states = {}  # (env_id, feature_id) -> state
        fs_id = 5000
        for i, f in enumerate(seed["features"]):
            fid = 401 + i
            age = dt.timedelta(days=float(f.get("age_days", 0)))
            created = self.now - age - dt.timedelta(days=1)
            tag_ids = [t["id"] for t in self.tags if t["label"] in f.get("tags", [])]
            base = f["states"].get("*", {"enabled": False, "value": None})
            self.features.append({
                "id": fid, "name": f["name"], "type": "STANDARD", "description": f.get("description", ""),
                "initial_value": None if base.get("value") is None else str(base.get("value")),
                "default_enabled": bool(base.get("enabled")), "is_archived": False, "tags": tag_ids,
                "created_date": _iso(created), "multivariate_options": [], "project": 101,
                "code_references_counts": [],
            })
            for env in self.envs:
                st = f["states"].get(env["name"], base)
                fs_id += 1
                self.states[(env["id"], fid)] = {
                    "id": fs_id, "feature": fid, "environment": env["id"], "enabled": bool(st.get("enabled")),
                    "feature_state_value": st.get("value"), "identity": None, "feature_segment": None,
                    "created_at": _iso(created), "updated_at": _iso(self.now - age),
                }

    # helpers -------------------------------------------------------------
    def env_by_key(self, key):
        return next((e for e in self.envs if e["api_key"] == key), None)

    def env_by_id(self, eid):
        return next((e for e in self.envs if e["id"] == eid), None)

    def feature(self, fid):
        return next((f for f in self.features if f["id"] == fid), None)

    def feature_view(self, f, env_id=None):
        out = dict(f)
        out["num_segment_overrides"] = 0
        out["num_identity_overrides"] = 0
        out["lifecycle_stage"] = ""
        if env_id is not None:
            st = self.states.get((env_id, f["id"]))
            out["environment_feature_state"] = {
                "enabled": st["enabled"], "feature_state_value": st["feature_state_value"],
                "id": st["id"], "updated_at": st["updated_at"]} if st else None
        return out


def page(results):
    return {"count": len(results), "next": None, "previous": None, "results": results}


def make_handler(state: State):
    class H(BaseHTTPRequestHandler):
        server_version = "MockFlagsmith/1.0"

        def log_message(self, fmt, *args):
            if LOG:
                print("mock:", fmt % args, flush=True)

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            return self.headers.get("Authorization", "") == f"Api-Key {API_KEY}"

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return None
            raw = self.rfile.read(n) if n else b"{}"
            try:
                return json.loads(raw or b"{}")
            except ValueError:
                return None

        def _route(self, method):
            u = urlparse(self.path)
            p, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
            with state.lock:
                state.requests.append(f"{method} {p}")
            if p == "/version/" or p == "/api/v1/version/":
                return self._send(200, {"image_tag": "2.300.0", "is_enterprise": False, "is_saas": False})
            if p.startswith("/api/v1/flags/"):
                env = state.env_by_key(self.headers.get("X-Environment-Key", ""))
                if not env:
                    return self._send(401, {"detail": "Invalid environment key"})
                out = []
                for f in state.features:
                    st = state.states[(env["id"], f["id"])]
                    out.append({"id": st["id"], "feature": {"id": f["id"], "name": f["name"], "type": "STANDARD"},
                                "enabled": st["enabled"], "feature_state_value": st["feature_state_value"]})
                return self._send(200, out)
            if not self._authed():
                return self._send(401, {"detail": "Invalid API key"})
            if p == "/api/v1/auth/users/me/":
                return self._send(200, {"id": 1, "email": "demo@example.com", "first_name": "Demo", "last_name": "User"})
            if p == "/api/v1/organisations/":
                return self._send(200, page([{"id": 7, "name": "Acme"}]))
            if p == "/api/v1/projects/":
                return self._send(200, [state.project])
            if p == f"/api/v1/projects/{state.project['id']}/":
                return self._send(200, state.project)
            if p == "/api/v1/environments/":
                return self._send(200, page(state.envs))
            m = re.fullmatch(r"/api/v1/environments/([A-Za-z0-9]+)/", p)
            if m:
                env = state.env_by_key(m.group(1))
                return self._send(200, env) if env else self._send(404, {"detail": "Not found."})
            m = re.fullmatch(r"/api/v1/environments/([A-Za-z0-9]+)/featurestates/", p)
            if m:
                env = state.env_by_key(m.group(1))
                if not env:
                    return self._send(404, {"detail": "Not found."})
                rows = [dict(v) for (eid, _), v in sorted(state.states.items()) if eid == env["id"]]
                if "feature" in q:
                    rows = [r for r in rows if str(r["feature"]) == q["feature"]]
                if q.get("anyIdentity"):
                    rows = []
                return self._send(200, page(rows))
            if p == f"/api/v1/projects/{state.project['id']}/tags/":
                return self._send(200, page(state.tags))
            if p == f"/api/v1/projects/{state.project['id']}/features/":
                if method == "POST":
                    return self._send(405, {"detail": "not in mock"})
                feats = state.features
                if q.get("is_archived") == "false":
                    feats = [f for f in feats if not f["is_archived"]]
                if q.get("search"):
                    feats = [f for f in feats if q["search"] in f["name"]]
                env_id = int(q["environment"]) if q.get("environment") else None
                return self._send(200, page([state.feature_view(f, env_id) for f in feats]))
            m = re.fullmatch(rf"/api/v1/projects/{state.project['id']}/features/(\d+)/", p)
            if m:
                f = state.feature(int(m.group(1)))
                if not f:
                    return self._send(404, {"detail": "Not found."})
                if method == "PATCH":
                    body = self._body()
                    if body is None:
                        return self._send(400, {"detail": "bad body"})
                    with state.lock:
                        if "is_archived" in body:
                            f["is_archived"] = bool(body["is_archived"])
                        if "description" in body:
                            f["description"] = str(body["description"])
                        state.writes.append({"op": "feature_patch", "feature": f["name"], "body": body})
                return self._send(200, state.feature_view(f))
            m = re.fullmatch(r"/api/__future__/environments/([A-Za-z0-9]+)/features/(\d+)/", p)
            if m and method in ("PATCH", "POST", "PUT"):
                env, f = state.env_by_key(m.group(1)), state.feature(int(m.group(2)))
                if not env or not f:
                    return self._send(404, {"detail": "Not found."})
                body = self._body() or {}
                d = body.get("environment_default") or {}
                st = state.states[(env["id"], f["id"])]
                with state.lock:
                    if "enabled" in d:
                        st["enabled"] = bool(d["enabled"])
                    if "value" in d and d["value"] is not None:
                        v = d["value"]
                        st["feature_state_value"] = {"integer": int, "boolean": lambda s: s == "true"}.get(
                            v.get("type"), str)(v.get("value"))
                    st["updated_at"] = _iso(dt.datetime.now(dt.timezone.utc))
                    state.writes.append({"op": "flag_update", "feature": f["name"], "env": env["name"], "body": body})
                val = st["feature_state_value"]
                vt = "integer" if isinstance(val, int) and not isinstance(val, bool) else \
                     "boolean" if isinstance(val, bool) else "string"
                return self._send(200, {"environment_default": {
                    "enabled": st["enabled"], "variants": [],
                    "value": None if val is None else {"type": vt, "value": str(val).lower() if isinstance(val, bool) else str(val)}},
                    "segment_overrides": []})
            return self._send(404, {"detail": f"mock: no route for {method} {p}"})

        def do_GET(self):
            self._route("GET")

        def do_PATCH(self):
            self._route("PATCH")

        def do_POST(self):
            self._route("POST")

        def do_PUT(self):
            self._route("PUT")

        def do_DELETE(self):
            self._route("DELETE")

    return H


class MockFlagsmith:
    """Context manager: starts the mock on a free port in a thread."""

    def __init__(self, seed_path: str, port: int = 0):
        with open(seed_path) as fh:
            self.state = State(json.load(fh))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(self.state))
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def env(self) -> dict:
        """Environment variables that point the real CLI at this mock."""
        host = f"127_0_0_1_{self.port}"
        return {"FLAGSMITH_API_URL": self.url, "FLAGSMITH_SDK_API_URL": self.url,
                f"FLAGSMITH_API_KEY_{host}": API_KEY, "FLAGSMITH_PROJECT": str(self.state.project["id"]),
                "FLAGSMITH_NO_INPUT": "1"}

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", required=True)
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--log", action="store_true")
    a = ap.parse_args()
    LOG = a.log
    m = MockFlagsmith(a.seed, a.port)
    print(f"mock Flagsmith on {m.url}")
    for k, v in m.env().items():
        print(f"export {k}={v}")
    m.httpd.serve_forever()
