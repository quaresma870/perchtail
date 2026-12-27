package docker

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"strings"
	"time"

	"github.com/quaresma870/perchtail/updater/internal/state"
	"github.com/quaresma870/perchtail/updater/internal/verify"
)

// The Compose labels that name a container's project and service.
const (
	ProjectLabel = "com.docker.compose.project"
	ServiceLabel = "com.docker.compose.service"
)

// PreviousSuffix ends the name of the container kept during a switch.
const PreviousSuffix = "-previous"

// Reasons an attempt ends with, beyond the ones of the API (docs/updater.md).
const (
	ReasonStartFailed       = "start_failed"
	ReasonNotReady          = "not_ready"
	ReasonVersionMismatch   = "version_mismatch"
	ReasonRollbackNotReady  = "rollback_not_ready"
	ReasonUnsupportedLayout = "unsupported_layout"
	ReasonStopFailed        = "stop_failed"
	ReasonEnvNotWritable    = "env_not_writable"
	ReasonInterrupted       = "interrupted"
)

// readyzCommand asks the PerchTail in the container for /readyz on its
// loopback, which the probe check lets through, and prints the answer.
var readyzCommand = []string{
	"python", "-c",
	"import sys, urllib.request\n" +
		"try:\n" +
		"    answer = urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=5)\n" +
		"    sys.stdout.write(answer.read(4096).decode())\n" +
		"except Exception:\n" +
		"    sys.exit(1)\n",
}

// Engine is the part of the Docker Engine API the backend uses (Client).
type Engine interface {
	ListByLabels(ctx context.Context, labels map[string]string) ([]Summary, error)
	Inspect(ctx context.Context, id string) (map[string]any, error)
	InspectImage(ctx context.Context, ref string) (map[string]any, error)
	Stop(ctx context.Context, id string, timeout time.Duration) error
	Rename(ctx context.Context, id, name string) error
	Create(ctx context.Context, name string, body map[string]any) (string, error)
	Start(ctx context.Context, id string) error
	Remove(ctx context.Context, id string) error
	Pull(ctx context.Context, ref string) error
	Exec(ctx context.Context, id string, cmd []string) (int, string, error)
}

// Backend upgrades the PerchTail service of one Compose project.
type Backend struct {
	Engine  Engine
	Project string // the Compose project, the updater's own
	Service string // the PerchTail service in it, "perchtail"
	EnvFile string // the project's .env, as mounted in the updater
	// StateDir is the updater's state folder, where the .env write's
	// journal is kept until the write is over.
	StateDir string
	// Store is the state file, where a successful switch records the digest
	// and version it installed, the running version's first source.
	Store *state.Store
	// ReadyTimeout is how long a started version has to be ready.
	ReadyTimeout time.Duration
	// Poll is the pause between two readiness checks.
	Poll time.Duration
	// StopTimeout is used when the container names none.
	StopTimeout time.Duration
	Log         *slog.Logger
}

// Name is the install kind PerchTail compares with PERCHTAIL_INSTALL.
func (b *Backend) Name() string { return "docker" }

// Install is always supported on Docker: a project the updater can't
// upgrade is found by the switch (unsupported_layout).
func (b *Backend) Install(context.Context, slog.Level) (bool, string) { return true, "" }

func (b *Backend) labels() map[string]string {
	return map[string]string{ProjectLabel: b.Project, ServiceLabel: b.Service}
}

// containers are the service's current container and the one a switch
// kept aside, when there is one.
type containers struct {
	current  *Summary
	previous *Summary
}

// errUnsupported is a Compose project the updater can't upgrade: no
// PerchTail container, or more than one.
var errUnsupported = errors.New(ReasonUnsupportedLayout)

func (b *Backend) find(ctx context.Context) (containers, error) {
	list, err := b.Engine.ListByLabels(ctx, b.labels())
	if err != nil {
		return containers{}, err
	}
	var found containers
	for i := range list {
		item := &list[i]
		// The list filters on labels already; checked again so that a
		// container of another project or service is never touched.
		if item.Labels[ProjectLabel] != b.Project || item.Labels[ServiceLabel] != b.Service {
			continue
		}
		slot := &found.current
		if strings.HasSuffix(item.Name(), PreviousSuffix) {
			slot = &found.previous
		}
		if *slot != nil {
			return containers{}, errUnsupported
		}
		*slot = item
	}
	return found, nil
}

// ready runs the readiness check in the container. Only whether it is
// ready counts: the version it answers is the container's word, never
// taken for the version it runs (versionOf, runsDigest).
func (b *Backend) ready(ctx context.Context, id string) bool {
	code, output, err := b.Engine.Exec(ctx, id, readyzCommand)
	if err != nil || code != 0 {
		return false
	}
	var answer struct {
		Status string `json:"status"`
	}
	return json.Unmarshal([]byte(strings.TrimSpace(output)), &answer) == nil && answer.Status == "ready"
}

// VersionLabel is the label the release workflow gives PerchTail's image
// with its version.
const VersionLabel = "org.opencontainers.image.version"

// errVersionUnknown is a running image whose version the updater can't
// tell: neither the image it installed last nor one labelled with it.
var errVersionUnknown = errors.New("the running image's version is unknown: it is neither the image the updater installed last nor labelled " + VersionLabel)

// imageDigests are the repository digests of an image, as the Engine
// knows them.
func imageDigests(image map[string]any) []string {
	var out []string
	digests, _ := image["RepoDigests"].([]any)
	for _, raw := range digests {
		if text, ok := raw.(string); ok && strings.Contains(text, "@sha256:") {
			out = append(out, text[strings.Index(text, "@")+1:])
		}
	}
	return out
}

// versionOf is the version of the image a container runs, from what the
// Engine knows of the image, never from the container: the version the
// updater recorded when it installed that digest, or else the image's
// version label.
func (b *Backend) versionOf(image map[string]any) (string, error) {
	if b.Store != nil {
		if installed := b.Store.Installed(); installed != nil {
			for _, digest := range imageDigests(image) {
				if digest == installed.Digest {
					return installed.Version, nil
				}
			}
		}
	}
	config, _ := image["Config"].(map[string]any)
	labels, _ := config["Labels"].(map[string]any)
	label, _ := labels[VersionLabel].(string)
	if label == "" {
		return "", errVersionUnknown
	}
	if _, ok := verify.ParseVersion(label); !ok {
		return "", fmt.Errorf("the running image's %s isn't a version", VersionLabel)
	}
	return label, nil
}

// Current is the running PerchTail's version and image digest. The version
// is read from the image the container runs (versionOf); a container that
// isn't running or ready gives none.
func (b *Backend) Current(ctx context.Context) (string, string, error) {
	found, err := b.find(ctx)
	if err != nil {
		return "", "", err
	}
	if found.current == nil {
		return "", "", errUnsupported
	}
	inspected, err := b.Engine.Inspect(ctx, found.current.ID)
	if err != nil {
		return "", "", err
	}
	digest := b.digestOf(ctx, inspected)
	if !running(inspected) {
		return "", digest, errors.New("PerchTail isn't running")
	}
	imageID, _ := inspected["Image"].(string)
	if imageID == "" {
		return "", digest, errVersionUnknown
	}
	image, err := b.Engine.InspectImage(ctx, imageID)
	if err != nil {
		return "", digest, err
	}
	version, err := b.versionOf(image)
	if err != nil {
		return "", digest, err
	}
	if !b.ready(ctx, found.current.ID) {
		return "", digest, errors.New("PerchTail isn't ready")
	}
	return version, digest, nil
}

// runsDigest reports whether the container runs the image of that digest,
// as the Engine knows the image.
func (b *Backend) runsDigest(ctx context.Context, inspected map[string]any, digest string) bool {
	imageID, _ := inspected["Image"].(string)
	if imageID == "" || digest == "" {
		return false
	}
	image, err := b.Engine.InspectImage(ctx, imageID)
	if err != nil {
		return false
	}
	for _, candidate := range imageDigests(image) {
		if candidate == digest {
			return true
		}
	}
	return false
}

// digestIn is the digest of an image reference named by digest.
func digestIn(ref string) string {
	if at := strings.Index(ref, "@sha256:"); at >= 0 {
		return ref[at+1:]
	}
	return ""
}

// digestOf is the repository digest of the container's image, when the
// image came from a registry.
func (b *Backend) digestOf(ctx context.Context, inspected map[string]any) string {
	config, _ := inspected["Config"].(map[string]any)
	if ref, _ := config["Image"].(string); strings.Contains(ref, "@sha256:") {
		return ref[strings.Index(ref, "@")+1:]
	}
	imageID, _ := inspected["Image"].(string)
	if imageID == "" {
		return ""
	}
	image, err := b.Engine.InspectImage(ctx, imageID)
	if err != nil {
		return ""
	}
	if digests := imageDigests(image); len(digests) > 0 {
		return digests[0]
	}
	return ""
}

func running(inspected map[string]any) bool {
	status, _ := inspected["State"].(map[string]any)
	value, _ := status["Running"].(bool)
	return value
}

// exited reports a container that stopped and that the Engine won't start
// again by itself.
func exited(inspected map[string]any) bool {
	status, _ := inspected["State"].(map[string]any)
	if value, _ := status["Running"].(bool); value {
		return false
	}
	if value, _ := status["Restarting"].(bool); value {
		return false
	}
	text, _ := status["Status"].(string)
	if text != "exited" && text != "dead" {
		return false
	}
	host, _ := inspected["HostConfig"].(map[string]any)
	policy, _ := host["RestartPolicy"].(map[string]any)
	name, _ := policy["Name"].(string)
	return name == "" || name == "no" || name == "on-failure"
}

// restarted reports a container the Engine has restarted since it was
// started, or is restarting.
func restarted(inspected map[string]any) bool {
	if count, _ := inspected["RestartCount"].(float64); count > 0 {
		return true
	}
	status, _ := inspected["State"].(map[string]any)
	value, _ := status["Restarting"].(bool)
	return value
}

// Prepare pulls the verified image, by digest, before anything stops.
func (b *Backend) Prepare(ctx context.Context, _ state.Attempt, verified verify.Verified) error {
	return b.Engine.Pull(ctx, verified.Image)
}

func (b *Backend) stopTimeout(inspected map[string]any) time.Duration {
	config, _ := inspected["Config"].(map[string]any)
	if seconds, ok := config["StopTimeout"].(float64); ok && seconds > 0 {
		return time.Duration(seconds) * time.Second
	}
	return b.StopTimeout
}

// Switch stops PerchTail, keeps its container aside as <name>-previous,
// starts a clone of it on the verified image and waits for it to be ready
// on that image. A new version that doesn't start, isn't ready in time or
// runs another image is removed and the previous
// container started again; its entrypoint restores the pre-upgrade backup.
func (b *Backend) Switch(ctx context.Context, attempt state.Attempt, progress func(string, string)) (string, string) {
	log := b.Log.With("attempt_id", attempt.ID)
	found, err := b.find(ctx)
	if err != nil || found.current == nil || found.previous != nil {
		log.Error("updater.docker_layout", "error", fmt.Sprint(err))
		return state.Failed, ReasonUnsupportedLayout
	}
	if b.EnvFile != "" {
		// Checked before anything stops: a .env the switch couldn't name
		// the new image in would bring the old one back at the next
		// `docker compose up`.
		if err := CheckEnvWritable(b.EnvFile, b.StateDir); err != nil {
			log.Error("updater.env_not_writable", "error", err.Error())
			return state.Failed, ReasonEnvNotWritable
		}
	}
	if !strings.Contains(attempt.Image, "@sha256:") {
		return state.Failed, "image_not_verified"
	}
	old, err := b.Engine.Inspect(ctx, found.current.ID)
	if err != nil {
		log.Error("updater.docker_inspect", "error", err.Error())
		return state.Failed, ReasonStopFailed
	}
	name := containerName(old)
	imageID, _ := old["Image"].(string)
	previousImage, err := b.Engine.InspectImage(ctx, imageID)
	if err != nil {
		log.Error("updater.docker_inspect", "error", err.Error())
		return state.Failed, ReasonStopFailed
	}
	body, err := CloneBody(old, previousImage, attempt.Image)
	if err != nil {
		log.Error("updater.docker_clone", "error", err.Error())
		return state.Failed, ReasonStopFailed
	}

	progress(state.Switching, "stop")
	if err := b.Engine.Stop(ctx, found.current.ID, b.stopTimeout(old)); err != nil {
		log.Error("updater.docker_stop", "error", err.Error())
		return b.restartPrevious(ctx, log, found.current.ID, name, "", ReasonStopFailed, progress)
	}
	if err := b.Engine.Rename(ctx, found.current.ID, name+PreviousSuffix); err != nil {
		log.Error("updater.docker_rename", "error", err.Error())
		return b.restartPrevious(ctx, log, found.current.ID, name, "", ReasonStopFailed, progress)
	}

	progress(state.Switching, "start")
	newID, err := b.Engine.Create(ctx, name, body)
	if err != nil {
		log.Error("updater.docker_create", "error", err.Error())
		return b.rollBack(ctx, log, found.current.ID, "", name, ReasonStartFailed, progress)
	}
	if err := b.Engine.Start(ctx, newID); err != nil {
		log.Error("updater.docker_start", "error", err.Error())
		return b.rollBack(ctx, log, found.current.ID, newID, name, ReasonStartFailed, progress)
	}

	progress(state.HealthCheck, "")
	if reason := b.waitReady(ctx, newID, digestIn(attempt.Image)); reason != "" {
		log.Warn("updater.docker_not_ready", "reason", reason)
		return b.rollBack(ctx, log, found.current.ID, newID, name, reason, progress)
	}
	return b.succeed(ctx, log, found.current.ID, attempt)
}

// waitReady waits for the container to answer /readyz: "" when it does,
// or the reason it won't. With a digest, the container is the new one, and
// must run the image of that digest as the Engine knows it (the version
// /readyz answers isn't taken): once it has restarted (its restart policy
// brings it back after a crash, so it would never be ready), it fails at
// once rather than at the end of ReadyTimeout. The previous container,
// waited for without a digest, may have restarts from before the upgrade.
func (b *Backend) waitReady(ctx context.Context, id, digest string) string {
	deadline := time.Now().Add(b.ReadyTimeout)
	for {
		inspected, err := b.Engine.Inspect(ctx, id)
		if err == nil && (exited(inspected) || (digest != "" && restarted(inspected))) {
			return ReasonStartFailed
		}
		if err == nil && running(inspected) && b.ready(ctx, id) {
			if digest != "" && !b.runsDigest(ctx, inspected, digest) {
				return ReasonVersionMismatch
			}
			return ""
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

// succeed records the digest and version installed, removes the previous
// container and names the new image in the .env, so that the next
// `docker compose up` keeps it.
func (b *Backend) succeed(ctx context.Context, log *slog.Logger, previousID string, attempt state.Attempt) (string, string) {
	image := attempt.Image
	if b.Store != nil {
		if err := b.Store.RecordInstalled(digestIn(image), attempt.Version); err != nil {
			// The upgrade itself went through; the running version is then
			// read from the image's label.
			log.Error("updater.installed_not_recorded", "error", err.Error())
		}
	}
	if previousID != "" {
		if err := b.Engine.Remove(ctx, previousID); err != nil && !IsNotFound(err) {
			log.Warn("updater.docker_remove_previous", "error", err.Error())
		}
	}
	if b.EnvFile != "" {
		if err := WriteImage(b.EnvFile, image, b.StateDir); err != nil {
			// The upgrade itself went through; a later `docker compose up`
			// would start the image the .env names.
			log.Error("updater.env_not_written", "error", err.Error())
		}
	}
	log.Info("updater.docker_switched", "image", image)
	return state.Succeeded, ""
}

// rollBack removes the new container, gives the previous one its name back
// and starts it. The reason is given with rolling_back already: the
// previous version records it when it starts, before the rollback ends.
func (b *Backend) rollBack(ctx context.Context, log *slog.Logger, previousID, newID, name, reason string, progress func(string, string)) (string, string) {
	if ctx.Err() != nil {
		// The updater is stopping: no rollback is started, and the attempt
		// is left to Resume, which reads what the Engine shows.
		log.Warn("updater.docker_stopped", "reason", reason)
		return state.Failed, ReasonInterrupted
	}
	progress(state.RollingBack, reason)
	if newID != "" {
		if err := b.Engine.Stop(ctx, newID, b.StopTimeout); err != nil && !IsNotFound(err) {
			log.Warn("updater.docker_stop_new", "error", err.Error())
		}
		if err := b.Engine.Remove(ctx, newID); err != nil && !IsNotFound(err) {
			log.Error("updater.docker_remove_new", "error", err.Error())
			return state.Failed, ReasonRollbackNotReady
		}
	}
	return b.restartPrevious(ctx, log, previousID, name, reason, reason, progress)
}

// restartPrevious names the previous container back and starts it. reason
// is the attempt's reason once it is ready; failReason the one when it was
// stopped before anything changed.
func (b *Backend) restartPrevious(ctx context.Context, log *slog.Logger, previousID, name, reason, failReason string, progress func(string, string)) (string, string) {
	if ctx.Err() != nil {
		log.Warn("updater.docker_stopped", "reason", failReason)
		return state.Failed, ReasonInterrupted
	}
	if inspected, err := b.Engine.Inspect(ctx, previousID); err == nil && containerName(inspected) != name {
		if err := b.Engine.Rename(ctx, previousID, name); err != nil {
			log.Error("updater.docker_rename_back", "error", err.Error())
			return state.Failed, ReasonRollbackNotReady
		}
	}
	if err := b.Engine.Start(ctx, previousID); err != nil {
		log.Error("updater.docker_start_previous", "error", err.Error())
		return state.Failed, ReasonRollbackNotReady
	}
	if reason == "" {
		// Nothing was switched: PerchTail runs as before.
		if b.waitReady(ctx, previousID, "") != "" {
			return state.Failed, ReasonRollbackNotReady
		}
		return state.Failed, failReason
	}
	if b.waitReady(ctx, previousID, "") != "" {
		log.Error("updater.docker_rollback_not_ready")
		return state.Failed, ReasonRollbackNotReady
	}
	return state.RolledBack, reason
}

// Resume finishes a switch the updater's restart interrupted, from what
// the Engine shows: a ready new version is kept, anything else is rolled
// back to the previous container.
func (b *Backend) Resume(ctx context.Context, attempt state.Attempt, progress func(string, string)) (string, string) {
	log := b.Log.With("attempt_id", attempt.ID)
	found, err := b.find(ctx)
	if err != nil {
		log.Error("updater.docker_layout", "error", err.Error())
		return state.Failed, ReasonUnsupportedLayout
	}
	if found.previous == nil {
		// The previous container is gone: either the switch succeeded and
		// only the .env was left, or it never stopped anything.
		if found.current == nil {
			return state.Failed, ReasonUnsupportedLayout
		}
		if inspected, err := b.Engine.Inspect(ctx, found.current.ID); err == nil && running(inspected) &&
			b.runsDigest(ctx, inspected, digestIn(attempt.Image)) && b.ready(ctx, found.current.ID) {
			return b.succeed(ctx, log, "", attempt)
		}
		// Stopped before it was set aside: started again as it was.
		return b.restartPrevious(ctx, log, found.current.ID, found.current.Name(), "", ReasonInterrupted, progress)
	}
	previous, err := b.Engine.Inspect(ctx, found.previous.ID)
	if err != nil {
		return state.Failed, ReasonRollbackNotReady
	}
	name := strings.TrimSuffix(containerName(previous), PreviousSuffix)
	if found.current == nil {
		return b.restartPrevious(ctx, log, found.previous.ID, name, ReasonStartFailed, ReasonStartFailed, progress)
	}
	progress(state.HealthCheck, "")
	if reason := b.waitReady(ctx, found.current.ID, digestIn(attempt.Image)); reason != "" {
		return b.rollBack(ctx, log, found.previous.ID, found.current.ID, name, reason, progress)
	}
	return b.succeed(ctx, log, found.previous.ID, attempt)
}

// ProjectOf reads the Compose project of the container this process runs
// in, from its hostname, which the Engine sets to the container's id.
func ProjectOf(ctx context.Context, engine Engine) (string, error) {
	hostname, err := os.Hostname()
	if err != nil {
		return "", err
	}
	inspected, err := engine.Inspect(ctx, hostname)
	if err != nil {
		return "", fmt.Errorf("the updater's own container can't be inspected (set UPDATER_COMPOSE_PROJECT): %w", err)
	}
	config, _ := inspected["Config"].(map[string]any)
	labels, _ := config["Labels"].(map[string]any)
	project, _ := labels[ProjectLabel].(string)
	if project == "" {
		return "", errors.New("the updater doesn't run in a Compose project (set UPDATER_COMPOSE_PROJECT)")
	}
	return project, nil
}
