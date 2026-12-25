#!/usr/bin/env python3
"""Applies the dashboards and alerts versioned in observability/ to a Grafana, through the API — no external dependencies.

DRY-RUN IS THE DEFAULT: without --apply nothing is changed; the script shows the plan (CREATE/UPDATE/UNCHANGED/CONFLICT).
The skill only uses --apply after showing the dry-run and getting explicit confirmation from the user.

    export GRAFANA_URL=https://grafana-staging.example.com GRAFANA_TOKEN=...   # service account token
    python grafana_apply.py --path observability/                    # dry-run
    python grafana_apply.py --path observability/ --apply            # applies (staging before production)

Files read (inside --path):
    dashboards/grafana/*.json              dashboards (field "uid" required and stable)
    dashboards/*/grafana/*.json            the same, for shared/ (every microservice) and business/ (one per journey)
    <folder of the JSON>/provider.yaml     optional: folder / folderUid of its dashboards (provisioning format)
    alerts/grafana/*.yaml                  Grafana provisioning format: groups, contactPoints,
                                           templates, policies (templates/alert-rules.grafana.yaml and
                                           templates/grafana-notifications.yaml)

Order (each step depends on the previous one): data sources (check only) → folders → dashboards → message
templates → contact points → rule groups → notification policies (only with --include-policies, because it
REPLACES the organization's whole tree).

Detecting manual edits in dashboards: each apply records the version message
"grafana_apply sha256:<hash>". If the latest version in Grafana does not have that mark, someone saved through the UI:
the script flags CONFLICT and only overwrites with --force.

Secrets: $VAR / ${VAR} values in contact points come from environment variables (as in Grafana's
provisioning) and are never printed.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import obs_yaml  # noqa: E402

MARKER = "grafana_apply sha256:"
SECRET_KEYS = re.compile(r"(url|key|token|password|secret|integrationkey|apikey|webhook)", re.I)
ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


class ApplyError(RuntimeError):
    pass


# --------------------------------------------------------------------------- utilities


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def canonical_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def duration_seconds(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    total, found = 0, False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h|d|w)", str(value)):
        found = True
        total += float(num) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    return int(total) if found else None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")[:40] or "folder"


def subset_diff(local: Any, remote: Any, path: str = "") -> List[str]:
    """Differences where `local` is not contained in `remote` (Grafana adds fields; we ignore them)."""
    if isinstance(local, dict):
        if not isinstance(remote, dict):
            return [f"{path or '/'}: different type"]
        out: List[str] = []
        for k, v in local.items():
            out += subset_diff(v, remote.get(k), f"{path}/{k}")
        return out
    if isinstance(local, list):
        if not isinstance(remote, list) or len(local) != len(remote):
            return [f"{path}: different list"]
        out = []
        for i, (a, b) in enumerate(zip(local, remote)):
            out += subset_diff(a, b, f"{path}[{i}]")
        return out
    if isinstance(local, (int, float)) and isinstance(remote, (int, float)) and not isinstance(local, bool):
        return [] if float(local) == float(remote) else [f"{path}: {remote!r} → {local!r}"]
    if local != remote:
        return [f"{path}: {_short(remote)} → {_short(local)}"]
    return []


def _short(v: Any) -> str:
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else repr(v)
    return s if len(s) <= 60 else s[:57] + "..."


def interpolate_env(obj: Any, missing: set) -> Any:
    if isinstance(obj, dict):
        return {k: interpolate_env(v, missing) for k, v in obj.items()}
    if isinstance(obj, list):
        return [interpolate_env(v, missing) for v in obj]
    if isinstance(obj, str):
        def repl(m: re.Match) -> str:
            name = m.group(1) or m.group(2)
            if name not in os.environ:
                missing.add(name)
                return m.group(0)
            return os.environ[name]
        return ENV_REF.sub(repl, obj)
    return obj


def mask_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    return {k: ("***" if SECRET_KEYS.search(k) else v) for k, v in (settings or {}).items()}


# --------------------------------------------------------------------------- HTTP client


class Grafana:
    def __init__(self, url: str, token: str, org_id: int = 1, timeout: int = 30):
        self.base = url.rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Grafana-Org-Id": str(org_id),
        }
        self.timeout = timeout

    def request(self, method: str, path: str, body: Any = None) -> Tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            e.close()
            try:
                payload = json.loads(raw) if raw else None
            except ValueError:
                payload = raw.decode(errors="replace")
            return e.code, payload
        except urllib.error.URLError as e:
            raise ApplyError(f"could not connect to {self.base}: {e.reason}") from e

    def get(self, path: str) -> Tuple[int, Any]:
        return self.request("GET", path)


def expect(status: int, payload: Any, ok: Tuple[int, ...], what: str) -> Any:
    if status not in ok:
        msg = payload.get("message") if isinstance(payload, dict) else payload
        raise ApplyError(f"{what}: HTTP {status} — {msg}")
    return payload


# --------------------------------------------------------------------------- plan


@dataclass
class Action:
    kind: str
    ident: str
    op: str  # CREATE | UPDATE | UNCHANGED | CONFLICT | SKIP | ERROR | CHECK
    detail: str = ""
    changes: List[str] = field(default_factory=list)
    run: Optional[Callable[[], None]] = None
    force_run: Optional[Callable[[], None]] = None

    def render(self) -> str:
        line = f"{self.op:9} {self.kind:15} {self.ident}"
        if self.detail:
            line += f"  — {self.detail}"
        for c in self.changes[:8]:
            line += f"\n{'':27}{c}"
        if len(self.changes) > 8:
            line += f"\n{'':27}… +{len(self.changes) - 8} difference(s)"
        return line


@dataclass
class Project:
    dashboards: List[Tuple[str, Dict[str, Any]]] = field(default_factory=list)
    dashboard_folders: Dict[str, Tuple[Optional[str], str]] = field(default_factory=dict)  # directory → (uid, title)
    groups: List[Dict[str, Any]] = field(default_factory=list)
    contact_points: List[Dict[str, Any]] = field(default_factory=list)
    templates: List[Dict[str, Any]] = field(default_factory=list)
    policies: Optional[Dict[str, Any]] = None
    missing_env: set = field(default_factory=set)


def load_project(path: str, only: Optional[str]) -> Project:
    proj = Project()
    if only in (None, "dashboards"):
        base = os.path.join(path, "dashboards")
        for dash_dir in [os.path.join(base, "grafana"), *sorted(glob.glob(os.path.join(base, "*", "grafana")))]:
            for f in sorted(glob.glob(os.path.join(dash_dir, "*.json"))):
                with open(f, encoding="utf-8") as fh:
                    proj.dashboards.append((f, json.load(fh)))
            provider = next((p for p in (os.path.join(dash_dir, "provider.yaml"), os.path.join(dash_dir, "provider.yml"))
                             if os.path.exists(p)), None)
            if provider:
                doc = obs_yaml.load(read_text(provider)) or {}
                prov = (doc.get("providers") or [{}])[0]
                if prov.get("folder") or prov.get("folderUid"):
                    proj.dashboard_folders[dash_dir] = (prov.get("folderUid"), prov.get("folder") or prov.get("folderUid"))
    if only in (None, "alerts"):
        files = sorted(glob.glob(os.path.join(path, "alerts", "grafana", "*.yaml")) +
                       glob.glob(os.path.join(path, "alerts", "grafana", "*.yml")))
        for f in files:
            doc = obs_yaml.load(read_text(f)) or {}
            proj.groups += doc.get("groups") or []
            for cp in doc.get("contactPoints") or []:
                for r in cp.get("receivers") or []:
                    proj.contact_points.append({
                        "uid": r.get("uid"), "name": cp.get("name"), "type": r.get("type"),
                        "settings": interpolate_env(r.get("settings") or {}, proj.missing_env),
                        "disableResolveMessage": bool(r.get("disableResolveMessage", False)),
                    })
            proj.templates += doc.get("templates") or []
            if doc.get("policies"):
                tree = dict(doc["policies"][0])
                tree.pop("orgId", None)
                proj.policies = tree
    return proj


def datasource_uids(proj: Project) -> List[str]:
    uids = set()
    for g in proj.groups:
        for rule in g.get("rules") or []:
            for q in rule.get("data") or []:
                uid = q.get("datasourceUid")
                if uid and uid != "__expr__":
                    uids.add(uid)

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            ds = o.get("datasource")
            if isinstance(ds, dict):
                uid = ds.get("uid")
                if isinstance(uid, str) and uid and not uid.startswith(("$", "-- ")) and uid != "grafana":
                    uids.add(uid)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for _, d in proj.dashboards:
        walk(d.get("panels"))
    return sorted(uids)


def build_plan(gf: Grafana, proj: Project, include_policies: bool) -> List[Action]:
    plan: List[Action] = []

    # 0) environment variables
    if proj.missing_env:
        plan.append(Action("env", ", ".join(sorted(proj.missing_env)), "ERROR",
                           "environment variables referenced in the contact points are not set"))

    # 1) data sources
    for uid in datasource_uids(proj):
        st, _ = gf.get(f"/api/datasources/uid/{urllib.parse.quote(uid)}")
        if st == 200:
            plan.append(Action("datasource", uid, "CHECK", "exists"))
        elif st == 404:
            plan.append(Action("datasource", uid, "ERROR", "UID does not exist in this Grafana — fix the datasourceUid"))
        else:
            plan.append(Action("datasource", uid, "ERROR", f"HTTP {st} on lookup (token permission?)"))

    # 2) folders
    st, folders = gf.get("/api/folders?limit=1000")
    folders = expect(st, folders, (200,), "list folders") or []
    by_title = {f["title"]: f["uid"] for f in folders}
    by_uid = {f["uid"]: f["title"] for f in folders}
    folder_uid_for: Dict[str, str] = {}
    wanted: List[Tuple[Optional[str], str]] = []
    wanted.extend(proj.dashboard_folders.values())
    for g in proj.groups:
        wanted.append((g.get("folderUid"), g.get("folder") or "General"))
    for uid, title in wanted:
        if title in folder_uid_for:
            continue
        if uid and uid in by_uid:
            folder_uid_for[title] = uid
            continue
        if not uid and title in by_title:
            folder_uid_for[title] = by_title[title]
            continue
        new_uid = uid or slug(title)
        folder_uid_for[title] = new_uid

        def mk(u: str = new_uid, t: str = title) -> None:
            expect(*gf.request("POST", "/api/folders", {"uid": u, "title": t}), (200,), f"create folder {t}")
        plan.append(Action("folder", f"{title} ({new_uid})", "CREATE", run=mk))

    # 3) dashboards
    for path, dash in proj.dashboards:
        folder = proj.dashboard_folders.get(os.path.dirname(path))
        dash_folder_uid = folder_uid_for.get(folder[1]) if folder else None
        uid = dash.get("uid")
        if not uid:
            plan.append(Action("dashboard", os.path.basename(path), "ERROR", "no 'uid' — set a stable UID"))
            continue
        local = {k: v for k, v in dash.items() if k not in ("id", "version")}
        h = canonical_hash(local)
        st, remote = gf.get(f"/api/dashboards/uid/{urllib.parse.quote(uid)}")
        title = dash.get("title", uid)

        def push(overwrite: bool, version: Optional[int], d: Dict[str, Any] = local, hh: str = h,
                 dash_folder_uid: Optional[str] = dash_folder_uid) -> None:
            body: Dict[str, Any] = {"dashboard": dict(d, id=None), "message": f"{MARKER}{hh}", "overwrite": overwrite}
            if version is not None:
                body["dashboard"]["version"] = version
            if dash_folder_uid:
                body["folderUid"] = dash_folder_uid
            expect(*gf.request("POST", "/api/dashboards/db", body), (200,), f"save dashboard {d.get('uid')}")

        if st == 404:
            plan.append(Action("dashboard", uid, "CREATE", title, run=lambda p=push: p(False, None)))
            continue
        remote = expect(st, remote, (200,), f"read dashboard {uid}")
        rversion = (remote.get("dashboard") or {}).get("version")
        last_msg = _last_version_message(gf, uid)
        if last_msg is not None and last_msg.startswith(MARKER):
            if last_msg[len(MARKER):] == h:
                plan.append(Action("dashboard", uid, "UNCHANGED", title))
            else:
                changes = subset_diff({k: v for k, v in local.items() if k in ("title", "tags", "templating")},
                                      remote.get("dashboard") or {})
                n_local, n_remote = len(local.get("panels") or []), len((remote.get("dashboard") or {}).get("panels") or [])
                if n_local != n_remote:
                    changes.append(f"/panels: {n_remote} → {n_local} panels")
                plan.append(Action("dashboard", uid, "UPDATE", title, changes or ["content changed"],
                                   run=lambda p=push, v=rversion: p(False, v)))
        else:
            who = (remote.get("meta") or {}).get("updatedBy", "?")
            plan.append(Action("dashboard", uid, "CONFLICT",
                               f"latest version saved outside grafana_apply (by {who}); export the changes to the "
                               "versioned JSON or use --force to overwrite",
                               force_run=lambda p=push: p(True, None)))

    # 4) message templates
    for t in proj.templates:
        name = t.get("name")
        body = {"template": t.get("template", "")}
        st, remote = gf.get(f"/api/v1/provisioning/templates/{urllib.parse.quote(name)}")

        def put_t(n: str = name, b: Dict[str, Any] = body) -> None:
            expect(*gf.request("PUT", f"/api/v1/provisioning/templates/{urllib.parse.quote(n)}", b),
                   (200, 202), f"save template {n}")
        if st == 404:
            plan.append(Action("template", name, "CREATE", run=put_t))
        elif st == 200 and (remote or {}).get("template", "").strip() == body["template"].strip():
            plan.append(Action("template", name, "UNCHANGED"))
        else:
            plan.append(Action("template", name, "UPDATE", run=put_t))

    # 5) contact points
    if proj.contact_points:
        st, remote_cps = gf.get("/api/v1/provisioning/contact-points")
        remote_cps = expect(st, remote_cps, (200,), "list contact points") or []
        by_cp_uid = {c.get("uid"): c for c in remote_cps}
        for cp in proj.contact_points:
            ident = f"{cp['name']} / {cp['type']} ({cp['uid']})"
            if not cp.get("uid"):
                plan.append(Action("contact-point", ident, "ERROR", "receiver without 'uid' — set a stable UID"))
                continue
            payload = {k: cp[k] for k in ("uid", "name", "type", "settings", "disableResolveMessage")}

            def save_cp(p: Dict[str, Any] = payload, exists: bool = cp["uid"] in by_cp_uid) -> None:
                if exists:
                    expect(*gf.request("PUT", f"/api/v1/provisioning/contact-points/{p['uid']}", p),
                           (200, 202), f"update contact point {p['uid']}")
                else:
                    expect(*gf.request("POST", "/api/v1/provisioning/contact-points", p),
                           (200, 201, 202), f"create contact point {p['uid']}")
            remote = by_cp_uid.get(cp["uid"])
            if remote is None:
                plan.append(Action("contact-point", ident, "CREATE", f"settings: {mask_settings(cp['settings'])}",
                                   run=save_cp))
                continue
            # secrets come back redacted from the API: compare only the non-secret fields
            public_local = {k: v for k, v in cp["settings"].items() if not SECRET_KEYS.search(k)}
            changes = subset_diff({"name": cp["name"], "type": cp["type"], "settings": public_local},
                                  {"name": remote.get("name"), "type": remote.get("type"),
                                   "settings": remote.get("settings") or {}})
            if changes:
                plan.append(Action("contact-point", ident, "UPDATE", "", changes, run=save_cp))
            else:
                plan.append(Action("contact-point", ident, "UNCHANGED",
                                   "secret fields cannot be compared (use --rotate-secrets to resend)",
                                   force_run=save_cp))

    # 6) rule groups
    for g in proj.groups:
        name, title = g.get("name"), g.get("folder") or "General"
        fuid = folder_uid_for.get(title, "")
        interval = duration_seconds(g.get("interval")) or 60
        rules = []
        for r in g.get("rules") or []:
            rule = {k: r[k] for k in ("uid", "title", "condition", "data", "noDataState", "execErrState",
                                      "for", "labels", "annotations", "isPaused") if k in r}
            rule.update({"folderUID": fuid, "ruleGroup": name, "orgID": g.get("orgId", 1)})
            rules.append(rule)
        missing_uid = [r.get("title") for r in rules if not r.get("uid")]
        ident = f"{title}/{name}"
        if missing_uid:
            plan.append(Action("rule-group", ident, "ERROR", f"rules without a stable 'uid': {missing_uid}"))
            continue
        body = {"title": name, "folderUid": fuid, "interval": interval, "rules": rules}
        path = f"/api/v1/provisioning/folder/{urllib.parse.quote(fuid)}/rule-groups/{urllib.parse.quote(name)}"

        def put_group(p: str = path, b: Dict[str, Any] = body) -> None:
            st2, payload = gf.request("PUT", p, b)
            if st2 == 404:  # versions that do not create a group through PUT: create rule by rule, then adjust the group
                for rule in b["rules"]:
                    expect(*gf.request("POST", "/api/v1/provisioning/alert-rules", rule), (200, 201),
                           f"create rule {rule['uid']}")
                st2, payload = gf.request("PUT", p, b)
            expect(st2, payload, (200, 202), f"save group {b['title']}")

        st, remote = gf.get(path) if fuid in by_uid else (404, None)
        if st == 404:
            plan.append(Action("rule-group", ident, "CREATE", f"{len(rules)} rule(s), interval {interval}s",
                               run=put_group))
            continue
        remote = expect(st, remote, (200,), f"read group {ident}") or {}
        changes: List[str] = []
        if duration_seconds(remote.get("interval")) != interval:
            changes.append(f"/interval: {remote.get('interval')} → {interval}")
        remote_rules = {r.get("uid"): r for r in remote.get("rules") or []}
        for rule in rules:
            rr = remote_rules.get(rule["uid"])
            if rr is None:
                changes.append(f"+ rule {rule['uid']}")
                continue
            local_cmp = {k: v for k, v in rule.items() if k not in ("folderUID", "ruleGroup", "orgID", "for")}
            changes += [f"{rule['uid']}{c}" for c in subset_diff(local_cmp, rr)]
            if duration_seconds(rule.get("for")) != duration_seconds(rr.get("for")):
                changes.append(f"{rule['uid']}/for: {rr.get('for')} → {rule.get('for')}")
        for uid in set(remote_rules) - {r["uid"] for r in rules}:
            changes.append(f"- rule {uid} (will be removed from the group)")
        if changes:
            plan.append(Action("rule-group", ident, "UPDATE", "", changes, run=put_group))
        else:
            plan.append(Action("rule-group", ident, "UNCHANGED", f"{len(rules)} rule(s)"))

    # 7) notification policies
    if proj.policies is not None:
        if not include_policies:
            plan.append(Action("policies", "organization tree", "SKIP",
                               "not applied: it replaces the WHOLE tree; use --include-policies if this file "
                               "owns the tree"))
        else:
            st, remote = gf.get("/api/v1/provisioning/policies")
            remote = expect(st, remote, (200,), "read policies") or {}
            changes = subset_diff(proj.policies, remote)

            def put_p(b: Dict[str, Any] = proj.policies) -> None:
                expect(*gf.request("PUT", "/api/v1/provisioning/policies", b), (200, 202), "save policies")
            if changes:
                plan.append(Action("policies", "organization tree", "UPDATE",
                                   "REPLACES the whole tree", changes, run=put_p))
            else:
                plan.append(Action("policies", "organization tree", "UNCHANGED"))
    return plan


def _last_version_message(gf: Grafana, uid: str) -> Optional[str]:
    st, payload = gf.get(f"/api/dashboards/uid/{urllib.parse.quote(uid)}/versions?limit=1")
    if st != 200 or payload is None:
        return None
    versions = payload.get("versions") if isinstance(payload, dict) else payload
    if not versions:
        return None
    latest = max(versions, key=lambda v: v.get("version", 0))
    return latest.get("message") or ""


# --------------------------------------------------------------------------- CLI


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Applies dashboards and alerts from observability/ to Grafana (dry-run by default).")
    ap.add_argument("--url", default=os.environ.get("GRAFANA_URL"), help="Grafana URL (or GRAFANA_URL)")
    ap.add_argument("--path", default="observability", help="the project's observability/ folder")
    ap.add_argument("--org-id", type=int, default=1)
    ap.add_argument("--only", choices=["dashboards", "alerts"], help="applies only one part")
    ap.add_argument("--apply", action="store_true", help="executes the plan (without it: dry-run)")
    ap.add_argument("--force", action="store_true", help="overwrites dashboards edited through the UI (CONFLICT)")
    ap.add_argument("--include-policies", action="store_true",
                    help="applies notification policies (REPLACES the organization's whole tree)")
    ap.add_argument("--rotate-secrets", action="store_true", help="resends contact points even without a visible change")
    args = ap.parse_args(argv)

    token = os.environ.get("GRAFANA_TOKEN")
    if not args.url or not token:
        print("Set --url (or GRAFANA_URL) and the GRAFANA_TOKEN environment variable (service account, least privilege).",
              file=sys.stderr)
        return 2
    if not os.path.isdir(args.path):
        print(f"Folder not found: {args.path}", file=sys.stderr)
        return 2

    try:
        proj = load_project(args.path, args.only)
        if not (proj.dashboards or proj.groups or proj.contact_points or proj.templates or proj.policies):
            print(f"Nothing to apply in {args.path} (dashboards/grafana/*.json, alerts/grafana/*.yaml).")
            return 0
        gf = Grafana(args.url, token, args.org_id)
        plan = build_plan(gf, proj, args.include_policies)
    except (ApplyError, obs_yaml.YamlError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    mode = "APPLY" if args.apply else "DRY-RUN (nothing will be changed)"
    print(f"Grafana: {args.url}  ·  org {args.org_id}  ·  {mode}\n")
    for a in plan:
        print(a.render())
    counts: Dict[str, int] = {}
    for a in plan:
        counts[a.op] = counts.get(a.op, 0) + 1
    print("\n" + "  ".join(f"{k}: {v}" for k, v in sorted(counts.items())))

    blocking = [a for a in plan if a.op == "ERROR" or (a.op == "CONFLICT" and not args.force)]
    if not args.apply:
        if blocking:
            print("\nThere are ERROR/CONFLICT items: resolve them before applying.")
        print("\nDry-run finished. To apply: repeat with --apply (staging before production).")
        return 1 if any(a.op == "ERROR" for a in plan) else 0
    if blocking:
        print("\nNothing applied: there are ERROR or CONFLICT items (CONFLICT requires --force).", file=sys.stderr)
        return 1

    print("\nApplying…")
    for a in plan:
        fn = a.run
        if a.op == "CONFLICT" and args.force:
            fn = a.force_run
        elif a.op == "UNCHANGED" and a.kind == "contact-point" and args.rotate_secrets:
            fn = a.force_run
        if fn is None:
            continue
        try:
            fn()
            print(f"  ok   {a.kind} {a.ident}")
        except ApplyError as e:
            print(f"  FAILED {a.kind} {a.ident}: {e}", file=sys.stderr)
            print("Stopped; earlier items have already been applied. Run the dry-run again to see the state.",
                  file=sys.stderr)
            return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
