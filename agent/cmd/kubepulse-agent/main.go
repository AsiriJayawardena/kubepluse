// Command kubepulse-agent is the KubePulse node agent (docs/specs/agent-protocol.md). It runs
// as a hostNetwork DaemonSet and reports over the control channel (Lease, NodeReport and
// NodeFacts) and the data channel (/metrics, scraped by the otelcol sidecar).
//
// It loads and validates its configuration, serves /healthz, /readyz and /metrics on the metrics
// address, starts the sub-systems in the spec's order (heartbeat, facts, upgrade window, report,
// canary peers, probes), and shuts down gracefully on SIGTERM or SIGINT. Each sub-system runs in
// its own goroutine and is restarted if it panics or returns, so a failing one never blocks the
// heartbeat. Log-template mining (agent.logTemplates.enabled) starts last.
//
// `kubepulse-agent resolve-remote-write` (resolve.go) is the subcommand of the store-endpoint init
// container: it writes the otelcol remote-write URL by the store Service's ClusterIP.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"math"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/signal"
	"path"
	"sync"
	"syscall"
	"time"

	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/client-go/rest"

	"kubepulse.example.io/agent/internal/config"
	"kubepulse.example.io/agent/internal/facts"
	"kubepulse.example.io/agent/internal/health"
	"kubepulse.example.io/agent/internal/heartbeat"
	"kubepulse.example.io/agent/internal/httpserv"
	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/largecluster"
	"kubepulse.example.io/agent/internal/logtpl"
	"kubepulse.example.io/agent/internal/metrics"
	"kubepulse.example.io/agent/internal/peers"
	"kubepulse.example.io/agent/internal/probes"
	"kubepulse.example.io/agent/internal/report"
	"kubepulse.example.io/agent/internal/storeaddr"
	"kubepulse.example.io/agent/internal/version"
	"kubepulse.example.io/agent/internal/window"
)

// Exit codes.
const (
	exitOK      = 0
	exitFailure = 1
	exitUsage   = 2
)

// conditionFactsPublished is the NodeReport condition that carries the facts publisher's state.
const conditionFactsPublished = "FactsPublished"

// conditionCanaryPeers is the NodeReport condition for the peer list delivered to the local canary.
const conditionCanaryPeers = "CanaryPeers"

// newRESTConfig returns the API client configuration. Tests replace it.
var newRESTConfig = rest.InClusterConfig

// restartDelay is the pause before a sub-system that panicked or returned early is restarted.
var restartDelay = 5 * time.Second

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	// After the first signal, restore default handling so that a second one exits at once.
	context.AfterFunc(ctx, stop)
	os.Exit(dispatch(ctx, os.Args[1:], os.Getenv, os.Stderr))
}

// run loads the configuration, binds the metrics address, builds the API clients and serves
// until ctx is done. It returns the process exit code.
func run(ctx context.Context, args []string, getenv func(string) string, stderr io.Writer) int {
	cfg, err := config.LoadAgent(config.Source{Args: args, Getenv: getenv, Output: stderr})
	if errors.Is(err, flag.ErrHelp) {
		return exitOK
	}
	if err != nil {
		_, _ = fmt.Fprintf(stderr, "kubepulse-agent: invalid configuration:\n%v\n", err)
		return exitUsage
	}
	logger := slog.New(slog.NewJSONHandler(stderr, &slog.HandlerOptions{Level: cfg.LogLevel}))
	logger.Info("starting kubepulse-agent", "version", version.Version, "commit", version.Commit, "config", cfg)
	if !config.IsLoopbackAddr(cfg.MetricsAddr) {
		logger.Warn("metrics address is not loopback; on hostNetwork it is reachable from the node network",
			"addr", cfg.MetricsAddr)
	}

	ln, err := (&net.ListenConfig{}).Listen(ctx, "tcp", cfg.MetricsAddr)
	if err != nil {
		logger.Error("cannot listen on the metrics address", "addr", cfg.MetricsAddr, "err", err)
		return exitFailure
	}
	restCfg, err := newRESTConfig()
	if err != nil {
		_ = ln.Close()
		logger.Error("no in-cluster API configuration; run the agent as a pod with its service account", "err", err)
		return exitFailure
	}
	clients, err := kube.NewClients(restCfg, "kubepulse-agent/"+version.Version)
	if err != nil {
		_ = ln.Close()
		logger.Error("cannot build the API clients", "err", err)
		return exitFailure
	}
	if err := serve(ctx, ln, logger, newAgent(cfg, clients, logger)); err != nil {
		logger.Error("kubepulse-agent stopped with an error", "err", err)
		return exitFailure
	}
	logger.Info("kubepulse-agent stopped")
	return exitOK
}

// agent holds the running sub-systems.
type agent struct {
	cfg       config.Agent
	logger    *slog.Logger
	heartbeat *heartbeat.Heartbeat
	facts     *facts.Publisher
	window    *window.Window
	report    *report.Reporter
	// large is large-cluster mode: the node count, whether the mode is on, and the scaled
	// intervals (agent-protocol.md, "Large-cluster mode").
	large *largecluster.State
	// The canary sub-systems are nil when canary.enabled is false.
	peers  *peers.Watcher
	pusher *peers.Pusher
	probes *probes.Prober
	// zones is nil when the canary is off or agent.largeCluster.mode is off.
	zones *peers.Zones
	// logtpl is nil unless agent.logTemplates.enabled.
	logtpl *logtpl.Miner
	// storeAddr is nil unless KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE is set (the bundled store with
	// collection.storeAddress.mode auto).
	storeAddr *storeaddr.Watcher
}

// newAgent builds the sub-systems from the configuration and clients.
func newAgent(cfg config.Agent, c *kube.Clients, logger *slog.Logger) *agent {
	objLabels := map[string]string{"app.kubernetes.io/name": "kubepulse-agent"}
	nodes := kube.NewNodeGetter(c.Core, cfg.NodeName)
	a := &agent{cfg: cfg, logger: logger}
	a.large = newLargeCluster(cfg, logger)
	a.window = window.New(window.Config{
		NodeName: cfg.NodeName,
		StateDir: cfg.StateDir,
		OnChange: a.triggerReport,
		Logger:   logger.With("subsystem", "window"),
	})

	a.heartbeat = heartbeat.New(heartbeat.Config{
		Leases:    c.HeartbeatCoordination,
		Nodes:     kube.NewNodeGetter(c.HeartbeatCore, cfg.NodeName),
		Namespace: cfg.PodNamespace,
		Name:      cfg.LeaseName(),
		NodeName:  cfg.NodeName,
		Interval:  cfg.HeartbeatInterval(),
		Effective: a.large.Heartbeat,
		Logger:    logger.With("subsystem", "heartbeat"),
	})
	a.facts = facts.NewPublisher(facts.PublisherConfig{
		Collector: &facts.Collector{
			Paths:             facts.HostPaths(cfg.HostRoot),
			ReadKubeletConfig: cfg.FactsReadKubeletConfig,
			ReadStaticPods:    cfg.FactsReadStaticPods,
		},
		Nodes:    nodes,
		Writer:   kube.NewStatusWriter(c.Dynamic, kube.NodeFactsResource, "NodeFacts", cfg.NodeName, objLabels, nodes),
		NodeName: cfg.NodeName,
		Interval: cfg.FactsInterval(),
		Observe:  a.observe,
		Logger:   logger.With("subsystem", "facts"),
	})
	a.report = report.New(report.Config{
		Writer:        kube.NewStatusWriter(c.Dynamic, kube.NodeReportResource, "NodeReport", cfg.NodeName, objLabels, nodes),
		AgentVersion:  version.Version,
		MaxAge:        cfg.ReportInterval(),
		CheckInterval: cfg.HeartbeatInterval(),
		Intervals:     func() (time.Duration, time.Duration) { return a.large.Heartbeat(), a.large.ReportMaxAge() },
		Inputs: report.Inputs{
			APIServerLatency: a.heartbeat.LastLatency,
			Probes:           a.reportProbes,
			Window:           a.reportWindow,
			LogTemplates:     a.reportLogTemplates,
			Conditions:       a.conditions,
		},
		Logger: logger.With("subsystem", "report"),
	})
	if cfg.CanaryEnabled {
		a.newCanarySubsystems(c)
	}
	if cfg.LogTemplates.Enabled {
		a.newLogMiner()
	}
	if cfg.RemoteWriteAddressFile != "" {
		a.newStoreAddress(c)
	}
	return a
}

// newStoreAddress builds the remote-write address watcher: the address metric from the file, and
// with KUBEPULSE_REMOTE_WRITE_SERVICE the 10-minute check of the store's Service.
func (a *agent) newStoreAddress(c *kube.Clients) {
	wc := storeaddr.WatcherConfig{
		File:        a.cfg.RemoteWriteAddressFile,
		NodeName:    a.cfg.NodeName,
		RestartHint: fmt.Sprintf("kubectl -n %s rollout restart daemonset/kubepulse-agent", a.cfg.PodNamespace),
		Logger:      a.logger.With("subsystem", "store-address"),
	}
	if a.cfg.RemoteWriteService != "" {
		ns, name, err := config.SplitNamespacedName(a.cfg.RemoteWriteService)
		if err != nil { // config.Validate rejects this; keep the address metric regardless
			a.logger.Error("invalid remote-write service; the Service check is off", "err", err)
		} else {
			wc.Services, wc.Namespace, wc.Name = c.Core, ns, name
		}
	}
	a.storeAddr = storeaddr.NewWatcher(wc)
}

// newLargeCluster builds the large-cluster state from agent.largeCluster. config.Validate
// rejects an unknown mode; an unvalidated one (tests) falls back to auto.
func newLargeCluster(cfg config.Agent, logger *slog.Logger) *largecluster.State {
	lc := cfg.LargeCluster
	mode, err := largecluster.ParseMode(lc.Mode)
	if err != nil {
		mode = largecluster.ModeAuto
	}
	return largecluster.New(largecluster.Config{
		Mode:                    mode,
		AutoThresholdNodes:      lc.AutoThresholdNodes,
		MaxLeaseWritesPerSecond: lc.MaxLeaseWritesPerSecond,
		SameZonePeers:           lc.SameZonePeers,
		CrossZonePeers:          lc.CrossZonePeers,
		Heartbeat:               cfg.HeartbeatInterval(),
		Report:                  cfg.ReportInterval(),
		LogTemplates:            cfg.LogTemplates.Enabled,
		Logger:                  logger.With("subsystem", "large-cluster"),
	})
}

// selectPeers is the peers watcher's Select: it records the node count and returns the full
// list, or the zone-aware sample while large-cluster mode is on.
func (a *agent) selectPeers(nodes int) peers.Selection {
	a.large.Observe(nodes)
	if !a.large.Active() {
		return peers.Selection{MaxPeers: peers.MaxPeers}
	}
	same, cross := a.large.SamplePeers()
	return peers.Selection{MaxPeers: peers.MaxPeers, Sample: true, SameZone: same, CrossZone: cross}
}

// newLogMiner builds the log-template miner. A configuration it rejects leaves it off and the
// rest of the agent running.
func (a *agent) newLogMiner() {
	lt := a.cfg.LogTemplates
	roots := make([]string, len(lt.Paths))
	for i, p := range lt.Paths {
		roots[i] = path.Join(a.cfg.HostRoot, p)
	}
	m, err := logtpl.New(logtpl.Config{
		NodeName:                 a.cfg.NodeName,
		Roots:                    roots,
		StateDir:                 path.Join(a.cfg.StateDir, "drain"),
		MaxTemplatesPerContainer: lt.MaxTemplatesPerContainer,
		SimilarityThreshold:      lt.SimilarityThreshold,
		Depth:                    lt.Depth,
		Redact:                   lt.Redact,
		MaxLinesPerSecond:        lt.MaxLinesPerSecond,
		MaxOpenFiles:             lt.MaxOpenFiles,
		PersistInterval:          lt.PersistInterval(),
		Logger:                   a.logger.With("subsystem", "logtpl"),
	})
	if err != nil {
		a.logger.Error("log-template mining is off: invalid configuration", "err", err)
		return
	}
	a.logtpl = m
}

// reportLogTemplates returns the NodeReport log-template section, or nil while mining is off or
// before its first scan.
func (a *agent) reportLogTemplates() *report.LogTemplates {
	if a.logtpl == nil {
		return nil
	}
	s := a.logtpl.Summary()
	if s == nil {
		return nil
	}
	return logTemplatesSection(s)
}

// logTemplatesSection writes the miner's summary in the form of the report.
func logTemplatesSection(s *logtpl.Summary) *report.LogTemplates {
	out := &report.LogTemplates{NewTemplates5m: s.NewTemplates5m, ErrorRate5m: s.ErrorRate5m, Templates: make([]report.LogTemplate, len(s.Templates))}
	for i, t := range s.Templates {
		out.Templates[i] = report.LogTemplate{
			ID: t.ID, Namespace: t.Namespace, Container: t.Container, Level: t.Level, Text: t.Text,
			FirstSeen: t.FirstSeen.UTC().Format(time.RFC3339), Count: int64(min(t.Count, math.MaxInt64)), //nolint:gosec // G115: clamped
		}
	}
	for _, r := range s.BeforeRestart {
		lines := make([]report.LogLine, len(r.Lines))
		for i, l := range r.Lines {
			lines[i] = report.LogLine{Level: l.Level, Text: l.Text}
		}
		out.BeforeRestart = append(out.BeforeRestart, report.LogRestart{
			Namespace: r.Namespace, Pod: r.Pod, Container: r.Container, At: r.At.UTC().Format(time.RFC3339), Lines: lines,
		})
	}
	return out
}

// newCanarySubsystems builds canary discovery, PUT /peers and the probes.
func (a *agent) newCanarySubsystems(c *kube.Clients) {
	cfg := a.cfg
	sel, err := labels.Parse(cfg.CanarySelector)
	if err != nil { // config.Validate rejects this; keep the rest of the agent running regardless
		a.logger.Error("invalid canary selector; canary peers and probes are off", "err", err)
		return
	}
	if a.large.Mode() != largecluster.ModeOff {
		// The zone membership of the sample: read only while large-cluster mode is on.
		a.zones = peers.NewZones(peers.ZonesConfig{
			Lister:   peers.APIZoneLister{Node: kube.NewNodeGetter(c.Core, cfg.NodeName), Client: c.Core.RESTClient()},
			OnChange: func() { a.peers.Refresh() },
			Logger:   a.logger.With("subsystem", "peers-zones"),
		})
	}
	a.peers = peers.NewWatcher(peers.WatcherConfig{
		Pods:      c.Core,
		Namespace: cfg.PodNamespace,
		Selector:  sel,
		NodeName:  cfg.NodeName,
		OnChange:  func() { a.pusher.Trigger() },
		Select:    a.selectPeers,
		Zones:     a.zones,
		Logger:    a.logger.With("subsystem", "peers"),
	})
	a.pusher = peers.NewPusher(peers.PusherConfig{
		Snapshot:   a.peers.Snapshot,
		Port:       cfg.CanaryPort,
		NodeName:   cfg.NodeName,
		TokenFile:  cfg.PeersTokenFile,
		SourceAddr: cfg.HostIP,
		OnChange:   a.triggerReport,
		Logger:     a.logger.With("subsystem", "peers"),
	})
	a.probes = probes.New(probes.Config{
		NodeName:  cfg.NodeName,
		Targets:   a.targets,
		CrossNode: cfg.Probes.CrossNodeEnabled,
		Interval:  cfg.Probes.Interval(),
		Timeout:   cfg.Probes.Timeout(),
		OnRound:   a.triggerReport,
		Logger:    a.logger.With("subsystem", "probes"),
	})
}

// triggerReport asks the reporter to compare now; it writes only on a significant change.
func (a *agent) triggerReport() {
	if a.report != nil {
		a.report.Trigger()
	}
}

// observe feeds the facts publisher's per-minute check to the upgrade window.
func (a *agent) observe(o facts.Observation) {
	a.window.Observe(window.Observation{
		Time:            o.Time,
		Cordoned:        o.Unschedulable,
		KubeletVersion:  o.KubeletVersion,
		BootID:          o.BootID,
		StaticPodImages: o.StaticPodImages,
	})
}

// targets turns the canary snapshot into probe addresses.
func (a *agent) targets() probes.Targets {
	snap := a.peers.Snapshot()
	port := uint16(a.cfg.CanaryPort) //nolint:gosec // G115: config.Validate keeps the port in 1-65535
	var t probes.Targets
	if snap.Local.IsValid() {
		t.Local = netip.AddrPortFrom(snap.Local, port).String()
	}
	t.Remote = make([]string, len(snap.Remote))
	for i, ip := range snap.Remote {
		t.Remote[i] = netip.AddrPortFrom(ip, port).String()
	}
	return t
}

// reportProbes returns the NodeReport probe ratios, or nil when no probe has data.
func (a *agent) reportProbes() *report.Probes {
	if a.probes == nil {
		return nil
	}
	r := a.probes.Ratios()
	if r.CrossNode == nil && r.DNS == nil && r.LargePayload == nil {
		return nil
	}
	return &report.Probes{CrossNodeSuccess: r.CrossNode, DNSSuccess: r.DNS, LargePayloadSuccess: r.LargePayload}
}

// reportWindow returns the NodeReport upgrade window, or nil before it is known.
func (a *agent) reportWindow() *report.UpgradeWindow {
	st, ok := a.window.Status()
	if !ok {
		return nil
	}
	w := &report.UpgradeWindow{Active: st.Active, Reasons: st.Reasons}
	if !st.Since.IsZero() {
		w.Since = st.Since.UTC().Format(time.RFC3339)
	}
	return w
}

// conditions returns the conditions besides Reporting: FactsPublished, and CanaryPeers while the
// canary is enabled.
func (a *agent) conditions() []report.ConditionInput {
	out := a.factsCondition()
	if a.pusher != nil {
		d := a.pusher.State()
		out = append(out, report.ConditionInput{Type: conditionCanaryPeers, Status: d.Status, Reason: d.Reason, Message: d.Message})
	}
	return out
}

// factsCondition turns the facts publisher's state into the FactsPublished condition.
func (a *agent) factsCondition() []report.ConditionInput {
	st := a.facts.State()
	status := "False"
	switch {
	case st.Reason == facts.ReasonPending:
		status = "Unknown"
	case st.OK:
		status = "True"
	}
	return []report.ConditionInput{{Type: conditionFactsPublished, Status: status, Reason: st.Reason}}
}

// subsystem is one supervised goroutine.
type subsystem struct {
	name string
	run  func(context.Context)
}

// subsystems lists the sub-systems in start-up order (agent-protocol.md, "Lifecycle and
// budgets"): heartbeat first, then facts, the upgrade window and the report, then canary
// discovery and the probes, the remote-write address check, and log mining last.
func (a *agent) subsystems() []subsystem {
	list := []subsystem{
		{"heartbeat", a.heartbeat.Run},
		{"facts", a.facts.Run},
		{"window", a.window.Run},
		{"report", a.report.Run},
	}
	if a.peers != nil {
		list = append(list, subsystem{"peers", a.peers.Run})
		if a.zones != nil {
			list = append(list, subsystem{"peers-zones", a.zones.Run})
		}
		list = append(list,
			subsystem{"peers-push", a.pusher.Run},
			subsystem{"probes", a.probes.Run},
		)
	}
	if a.storeAddr != nil && a.storeAddr.Checks() {
		list = append(list, subsystem{"store-address", a.storeAddr.Run})
	}
	if a.logtpl != nil {
		list = append(list, subsystem{"logtpl", a.logtpl.Run})
	}
	return list
}

// start runs the sub-systems in start-up order until ctx is done. The returned WaitGroup is done
// when all have stopped.
func (a *agent) start(ctx context.Context) (*sync.WaitGroup, []string) {
	var wg sync.WaitGroup
	var names []string
	for _, s := range a.subsystems() {
		supervise(ctx, &wg, a.logger, s.name, s.run)
		names = append(names, s.name)
	}
	return &wg, names
}

// gather returns the agent's metric families.
func (a *agent) gather() []metrics.Family {
	families := []metrics.Family{
		metrics.BuildInfo(metrics.AgentBuildInfo, version.Version, version.Commit),
		a.heartbeat.Family(a.cfg.NodeName),
		a.window.Family(),
	}
	families = append(families, a.large.Families(a.cfg.NodeName)...)
	if a.probes != nil {
		families = append(families, a.pusher.Family(), a.pusher.FallbackFamily())
		families = append(families, a.peers.Families()...)
		families = append(families, a.probes.Families()...)
	}
	if a.logtpl != nil {
		families = append(families, a.logtpl.Families()...)
	}
	if a.storeAddr != nil {
		families = append(families, a.storeAddr.Families()...)
	}
	return families
}

// supervise runs fn in its own goroutine until ctx is done, restarting it after restartDelay
// when it panics or returns early. A panic is logged, never propagated, so one sub-system cannot
// take the heartbeat down with it.
func supervise(ctx context.Context, wg *sync.WaitGroup, logger *slog.Logger, name string, fn func(context.Context)) {
	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			func() {
				defer func() {
					if r := recover(); r != nil {
						logger.Error("sub-system panicked; restarting", "subsystem", name, "panic", fmt.Sprint(r))
					}
				}()
				fn(ctx)
			}()
			if ctx.Err() != nil {
				return
			}
			t := time.NewTimer(restartDelay)
			select {
			case <-ctx.Done():
				t.Stop()
				return
			case <-t.C:
			}
		}
	}()
}

// serve starts the sub-systems and serves the agent's endpoints on ln until ctx is done. The
// agent becomes ready after its first heartbeat attempt has finished, so a DaemonSet rollout
// (maxUnavailable 10%) waits for a working control channel; it stays ready if that attempt
// failed, because the heartbeat retries on its own.
func serve(ctx context.Context, ln net.Listener, logger *slog.Logger, a *agent) error {
	var ready health.Readiness
	srv := httpserv.New(newHandler(&ready, a.gather, logger), logger)

	wg, running := a.start(ctx)
	logger.Info("sub-systems started", "running", running, "log_templates_enabled", a.logtpl != nil)

	go func() {
		select {
		case <-a.heartbeat.FirstAttempt():
			if ctx.Err() == nil {
				ready.Set(true)
			}
		case <-ctx.Done():
		}
	}()
	context.AfterFunc(ctx, func() { ready.Set(false) })
	logger.Info("serving /healthz, /readyz and /metrics", "addr", ln.Addr().String())
	err := httpserv.Serve(ctx, srv, ln, httpserv.ShutdownTimeout)
	wg.Wait()
	return err
}

// newHandler returns the agent's routes. No route reads a request body.
func newHandler(ready *health.Readiness, gather func() []metrics.Family, logger *slog.Logger) http.Handler {
	mux := http.NewServeMux()
	mux.Handle("GET /healthz", health.Live())
	mux.Handle("GET /readyz", ready.Handler())
	mux.Handle("GET /metrics", metrics.Handler(gather, logger))
	return mux
}
