# Audit d'usage des API Google Workspace & MCP (GCP)

Script Python autonome (**bibliothèque standard uniquement**, aucune dépendance externe) permettant d'auditer en **lecture seule** les appels aux API Google Workspace et endpoints MCP sur les projets d'une organisation GCP.

## Exécution rapide dans Google Cloud Shell

1. Ouvrez [Google Cloud Shell](https://shell.cloud.google.com/?show=terminal) avec un compte ayant les droits de lecture sur votre organisation / vos projets.
2. Exécutez :

```bash
curl -fsSLO https://raw.githubusercontent.com/adrienriviere-rgb/gcp-workspace-audit/v1.0/audit_org_workspace_usage.py && python3 audit_org_workspace_usage.py
```

Le script :
- détecte automatiquement votre ID d'organisation (ou propose un menu si vous avez accès à plusieurs organisations) ;
- analyse les métriques Cloud Monitoring (`serviceruntime.googleapis.com/api/request_count`) des 30 derniers jours ;
- identifie les propriétaires / contacts essentiels / labels des projets actifs ;
- génère un fichier CSV local et déclenche automatiquement son téléchargement dans Cloud Shell.

## Options CLI

```bash
# Analyser les 7 derniers jours uniquement
python3 audit_org_workspace_usage.py --days 7

# Cibler une organisation spécifique (sans invite interactive)
python3 audit_org_workspace_usage.py --org-id 123456789012

# Scanner uniquement les projets accessibles au compte (sans filtre d'organisation)
python3 audit_org_workspace_usage.py --no-org

# Forcer un projet de quota en cas d'erreurs HTTP 403
python3 audit_org_workspace_usage.py --quota-project MON_PROJET_ID

# Personnaliser le fichier de sortie ou désactiver le téléchargement auto
python3 audit_org_workspace_usage.py --output audit_client.csv --no-download
```

## Sécurité & Confidentialité

- **100 % lecture seule** : le script n'effectue aucune création, modification ou suppression de ressources GCP.
- **Aucune exfiltration** : toutes les requêtes partent directement de votre session Cloud Shell vers les API officielles `*.googleapis.com` et le rapport CSV reste exclusivement dans votre environnement.
- **APIs interrogées** :
  - Cloud Asset / Resource Manager (liste des projets actifs & politique IAM)
  - Cloud Monitoring (compteurs de requêtes API & erreurs `429`)
  - Essential Contacts (contacts projet, si accessible)
