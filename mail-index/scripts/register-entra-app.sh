#!/usr/bin/env bash
# Registers the Mail Intelligence app in your Microsoft 365 tenant: a public
# client (device-code sign-in, no client secret) whose ONLY permissions are the
# delegated, read-only Microsoft Graph scopes below. Safe to re-run.
#
# Needs the Azure CLI (brew install azure-cli) and an account that can register
# apps. Granting consent for everyone needs an administrator role; if yours
# lacks it, the script still saves the IDs and tells you what to ask for.
#
# Usage: scripts/register-entra-app.sh ["Display name"]
set -euo pipefail

NAME="${1:-Mail Intelligence}"
SCOPES="Mail.Read Calendars.Read User.Read offline_access"
GRAPH_APP_ID="00000003-0000-0000-c000-000000000000"   # Microsoft Graph (well-known)
CONFIG="${MAILINDEX_HOME:-$HOME/Library/Application Support/StarkhornMailIndex}/config.toml"

command -v az >/dev/null || { echo "Install the Azure CLI first: brew install azure-cli" >&2; exit 1; }
az account show >/dev/null 2>&1 || az login --use-device-code --allow-no-subscriptions >/dev/null
TENANT_ID="$(az account show --query tenantId -o tsv)"
echo "Tenant: $TENANT_ID"

# Exact-name match only. Several matches means we cannot tell which to use: stop.
MATCHES="$(az ad app list --filter "displayName eq '${NAME//\'/\'\'}'" --query "[].appId" -o tsv)"
COUNT="$(printf '%s' "$MATCHES" | grep -c . || true)"
if [[ "$COUNT" -gt 1 ]]; then
  echo "More than one app is named '$NAME'. Re-run with a unique name as the first argument." >&2
  exit 1
elif [[ "$COUNT" -eq 1 ]]; then
  APP_ID="$MATCHES"
  echo "Reusing app registration '$NAME' ($APP_ID)"
else
  APP_ID="$(az ad app create --display-name "$NAME" --sign-in-audience AzureADMyOrg \
            --is-fallback-public-client true --query appId -o tsv)"
  echo "Created app registration '$NAME' ($APP_ID)"
fi

# Declare the complete permission set. This replaces whatever the app had, so a
# reused app can never carry extra (for example application-level) permissions.
MANIFEST="$(mktemp)"
trap 'rm -f "$MANIFEST"' EXIT
{
  printf '[{"resourceAppId": "%s", "resourceAccess": [' "$GRAPH_APP_ID"
  sep=""
  for scope in $SCOPES; do
    sid="$(az ad sp show --id "$GRAPH_APP_ID" --query "oauth2PermissionScopes[?value=='$scope'].id | [0]" -o tsv)"
    [[ -n "$sid" ]] || { echo "Could not find Graph permission $scope" >&2; exit 1; }
    printf '%s{"id": "%s", "type": "Scope"}' "$sep" "$sid"
    sep=", "
  done
  printf ']}]'
} > "$MANIFEST"
az ad app update --id "$APP_ID" --is-fallback-public-client true --required-resource-accesses "@$MANIFEST"
echo "Permissions set to exactly: $SCOPES (delegated)"

# Save the IDs before consent, so a consent problem never loses them.
if [[ -f "$CONFIG" ]]; then
  sed -i.bak -e "s/^tenant_id = .*/tenant_id = \"$TENANT_ID\"/" -e "s/^client_id = .*/client_id = \"$APP_ID\"/" "$CONFIG"
  echo "IDs written to $CONFIG (previous version saved as config.toml.bak)"
else
  echo "No config yet. Put these in the [graph] section of config.toml:"
fi
echo "  tenant_id = \"$TENANT_ID\""
echo "  client_id = \"$APP_ID\""

az ad sp show --id "$APP_ID" >/dev/null 2>&1 || az ad sp create --id "$APP_ID" >/dev/null

# Delegated consent for these scopes only (Graph oauth2PermissionGrant). New
# service principals can take a moment to replicate, so retry briefly.
for attempt in 1 2 3 4 5; do
  if az ad app permission grant --id "$APP_ID" --api "$GRAPH_APP_ID" --scope "$SCOPES" >/dev/null 2>&1; then
    echo "Consent granted for: $SCOPES"
    exit 0
  fi
  sleep $((attempt * 5))
done
echo "Could not grant consent. Ask an administrator to open the app '$NAME' in Entra," >&2
echo "API permissions > Grant admin consent. Alternatively, 'mailindex login' will ask you to consent" >&2
echo "for yourself if your organisation allows user consent." >&2
exit 2
