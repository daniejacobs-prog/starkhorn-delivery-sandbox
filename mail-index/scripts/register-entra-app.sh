#!/usr/bin/env bash
# Registers the Mail Intelligence app in your Microsoft 365 tenant with delegated,
# read-only Microsoft Graph permissions (Mail.Read, Calendars.Read, User.Read,
# offline_access), as a public client (device-code sign-in, no client secret).
#
# Needs the Azure CLI (brew install azure-cli) and an account that can register
# apps and grant admin consent. Safe to re-run: an existing app with the same
# name is reused.
#
# Usage: scripts/register-entra-app.sh ["Display name"]
set -euo pipefail

NAME="${1:-Mail Intelligence}"
GRAPH_APP_ID="00000003-0000-0000-c000-000000000000"   # Microsoft Graph (well-known)
CONFIG="${MAILINDEX_HOME:-$HOME/Library/Application Support/StarkhornMailIndex}/config.toml"

command -v az >/dev/null || { echo "Install the Azure CLI first: brew install azure-cli" >&2; exit 1; }
az account show >/dev/null 2>&1 || az login --use-device-code --allow-no-subscriptions >/dev/null
TENANT_ID="$(az account show --query tenantId -o tsv)"
echo "Tenant: $TENANT_ID"

APP_ID="$(az ad app list --display-name "$NAME" --query "[0].appId" -o tsv)"
if [[ -n "$APP_ID" ]]; then
  echo "Reusing existing app registration '$NAME' ($APP_ID)"
else
  APP_ID="$(az ad app create --display-name "$NAME" --sign-in-audience AzureADMyOrg \
            --is-fallback-public-client true --query appId -o tsv)"
  echo "Created app registration '$NAME' ($APP_ID)"
fi
az ad app update --id "$APP_ID" --is-fallback-public-client true

# Look the permission ids up from the tenant rather than hard-coding them.
scope_id() {
  az ad sp show --id "$GRAPH_APP_ID" --query "oauth2PermissionScopes[?value=='$1'].id | [0]" -o tsv
}
HAVE="$(az ad app show --id "$APP_ID" --query "requiredResourceAccess[].resourceAccess[].id" -o tsv)"
for scope in Mail.Read Calendars.Read User.Read offline_access; do
  sid="$(scope_id "$scope")"
  [[ -n "$sid" ]] || { echo "Could not find Graph permission $scope" >&2; exit 1; }
  if grep -qx "$sid" <<<"$HAVE"; then
    echo "Permission $scope already present"
  else
    az ad app permission add --id "$APP_ID" --api "$GRAPH_APP_ID" --api-permissions "$sid=Scope" >/dev/null
    echo "Added delegated permission $scope"
  fi
done

az ad sp show --id "$APP_ID" >/dev/null 2>&1 || az ad sp create --id "$APP_ID" >/dev/null
echo "Granting admin consent (you need the right role; otherwise ask an administrator)..."
az ad app permission admin-consent --id "$APP_ID"

echo
echo "tenant_id = \"$TENANT_ID\""
echo "client_id = \"$APP_ID\""
if [[ -f "$CONFIG" ]]; then
  cp "$CONFIG" "$CONFIG.bak.$(date +%Y%m%d%H%M%S)"
  sed -i '' -e "s/^tenant_id = .*/tenant_id = \"$TENANT_ID\"/" -e "s/^client_id = .*/client_id = \"$APP_ID\"/" "$CONFIG"
  echo "Written to $CONFIG (previous version backed up alongside)."
else
  echo "Put these two lines in the [graph] section of config.toml."
fi
