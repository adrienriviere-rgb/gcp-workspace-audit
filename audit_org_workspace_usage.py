#!/usr/bin/env python3
import argparse
import concurrent.futures
import csv
import datetime
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict


WORKSPACE_SERVICES = [
    "gmailmcp.googleapis.com", "drivemcp.googleapis.com", "docsmcp.googleapis.com",
    "sheetsmcp.googleapis.com", "slidesmcp.googleapis.com", "calendarmcp.googleapis.com",
    "chatmcp.googleapis.com", "tasksmcp.googleapis.com", "people.googleapis.com",
    "gmail.googleapis.com", "drive.googleapis.com", "docs.googleapis.com",
    "sheets.googleapis.com", "slides.googleapis.com", "calendar-json.googleapis.com",
    "chat.googleapis.com", "tasks.googleapis.com",
]
CONTACT_LABEL_KEYS = ("owner", "contact", "team", "squad", "maintainer", "email", "department", "bu")
MCP_STANDARD_DAILY_QUOTA = 5000


def run_gcloud(args):
    p = subprocess.run(["gcloud", *args, "--quiet"], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or f"gcloud failed: {' '.join(args)}")
    return p.stdout.strip()


def detect_org_id():
    """Detecte automatiquement l'ID d'organisation GCP (ou propose un menu si plusieurs)."""
    try:
        raw = run_gcloud(["organizations", "list", "--format=json"])
        orgs = []
        for o in json.loads(raw or "[]"):
            oid = (o.get("name") or "").split("/")[-1] or o.get("id") or ""
            if oid:
                orgs.append((oid, o.get("displayName") or oid))
    except RuntimeError as e:
        print(f"[Info] Impossible de lister les organisations ({e.args[0].splitlines()[0]}). Scan des projets accessibles.", file=sys.stderr)
        return None

    if not orgs:
        print("[Info] Aucune organisation detectee. Scan des projets accessibles au compte.", file=sys.stderr)
        return None

    if len(orgs) == 1:
        oid, name = orgs[0]
        print(f"[Info] Organisation detectee automatiquement : {name} ({oid})", file=sys.stderr)
        return oid

    if not sys.stdin.isatty():
        print("[Info] Plusieurs organisations detectees (mode non-interactif). Scan des projets accessibles (utilisez --org-id pour cibler une org).", file=sys.stderr)
        return None

    print("\nPlusieurs organisations GCP detectees :", file=sys.stderr)
    for idx, (oid, name) in enumerate(orgs, start=1):
        print(f"  [{idx}] {name} ({oid})", file=sys.stderr)
    print("  [0] Tous les projets accessibles a mon compte (sans filtre d'organisation)", file=sys.stderr)

    while True:
        try:
            choice = input("Choisissez le numero a auditer [1] : ").strip()
        except EOFError:
            return None
        if choice == "":
            return orgs[0][0]
        if choice == "0":
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(orgs):
            return orgs[int(choice) - 1][0]
        print(f"Choix invalide. Entrez un nombre entre 0 et {len(orgs)}.", file=sys.stderr)


def http_json(url, token, method="GET", body=None, quota_project=None, timeout=25):
    headers = {"Authorization": f"Bearer {token}"}
    if quota_project:
        headers["X-Goog-User-Project"] = quota_project
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def list_projects(org_id=None):
    if org_id:
        try:
            raw = run_gcloud([
                "asset", "search-all-resources", f"--scope=organizations/{org_id}",
                "--asset-types=cloudresourcemanager.googleapis.com/Project",
                "--query=state:ACTIVE",
                "--read-mask=name,displayName,labels,additionalAttributes", "--format=json",
            ])
            seen = {}
            for a in json.loads(raw or "[]"):
                attrs = a.get("additionalAttributes") or {}
                pid = attrs.get("projectId") or a.get("displayName")
                if pid:
                    seen[pid] = (pid, a.get("displayName") or pid, a.get("labels") or {})
            if seen:
                return sorted(seen.values(), key=lambda x: x[0])
        except RuntimeError as e:
            print(f"[Info] Repli sur gcloud projects list ({e.args[0].splitlines()[0]})", file=sys.stderr)
    raw = run_gcloud(["projects", "list", "--filter=lifecycleState:ACTIVE", "--format=json(projectId,name,labels)"])
    return sorted({
        (p["projectId"], p.get("name", p["projectId"]), json.dumps(p.get("labels") or {}))
        for p in json.loads(raw or "[]")
    })


def fetch_contacts(pid, labels, token, quota_project=None):
    owners_h, owners_sa, editors_h, iam_note = [], [], [], ""
    try:
        pol = http_json(f"https://cloudresourcemanager.googleapis.com/v1/projects/{pid}:getIamPolicy", token, "POST", {}, quota_project)
        for b in pol.get("bindings", []):
            role, mems = b.get("role", ""), b.get("members", [])
            if role == "roles/owner":
                for m in mems:
                    if m.startswith(("user:", "group:")):
                        owners_h.append(m.split(":", 1)[1])
                    elif m.startswith("serviceAccount:"):
                        owners_sa.append(m.split(":", 1)[1])
            elif role == "roles/editor":
                for m in mems:
                    if m.startswith(("user:", "group:")):
                        editors_h.append(m.split(":", 1)[1])
    except urllib.error.HTTPError as e:
        iam_note = f"(IAM HTTP {e.code})"
    except Exception:
        iam_note = "(IAM indisponible)"

    if owners_h:
        owners_str = ", ".join(sorted(set(owners_h))[:5])
    elif editors_h:
        owners_str = "Editors: " + ", ".join(sorted(set(editors_h))[:4])
    elif owners_sa:
        owners_str = "SA: " + ", ".join(sorted(set(owners_sa))[:2])
    else:
        owners_str = iam_note or "(herite Org/Folder)"

    essential = []
    try:
        ec = http_json(f"https://essentialcontacts.googleapis.com/v1/projects/{pid}/contacts", token, "GET", None, quota_project)
        essential = [c["email"] for c in ec.get("contacts", []) if c.get("email")]
    except Exception:
        pass

    lbl = json.loads(labels) if isinstance(labels, str) else (labels or {})
    lbl_hits = [f"{k}={v}" for k, v in sorted(lbl.items()) if any(x in k.lower() for x in CONTACT_LABEL_KEYS)]
    extra = []
    if essential:
        extra.append("Contacts: " + ", ".join(sorted(set(essential))[:3]))
    if lbl_hits:
        extra.append("Labels: " + ", ".join(lbl_hits[:4]))
    return owners_str, " | ".join(extra)


def query_project(pid, pname, labels, token, start_iso, end_iso, quota_project=None):
    svc_expr = " OR ".join(f'resource.labels.service="{s}"' for s in WORKSPACE_SERVICES)
    params = [
        ("filter", f'metric.type="serviceruntime.googleapis.com/api/request_count" AND ({svc_expr})'),
        ("interval.startTime", start_iso), ("interval.endTime", end_iso),
        ("aggregation.alignmentPeriod", "86400s"), ("aggregation.perSeriesAligner", "ALIGN_SUM"),
        ("aggregation.crossSeriesReducer", "REDUCE_SUM"),
        ("aggregation.groupByFields", "resource.labels.service"),
        ("aggregation.groupByFields", "metric.labels.response_code"), ("pageSize", "1000"),
    ]
    total, per_day, per_day_429, per_svc = 0, defaultdict(int), defaultdict(int), defaultdict(int)
    per_day_mcp, page_token = defaultdict(lambda: defaultdict(int)), None
    while True:
        q = list(params) + ([("pageToken", page_token)] if page_token else [])
        url = f"https://monitoring.googleapis.com/v3/projects/{pid}/timeSeries?" + urllib.parse.urlencode(q)
        try:
            data = http_json(url, token, "GET", None, quota_project, 30)
        except urllib.error.HTTPError as e:
            return {"project_id": pid, "project_name": pname, "error": f"HTTP {e.code}"}
        except Exception as e:
            return {"project_id": pid, "project_name": pname, "error": str(e)[:60]}
        for ts in data.get("timeSeries", []):
            svc = ts.get("resource", {}).get("labels", {}).get("service", "unknown")
            code = str(ts.get("metric", {}).get("labels", {}).get("response_code", ""))
            is_mcp = "mcp.googleapis.com" in svc
            for pt in ts.get("points", []):
                v = pt.get("value", {})
                val = int(v.get("int64Value", 0) or float(v.get("doubleValue", 0) or 0))
                day = pt.get("interval", {}).get("endTime", "")[:10]
                total += val
                per_day[day] += val
                per_svc[svc] += val
                if code == "429":
                    per_day_429[day] += val
                if is_mcp:
                    per_day_mcp[svc][day] += val
        page_token = data.get("nextPageToken")
        if not page_token:
            break

    max_day, max_429 = max(per_day.values(), default=0), max(per_day_429.values(), default=0)
    mcp_pct = max(((max(d.values(), default=0) / MCP_STANDARD_DAILY_QUOTA) * 100.0 for d in per_day_mcp.values()), default=0.0)
    impact = "ELEVE" if max_429 > 10 else ("MOYEN" if (max_429 > 0 or mcp_pct >= 90.0) else ("FAIBLE" if total > 0 else "INACTIF"))
    top = ", ".join(
        f"{s.replace('.googleapis.com', '')}:{v:,}".replace(",", " ")
        for s, v in sorted(per_svc.items(), key=lambda x: x[1], reverse=True)[:3]
    )
    owners_str, contacts_str = fetch_contacts(pid, labels, token, quota_project) if total > 0 else ("", "")
    return {
        "project_id": pid, "project_name": pname, "total_reqs": total, "max_daily_reqs": max_day,
        "max_daily_429": max_429, "max_mcp_pct": round(mcp_pct, 1), "impact": impact,
        "owners": owners_str, "contacts_labels": contacts_str, "endpoints_count": len(per_svc),
        "top_endpoints": top, "dashboard_url": f"https://console.cloud.google.com/workspace-api/dashboard?project={pid}", "error": "",
    }


def trigger_cloudshell_download(filepath):
    if os.environ.get("CLOUD_SHELL") and shutil.which("cloudshell"):
        print(f"\n[Info] Lancement du telechargement automatique de {filepath} depuis Cloud Shell...", file=sys.stderr)
        subprocess.run(["cloudshell", "download", filepath], check=False)


def main():
    ap = argparse.ArgumentParser(description="Audit en lecture seule des appels API Google Workspace et MCP sur vos projets GCP.")
    ap.add_argument("--org-id", help="ID d'organisation GCP (auto-detecte par defaut).")
    ap.add_argument("--no-org", action="store_true", help="Ne pas filtrer par organisation ; scanner tous les projets accessibles au compte.")
    ap.add_argument("--days", type=int, default=30, help="Nombre de jours a analyser (defaut : 30).")
    ap.add_argument("--quota-project", help="Projet GCP a utiliser comme projet de quota en cas d'erreur HTTP 403.")
    ap.add_argument("--output", help="Chemin du fichier CSV de sortie (defaut : workspace_org_usage_<days>d.csv).")
    ap.add_argument("--no-download", action="store_true", help="Desactive le telechargement automatique du CSV dans Cloud Shell.")
    args = ap.parse_args()

    output_path = args.output or f"workspace_org_usage_{args.days}d.csv"
    org_id = None if args.no_org else (args.org_id or detect_org_id())

    now = datetime.datetime.now(datetime.timezone.utc)
    start_iso = (now - datetime.timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    token = run_gcloud(["auth", "print-access-token"])
    projects = list_projects(org_id)
    print(f"Analyse de {len(projects)} projets sur {args.days} jours (+ proprietaires)...", file=sys.stderr)

    rows, errs = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        for res in ex.map(lambda p: query_project(p[0], p[1], p[2], token, start_iso, end_iso, args.quota_project), projects):
            (errs if res["error"] else rows).append(res)

    rows.sort(key=lambda r: (r["total_reqs"], r["max_daily_429"]), reverse=True)
    fields = [
        "project_id", "project_name", "total_reqs", "max_daily_reqs", "max_daily_429",
        "max_mcp_pct", "impact", "owners", "contacts_labels", "endpoints_count", "top_endpoints", "dashboard_url",
    ]
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in fields})

    active = [r for r in rows if r["total_reqs"] > 0]
    print(f"\n{'PROJECT_ID':<28} {'TOTAL':>10} {'PIC/J':>8} {'429/J':>6} {'MCP%':>6} {'IMPACT':<7} {'PROPRIETAIRES / CONTACTS':<34} TOP ENDPOINTS")
    print("-" * 135)
    for r in active:
        who = r["owners"] or r["contacts_labels"] or "-"
        who = (who[:30] + "...") if len(who) > 33 else who
        print(f"{r['project_id']:<28} {r['total_reqs']:>10,} {r['max_daily_reqs']:>8,} {r['max_daily_429']:>6,} {r['max_mcp_pct']:>5.1f}% {r['impact']:<7} {who:<34} {r['top_endpoints']}")
    print("-" * 135)
    print(f"Actifs : {len(active)} / {len(rows)} ({len(errs)} ignores) | CSV complet : {output_path}")

    if errs and not args.quota_project and any(e["error"] == "HTTP 403" for e in errs):
        print("[Astuce] Des projets ont retourne HTTP 403. Relancez avec : python3 audit_org_workspace_usage.py --quota-project VOTRE_PROJET_ID", file=sys.stderr)

    for r in active[:5]:
        who = r["owners"] + (f" | {r['contacts_labels']}" if r["contacts_labels"] else "")
        print(f" -> {r['project_id']} ({r['impact']}) [{who}] -> {r['dashboard_url']}")

    if not args.no_download:
        trigger_cloudshell_download(output_path)


if __name__ == "__main__":
    main()
