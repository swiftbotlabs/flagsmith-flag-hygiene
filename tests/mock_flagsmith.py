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
        self.experiments = []
        fs_id = 5000
        opt_id = 7000
        for i, f in enumerate(seed["features"]):
            fid = 401 + i
            age = dt.timedelta(days=float(f.get("age_days", 0)))
            created = self.now - age - dt.timedelta(days=1)
            tag_ids = [t["id"] for t in self.tags if t["label"] in f.get("tags", [])]
            base = f["states"].get("*", {"enabled": False, "value": None})
            opts = []
            for v in f.get("variants", []):
                opt_id += 1
                opts.append({"id": opt_id, "key": v["key"], "type": "unicode", "string_value": v["value"],
                             "integer_value": None, "boolean_value": None, "default_percentage_allocation": 0,
                             "feature": fid})
            self.features.append({
                "id": fid, "name": f["name"], "type": "MULTIVARIATE" if opts else "STANDARD",
                "description": f.get("description", ""),
                "initial_value": None if base.get("value") is None else str(base.get("value")),
                "default_enabled": bool(base.get("enabled")), "is_archived": False, "tags": tag_ids,
                "created_date": _iso(created), "multivariate_options": opts, "project": 101,
                "code_references_counts": [],
            })
            for env in self.envs:
                st = f["states"].get(env["name"], base)
                fs_id += 1
                self.states[(env["id"], fid)] = {
                    "id": fs_id, "feature": fid, "environment": env["id"], "enabled": bool(st.get("enabled")),
                    "feature_state_value": st.get("value"), "identity": None, "feature_segment": None,
                    "created_at": _iso(created), "updated_at": _iso(self.now - age),
                    "weights": {o["id"]: 0.0 for o in opts},
                }
            x = f.get("experiment")
            if x:
                env = next(e for e in self.envs if e["name"] == x["env"])
                self.experiments.append({
                    "id": 900 + len(self.experiments) + 1, "name": x["name"], "status": x.get("status", "running"),
                    "env": env["id"], "feature": fid, "hypothesis": x.get("hypothesis", ""),
                    "rollout_decision": None, "rollout_variant": None, "results": x.get("results"),
                    "srm": x.get("srm"), "split": {o["id"]: 50.0 for o in opts}})

    # helpers -------------------------------------------------------------
    def env_by_key(self, key):
        return next((e for e in self.envs if e["api_key"] == key), None)

    def env_by_id(self, eid):
        return next((e for e in self.envs if e["id"] == eid), None)

    def feature(self, fid):
        return next((f for f in self.features if f["id"] == fid), None)

    def running_exp(self, env_id, fid):
        return next((x for x in self.experiments if x["env"] == env_id and x["feature"] == fid
                     and x["status"] == "running"), None)

    def served_value(self, env_id, f, identity=None):
        """What an SDK gets: an identity in a running experiment, or with a 100% variant weight, gets that variant."""
        st = self.states[(env_id, f["id"])]
        if identity:
            x = self.running_exp(env_id, f["id"])
            weights = x["split"] if x else st["weights"]
            bucket = sum(map(ord, identity + f["name"])) % 100
            acc = 0.0
            for o in f["multivariate_options"]:
                acc += weights.get(o["id"], 0.0)
                if bucket < acc:
                    return o["string_value"]
        return st["feature_state_value"]

    def exp_view(self, x):
        f = self.feature(x["feature"])
        return {"id": x["id"], "name": x["name"], "status": x["status"], "hypothesis": x["hypothesis"],
                "rollout_decision": x["rollout_decision"], "rollout_variant": x["rollout_variant"],
                "feature": {"id": f["id"], "name": f["name"], "type": f["type"],
                            "multivariate_options": f["multivariate_options"]},
                "metrics": [{"metric": 1, "metric_name": "conversions"}]}

    def feature_view(self, f, env_id=None):
        out = dict(f)
        out["num_segment_overrides"] = 1 if env_id is not None and self.running_exp(env_id, f["id"]) else 0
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
                    out.append({"id": st["id"], "feature": {"id": f["id"], "name": f["name"], "type": f["type"]},
                                "enabled": st["enabled"], "feature_state_value": st["feature_state_value"]})
                return self._send(200, out)
            if p.startswith("/api/v1/identities/"):
                env = state.env_by_key(self.headers.get("X-Environment-Key", ""))
                if not env:
                    return self._send(401, {"detail": "Invalid environment key"})
                body = self._body() if method == "POST" else {}
                ident = (body or {}).get("identifier") or q.get("identifier") or "anon"
                flags = []
                for f in state.features:
                    st = state.states[(env["id"], f["id"])]
                    flags.append({"id": st["id"], "feature": {"id": f["id"], "name": f["name"], "type": f["type"]},
                                  "enabled": st["enabled"], "feature_state_value": state.served_value(env["id"], f, ident)})
                return self._send(200, {"identifier": ident, "flags": flags, "traits": []})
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
                rows = [{k: v for k, v in r.items() if k != "weights"} for (eid, _), r in sorted(state.states.items())
                        if eid == env["id"]]
                if "feature" in q:
                    rows = [r for r in rows if str(r["feature"]) == q["feature"]]
                if q.get("anyIdentity"):
                    rows = []
                return self._send(200, page(rows))
            m = re.fullmatch(r"/api/v1/environments/([A-Za-z0-9]+)/experiments/(?:(\d+)/(results/|complete/)?)?", p)
            if m:
                env = state.env_by_key(m.group(1))
                if not env:
                    return self._send(404, {"detail": "Not found."})
                if not m.group(2):
                    return self._send(200, page([state.exp_view(x) for x in state.experiments if x["env"] == env["id"]]))
                x = next((x for x in state.experiments if x["id"] == int(m.group(2)) and x["env"] == env["id"]), None)
                if not x:
                    return self._send(404, {"detail": "Not found."})
                if m.group(3) == "results/":
                    r = x["results"]
                    if not r:
                        return self._send(200, {"results": None})
                    inf = {k: {"chance_to_win": v["chance"], "lift": v.get("lift", 0)} for k, v in r.items() if "chance" in v}
                    return self._send(200, {"results": {"as_of": _iso(state.now), "payload": {
                        "srm_p_value": x["srm"], "metrics": [{"metric_id": 1, "inference": inf,
                                                              "variants": {k: {"n": v["n"]} for k, v in r.items()}}]}}})
                if m.group(3) == "complete/" and method == "POST":
                    body = self._body() or {}
                    with state.lock:
                        if x["status"] != "running":
                            return self._send(400, {"detail": "experiment is not running"})
                        x["status"], x["rollout_decision"] = "completed", body.get("rollout_decision")
                        x["rollout_variant"] = body.get("rollout_variant")
                        st = state.states[(env["id"], x["feature"])]
                        for oid in st["weights"]:
                            st["weights"][oid] = 100.0 if oid == x["rollout_variant"] else 0.0
                        state.writes.append({"op": "experiment_complete", "experiment": x["id"], "body": body})
                    return self._send(200, state.exp_view(x))
                return self._send(200, state.exp_view(x))
            if p == "/api/v1/features/featurestates/":
                env = state.env_by_id(int(q.get("environment", 0)))
                st = state.states.get((env["id"], int(q.get("feature", 0)))) if env else None
                if not st:
                    return self._send(200, page([]))
                row = dict(st)
                row["multivariate_feature_state_values"] = [
                    {"id": 8000 + oid, "multivariate_feature_option": oid, "percentage_allocation": w}
                    for oid, w in st["weights"].items()]
                row.pop("weights", None)
                v = row["feature_state_value"]
                row["feature_state_value"] = {
                    "type": "int" if isinstance(v, int) and not isinstance(v, bool) else "bool" if isinstance(v, bool) else "unicode",
                    "string_value": v if isinstance(v, str) else None,
                    "integer_value": v if isinstance(v, int) and not isinstance(v, bool) else None,
                    "boolean_value": v if isinstance(v, bool) else None}
                return self._send(200, page([row]))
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
                    for vw in d.get("variants") or []:
                        if vw.get("id") in st["weights"]:
                            st["weights"][vw["id"]] = float(vw.get("weight", 0))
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
                    "enabled": st["enabled"], "variants": [{"id": k, "weight": w} for k, w in st["weights"].items()],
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
