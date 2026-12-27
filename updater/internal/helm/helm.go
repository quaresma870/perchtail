// Package helm runs the helm binary for the Kubernetes backend: the
// release's history, the one user value the backend reads (image.tag), an
// upgrade from a verified chart package, and a rollback to a revision. The
// binary is run without a shell and with fixed arguments; its own cache,
// configuration and data live in a folder of the process's own, and its
// output never goes to the log whole.
package helm

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Size limits of what is kept of the binary's output.
const (
	maxStdout = 4 << 20
	maxStderr = 64 << 10
	// maxErrorLine is how much of an error's first line is kept.
	maxErrorLine = 200
)

// Timeout bounds one run of the binary. No command waits for the pods
// (--wait is never given), so each one ends once the API server answered.
const Timeout = 5 * time.Minute

// ErrNotFound is a release Helm doesn't know in the namespace.
var ErrNotFound = errors.New("helm: release not found")

// Error is a failed run: the subcommand and the first line of what it
// wrote on its standard error, cut short, never more.
type Error struct {
	Command string
	Line    string
}

func (e *Error) Error() string { return "helm " + e.Command + ": " + e.Line }

// Revision is one revision of a release, as `helm history` lists it.
type Revision struct {
	Revision   int    `json:"revision"`
	Status     string `json:"status"`
	Chart      string `json:"chart"`
	AppVersion string `json:"app_version"`
	// Description is helm's own, such as "Rollback to 4"; never logged.
	Description string `json:"description"`
}

// The statuses of a revision the backend acts on.
const (
	StatusDeployed = "deployed"
	// A revision whose status starts with this was being installed,
	// upgraded or rolled back when its helm process stopped.
	StatusPendingPrefix = "pending-"
)

var (
	// releaseName is a Helm release name (DNS-1123 label, at most 53
	// characters): never something helm could read as an option.
	releaseName = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]{0,51}[a-z0-9])?$`)
	namespace   = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$`)
	digest      = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
	version     = regexp.MustCompile(`^[0-9]+\.[0-9]+\.[0-9]+$`)
)

// ValidRelease reports whether name is a Helm release name.
func ValidRelease(name string) bool { return releaseName.MatchString(name) }

// ValidNamespace reports whether name is a Kubernetes namespace name.
func ValidNamespace(name string) bool { return namespace.MatchString(name) }

// Runner runs the helm binary on one namespace.
type Runner struct {
	Binary    string
	Namespace string
	home      string
}

// NewRunner returns a runner of binary on namespace, with HELM_CACHE_HOME,
// HELM_CONFIG_HOME and HELM_DATA_HOME in a new folder of the process's own
// (0700), removed by Close.
func NewRunner(binary, ns string) (*Runner, error) {
	if !ValidNamespace(ns) {
		return nil, fmt.Errorf("%q isn't a namespace name", ns)
	}
	if !filepath.IsAbs(binary) {
		return nil, fmt.Errorf("the helm binary must be named by an absolute path, not %q", binary)
	}
	home, err := os.MkdirTemp("", "perchtail-updater-helm-")
	if err != nil {
		return nil, err
	}
	for _, sub := range []string{"cache", "config", "data"} {
		if err := os.Mkdir(filepath.Join(home, sub), 0o700); err != nil {
			_ = os.RemoveAll(home)
			return nil, err
		}
	}
	return &Runner{Binary: binary, Namespace: ns, home: home}, nil
}

// Close removes the runner's folder.
func (r *Runner) Close() error { return os.RemoveAll(r.home) }

// env is the binary's whole environment: what it needs to reach the API
// server from the pod, and its own folders. Nothing else of the updater's
// environment is passed on.
func (r *Runner) env() []string {
	env := []string{
		"HOME=" + r.home,
		"HELM_CACHE_HOME=" + filepath.Join(r.home, "cache"),
		"HELM_CONFIG_HOME=" + filepath.Join(r.home, "config"),
		"HELM_DATA_HOME=" + filepath.Join(r.home, "data"),
	}
	for _, name := range []string{"KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT", "PATH"} {
		if value, ok := os.LookupEnv(name); ok {
			env = append(env, name+"="+value)
		}
	}
	return env
}

// limited keeps at most max bytes of what is written to it and drops the
// rest, so a run never fails for its output's size.
type limited struct {
	buf bytes.Buffer
	max int
}

func (l *limited) Write(p []byte) (int, error) {
	if room := l.max - l.buf.Len(); room > 0 {
		l.buf.Write(p[:min(room, len(p))])
	}
	return len(p), nil
}

// firstLine is the first non-empty line of text, cut to maxErrorLine.
func firstLine(text string) string {
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		if len(line) > maxErrorLine {
			line = line[:maxErrorLine] + "…"
		}
		return line
	}
	return "no error message"
}

func (r *Runner) run(ctx context.Context, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(ctx, Timeout)
	defer cancel()
	// #nosec G204 -- the binary is the operator's UPDATER_HELM, an absolute
	// path, run without a shell; every argument is a fixed word or a value
	// checked against a strict pattern (release, namespace, revision,
	// digest, version) or the chart's path in the state folder.
	command := exec.CommandContext(ctx, r.Binary, args...)
	command.Env = r.env()
	command.Dir = r.home
	stdout := &limited{max: maxStdout}
	stderr := &limited{max: maxStderr}
	command.Stdout, command.Stderr = stdout, stderr
	if err := command.Run(); err != nil {
		text := stderr.buf.String()
		if strings.Contains(text, "release: not found") {
			return nil, ErrNotFound
		}
		if text == "" && ctx.Err() != nil {
			text = ctx.Err().Error()
		}
		return nil, &Error{Command: args[0], Line: firstLine(text)}
	}
	return stdout.buf.Bytes(), nil
}

// Version is the binary's version, for the log.
func (r *Runner) Version(ctx context.Context) (string, error) {
	out, err := r.run(ctx, "version", "--short")
	if err != nil {
		return "", err
	}
	return firstLine(string(out)), nil
}

// History is the release's last revisions, oldest first; ErrNotFound when
// the namespace has no such release.
func (r *Runner) History(ctx context.Context, release string) ([]Revision, error) {
	if !ValidRelease(release) {
		return nil, fmt.Errorf("%q isn't a release name", release)
	}
	out, err := r.run(ctx, "history", release, "-n", r.Namespace, "--max", "20", "-o", "json")
	if err != nil {
		return nil, err
	}
	var revisions []Revision
	if err := json.Unmarshal(out, &revisions); err != nil {
		return nil, errors.New("helm history: the answer isn't the list expected")
	}
	return revisions, nil
}

// ImageTag is the image.tag the release's user-supplied values set, or ""
// when they set none. No other value is kept or returned.
func (r *Runner) ImageTag(ctx context.Context, release string) (string, error) {
	if !ValidRelease(release) {
		return "", fmt.Errorf("%q isn't a release name", release)
	}
	out, err := r.run(ctx, "get", "values", release, "-n", r.Namespace, "-o", "json")
	if err != nil {
		return "", err
	}
	var values struct {
		Image *struct {
			Tag json.RawMessage `json:"tag"`
		} `json:"image"`
	}
	if err := json.Unmarshal(out, &values); err != nil {
		return "", errors.New("helm get values: the answer isn't a JSON object")
	}
	if values.Image == nil || len(values.Image.Tag) == 0 || string(values.Image.Tag) == "null" {
		return "", nil
	}
	var tag string
	if err := json.Unmarshal(values.Image.Tag, &tag); err != nil {
		// A number or anything else: never the release's version.
		return string(values.Image.Tag), nil
	}
	return tag, nil
}

// Upgrade upgrades the release to the chart package at chartPath, with the
// chart's defaults and the release's user-supplied values, and the image
// pinned to its verified digest and version. It never waits for the pods.
func (r *Runner) Upgrade(ctx context.Context, release, chartPath, imageDigest, imageVersion string) error {
	switch {
	case !ValidRelease(release):
		return fmt.Errorf("%q isn't a release name", release)
	case !filepath.IsAbs(chartPath):
		return errors.New("the chart's path isn't absolute")
	case !digest.MatchString(imageDigest):
		return errors.New("the image digest isn't a sha256 digest")
	case !version.MatchString(imageVersion):
		return errors.New("the version isn't X.Y.Z")
	}
	_, err := r.run(ctx, "upgrade", release, chartPath, "-n", r.Namespace,
		"--reset-then-reuse-values", "--set", "image.digest="+imageDigest, "--set", "image.tag="+imageVersion)
	return err
}

// Rollback rolls the release back to revision.
func (r *Runner) Rollback(ctx context.Context, release string, revision int) error {
	if !ValidRelease(release) {
		return fmt.Errorf("%q isn't a release name", release)
	}
	if revision < 1 {
		return errors.New("no revision to roll back to")
	}
	_, err := r.run(ctx, "rollback", release, strconv.Itoa(revision), "-n", r.Namespace)
	return err
}
