package kube

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/quaresma870/perchtail/updater/internal/helm"
	"github.com/quaresma870/perchtail/updater/internal/state"
	"github.com/quaresma870/perchtail/updater/internal/verify"
)

// Reasons an install isn't supported, or an attempt ends with, beyond the
// ones of the API (docs/updater.md).
const (
	ReasonNotHelmManaged    = "not_helm_managed"
	ReasonGitOpsManaged     = "gitops_managed"
	ReasonUnsupportedLayout = "unsupported_layout"
	ReasonStartFailed       = "start_failed"
	ReasonNotReady          = "not_ready"
	ReasonVersionMismatch   = "version_mismatch"
	ReasonRollbackNotReady  = "rollback_not_ready"
	ReasonInterrupted       = "interrupted"
)

// The chart's labels the backend finds PerchTail's objects by, and the
// version label it reads.
const (
	NameLabel     = "app.kubernetes.io/name"
	InstanceLabel = "app.kubernetes.io/instance"
	VersionLabel  = "app.kubernetes.io/version"
	// RevisionAnnotation is the Deployment's revision, which its current
	// ReplicaSet carries too.
	RevisionAnnotation = "deployment.kubernetes.io/revision"
	chartName          = "perchtail"
	// statusSuperseded is a revision deployed once, then replaced.
	statusSuperseded = "superseded"
)

// fluxLabels mark the objects of a release Flux's helm-controller manages:
// Flux would put back the version its Git repository names.
var fluxLabels = []string{"helm.toolkit.fluxcd.io/name", "helm.toolkit.fluxcd.io/namespace"}

// failedWaiting are the reasons a container waits for that won't go away by
// themselves: the new version failed to start.
var failedWaiting = []string{
	"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "InvalidImageName",
	"CreateContainerConfigError", "CreateContainerError",
}

// Helm is the part of the helm binary the backend uses (helm.Runner).
type Helm interface {
	History(ctx context.Context, release string) ([]helm.Revision, error)
	ImageTag(ctx context.Context, release string) (string, error)
	Upgrade(ctx context.Context, release, chartPath, digest, version string) error
	Rollback(ctx context.Context, release string, revision int) error
}

// Charts gets a release's chart, verified (verify.Source).
type Charts interface {
	Chart(ctx context.Context, version string) (verify.Chart, error)
}

// Recorder saves a change to the current attempt (state.Store.Update).
type Recorder func(id string, change func(*state.Attempt)) (*state.Attempt, error)

// Backend upgrades one Helm release of PerchTail's chart.
type Backend struct {
	API       API
	Helm      Helm
	Charts    Charts
	Record    Recorder
	Namespace string
	Release   string
	// GitOps is UPDATER_GITOPS: the operator declared the install managed
	// by GitOps, so it is never upgraded here.
	GitOps bool
	// StateDir is the updater's state folder; the verified chart packages
	// are kept in its charts folder.
	StateDir string
	// ReadyTimeout is how long a started version has to be ready.
	ReadyTimeout time.Duration
	// Poll is the pause between two readiness checks.
	Poll time.Duration
	Log  *slog.Logger
}

// Name is the install kind PerchTail compares with PERCHTAIL_INSTALL.
func (b *Backend) Name() string { return "kubernetes" }

func (b *Backend) selector() string {
	return NameLabel + "=" + chartName + "," + InstanceLabel + "=" + b.Release
}

// latest is the release's newest revision, and the newest one deployed.
func latest(revisions []helm.Revision) (newest, deployed *helm.Revision) {
	for i := range revisions {
		r := &revisions[i]
		if newest == nil || r.Revision > newest.Revision {
			newest = r
		}
		if r.Status == helm.StatusDeployed && (deployed == nil || r.Revision > deployed.Revision) {
			deployed = r
		}
	}
	return newest, deployed
}

// deployment is the release's one Deployment of PerchTail.
func (b *Backend) deployment(ctx context.Context) (*Deployment, error) {
	list, err := b.API.Deployments(ctx, b.Namespace, b.selector())
	if err != nil {
		return nil, err
	}
	var found []Deployment
	for _, d := range list {
		// The list filters on labels already; checked again so that
		// another release's Deployment is never taken for this one.
		if d.Metadata.Labels[NameLabel] == chartName && d.Metadata.Labels[InstanceLabel] == b.Release {
			found = append(found, d)
		}
	}
	if len(found) != 1 {
		return nil, errors.New(ReasonUnsupportedLayout)
	}
	return &found[0], nil
}

func fluxManaged(d *Deployment) bool {
	for _, label := range fluxLabels {
		if _, ok := d.Metadata.Labels[label]; ok {
			return true
		}
	}
	return false
}

// Install says whether this install can be upgraded here, and why not:
// gitops_managed when declared or when Flux manages the release,
// not_helm_managed without a Helm release (Argo CD, `helm template`),
// unsupported_layout without exactly one Deployment of the chart, or when
// the release's values pin image.tag to another version than the chart's,
// or when helm or the Kubernetes API fails. Why is logged at level.
func (b *Backend) Install(ctx context.Context, level slog.Level) (bool, string) {
	reason, err := b.check(ctx)
	if reason != "" {
		b.Log.Log(ctx, level, "updater.kubernetes_install", "reason", reason, "error", fmt.Sprint(err))
	}
	return reason == "", reason
}

func (b *Backend) check(ctx context.Context) (string, error) {
	if b.GitOps {
		return ReasonGitOpsManaged, nil
	}
	revisions, err := b.Helm.History(ctx, b.Release)
	if errors.Is(err, helm.ErrNotFound) || (err == nil && len(revisions) == 0) {
		return ReasonNotHelmManaged, nil
	}
	if err != nil {
		return ReasonUnsupportedLayout, err
	}
	d, err := b.deployment(ctx)
	if err != nil {
		return ReasonUnsupportedLayout, err
	}
	if fluxManaged(d) {
		return ReasonGitOpsManaged, nil
	}
	_, deployed := latest(revisions)
	if deployed == nil {
		return ReasonUnsupportedLayout, errors.New("no revision of the release is deployed")
	}
	tag, err := b.Helm.ImageTag(ctx, b.Release)
	if err != nil {
		return ReasonUnsupportedLayout, err
	}
	if tag != "" && tag != deployed.AppVersion {
		return ReasonUnsupportedLayout, errors.New("the release's values pin image.tag to another version than the chart's")
	}
	return "", nil
}

// currentReplicaSet is the Deployment's ReplicaSet of its current revision.
func (b *Backend) currentReplicaSet(ctx context.Context, d *Deployment) (*ReplicaSet, error) {
	revision := d.Metadata.Annotations[RevisionAnnotation]
	if revision == "" {
		return nil, nil
	}
	list, err := b.API.ReplicaSets(ctx, b.Namespace, b.selector())
	if err != nil {
		return nil, err
	}
	for i := range list {
		rs := &list[i]
		if rs.Metadata.OwnedBy(d.Metadata.UID) && rs.Metadata.Annotations[RevisionAnnotation] == revision {
			return rs, nil
		}
	}
	return nil, nil
}

// pods are the pods of the ReplicaSet, but those being deleted.
func (b *Backend) pods(ctx context.Context, rs *ReplicaSet) ([]Pod, error) {
	list, err := b.API.Pods(ctx, b.Namespace, b.selector())
	if err != nil {
		return nil, err
	}
	var owned []Pod
	for _, p := range list {
		if p.Metadata.OwnedBy(rs.Metadata.UID) && p.Metadata.DeletionTimestamp == nil {
			owned = append(owned, p)
		}
	}
	return owned, nil
}

var digestPattern = regexp.MustCompile(`@(sha256:[0-9a-f]{64})$`)

// digestOf is the digest of the image a container runs, from its imageID.
func digestOf(status ContainerStatus) string {
	match := digestPattern.FindStringSubmatch(status.ImageID)
	if match == nil {
		return ""
	}
	return match[1]
}

func podReady(p *Pod) bool {
	for _, c := range p.Status.Conditions {
		if c.Type == "Ready" {
			return c.Status == "True"
		}
	}
	return false
}

// perchtail is the status of the pod's PerchTail container.
func perchtail(p *Pod) *ContainerStatus {
	for i := range p.Status.ContainerStatuses {
		if p.Status.ContainerStatuses[i].Name == chartName {
			return &p.Status.ContainerStatuses[i]
		}
	}
	return nil
}

// Current is the running PerchTail's version and image digest: the
// version of the release's deployed chart, which the Deployment's version
// label must name too, and the digest the ready pod runs. PerchTail can
// change neither: it has no access to the Kubernetes API.
func (b *Backend) Current(ctx context.Context) (string, string, error) {
	revisions, err := b.Helm.History(ctx, b.Release)
	if err != nil {
		return "", "", err
	}
	_, deployed := latest(revisions)
	if deployed == nil {
		return "", "", errors.New("no revision of the release is deployed")
	}
	d, err := b.deployment(ctx)
	if err != nil {
		return "", "", err
	}
	if d.Metadata.Labels[VersionLabel] != deployed.AppVersion {
		return "", "", errors.New("the Deployment's version label isn't the release's chart version")
	}
	rs, err := b.currentReplicaSet(ctx, d)
	if err != nil || rs == nil {
		return "", "", errors.New("PerchTail's current ReplicaSet can't be found")
	}
	pods, err := b.pods(ctx, rs)
	if err != nil {
		return "", "", err
	}
	for i := range pods {
		if container := perchtail(&pods[i]); container != nil && podReady(&pods[i]) && container.Ready {
			return deployed.AppVersion, digestOf(*container), nil
		}
	}
	return "", "", errors.New("PerchTail isn't ready")
}

// ChartPath is where the attempt's verified chart package is kept.
func (b *Backend) ChartPath(attemptID string) string {
	return filepath.Join(b.StateDir, "charts", attemptID+".tgz")
}

// Prepare downloads and verifies the release's chart, and keeps the package
// in the state folder (0600) with its SHA-256 in the attempt, so the switch
// checks it again. Chart packages of earlier attempts are removed. The image
// isn't pulled ahead: that would need the right to create pods.
func (b *Backend) Prepare(ctx context.Context, attempt state.Attempt, _ verify.Verified) error {
	chart, err := b.Charts.Chart(ctx, attempt.Version)
	if err != nil {
		return err
	}
	dir := filepath.Join(b.StateDir, "charts")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	if entries, err := os.ReadDir(dir); err == nil {
		for _, entry := range entries {
			if entry.Name() != attempt.ID+".tgz" {
				_ = os.Remove(filepath.Join(dir, entry.Name()))
			}
		}
	}
	path := b.ChartPath(attempt.ID)
	if err := writeFile(path, chart.Data); err != nil {
		return err
	}
	_, err = b.Record(attempt.ID, func(a *state.Attempt) {
		a.Chart, a.ChartSHA256 = filepath.Base(path), chart.SHA256
	})
	if err == nil {
		b.Log.Info("updater.chart_verified", "attempt_id", attempt.ID, "version", chart.Version,
			"sha256", chart.SHA256, "key", chart.VerifiedWith)
	}
	return err
}

func writeFile(path string, data []byte) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".chart-*")
	if err != nil {
		return err
	}
	name := tmp.Name()
	_, err = tmp.Write(data)
	if err == nil {
		err = tmp.Sync()
	}
	if closeErr := tmp.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Chmod(name, 0o600)
	}
	if err == nil {
		err = os.Rename(name, path)
	}
	if err != nil {
		_ = os.Remove(name)
	}
	return err
}

// chartChecked reads the attempt's chart package once, checks its SHA-256
// is the one verified at preparation, and returns those very bytes: helm is
// given a copy of them, never the file of the volume read again.
func (b *Backend) chartChecked(attempt state.Attempt) ([]byte, error) {
	if attempt.Chart != attempt.ID+".tgz" || attempt.ChartSHA256 == "" {
		return nil, errors.New("the attempt has no verified chart")
	}
	data, err := os.ReadFile(b.ChartPath(attempt.ID)) // #nosec G304 -- the attempt's own file in the state folder
	if err != nil {
		return nil, err
	}
	sum := sha256.Sum256(data)
	if hex.EncodeToString(sum[:]) != attempt.ChartSHA256 {
		return nil, errors.New("the chart package changed since it was verified")
	}
	return data, nil
}

// chartCopy writes the checked chart's bytes into a new folder of the
// process's own (0700, in its temporary folder), for helm; remove removes
// it.
func chartCopy(data []byte) (path string, remove func(), err error) {
	dir, err := os.MkdirTemp("", "perchtail-chart-")
	if err != nil {
		return "", nil, err
	}
	remove = func() { _ = os.RemoveAll(dir) }
	path = filepath.Join(dir, "chart.tgz")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		remove()
		return "", nil, err
	}
	return path, remove, nil
}

func imageDigest(image string) string {
	_, digest, ok := strings.Cut(image, "@")
	if !ok || !strings.HasPrefix(digest, "sha256:") {
		return ""
	}
	return digest
}

// Switch upgrades the release to the verified chart, with the image pinned
// to its verified digest, and waits for the new pod to be ready with it. A
// new version that doesn't start, isn't ready in time or runs another
// image is rolled back to the revision before the upgrade; the previous
// version's entrypoint restores the pre-upgrade backup.
func (b *Backend) Switch(ctx context.Context, attempt state.Attempt, progress func(string, string)) (string, string) {
	log := b.Log.With("attempt_id", attempt.ID)
	// Checked again: nothing is changed on an install that can't be
	// upgraded here.
	if reason, err := b.check(ctx); reason != "" {
		log.Error("updater.kubernetes_install", "reason", reason, "error", fmt.Sprint(err))
		return state.Failed, reason
	}
	digest := imageDigest(attempt.Image)
	if digest == "" {
		return state.Failed, "image_not_verified"
	}
	// The digest that runs, which a rollback must bring back: without it,
	// nothing is switched.
	_, previousDigest, err := b.Current(ctx)
	if err != nil || previousDigest == "" {
		log.Warn("updater.switch_refused", "reason", "current digest unreadable")
		return state.Failed, ReasonNotReady
	}
	chart, err := b.chartChecked(attempt)
	if err != nil {
		log.Error("updater.chart_changed", "error", err.Error())
		return state.Failed, verify.ReasonChart
	}
	chartPath, removeChart, err := chartCopy(chart)
	if err != nil {
		log.Error("updater.chart_copy", "error", err.Error())
		return state.Failed, verify.ReasonChart
	}
	defer removeChart()
	revisions, err := b.Helm.History(ctx, b.Release)
	if err != nil {
		log.Error("updater.helm_history", "error", err.Error())
		return state.Failed, ReasonUnsupportedLayout
	}
	newest, _ := latest(revisions)
	if newest == nil || newest.Status != helm.StatusDeployed {
		log.Error("updater.helm_not_deployed")
		return state.Failed, ReasonUnsupportedLayout
	}
	previous := newest.Revision
	// Saved before anything changes, so a restart knows where to go back.
	if _, err := b.Record(attempt.ID, func(a *state.Attempt) {
		a.PreviousRevision, a.PreviousDigest = previous, previousDigest
	}); err != nil {
		log.Error("updater.state_failed", "error", err.Error())
		return state.Failed, ReasonUnsupportedLayout
	}
	attempt.PreviousRevision, attempt.PreviousDigest = previous, previousDigest

	progress(state.Switching, "start")
	if err := b.Helm.Upgrade(ctx, b.Release, chartPath, digest, attempt.Version); err != nil {
		log.Error("updater.helm_upgrade", "error", err.Error())
		if b.unchanged(ctx, previous) {
			// No revision was made: PerchTail runs as before.
			return state.Failed, ReasonStartFailed
		}
		return b.rollBack(ctx, log, attempt, ReasonStartFailed, progress)
	}
	log.Info("updater.helm_upgraded", "previous_revision", previous)

	progress(state.HealthCheck, "")
	if reason := b.waitReady(ctx, attempt.Version, digest); reason != "" {
		log.Warn("updater.kubernetes_not_ready", "reason", reason)
		return b.rollBack(ctx, log, attempt, reason, progress)
	}
	log.Info("updater.kubernetes_switched", "digest", digest)
	return state.Succeeded, ""
}

// unchanged reports whether the release's newest revision is still the
// one before the upgrade.
func (b *Backend) unchanged(ctx context.Context, previous int) bool {
	revisions, err := b.Helm.History(ctx, b.Release)
	if err != nil {
		return false
	}
	newest, _ := latest(revisions)
	return newest != nil && newest.Revision == previous && newest.Status == helm.StatusDeployed
}

// failedToStart reports a pod whose PerchTail won't start: its phase is
// Failed, a container has restarted, or one waits for a reason that won't
// go away by itself.
func failedToStart(p *Pod) bool {
	if p.Status.Phase == "Failed" {
		return true
	}
	for _, list := range [][]ContainerStatus{p.Status.InitContainerStatuses, p.Status.ContainerStatuses} {
		for _, c := range list {
			if c.RestartCount > 0 {
				return true
			}
			if c.State.Waiting != nil && slices.Contains(failedWaiting, c.State.Waiting.Reason) {
				return true
			}
		}
	}
	return false
}

func progressDeadlineExceeded(d *Deployment) bool {
	for _, c := range d.Status.Conditions {
		if c.Type == "Progressing" && c.Reason == "ProgressDeadlineExceeded" {
			return true
		}
	}
	return false
}

// waitReady waits for the pod of the Deployment's current ReplicaSet to be
// ready: "" when it is, or the reason it won't. With a version, the pod is
// the new one, which must run the digest verified and must not have
// restarted. Without one, it is the previous version's after a rollback,
// which may restart while it restores the backup, and which must run
// digest, when known (version_mismatch otherwise).
func (b *Backend) waitReady(ctx context.Context, version, digest string) string {
	deadline := time.Now().Add(b.ReadyTimeout)
	for {
		if reason, done := b.readiness(ctx, version, digest); done {
			return reason
		}
		if !time.Now().Add(b.Poll).Before(deadline) {
			return ReasonNotReady
		}
		select {
		case <-ctx.Done():
			return ReasonNotReady
		case <-time.After(b.Poll):
		}
	}
}

// readiness is one readiness check: done with "" once ready, done with a
// reason once it won't be, not done otherwise.
func (b *Backend) readiness(ctx context.Context, version, digest string) (string, bool) {
	d, err := b.deployment(ctx)
	if err != nil || d.Status.ObservedGeneration < d.Metadata.Generation {
		return "", false
	}
	if version != "" && progressDeadlineExceeded(d) {
		return ReasonNotReady, true
	}
	rs, err := b.currentReplicaSet(ctx, d)
	if err != nil || rs == nil {
		return "", false
	}
	if version != "" && !strings.HasSuffix(rs.Image(chartName), "@"+digest) {
		// Not the upgrade's ReplicaSet yet: the Deployment controller
		// hasn't made it current.
		return "", false
	}
	pods, err := b.pods(ctx, rs)
	if err != nil {
		return "", false
	}
	for i := range pods {
		pod := &pods[i]
		if version != "" && failedToStart(pod) {
			return ReasonStartFailed, true
		}
		container := perchtail(pod)
		if container == nil || !container.Ready || !podReady(pod) {
			continue
		}
		if version != "" && (digestOf(*container) != digest || d.Metadata.Labels[VersionLabel] != version) {
			return ReasonVersionMismatch, true
		}
		if version == "" && digest != "" && digestOf(*container) != digest {
			return ReasonVersionMismatch, true
		}
		return "", true
	}
	return "", false
}

// rollBack rolls the release back to the revision before the upgrade and
// waits for the previous version to be ready. The reason is given with
// rolling_back already: the previous version records it when it starts,
// before the rollback ends.
func (b *Backend) rollBack(ctx context.Context, log *slog.Logger, attempt state.Attempt, reason string, progress func(string, string)) (string, string) {
	if ctx.Err() != nil {
		// The updater is stopping: no rollback is started, and the attempt
		// is left to Resume, which reads where the release stands.
		log.Warn("updater.kubernetes_stopped", "reason", reason)
		return state.Failed, ReasonInterrupted
	}
	progress(state.RollingBack, reason)
	if attempt.PreviousRevision < 1 {
		log.Error("updater.helm_rollback", "error", "no revision to roll back to")
		return state.Failed, ReasonRollbackNotReady
	}
	// The revision must be one of the release's, at most its newest: the
	// state file never decides where the release goes on its own.
	if known, err := b.knownRevision(ctx, attempt.PreviousRevision); err != nil || !known {
		log.Error("updater.state_invalid", "field", "previous_revision", "revision", attempt.PreviousRevision)
		return state.Failed, ReasonInterrupted
	}
	if err := b.Helm.Rollback(ctx, b.Release, attempt.PreviousRevision); err != nil {
		log.Error("updater.helm_rollback", "error", err.Error())
		return state.Failed, ReasonRollbackNotReady
	}
	log.Info("updater.helm_rolled_back", "revision", attempt.PreviousRevision)
	if attempt.PreviousDigest == "" {
		// An attempt saved before the digest was kept: the rollback is
		// done once a pod is ready, whatever it runs.
		log.Warn("updater.rollback_digest_unknown", "revision", attempt.PreviousRevision)
	}
	switch b.waitReady(ctx, "", attempt.PreviousDigest) {
	case "":
	case ReasonVersionMismatch:
		log.Error("updater.kubernetes_rollback_mismatch", "digest", attempt.PreviousDigest)
		return state.Failed, ReasonVersionMismatch
	default:
		log.Error("updater.kubernetes_rollback_not_ready")
		return state.Failed, ReasonRollbackNotReady
	}
	return state.RolledBack, reason
}

// knownRevision reports whether revision is one of the release's
// revisions, at most its newest.
func (b *Backend) knownRevision(ctx context.Context, revision int) (bool, error) {
	revisions, err := b.Helm.History(ctx, b.Release)
	if err != nil {
		return false, err
	}
	newest, _ := latest(revisions)
	if newest == nil || revision > newest.Revision {
		return false, nil
	}
	for _, r := range revisions {
		if r.Revision == revision {
			return true, nil
		}
	}
	return false, nil
}

// statusPendingRollback is a rollback whose helm process stopped.
const statusPendingRollback = "pending-rollback"

// rollbackTarget is the revision a rollback revision went back to, from
// helm's description ("Rollback to 4"), or 0 when it doesn't say.
var rollbackTarget = regexp.MustCompile(`^Rollback to ([1-9][0-9]{0,8})$`)

// RecoverPending puts back, after a reset of the state, a release a switch
// left pending (a pending-upgrade or pending-install newest revision), as
// Resume does, from the release's history alone: it is rolled back to the
// newest revision before it that was deployed. A rollback left pending is
// never rolled back again: the revision deployed before it may be the
// version that failed, so it is only logged, with the revision it was
// going back to, for the operator to roll back by hand. Nothing else is
// changed.
func (b *Backend) RecoverPending(ctx context.Context) {
	log := b.Log.With("after", "state_reset")
	revisions, err := b.Helm.History(ctx, b.Release)
	if err != nil {
		log.Error("updater.helm_history", "error", err.Error())
		return
	}
	newest, _ := latest(revisions)
	if newest == nil || !strings.HasPrefix(newest.Status, helm.StatusPendingPrefix) {
		return
	}
	if newest.Status == statusPendingRollback {
		args := []any{"pending_revision", newest.Revision,
			"message", "a rollback was interrupted: nothing is rolled back; roll the release back by hand"}
		if m := rollbackTarget.FindStringSubmatch(newest.Description); m != nil {
			if target, err := strconv.Atoi(m[1]); err == nil {
				args = append(args, "target_revision", target)
			}
		}
		log.Warn("updater.state_reset_pending_rollback", args...)
		return
	}
	previous := 0
	for _, r := range revisions {
		if r.Revision < newest.Revision && r.Revision > previous &&
			(r.Status == helm.StatusDeployed || r.Status == statusSuperseded) {
			previous = r.Revision
		}
	}
	if previous == 0 {
		log.Error("updater.helm_rollback", "error", "no deployed revision before the pending one")
		return
	}
	log.Warn("updater.state_reset_rollback", "pending_revision", newest.Revision, "revision", previous)
	final, reason := b.rollBack(ctx, log, state.Attempt{PreviousRevision: previous}, ReasonInterrupted, func(string, string) {})
	log.Info("updater.state_reset_rollback_done", "state", final, "reason", reason)
}

// Resume finishes a switch the updater's restart interrupted, from the
// release's history: an upgrade or rollback left pending is rolled back,
// a rollback under way is done again, a deployed revision of the version
// asked for is checked, and a release the switch never changed is left as
// it is (interrupted).
func (b *Backend) Resume(ctx context.Context, attempt state.Attempt, progress func(string, string)) (string, string) {
	log := b.Log.With("attempt_id", attempt.ID)
	revisions, err := b.Helm.History(ctx, b.Release)
	if err != nil {
		log.Error("updater.helm_history", "error", err.Error())
		return state.Failed, ReasonRollbackNotReady
	}
	newest, _ := latest(revisions)
	if newest == nil {
		return state.Failed, ReasonNotHelmManaged
	}
	if attempt.PreviousRevision < 1 || (newest.Revision == attempt.PreviousRevision && newest.Status == helm.StatusDeployed) {
		// Stopped before the upgrade made a revision.
		return state.Failed, ReasonInterrupted
	}
	if attempt.State == state.RollingBack {
		reason := attempt.Reason
		if reason == "" {
			reason = ReasonInterrupted
		}
		return b.rollBack(ctx, log, attempt, reason, progress)
	}
	if strings.HasPrefix(newest.Status, helm.StatusPendingPrefix) {
		return b.rollBack(ctx, log, attempt, ReasonInterrupted, progress)
	}
	if newest.Status != helm.StatusDeployed || newest.AppVersion != attempt.Version {
		return b.rollBack(ctx, log, attempt, ReasonStartFailed, progress)
	}
	digest := imageDigest(attempt.Image)
	progress(state.HealthCheck, "")
	if reason := b.waitReady(ctx, attempt.Version, digest); reason != "" {
		return b.rollBack(ctx, log, attempt, reason, progress)
	}
	return state.Succeeded, ""
}
