package metrics

import (
	"errors"
	"io/fs"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"
)

// specPath is docs/specs/agent-protocol.md relative to this package directory. Forward slashes
// work on every platform os.ReadFile supports.
const specPath = "../../../docs/specs/agent-protocol.md"

var (
	backticked  = regexp.MustCompile("`([^`]+)`")
	parentheses = regexp.MustCompile(`\([^)]*\)`)
)

// TestSpecMetrics checks Spec() against the "Metrics" table of agent-protocol.md: the same
// families, in the same order, with the same types and label names.
func TestSpecMetrics(t *testing.T) {
	raw, err := os.ReadFile(specPath)
	if errors.Is(err, fs.ErrNotExist) {
		t.Skipf("%s not found (agent module built outside the repository)", specPath)
	}
	if err != nil {
		t.Fatalf("read spec: %v", err)
	}
	want := parseSpecMetrics(t, string(raw))
	if len(want) == 0 {
		t.Fatalf("no kubepulse_* rows found in the Metrics table of %s", specPath)
	}
	got := Spec()
	if len(got) != len(want) {
		t.Errorf("Spec() has %d families, the spec table has %d", len(got), len(want))
	}
	for i := 0; i < len(got) && i < len(want); i++ {
		g, w := got[i], want[i]
		if g.Name != w.Name || g.Type != w.Type || !slices.Equal(g.Labels, w.Labels) {
			t.Errorf("family %d:\n  code: %s %s %v\n  spec: %s %s %v", i, g.Name, g.Type, g.Labels, w.Name, w.Type, w.Labels)
		}
		if g.Help == "" {
			t.Errorf("%s: empty help text", g.Name)
		}
	}
}

// parseSpecMetrics reads the rows of the table under "## Metrics" that name a kubepulse_* family.
// The type is the first word of the second column; the label names are the backticked words of
// the third column outside parentheses (parentheses list label values).
func parseSpecMetrics(t *testing.T, doc string) []Desc {
	t.Helper()
	var out []Desc
	inSection := false
	for _, line := range strings.Split(doc, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "## ") {
			inSection = strings.HasPrefix(line, "## Metrics")
			continue
		}
		if !inSection || !strings.HasPrefix(line, "| `kubepulse_") {
			continue
		}
		cols := strings.Split(strings.Trim(line, "|"), "|")
		if len(cols) != 3 {
			t.Fatalf("unexpected metrics row %q", line)
		}
		name := backticked.FindStringSubmatch(cols[0])
		typ := strings.Fields(cols[1])
		if name == nil || len(typ) == 0 {
			t.Fatalf("unexpected metrics row %q", line)
		}
		d := Desc{Name: name[1], Type: Type(typ[0])}
		for _, m := range backticked.FindAllStringSubmatch(parentheses.ReplaceAllString(cols[2], ""), -1) {
			d.Labels = append(d.Labels, m[1])
		}
		out = append(out, d)
	}
	return out
}

func TestCanaryDescsAreWritable(t *testing.T) {
	peers := CanaryPeers.Family()
	peers.Samples = []Sample{CanaryPeers.Sample(3)}
	updates := CanaryPeerUpdatesTotal.Family()
	updates.Samples = []Sample{CanaryPeerUpdatesTotal.Sample(1, "accepted")}

	var sb strings.Builder
	if err := WriteText(&sb, []Family{BuildInfo(CanaryBuildInfo, "v0.1.0", "abc123"), peers, updates}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	checkExposition(t, sb.String())
}
