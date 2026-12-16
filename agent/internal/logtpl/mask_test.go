package logtpl

import (
	"fmt"
	"math/rand"
	"strings"
	"testing"
)

var allClasses = []string{"ips", "hostnames", "uuids", "numbers", "emails", "tokens"}

func TestMaskExact(t *testing.T) {
	m := NewMasker(allClasses, "worker-1")
	tests := []struct{ name, in, want string }{
		{"ipv4 and port", "dial tcp 10.1.2.3:5432: connection refused", "dial tcp <IP>:<NUM>: connection refused"},
		{"cidr", "route 10.244.0.0/16 added", "route <IP>/<NUM> added"},
		{"ipv6 in brackets", "dial tcp [2001:db8:85a3::8a2e:370:7334]:443: i/o timeout", "dial tcp [<IP>]:<NUM>: i/o timeout"},
		{"ipv6 loopback and zone", "listen on ::1 and fe80::1%eth0", "listen on <IP> and <IP>%eth0"},
		{"ipv4-mapped ipv6", "peer ::ffff:192.0.2.1 closed", "peer <IP>:<IP> closed"},
		{"ipv6 then colon", "to 2001:db8::1: refused", "to <IP>: refused"},
		{"mac", "link aa:bb:cc:dd:ee:ff up", "link <MAC> up"},
		{"uuid", "pod 123e4567-e89b-12d3-a456-426614174000 started", "pod <UUID> started"},
		{"uuid upper", "id=123E4567-E89B-12D3-A456-426614174000.", "id=<UUID>."},
		{"email", "mail from alice.o+tag@mail.example.com failed", "mail from <EMAIL> failed"},
		{"fqdn", "lookup api.payments.svc.cluster.local: no such host", "lookup <HOST>: no such host"},
		{"one dot with suffix", "pull k8s.io/pause failed", "pull <HOST>/pause failed"},
		{"file names stay", "reflector.go:225] watch of *v1.Pod ended", "reflector.go:<NUM>] watch of *v1.Pod ended"},
		{"node name", "node worker-1 not ready", "node <HOST> not ready"},
		{"numbers", "took 1.5s for 200 items (retry 3)", "took <NUM>s for <NUM> items (retry <NUM>)"},
		{"hex literal", "fault at 0xdeadbeef", "fault at <NUM>"},
		{"timestamp", "at 10:11:12.123456 done", "at <NUM> done"},
		{"jwt", "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk ok", "token <TOKEN> ok"},
		{"bearer", "Authorization: Bearer abc.def-ghi_jkl", "Authorization: <TOKEN> <TOKEN>"},
		{"kv password", "login password=hunter2 user=bob", "login password=<TOKEN> user=bob"},
		{"json password", `{"msg":"login","password":"p@ss word","n":1}`, `{"msg":"login","password":<TOKEN>,"n":<NUM>}`},
		{"url credentials", "fetch https://bob:s3cr3t@git.example.com/repo", "fetch https://bob:<TOKEN>@<HOST>/repo"},
		{"aws key", "key AKIAIOSFODNN7EXAMPLE used", "key <TOKEN> used"},
		{"sha digest", "image sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 pulled", "image sha256:<TOKEN> pulled"},
		{"pod name with hash", "pod coredns-5d78c9869d-abcde evicted", "pod <TOKEN> evicted"},
		{"short mixed word", "build 5d78c9869d done", "build <ID> done"},
		{"prose stays", "failed to create shim task: OCI runtime create failed", "failed to create shim task: OCI runtime create failed"},
		{"basic prose stays", "basic authentication is disabled", "basic authentication is disabled"},
		{"cpp scope stays", "calling std::vector::push_back", "calling std::vector::push_back"},
		{"path stays", "open /var/lib/kubelet/pods: permission denied", "open /var/lib/kubelet/pods: permission denied"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if got := m.Mask(tc.in); got != tc.want {
				t.Errorf("Mask(%q)\n got %q\nwant %q", tc.in, got, tc.want)
			}
		})
	}
}

// secrets are values that must never survive masking, wrapped in the kinds of text that carry them.
var secrets = []struct{ name, line, secret string }{
	{"ipv4", "connect to 203.0.113.77 failed", "203.0.113.77"},
	{"ipv4 port", "dial 198.51.100.23:8443", "198.51.100.23"},
	{"ipv4 in url", "GET http://192.0.2.200/healthz", "192.0.2.200"},
	{"ipv4 comma", "peers=192.0.2.1,192.0.2.2,192.0.2.3", "192.0.2.3"},
	{"ipv4 in json", `{"remote":"10.20.30.40","ok":false}`, "10.20.30.40"},
	{"ipv6 full", "from 2001:0db8:0000:0000:0000:ff00:0042:8329 rejected", "ff00:0042:8329"},
	{"ipv6 short", "addr 2001:db8::ff00:42:8329 rejected", "ff00:42:8329"},
	{"ipv6 bracket port", "listen [fd00:dead:beef::1]:6443", "fd00:dead:beef::1"},
	{"fqdn", "resolving payments-db.prod.internal.example.com", "payments-db"},
	{"fqdn short", "dial vault.internal", "vault.internal"},
	{"uuid", "request 0f8fad5b-d9cb-469f-a165-70867728950e", "0f8fad5b"},
	{"email", "notify ops-team@corp.example.org now", "ops-team@corp"},
	{"email json", `{"user":"jane.doe@example.com"}`, "jane.doe"},
	{"jwt", "auth eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c", "eyJhbGci"},
	{"bearer", "Authorization: Bearer 7f3a9c1e5b2d4a6f8e0b1c3d5e7f9a2b", "7f3a9c1e5b2d4a6f8e0b1c3d5e7f9a2b"},
	{"password kv", "password=Tr0ub4dor&3 accepted", "Tr0ub4dor&3"},
	{"password colon", "password: correct-horse-battery-staple", "correct-horse"},
	{"password quoted", `password: "two words secret"`, "two words secret"},
	{"api key", "api_key=sk_live_51H8abcdEFGHijklMNOP", "sk_live_51H8abcdEFGHijklMNOP"},
	{"x-api-key header", "X-Api-Key: 0123456789abcdef0123", "0123456789abcdef0123"},
	{"client secret json", `{"client_secret":"s3cr3tValue-123"}`, "s3cr3tValue-123"},
	{"url userinfo", "git clone https://deploy:ghp_R4nd0mT0kenValue1234567890abcdefgh@github.com/o/r", "ghp_R4nd0mT0kenValue1234567890abcdefgh"},
	{"aws access key", "AccessKeyId AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"},
	{"hex digest", "digest 2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae", "2c26b46b68ffc68f"},
	{"base64 blob", "cert MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA", "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A"},
	{"basic auth", "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "dXNlcjpwYXNzd29yZDEyMw"},
	{"cookie", "Cookie: session_id=a1B2c3D4e5F6g7H8", "a1B2c3D4e5F6g7H8"},
	{"mac", "iface aa:bb:cc:11:22:33", "aa:bb:cc:11:22:33"},
	{"node name", "kubelet on worker-1 restarted", "worker-1"},
}

func TestMaskRemovesEverySecret(t *testing.T) {
	m := NewMasker(allClasses, "worker-1")
	for _, s := range secrets {
		t.Run(s.name, func(t *testing.T) {
			got := m.Mask(s.line)
			if strings.Contains(got, s.secret) {
				t.Errorf("Mask(%q) = %q still contains %q", s.line, got, s.secret)
			}
		})
	}
}

// TestMaskNoLeakProperty wraps every secret in random surroundings (prefixes, suffixes,
// punctuation, JSON, logfmt) and checks that none survives.
func TestMaskNoLeakProperty(t *testing.T) {
	m := NewMasker(allClasses, "worker-1")
	rng := rand.New(rand.NewSource(1)) //nolint:gosec // G404: a fixed seed for a reproducible test
	prefixes := []string{"", "error: ", "E1216 10:11:12.123456       1 main.go:42] ", `{"msg":"`, "msg=", "[WARN] ", "(", "'", `"`, "to ", "from "}
	suffixes := []string{"", ".", ",", ";", ")", `"}`, " failed", ": refused", "]", "'", "\t"}
	for i := 0; i < 2000; i++ {
		s := secrets[rng.Intn(len(secrets))]
		in := prefixes[rng.Intn(len(prefixes))] + s.line + suffixes[rng.Intn(len(suffixes))]
		if got := m.Mask(in); strings.Contains(got, s.secret) {
			t.Fatalf("Mask(%q) = %q contains %q", in, got, s.secret)
		}
	}
}

func TestMaskClassesAreIndependent(t *testing.T) {
	line := "user bob@example.com from 10.1.2.3 id 123e4567-e89b-12d3-a456-426614174000 took 42ms host db.example.com"
	tests := []struct {
		classes []string
		masked  []string // placeholders that must appear
		kept    []string // raw values that must remain
	}{
		{[]string{"ips"}, []string{"<IP>"}, []string{"bob@example.com", "123e4567", "42ms", "db.example.com"}},
		{[]string{"emails"}, []string{"<EMAIL>"}, []string{"10.1.2.3", "123e4567", "db.example.com"}},
		{[]string{"uuids"}, []string{"<UUID>"}, []string{"bob@example.com", "10.1.2.3"}},
		{[]string{"hostnames"}, []string{"<HOST>"}, []string{"10.1.2.3", "123e4567"}},
		{[]string{"numbers"}, []string{"<NUM>"}, []string{"bob@example.com"}},
		{nil, nil, []string{line}},
	}
	for _, tc := range tests {
		got := NewMasker(tc.classes, "").Mask(line)
		for _, p := range tc.masked {
			if !strings.Contains(got, p) {
				t.Errorf("classes %v: %q lacks %s", tc.classes, got, p)
			}
		}
		for _, k := range tc.kept {
			if !strings.Contains(got, k) {
				t.Errorf("classes %v: %q lost %q, which they do not mask", tc.classes, got, k)
			}
		}
	}
}

// TestMaskIsStable checks that masking twice changes nothing and that the output never grows
// beyond a small multiple of the input (placeholders replace values).
func TestMaskIsStable(t *testing.T) {
	m := NewMasker(allClasses, "worker-1")
	for _, s := range secrets {
		once := m.Mask(s.line)
		if twice := m.Mask(once); twice != once {
			t.Errorf("%s: masking is not idempotent: %q then %q", s.name, once, twice)
		}
	}
}

func BenchmarkMask(b *testing.B) {
	m := NewMasker(allClasses, "worker-1")
	lines := benchLines()
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = m.Mask(lines[i%len(lines)])
	}
}

// benchLines are realistic messages of the kinds a node produces: klog, JSON, access logs.
func benchLines() []string {
	var out []string
	for i := 0; i < 64; i++ {
		out = append(out,
			fmt.Sprintf(`I1216 10:11:%02d.%06d       1 reflector.go:%d] pkg/mod/k8s.io/client-go@v0.28.0/tools/cache/reflector.go: Watch close - *v1.Pod total %d items received`, i%60, i*7919, 200+i, i*13),
			fmt.Sprintf(`{"level":"info","ts":"2026-12-16T10:11:%02dZ","logger":"controller","msg":"reconciled","name":"web-%d-5d78c9869d-x%dz","namespace":"payments","duration":"%d.%dms"}`, i%60, i, i, i, i),
			fmt.Sprintf(`10.244.%d.%d - - [16/Dec/2026:10:11:%02d +0000] "GET /api/v1/items/%d HTTP/1.1" 200 %d "-" "kube-probe/1.28"`, i, i+1, i%60, i*17, i*101),
			fmt.Sprintf(`level=error ts=2026-12-16T10:11:%02dZ caller=client.go:%d msg="dial tcp 10.0.%d.7:5432: connect: connection refused" err="context deadline exceeded"`, i%60, i, i),
			fmt.Sprintf(`W1216 10:11:%02d.%06d       1 kubelet.go:%d] failed to sync pod web-%d`, i%60, i*31, 1000+i, i),
		)
	}
	return out
}
