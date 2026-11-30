#!/usr/bin/env python3
"""Aplica dashboards e alertas versionados em observability/ num Grafana, via API — sem dependências externas.

DRY-RUN É O PADRÃO: sem --apply, nada é alterado; o script mostra o plano (CREATE/UPDATE/UNCHANGED/CONFLICT).
A skill só usa --apply depois de mostrar o dry-run e receber confirmação explícita do usuário.

    export GRAFANA_URL=https://grafana-staging.example.com GRAFANA_TOKEN=...   # token de service account
    python grafana_apply.py --path observability/                    # dry-run
    python grafana_apply.py --path observability/ --apply            # aplica (staging antes de produção)

Arquivos lidos (dentro de --path):
    dashboards/grafana/*.json              dashboards (campo "uid" obrigatório e estável)
    dashboards/grafana/provider.yaml       opcional: folder / folderUid dos dashboards (formato de provisioning)
    alerts/grafana/*.yaml                  formato de provisioning do Grafana: groups, contactPoints,
                                           templates, policies (templates/alert-rules.grafana.yaml e
                                           templates/grafana-notifications.yaml)

Ordem (cada passo depende do anterior): data sources (só checa) → pastas → dashboards → templates de
mensagem → contact points → grupos de regras → notification policies (só com --include-policies, porque
SUBSTITUI a árvore inteira da organização).

Detecção de edição manual em dashboards: cada aplicação grava a mensagem de versão
"grafana_apply sha256:<hash>". Se a última versão no Grafana não tem essa marca, alguém salvou pela UI:
o script marca CONFLICT e só sobrescreve com --force.

Segredos: valores $VAR / ${VAR} nos contact points vêm de variáveis de ambiente (como no provisioning do
Grafana) e nunca são impressos.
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


# --------------------------------------------------------------------------- utilidades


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
    """Diferenças em que `local` não está contido em `remote` (o Grafana acrescenta campos; ignoramos)."""
    if isinstance(local, dict):
        if not isinstance(remote, dict):
            return [f"{path or '/'}: tipo diferente"]
        out: List[str] = []
        for k, v in local.items():
            out += subset_diff(v, remote.get(k), f"{path}/{k}")
        return out
    if isinstance(local, list):
        if not isinstance(remote, list) or len(local) != len(remote):
            return [f"{path}: lista diferente"]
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


# --------------------------------------------------------------------------- cliente HTTP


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
            raise ApplyError(f"não foi possível conectar em {self.base}: {e.reason}") from e

    def get(self, path: str) -> Tuple[int, Any]:
        return self.request("GET", path)


def expect(status: int, payload: Any, ok: Tuple[int, ...], what: str) -> Any:
    if status not in ok:
        msg = payload.get("message") if isinstance(payload, dict) else payload
        raise ApplyError(f"{what}: HTTP {status} — {msg}")
    return payload


# --------------------------------------------------------------------------- plano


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
            line += f"\n{'':27}… +{len(self.changes) - 8} diferença(s)"
        return line


@dataclass
class Project:
    dashboards: List[Tuple[str, Dict[str, Any]]] = field(default_factory=list)
    dashboard_folder: Optional[Tuple[Optional[str], str]] = None  # (uid, title)
    groups: List[Dict[str, Any]] = field(default_factory=list)
    contact_points: List[Dict[str, Any]] = field(default_factory=list)
    templates: List[Dict[str, Any]] = field(default_factory=list)
    policies: Optional[Dict[str, Any]] = None
    missing_env: set = field(default_factory=set)


def load_project(path: str, only: Optional[str]) -> Project:
    proj = Project()
    if only in (None, "dashboards"):
        dash_dir = os.path.join(path, "dashboards", "grafana")
        for f in sorted(glob.glob(os.path.join(dash_dir, "*.json"))):
            with open(f, encoding="utf-8") as fh:
                proj.dashboards.append((f, json.load(fh)))
        provider = next((p for p in (os.path.join(dash_dir, "provider.yaml"), os.path.join(dash_dir, "provider.yml"))
                         if os.path.exists(p)), None)
        if provider:
            doc = obs_yaml.load(read_text(provider)) or {}
            prov = (doc.get("providers") or [{}])[0]
            if prov.get("folder") or prov.get("folderUid"):
                proj.dashboard_folder = (prov.get("folderUid"), prov.get("folder") or prov.get("folderUid"))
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

    # 0) variáveis de ambiente
    if proj.missing_env:
        plan.append(Action("env", ", ".join(sorted(proj.missing_env)), "ERROR",
                           "variáveis de ambiente referenciadas nos contact points não estão definidas"))

    # 1) data sources
    for uid in datasource_uids(proj):
        st, _ = gf.get(f"/api/datasources/uid/{urllib.parse.quote(uid)}")
        if st == 200:
            plan.append(Action("datasource", uid, "CHECK", "existe"))
        elif st == 404:
            plan.append(Action("datasource", uid, "ERROR", "UID não existe neste Grafana — corrija o datasourceUid"))
        else:
            plan.append(Action("datasource", uid, "ERROR", f"HTTP {st} ao consultar (permissão do token?)"))

    # 2) pastas
    st, folders = gf.get("/api/folders?limit=1000")
    folders = expect(st, folders, (200,), "listar pastas") or []
    by_title = {f["title"]: f["uid"] for f in folders}
    by_uid = {f["uid"]: f["title"] for f in folders}
    folder_uid_for: Dict[str, str] = {}
    wanted: List[Tuple[Optional[str], str]] = []
    if proj.dashboard_folder:
        wanted.append(proj.dashboard_folder)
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
            expect(*gf.request("POST", "/api/folders", {"uid": u, "title": t}), (200,), f"criar pasta {t}")
        plan.append(Action("folder", f"{title} ({new_uid})", "CREATE", run=mk))

    # 3) dashboards
    dash_folder_uid = folder_uid_for.get(proj.dashboard_folder[1]) if proj.dashboard_folder else None
    for path, dash in proj.dashboards:
        uid = dash.get("uid")
        if not uid:
            plan.append(Action("dashboard", os.path.basename(path), "ERROR", "sem 'uid' — defina um UID estável"))
            continue
        local = {k: v for k, v in dash.items() if k not in ("id", "version")}
        h = canonical_hash(local)
        st, remote = gf.get(f"/api/dashboards/uid/{urllib.parse.quote(uid)}")
        title = dash.get("title", uid)

        def push(overwrite: bool, version: Optional[int], d: Dict[str, Any] = local, hh: str = h) -> None:
            body: Dict[str, Any] = {"dashboard": dict(d, id=None), "message": f"{MARKER}{hh}", "overwrite": overwrite}
            if version is not None:
                body["dashboard"]["version"] = version
            if dash_folder_uid:
                body["folderUid"] = dash_folder_uid
            expect(*gf.request("POST", "/api/dashboards/db", body), (200,), f"salvar dashboard {d.get('uid')}")

        if st == 404:
            plan.append(Action("dashboard", uid, "CREATE", title, run=lambda p=push: p(False, None)))
            continue
        remote = expect(st, remote, (200,), f"ler dashboard {uid}")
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
                    changes.append(f"/panels: {n_remote} → {n_local} painéis")
                plan.append(Action("dashboard", uid, "UPDATE", title, changes or ["conteúdo alterado"],
                                   run=lambda p=push, v=rversion: p(False, v)))
        else:
            who = (remote.get("meta") or {}).get("updatedBy", "?")
            plan.append(Action("dashboard", uid, "CONFLICT",
                               f"última versão salva fora do grafana_apply (por {who}); exporte as mudanças para o "
                               "JSON versionado ou use --force para sobrescrever",
                               force_run=lambda p=push: p(True, None)))

    # 4) templates de mensagem
    for t in proj.templates:
        name = t.get("name")
        body = {"template": t.get("template", "")}
        st, remote = gf.get(f"/api/v1/provisioning/templates/{urllib.parse.quote(name)}")

        def put_t(n: str = name, b: Dict[str, Any] = body) -> None:
            expect(*gf.request("PUT", f"/api/v1/provisioning/templates/{urllib.parse.quote(n)}", b),
                   (200, 202), f"salvar template {n}")
        if st == 404:
            plan.append(Action("template", name, "CREATE", run=put_t))
        elif st == 200 and (remote or {}).get("template", "").strip() == body["template"].strip():
            plan.append(Action("template", name, "UNCHANGED"))
        else:
            plan.append(Action("template", name, "UPDATE", run=put_t))

    # 5) contact points
    if proj.contact_points:
        st, remote_cps = gf.get("/api/v1/provisioning/contact-points")
        remote_cps = expect(st, remote_cps, (200,), "listar contact points") or []
        by_cp_uid = {c.get("uid"): c for c in remote_cps}
        for cp in proj.contact_points:
            ident = f"{cp['name']} / {cp['type']} ({cp['uid']})"
            if not cp.get("uid"):
                plan.append(Action("contact-point", ident, "ERROR", "receiver sem 'uid' — defina um UID estável"))
                continue
            payload = {k: cp[k] for k in ("uid", "name", "type", "settings", "disableResolveMessage")}

            def save_cp(p: Dict[str, Any] = payload, exists: bool = cp["uid"] in by_cp_uid) -> None:
                if exists:
                    expect(*gf.request("PUT", f"/api/v1/provisioning/contact-points/{p['uid']}", p),
                           (200, 202), f"atualizar contact point {p['uid']}")
                else:
                    expect(*gf.request("POST", "/api/v1/provisioning/contact-points", p),
                           (200, 201, 202), f"criar contact point {p['uid']}")
            remote = by_cp_uid.get(cp["uid"])
            if remote is None:
                plan.append(Action("contact-point", ident, "CREATE", f"settings: {mask_settings(cp['settings'])}",
                                   run=save_cp))
                continue
            # segredos voltam redigidos da API: compara só os campos não secretos
            public_local = {k: v for k, v in cp["settings"].items() if not SECRET_KEYS.search(k)}
            changes = subset_diff({"name": cp["name"], "type": cp["type"], "settings": public_local},
                                  {"name": remote.get("name"), "type": remote.get("type"),
                                   "settings": remote.get("settings") or {}})
            if changes:
                plan.append(Action("contact-point", ident, "UPDATE", "", changes, run=save_cp))
            else:
                plan.append(Action("contact-point", ident, "UNCHANGED",
                                   "campos secretos não são comparáveis (use --rotate-secrets para reenviar)",
                                   force_run=save_cp))

    # 6) grupos de regras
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
            plan.append(Action("rule-group", ident, "ERROR", f"regras sem 'uid' estável: {missing_uid}"))
            continue
        body = {"title": name, "folderUid": fuid, "interval": interval, "rules": rules}
        path = f"/api/v1/provisioning/folder/{urllib.parse.quote(fuid)}/rule-groups/{urllib.parse.quote(name)}"

        def put_group(p: str = path, b: Dict[str, Any] = body) -> None:
            st2, payload = gf.request("PUT", p, b)
            if st2 == 404:  # versões que não criam grupo pelo PUT: cria regra a regra, depois ajusta o grupo
                for rule in b["rules"]:
                    expect(*gf.request("POST", "/api/v1/provisioning/alert-rules", rule), (200, 201),
                           f"criar regra {rule['uid']}")
                st2, payload = gf.request("PUT", p, b)
            expect(st2, payload, (200, 202), f"salvar grupo {b['title']}")

        st, remote = gf.get(path) if fuid in by_uid else (404, None)
        if st == 404:
            plan.append(Action("rule-group", ident, "CREATE", f"{len(rules)} regra(s), intervalo {interval}s",
                               run=put_group))
            continue
        remote = expect(st, remote, (200,), f"ler grupo {ident}") or {}
        changes: List[str] = []
        if duration_seconds(remote.get("interval")) != interval:
            changes.append(f"/interval: {remote.get('interval')} → {interval}")
        remote_rules = {r.get("uid"): r for r in remote.get("rules") or []}
        for rule in rules:
            rr = remote_rules.get(rule["uid"])
            if rr is None:
                changes.append(f"+ regra {rule['uid']}")
                continue
            local_cmp = {k: v for k, v in rule.items() if k not in ("folderUID", "ruleGroup", "orgID", "for")}
            changes += [f"{rule['uid']}{c}" for c in subset_diff(local_cmp, rr)]
            if duration_seconds(rule.get("for")) != duration_seconds(rr.get("for")):
                changes.append(f"{rule['uid']}/for: {rr.get('for')} → {rule.get('for')}")
        for uid in set(remote_rules) - {r["uid"] for r in rules}:
            changes.append(f"- regra {uid} (será removida do grupo)")
        if changes:
            plan.append(Action("rule-group", ident, "UPDATE", "", changes, run=put_group))
        else:
            plan.append(Action("rule-group", ident, "UNCHANGED", f"{len(rules)} regra(s)"))

    # 7) notification policies
    if proj.policies is not None:
        if not include_policies:
            plan.append(Action("policies", "árvore da organização", "SKIP",
                               "não aplicado: substitui a árvore INTEIRA; use --include-policies se este arquivo "
                               "for o dono da árvore"))
        else:
            st, remote = gf.get("/api/v1/provisioning/policies")
            remote = expect(st, remote, (200,), "ler policies") or {}
            changes = subset_diff(proj.policies, remote)

            def put_p(b: Dict[str, Any] = proj.policies) -> None:
                expect(*gf.request("PUT", "/api/v1/provisioning/policies", b), (200, 202), "salvar policies")
            if changes:
                plan.append(Action("policies", "árvore da organização", "UPDATE",
                                   "SUBSTITUI a árvore inteira", changes, run=put_p))
            else:
                plan.append(Action("policies", "árvore da organização", "UNCHANGED"))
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
    ap = argparse.ArgumentParser(description="Aplica dashboards e alertas de observability/ no Grafana (dry-run por padrão).")
    ap.add_argument("--url", default=os.environ.get("GRAFANA_URL"), help="URL do Grafana (ou GRAFANA_URL)")
    ap.add_argument("--path", default="observability", help="pasta observability/ do projeto")
    ap.add_argument("--org-id", type=int, default=1)
    ap.add_argument("--only", choices=["dashboards", "alerts"], help="aplica só uma parte")
    ap.add_argument("--apply", action="store_true", help="executa o plano (sem isto: dry-run)")
    ap.add_argument("--force", action="store_true", help="sobrescreve dashboards editados pela UI (CONFLICT)")
    ap.add_argument("--include-policies", action="store_true",
                    help="aplica notification policies (SUBSTITUI a árvore inteira da organização)")
    ap.add_argument("--rotate-secrets", action="store_true", help="reenvia contact points mesmo sem mudança visível")
    args = ap.parse_args(argv)

    token = os.environ.get("GRAFANA_TOKEN")
    if not args.url or not token:
        print("Defina --url (ou GRAFANA_URL) e a variável de ambiente GRAFANA_TOKEN (service account, permissão mínima).",
              file=sys.stderr)
        return 2
    if not os.path.isdir(args.path):
        print(f"Pasta não encontrada: {args.path}", file=sys.stderr)
        return 2

    try:
        proj = load_project(args.path, args.only)
        if not (proj.dashboards or proj.groups or proj.contact_points or proj.templates or proj.policies):
            print(f"Nada para aplicar em {args.path} (dashboards/grafana/*.json, alerts/grafana/*.yaml).")
            return 0
        gf = Grafana(args.url, token, args.org_id)
        plan = build_plan(gf, proj, args.include_policies)
    except (ApplyError, obs_yaml.YamlError, json.JSONDecodeError) as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1

    mode = "APLICAR" if args.apply else "DRY-RUN (nada será alterado)"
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
            print("\nHá itens ERROR/CONFLICT: resolva antes de aplicar.")
        print("\nDry-run concluído. Para aplicar: repita com --apply (staging antes de produção).")
        return 1 if any(a.op == "ERROR" for a in plan) else 0
    if blocking:
        print("\nNada aplicado: há itens ERROR ou CONFLICT (CONFLICT exige --force).", file=sys.stderr)
        return 1

    print("\nAplicando…")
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
            print(f"  FALHOU {a.kind} {a.ident}: {e}", file=sys.stderr)
            print("Interrompido; itens anteriores já foram aplicados. Rode o dry-run de novo para ver o estado.",
                  file=sys.stderr)
            return 1
    print("Concluído.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
