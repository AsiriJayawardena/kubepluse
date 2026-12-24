# shellcheck shell=bash
# testbed/vm/lib-azure.sh: the Azure provider for testbed/vm/ (T2_PROVIDER=azure). Sourced by
# lib-vm.sh (load_vm_env); implements the azure_* half of the helper contract listed there.
# UNTESTED against Azure (written 2026-12-24 offline, against fake az/ssh/scp in testbed/tests/run.sh).
#
# What it creates, all in ONE resource group kubepulse-t2-<T2_NAME> (tags purpose=kubepulse-tier2 and
# expires=<UTC>), so that `az group delete --name kubepulse-t2-<T2_NAME> --yes` removes everything:
#   - a monthly cost budget on the group (T2_BUDGET_USD; see azure_budget)
#   - a network security group allowing TCP 22 and 6443 ONLY from T2_ALLOW_CIDR (VNet traffic is
#     allowed by Azure's default rules); a VNet and one subnet associated with it
#   - one Standard_B2s VM per node (Ubuntu 22.04 LTS gen2, pinned URN), admin user azureuser, a
#     per-cluster SSH key, a Standard static public IP each (below), daily auto-shutdown
#
# Public IPs: every VM gets one. Workers need outbound internet (apt, dl.k8s.io, image pulls), and
# for the API released after 2026-03-31 "new virtual networks default to using private subnets.
# Virtual machines in those subnets need an explicit outbound method to reach public endpoints"
# (learn.microsoft.com/azure/virtual-network/ip-services/default-outbound-access, retrieved
# 2026-12-24). A public IP on the NIC is such a method ("Virtual machines with public IP addresses
# explicitly associated to them") and costs less than a NAT gateway; it also gives SSH without a jump
# host. Inbound stays limited to T2_ALLOW_CIDR by the NSG.
#
# Privacy: nothing here prints account details. azure_signed_in is a yes/no check whose output is
# discarded; every az call that succeeds runs with `-o none` or a --query for one non-identifying
# value (an IP address, true/false); error text is passed through kp_redact_ids (GUIDs, e-mail
# addresses and /subscriptions/<id> paths removed) before it is shown and is never stored.

# shellcheck disable=SC2034 # read by lib-vm.sh load_vm_env (source once)
KP_AZURE_LOADED=1

azure_load_env() {
  T2_AZURE_RG="$T2_PREFIX"
  azure_require_rg_name "$T2_AZURE_RG"
  T2_AZURE_VNET="$T2_PREFIX-vnet"
  T2_AZURE_SUBNET="$T2_PREFIX-subnet"
  T2_AZURE_NSG="$T2_PREFIX-nsg"
  T2_SSH_KEY="$T2_CACHE_POSIX/id_ed25519"
  T2_SSH_CONFIG="$T2_CACHE_POSIX/ssh_config"
  T2_HOSTS="$T2_CACHE/hosts.tsv"
  T2_AZURE_TAGS_PURPOSE="purpose=kubepulse-tier2"
}

# azure_require_rg_name NAME: refuse any resource group not named kubepulse-t2-<name>.
azure_require_rg_name() {
  case "${1:-}" in
    kubepulse-t2-?*) ;;
    *) die "refusing resource group '${1:-}': Tier 2 resource groups are named kubepulse-t2-*" ;;
  esac
  case "$1" in
    *[!a-z0-9-]*) die "refusing resource group '$1': lowercase letters, digits and '-' only" ;;
  esac
}

azure_require_tools() {
  require_cmd az "Azure CLI: https://learn.microsoft.com/cli/azure/install-azure-cli"
  require_cmd ssh
  require_cmd scp
  require_cmd ssh-keygen
}

# azure_run WHAT AZ-ARGS...: run az with `-o none`. On failure, show a redacted first line of the
# error (never stored) and return az's exit code.
azure_run() {
  local what="$1" err rc
  shift
  if err="$(az "$@" -o none 2>&1 >/dev/null)"; then
    return 0
  else
    rc=$?
  fi
  warn "az $what failed (exit $rc): $(printf '%s\n' "$err" | tr -d '\r' | grep -v '^[[:space:]]*$' | grep -iv '^warning' | head -n 2 | kp_redact_ids | cut -c1-300 | tr '\n' ' ')"
  return "$rc"
}

# azure_query AZ-ARGS...: run az with -o tsv (the caller passes --query for one value); prints the
# value without carriage returns. Errors are discarded.
azure_query() { az "$@" -o tsv 2>/dev/null | tr -d '\r'; }

# azure_signed_in: 0 when the Azure CLI has an account. Yes/no only: the output is discarded.
azure_signed_in() { az account show --query isDefault -o tsv >/dev/null 2>&1; }

azure_require_signed_in() {
  azure_signed_in || die "the Azure CLI is not signed in. Sign in yourself first ('az login', with MFA); scripts never sign in for you."
  log "Azure CLI: signed in (account details are not shown)"
}

# azure_validate_cidr CIDR: an IPv4 network in CIDR form with zero host bits and a prefix of /16 or
# longer. No external lookup is made.
azure_validate_cidr() {
  local out
  # Messages below never repeat the address: it identifies the user's network.
  [ -n "${1:-}" ] || die "T2_ALLOW_CIDR is required on Azure: your own public IPv4 address as a /32 (for example T2_ALLOW_CIDR=203.0.113.7/32). It is the only source allowed to reach SSH and the API server; the scripts never look it up."
  out="$(kp_py -c '
import ipaddress, sys
value = sys.argv[1]
if "/" not in value:
    print("needs a prefix length (a /32 for one address)"); sys.exit(1)
try:
    net = ipaddress.IPv4Network(value, strict=True)
except ValueError:
    print("not an IPv4 network in CIDR form with zero host bits (for one address use a.b.c.d/32)"); sys.exit(1)
if net.prefixlen < 16:
    print("prefix /%d is too broad; use your public IPv4 address as a /32" % net.prefixlen); sys.exit(1)
if not net.is_global:
    print("WARN it is not a public (global) range; SSH from this machine works only if that is the address Azure sees")
' "$1" 2>&1)" || die "T2_ALLOW_CIDR: $(printf '%s' "$out" | tr -d '\r')"
  out="$(printf '%s' "$out" | tr -d '\r')"
  case "$out" in WARN*) warn "T2_ALLOW_CIDR: ${out#WARN }" ;; esac
}

# azure_validate_urn URN: Canonical Ubuntu 22.04 with a pinned version (not empty, not latest).
azure_validate_urn() {
  local urn="${1:-}" pub offer sku ver rest
  pub="${urn%%:*}"
  rest="${urn#*:}"
  offer="${rest%%:*}"
  rest="${rest#*:}"
  sku="${rest%%:*}"
  ver="${rest#*:}"
  [ "$pub:$offer:$sku:$ver" = "$urn" ] && [ -n "$pub" ] && [ -n "$offer" ] && [ -n "$sku" ] ||
    die "T2_AZURE_IMAGE_URN '$urn' is not publisher:offer:sku:version"
  case "$ver" in
    '' | latest | *[!0-9.]*) die "the Azure image version is not pinned (T2_AZURE_IMAGE_VERSION='$ver'). Run 'bash testbed/vm/azure-preflight.sh' (read-only) to find the newest Ubuntu 22.04 gen2 version, then set T2_AZURE_IMAGE_VERSION." ;;
  esac
  case "$sku" in
    22_04*) ;;
    *) die "T2_AZURE_IMAGE_URN '$urn': node-prep.sh assumes Ubuntu 22.04 (SKU 22_04-*)" ;;
  esac
}

# azure_times: T2_EXPIRES (ISO, the resource group tag) and T2_AUTOSHUTDOWN_UTC (HHMM, unless set)
# from now + T2_TTL_HOURS.
azure_times() {
  local out
  case "$T2_TTL_HOURS" in '' | *[!0-9]*) die "T2_TTL_HOURS must be a whole number of hours" ;; esac
  [ "$T2_TTL_HOURS" -ge 1 ] && [ "$T2_TTL_HOURS" -le 24 ] || die "T2_TTL_HOURS must be 1 to 24"
  out="$(kp_py -c '
import datetime, sys
t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=int(sys.argv[1]))
print(t.strftime("%Y-%m-%dT%H:%MZ") + " " + t.strftime("%H%M"))
' "$T2_TTL_HOURS")" || die "cannot compute the expiry time"
  out="$(printf '%s' "$out" | tr -d '\r')"
  # A runner computes these once and exports them, so create.sh tags with the same values.
  if [ -z "${T2_EXPIRES:-}" ]; then T2_EXPIRES="${out%% *}"; fi
  if [ -z "${T2_AUTOSHUTDOWN_UTC:-}" ]; then T2_AUTOSHUTDOWN_UTC="${out#* }"; fi
  export T2_EXPIRES T2_AUTOSHUTDOWN_UTC
  case "$T2_AUTOSHUTDOWN_UTC" in
    [01][0-9][0-5][0-9] | 2[0-3][0-5][0-9]) ;;
    *) die "T2_AUTOSHUTDOWN_UTC must be HHMM (UTC), got '$T2_AUTOSHUTDOWN_UTC'" ;;
  esac
}

# azure_check_config: static checks before anything is created (and before the teardown file).
azure_check_config() {
  azure_require_rg_name "$T2_AZURE_RG"
  azure_validate_cidr "${T2_ALLOW_CIDR:-}"
  azure_validate_urn "$T2_AZURE_IMAGE_URN"
  case "$T2_BUDGET_USD" in '' | *[!0-9]*) die "T2_BUDGET_USD must be a whole number of US dollars" ;; esac
  [ -n "$T2_AZURE_LOCATION" ] && [ -n "$T2_AZURE_SIZE" ] || die "T2_AZURE_LOCATION and T2_AZURE_SIZE must be set"
  azure_times
  azure_require_signed_in
}

azure_teardown_cmd() { printf 'az group delete --name %s --yes\n' "$T2_AZURE_RG"; }

azure_group_exists() { # rg -> prints true|false
  local out
  out="$(az group exists --name "$1" 2>/dev/null | tr -d '\r[:space:]')" || return 1
  case "$out" in true | false) printf '%s\n' "$out" ;; *) return 1 ;; esac
}
azure_group_gone() { [ "$(azure_group_exists "$1")" = false ]; }
azure_cluster_exists() { [ "$(azure_group_exists "$T2_AZURE_RG")" = true ]; }

# azure_ssh_key: the per-cluster key in .cache/vm/<prefix>/ (mode 600, gitignored, never printed).
azure_ssh_key() {
  mkdir -p "$T2_CACHE"
  chmod 700 "$T2_CACHE" 2>/dev/null || true
  if [ ! -s "$T2_SSH_KEY" ]; then
    log "generating the cluster's SSH key in ${T2_CACHE#"$KP_ROOT"/}/ (never printed)"
    (umask 077 && ssh-keygen -q -t ed25519 -N '' -C "$T2_PREFIX" -f "$T2_SSH_KEY" </dev/null) ||
      die "ssh-keygen failed"
  fi
  chmod 600 "$T2_SSH_KEY" 2>/dev/null || true
  [ -s "$T2_SSH_KEY.pub" ] || die "no public key next to $T2_SSH_KEY"
}

# azure_budget: a monthly cost budget on the resource group. Some subscription types do not
# allow budgets; then the user sets one in the portal and reruns with T2_BUDGET_OK=1.
azure_budget() {
  local dates start end
  dates="$(kp_py -c '
import datetime
d = datetime.datetime.now(datetime.timezone.utc).date().replace(day=1)
print(d.isoformat() + " " + d.replace(year=d.year + 1).isoformat())
')" || die "cannot compute the budget period"
  dates="$(printf '%s' "$dates" | tr -d '\r')"
  start="${dates%% *}"
  end="${dates#* }"
  # The Budgets REST API directly: `az consumption budget create` (a preview command group) was
  # rejected on a Pay-As-You-Go subscription with "please use filter interface with
  # 2019-05-01-preview version" (2026-12-24). Alerts go to the subscription's Owner role, so no
  # e-mail address is needed or stored; if the API refuses role-only alerts, the budget is created
  # without them and the log says so. The subscription id stays inside the request URL.
  local sub url notif body
  sub="$(az account show --query id -o tsv 2>/dev/null | tr -d '\r')"
  url="https://management.azure.com/subscriptions/$sub/resourceGroups/$T2_AZURE_RG/providers/Microsoft.Consumption/budgets/$T2_AZURE_RG-budget?api-version=2023-05-01"
  notif='"notifications": {"actual80": {"enabled": true, "operator": "GreaterThan", "threshold": 80, "thresholdType": "Actual", "contactEmails": [], "contactRoles": ["Owner"]}, "forecast100": {"enabled": true, "operator": "GreaterThan", "threshold": 100, "thresholdType": "Forecasted", "contactEmails": [], "contactRoles": ["Owner"]}}'
  body() {
    printf '{"properties": {"category": "Cost", "amount": %s, "timeGrain": "Monthly", "timePeriod": {"startDate": "%sT00:00:00Z", "endDate": "%sT00:00:00Z"}%s}}' \
      "$T2_BUDGET_USD" "$start" "$end" "${1:+, $1}"
  }
  if [ -n "$sub" ] && azure_run "budget (REST, alerts to Owner)" rest --method put --url "$url" --body "$(body "$notif")"; then
    log "budget: $T2_BUDGET_USD USD per month on resource group $T2_AZURE_RG, with e-mail alerts to the subscription Owner at 80% actual and 100% forecast"
    return 0
  fi
  if [ -n "$sub" ] && azure_run "budget (REST, no alerts)" rest --method put --url "$url" --body "$(body "")"; then
    log "budget: $T2_BUDGET_USD USD per month on resource group $T2_AZURE_RG, WITHOUT e-mail alerts (the API refused role-only alerts); add an alert in the portal, Cost Management > Budgets, if you want notifications"
    return 0
  fi
  warn "could not create a budget on $T2_AZURE_RG. Some subscription types do not allow budgets from the CLI. Set one yourself in the Azure portal: Cost Management > Budgets, scope resource group $T2_AZURE_RG (or the subscription), monthly, $T2_BUDGET_USD USD."
  [ "$T2_BUDGET_OK" = 1 ] ||
    die "stopping before any VM is created. After setting the budget in the portal, rerun with T2_BUDGET_OK=1. The resource group is empty; teardown: $(azure_teardown_cmd)"
  warn "T2_BUDGET_OK=1: continuing without a CLI-created budget"
}

# azure_provider_prepare: SSH key, resource group, budget, NSG, VNet and subnet. Refuses to run
# until the teardown command has been written (t2_write_teardown).
azure_provider_prepare() {
  [ -n "${T2_TEARDOWN_FILE:-}" ] && [ -s "$T2_TEARDOWN_FILE" ] ||
    die "refusing to create Azure resources: write the teardown command first (t2_write_teardown)"
  azure_require_rg_name "$T2_AZURE_RG"
  azure_ssh_key
  local tags_expires="expires=$T2_EXPIRES"
  log "resource group $T2_AZURE_RG in $T2_AZURE_LOCATION ($T2_AZURE_TAGS_PURPOSE, $tags_expires)"
  azure_run "group create" group create --name "$T2_AZURE_RG" --location "$T2_AZURE_LOCATION" \
    --tags "$T2_AZURE_TAGS_PURPOSE" "$tags_expires" || die "cannot create resource group $T2_AZURE_RG"
  azure_budget
  # The address itself is not logged: run logs may be shared, and it identifies the user's network.
  log "network security group $T2_AZURE_NSG: TCP 22 and 6443 from T2_ALLOW_CIDR (a /${T2_ALLOW_CIDR##*/}) only"
  azure_run "network nsg create" network nsg create --resource-group "$T2_AZURE_RG" --name "$T2_AZURE_NSG" \
    --location "$T2_AZURE_LOCATION" --tags "$T2_AZURE_TAGS_PURPOSE" "$tags_expires" || die "cannot create the NSG"
  azure_run "nsg rule ssh" network nsg rule create --resource-group "$T2_AZURE_RG" --nsg-name "$T2_AZURE_NSG" \
    --name allow-ssh-from-allow-cidr --priority 100 --direction Inbound --access Allow --protocol Tcp \
    --source-address-prefixes "$T2_ALLOW_CIDR" --source-port-ranges '*' --destination-address-prefixes '*' \
    --destination-port-ranges 22 || die "cannot create the SSH rule"
  azure_run "nsg rule apiserver" network nsg rule create --resource-group "$T2_AZURE_RG" --nsg-name "$T2_AZURE_NSG" \
    --name allow-apiserver-from-allow-cidr --priority 110 --direction Inbound --access Allow --protocol Tcp \
    --source-address-prefixes "$T2_ALLOW_CIDR" --source-port-ranges '*' --destination-address-prefixes '*' \
    --destination-port-ranges 6443 || die "cannot create the API server rule"
  log "VNet $T2_AZURE_VNET ($T2_AZURE_VNET_CIDR), subnet $T2_AZURE_SUBNET ($T2_AZURE_SUBNET_CIDR)"
  azure_run "network vnet create" network vnet create --resource-group "$T2_AZURE_RG" --name "$T2_AZURE_VNET" \
    --location "$T2_AZURE_LOCATION" --address-prefixes "$T2_AZURE_VNET_CIDR" --subnet-name "$T2_AZURE_SUBNET" \
    --subnet-prefixes "$T2_AZURE_SUBNET_CIDR" --tags "$T2_AZURE_TAGS_PURPOSE" "$tags_expires" || die "cannot create the VNet"
  azure_run "subnet nsg" network vnet subnet update --resource-group "$T2_AZURE_RG" --vnet-name "$T2_AZURE_VNET" \
    --name "$T2_AZURE_SUBNET" --network-security-group "$T2_AZURE_NSG" || die "cannot attach the NSG to the subnet"
}

# azure_sku_status LOCATION SIZE: "offered", "not-offered" or "restricted <reason codes>" for an
# exact VM size in one region, from the resource-SKU API filtered by location on the server. Returns 1
# when the query itself fails, so a failure never reads as "not offered". The subscription id is
# used only inside the request URL; it is never printed.
azure_sku_status() {
  local sub out name codes
  sub="$(az account show --query id -o tsv 2>/dev/null | tr -d '\r')"
  [ -n "$sub" ] || return 1
  out="$(az rest --method get \
    --url "https://management.azure.com/subscriptions/$sub/providers/Microsoft.Compute/skus?api-version=2021-07-01&\$filter=location eq '$1'" \
    --query "value[?resourceType=='virtualMachines' && name=='$2'] | [0].[name, join(',', restrictions[].reasonCode)]" \
    -o tsv 2>/dev/null)" || return 1
  out="$(printf '%s' "$out" | tr -d '\r' | head -n 1)"
  name="${out%%$'\t'*}"
  codes=""
  case "$out" in *$'\t'*) codes="${out#*$'\t'}" ;; esac
  if [ "$name" != "$2" ]; then
    echo not-offered
  elif [ -n "$codes" ]; then
    echo "restricted $codes"
  else
    echo offered
  fi
}

# azure_sku_family LOCATION SIZE: the quota family of an exact VM size (for example
# standardDalv6Family), from the same location-filtered resource-SKU API; empty on failure.
azure_sku_family() {
  local sub
  sub="$(az account show --query id -o tsv 2>/dev/null | tr -d '\r')"
  [ -n "$sub" ] || return 1
  az rest --method get \
    --url "https://management.azure.com/subscriptions/$sub/providers/Microsoft.Compute/skus?api-version=2021-07-01&\$filter=location eq '$1'" \
    --query "value[?resourceType=='virtualMachines' && name=='$2'] | [0].family" -o tsv 2>/dev/null | tr -d '\r' | head -n 1
}

azure_vm_exists() { [ -n "$(azure_query vm show --resource-group "$T2_AZURE_RG" --name "$1" --query name)" ]; }

# azure_vm_launch VM ROLE: the VM, its public IP and its auto-shutdown schedule.
azure_vm_launch() {
  [ -n "${T2_TEARDOWN_FILE:-}" ] && [ -s "$T2_TEARDOWN_FILE" ] ||
    die "refusing to create $1: write the teardown command first (t2_write_teardown)"
  azure_require_rg_name "$T2_AZURE_RG"
  [ -s "$T2_SSH_KEY.pub" ] || die "no SSH key (azure_provider_prepare first)"
  local disk_ctrl=()
  [ -n "${T2_AZURE_DISK_CONTROLLER:-}" ] && disk_ctrl=(--disk-controller-type "$T2_AZURE_DISK_CONTROLLER")
  log "az vm create $1 ($T2_AZURE_SIZE, $T2_AZURE_IMAGE_URN, disk controller ${T2_AZURE_DISK_CONTROLLER:-default}, public IP $1-pip)"
  azure_run "vm create $1" vm create --resource-group "$T2_AZURE_RG" --name "$1" --location "$T2_AZURE_LOCATION" \
    --image "$T2_AZURE_IMAGE_URN" --size "$T2_AZURE_SIZE" "${disk_ctrl[@]}" --admin-username "$T2_AZURE_ADMIN" \
    --authentication-type ssh --ssh-key-values "$(kp_native_path "$T2_SSH_KEY.pub")" \
    --vnet-name "$T2_AZURE_VNET" --subnet "$T2_AZURE_SUBNET" --nsg "$T2_AZURE_NSG" --nsg-rule NONE \
    --public-ip-address "$1-pip" --public-ip-sku Standard --os-disk-size-gb "$T2_AZURE_OS_DISK_GB" \
    --storage-sku StandardSSD_LRS --tags "$T2_AZURE_TAGS_PURPOSE" "expires=$T2_EXPIRES" "role=$2" ||
    die "cannot create VM $1. Teardown: $(azure_teardown_cmd)"
  azure_run "vm auto-shutdown $1" vm auto-shutdown --resource-group "$T2_AZURE_RG" --name "$1" \
    --time "$T2_AUTOSHUTDOWN_UTC" || die "cannot set auto-shutdown on $1. Teardown: $(azure_teardown_cmd)"
  log "$1: auto-shutdown daily at $T2_AUTOSHUTDOWN_UTC UTC"
  azure_record_ips "$1"
}

# azure_record_ips VM: cache VM's private and public IPs and rewrite the SSH config.
azure_record_ips() {
  local priv pub tmp
  priv="$(azure_query vm show --show-details --resource-group "$T2_AZURE_RG" --name "$1" --query privateIps)"
  pub="$(azure_query vm show --show-details --resource-group "$T2_AZURE_RG" --name "$1" --query publicIps)"
  priv="${priv%%,*}"
  pub="${pub%%,*}"
  [ -n "$priv" ] && [ -n "$pub" ] || die "no IP addresses for $1"
  mkdir -p "$T2_CACHE"
  tmp="$T2_HOSTS.tmp"
  { [ -f "$T2_HOSTS" ] && awk -F'\t' -v vm="$1" '$1 != vm' "$T2_HOSTS"; printf '%s\t%s\t%s\n' "$1" "$priv" "$pub"; } >"$tmp"
  mv -f "$tmp" "$T2_HOSTS"
  azure_write_ssh_config
}

# azure_host VM FIELD: FIELD 2 private, 3 public, from the cache (filled from az when missing).
azure_host() {
  local v=""
  [ -f "$T2_HOSTS" ] && v="$(awk -F'\t' -v vm="$1" -v f="$2" '$1 == vm {print $f; exit}' "$T2_HOSTS")"
  if [ -z "$v" ]; then
    azure_record_ips "$1" >/dev/null
    v="$(awk -F'\t' -v vm="$1" -v f="$2" '$1 == vm {print $f; exit}' "$T2_HOSTS")"
  fi
  printf '%s\n' "$v"
}
azure_vm_ip() { azure_host "$1" 2; }
azure_vm_public_ip() { azure_host "$1" 3; }

# azure_write_ssh_config: one Host entry per known VM; the key and known_hosts are per cluster, and
# ~/.ssh/config is not read (-F).
azure_write_ssh_config() {
  local tmp="$T2_SSH_CONFIG.tmp"
  {
    printf '# Written by testbed/vm/lib-azure.sh for %s. Deleted by testbed/vm/down.sh.\n' "$T2_PREFIX"
    awk -F'\t' '{printf "Host %s\n  HostName %s\n", $1, $3}' "$T2_HOSTS"
    printf 'Host *\n'
    printf '  User %s\n' "$T2_AZURE_ADMIN"
    printf '  IdentityFile "%s"\n' "$T2_SSH_KEY"
    printf '  IdentitiesOnly yes\n'
    printf '  UserKnownHostsFile "%s/known_hosts"\n' "$T2_CACHE_POSIX"
    printf '  StrictHostKeyChecking accept-new\n'
    printf '  BatchMode yes\n'
    printf '  ConnectTimeout 20\n'
    printf '  ServerAliveInterval 30\n'
    printf '  ServerAliveCountMax 4\n'
    printf '  LogLevel ERROR\n'
  } >"$tmp"
  mv -f "$tmp" "$T2_SSH_CONFIG"
}

azure_ssh() { # vm remote-command (stdin passed through)
  [ -s "$T2_SSH_CONFIG" ] || azure_record_ips "$1" >/dev/null
  ssh -F "$T2_SSH_CONFIG" "$1" "$2"
}

# azure_vm_sh VM SCRIPT: SCRIPT goes over stdin to `sudo bash -s`, so it needs no quoting and its
# content (for example a join token) never appears in a process list.
azure_vm_sh() { printf '%s\n' "$2" | azure_ssh "$1" 'sudo bash -s'; }
azure_vm_ssh_ok() { azure_ssh "$1" true </dev/null >/dev/null 2>&1; }
azure_vm_copy() { # src vm dest
  [ -s "$T2_SSH_CONFIG" ] || azure_record_ips "$2" >/dev/null
  scp -F "$T2_SSH_CONFIG" -q "$(kp_posix_path "$1")" "$2:$3"
}
azure_vm_delete() { azure_run "vm delete $1" vm delete --resource-group "$T2_AZURE_RG" --name "$1" --yes; }

azure_manifest_args() {
  printf '%s\n' "node_image=$T2_AZURE_IMAGE_URN" "azure.image_urn=$T2_AZURE_IMAGE_URN" \
    "azure.location=$T2_AZURE_LOCATION" "azure.size=$T2_AZURE_SIZE" "azure.resource_group=$T2_AZURE_RG" \
    "azure.expires=${T2_EXPIRES:-}" "azure.autoshutdown_utc=${T2_AUTOSHUTDOWN_UTC:-}" \
    "azure.budget_usd:=$T2_BUDGET_USD" "azure.budget_ok_override:=$([ "$T2_BUDGET_OK" = 1 ] && echo true || echo false)" \
    "azure.allow_cidr_prefix_len:=${T2_ALLOW_CIDR##*/}" \
    "tool_versions.az=$(az version --query '"azure-cli"' -o tsv 2>/dev/null | tr -d '\r' | head -n 1)"
}

# azure_provider_down: delete the resource group (only kubepulse-t2-*), wait, and confirm it is gone.
azure_provider_down() {
  local rg="$T2_AZURE_RG" exists
  azure_require_rg_name "$rg"
  azure_require_signed_in
  exists="$(azure_group_exists "$rg")" || die "cannot check resource group $rg ('az group exists' failed). Delete it yourself: $(azure_teardown_cmd)"
  if [ "$exists" = true ]; then
    log "deleting resource group $rg and everything in it (az waits until it is done; usually 3-10 minutes)"
    azure_run "group delete $rg" group delete --name "$rg" --yes || warn "az group delete returned an error; checking whether $rg is gone"
  else
    log "no resource group $rg"
  fi
  wait_until 1800 15 azure_group_gone "$rg" ||
    die "resource group $rg still exists after 30 minutes. Check the portal and run: $(azure_teardown_cmd)"
  log "confirmed: resource group $rg does not exist"
}
