# shellcheck shell=bash
# experiments/e3/cases/lib/webhook.sh: what the cases with an admission webhook share. Source it after
# lib/case.sh and scenarios/lib/kpremediate.sh.

# case_certificate NAMESPACE SERVICE SECRET: make a CA and a certificate for the Service, put the certificate
# into a TLS Secret, and set CASE_CA to the CA in base64. The keys live only in a temporary directory; the
# Secret is written and never read.
case_certificate() {
  local ns="$1" service="$2" secret="$3" dir
  require_cmd openssl
  dir="$(mktemp -d "${TMPDIR:-/tmp}/kp-case-tls.XXXXXX")"
  if ! (
    cd "$dir" || exit 1
    openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout ca.key -out ca.crt -subj "/CN=$service-ca" &&
      openssl req -newkey rsa:2048 -nodes -keyout tls.key -out tls.csr -subj "/CN=$service.$ns.svc" &&
      printf 'subjectAltName=DNS:%s.%s.svc\nextendedKeyUsage=serverAuth\n' "$service" "$ns" >ext.cnf &&
      openssl x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 2 -out tls.crt -extfile ext.cnf
  ) >/dev/null 2>&1; then
    rm -rf "$dir"
    die "openssl could not make the certificate of $service"
  fi
  kc -n "$ns" create secret tls "$secret" --cert="$(kp_native_path "$dir/tls.crt")" --key="$(kp_native_path "$dir/tls.key")" || {
    rm -rf "$dir"
    die "the Secret $ns/$secret could not be created"
  }
  # shellcheck disable=SC2034 # read by the caller
  CASE_CA="$(base64 <"$dir/ca.crt" | tr -d '\n')"
  rm -rf "$dir"
}

# case_ask TMP_DIR NAME OUTPUT < POD: may this pod be created? A dry run on the server: the webhooks are asked
# and nothing is created. TMP_DIR/NAME.out gets what kubectl prints (OUTPUT is its -o), TMP_DIR/NAME one word:
#   admitted, webhook (a webhook could not be called), denied (a webhook said no), refused (something else did),
#   or error (the API server did not answer).
case_ask() {
  local answer
  if kc create -f - --dry-run=server -o "$3" >"$1/$2.out" 2>"$1/$2.err"; then
    answer=admitted
  elif grep -q 'failed calling webhook' "$1/$2.err"; then
    answer=webhook
  elif grep -q 'denied the request' "$1/$2.err"; then
    answer=denied
  elif [ "$(rem_tool classify "$(kp_native_path "$1/$2.err")" | tr -d '\r')" = unreachable ]; then
    answer=error
  else
    answer=refused
  fi
  printf '%s\n' "$answer" >"$1/$2"
}

# case_answers TMP_DIR GROUP WORD: how many of the answers GROUP.1, GROUP.2, ... are WORD.
case_answers() { cat "$1/$2".[0-9] 2>/dev/null | grep -cx -- "$3"; }

# case_why TMP_DIR GROUP: the first message among the answers of a group.
case_why() {
  cat "$1/$2".[0-9].err 2>/dev/null >"$1/why"
  rem_first_line "$1/why"
}
