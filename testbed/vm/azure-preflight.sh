#!/usr/bin/env bash
# testbed/vm/azure-preflight.sh [--scenario DIR]: READ-ONLY checks before a Tier 2 run on Azure.
# Creates nothing and changes nothing. Prints:
#   1. whether the Azure CLI is signed in (yes or no; no account details)
#   2. whether T2_ALLOW_CIDR is set and valid (the address itself is not printed)
#   3. the newest Ubuntu 22.04 LTS gen2 image version, to pin as T2_AZURE_IMAGE_VERSION
#   4. whether T2_AZURE_SIZE is offered in T2_AZURE_LOCATION for this subscription
#   5. regional and B-family vCPU usage against the quota, and what the run needs
#   6. existing kubepulse-t2-* resource groups (there should be none)
#   7. the pay-as-you-go price of T2_AZURE_SIZE from the public Azure Retail Prices API
#      (prices.azure.com, no sign-in; T2_PREFLIGHT_PRICES=0 skips it), and an estimate for a run
# Exit 1 when a check fails that would stop create.sh.
set -uo pipefail

# shellcheck source=testbed/vm/lib-vm.sh
. "$(cd "$(dirname "$0")" && pwd)/lib-vm.sh"
KP_LOG_TAG='azure-preflight'
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)
      [ $# -ge 2 ] || die "--scenario needs a directory"
      t2_use_scenario "$2"
      shift
      ;;
    *) die "usage: azure-preflight.sh [--scenario DIR]" ;;
  esac
  shift
done
T2_PROVIDER=azure
export T2_PROVIDER
load_vm_env
require_cmd az "Azure CLI: https://learn.microsoft.com/cli/azure/install-azure-cli"
problems=0
say() { printf '%s\n' "$*"; }

say "Tier 2 on Azure, read-only preflight for $T2_PREFIX ($((1 + T2_WORKERS)) x $T2_AZURE_SIZE in $T2_AZURE_LOCATION)"

if azure_signed_in; then
  say "  signed in:        yes (account details not shown)"
else
  say "  signed in:        NO. Sign in yourself: az login (with MFA)"
  problems=$((problems + 1))
fi

if [ -z "${T2_ALLOW_CIDR:-}" ]; then
  say "  T2_ALLOW_CIDR:    NOT SET. Set it to your public IPv4 address as a /32"
  problems=$((problems + 1))
elif (azure_validate_cidr "$T2_ALLOW_CIDR") >/dev/null 2>&1; then
  say "  T2_ALLOW_CIDR:    set and valid (a /${T2_ALLOW_CIDR##*/}; the address is not printed)"
else
  say "  T2_ALLOW_CIDR:    INVALID: $( (azure_validate_cidr "$T2_ALLOW_CIDR") 2>&1 | tail -n 1 | sed 's/^.*ERROR: //')"
  problems=$((problems + 1))
fi

if azure_signed_in; then
  versions="$(azure_query vm image list --location "$T2_AZURE_LOCATION" --publisher "${T2_AZURE_IMAGE%%:*}" \
    --offer "$(printf '%s' "$T2_AZURE_IMAGE" | cut -d: -f2)" --sku "${T2_AZURE_IMAGE##*:}" --all --query '[].version')"
  newest="$(printf '%s\n' "$versions" | kp_py -c '
import sys
vs = [v.strip() for v in sys.stdin.read().split() if v.strip()]
key = lambda v: tuple(int(p) if p.isdigit() else 0 for p in v.split("."))
print(max(vs, key=key) if vs else "")
' | tr -d '\r')"
  if [ -n "$newest" ]; then
    say "  newest image:     $T2_AZURE_IMAGE:$newest"
    say "                    pin it: export T2_AZURE_IMAGE_VERSION=$newest   (current: ${T2_AZURE_IMAGE_VERSION:-unset})"
  else
    say "  newest image:     not found for $T2_AZURE_IMAGE in $T2_AZURE_LOCATION"
    problems=$((problems + 1))
  fi

  # One server-side-filtered resource-SKU query with an exact name match (azure_sku_status).
  # `az vm list-skus` downloads the whole catalogue (minutes on a slow link) and `--size` matches
  # by prefix, and an empty answer from a failed query read as "not offered" (2026-12-24).
  if sku="$(azure_sku_status "$T2_AZURE_LOCATION" "$T2_AZURE_SIZE")"; then
    case "$sku" in
      offered) say "  $T2_AZURE_SIZE:    offered in $T2_AZURE_LOCATION" ;;
      not-offered)
        say "  $T2_AZURE_SIZE:    NOT OFFERED in $T2_AZURE_LOCATION"
        problems=$((problems + 1))
        ;;
      *)
        say "  $T2_AZURE_SIZE:    RESTRICTED for this subscription in $T2_AZURE_LOCATION (${sku#restricted })"
        problems=$((problems + 1))
        ;;
    esac
  else
    say "  $T2_AZURE_SIZE:    COULD NOT CHECK (the resource-SKU query failed; retry)"
    problems=$((problems + 1))
  fi

  need=$((2 * (1 + T2_WORKERS)))
  # The size's own quota family (for example standardDalv6Family), not a fixed B-series family.
  family="$(azure_sku_family "$T2_AZURE_LOCATION" "$T2_AZURE_SIZE" || true)"
  say "  vCPU quota (need $need; name, used, limit; size family ${family:-unknown}):"
  azure_query vm list-usage --location "$T2_AZURE_LOCATION" \
    --query "[?name.value=='cores' || name.value=='${family:-standardBSFamily}'].[name.localizedValue, currentValue, limit]" |
    awk -F'\t' -v need="$need" '{ free = $3 - $2; flag = (free < need) ? "  NOT ENOUGH" : ""; printf "                    %s: %s used of %s%s\n", $1, $2, $3, flag }'

  groups="$(azure_query group list --query "[?starts_with(name, 'kubepulse-t2-')].name")"
  if [ -n "$groups" ]; then
    say "  existing groups:  $(printf '%s' "$groups" | tr '\n' ' ')(delete them first: az group delete --name <name> --yes)"
    problems=$((problems + 1))
  else
    say "  existing groups:  none named kubepulse-t2-*"
  fi
fi

# Public price list (no sign-in); retailPrice is pay-as-you-go USD per hour. T2_PREFLIGHT_PRICES=0 skips it.
price=""
[ "${T2_PREFLIGHT_PRICES:-1}" = 0 ] || price="$(kp_curl -G "https://prices.azure.com/api/retail/prices" \
  --data-urlencode "\$filter=serviceName eq 'Virtual Machines' and armRegionName eq '$T2_AZURE_LOCATION' and armSkuName eq '$T2_AZURE_SIZE' and priceType eq 'Consumption'" 2>/dev/null |
  kp_py -c '
import json, sys
try:
    items = json.load(sys.stdin).get("Items", [])
except ValueError:
    items = []
linux = [i for i in items if "Windows" not in i.get("productName", "") and "Spot" not in i.get("meterName", "")
         and "Low Priority" not in i.get("meterName", "") and i.get("unitOfMeasure") == "1 Hour"]
print(min(i["retailPrice"] for i in linux) if linux else "")
' 2>/dev/null | tr -d '\r')"
nodes=$((1 + T2_WORKERS))
if [ -n "$price" ]; then
  say "  price:            $T2_AZURE_SIZE Linux $price USD/hour (prices.azure.com), plus about 0.005 USD/hour per"
  say "                    Standard public IP and about 2.40 USD/month per 30 GiB Standard SSD disk"
  say "  estimate:         $nodes VMs x 2 h = $((2 * nodes)) VM-hours, about $(awk -v p="$price" -v n="$nodes" 'BEGIN { printf "%.2f", n * 2 * (p + 0.005 + 2.4 / 730) }') USD per run (budget $T2_BUDGET_USD USD)"
else
  say "  price:            not available (prices.azure.com unreachable); check the Azure pricing calculator"
fi

if [ "$problems" -gt 0 ]; then
  say "preflight: $problems problem(s); create.sh would stop."
  exit 1
fi
say "preflight: ok. Nothing was created."
