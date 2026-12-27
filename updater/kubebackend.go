package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/quaresma870/perchtail/updater/internal/api"
	"github.com/quaresma870/perchtail/updater/internal/helm"
	"github.com/quaresma870/perchtail/updater/internal/kube"
)

func init() {
	backends["kubernetes"] = newKubeBackend
}

// podNamespace is the namespace of the pod the updater runs in.
func podNamespace() (string, error) {
	raw, err := os.ReadFile(filepath.Join(kube.ServiceAccountDir, "namespace"))
	if err != nil {
		return "", fmt.Errorf("the pod's namespace can't be read (set UPDATER_NAMESPACE): %w", err)
	}
	return strings.TrimSpace(string(raw)), nil
}

func newKubeBackend(deps backendDeps) (api.Backend, error) {
	release := env("UPDATER_HELM_RELEASE", "")
	if release == "" {
		return nil, errors.New("UPDATER_HELM_RELEASE must name the Helm release of PerchTail's chart that the updater upgrades")
	}
	if !helm.ValidRelease(release) {
		return nil, fmt.Errorf("UPDATER_HELM_RELEASE %q isn't a Helm release name", release)
	}
	namespace := env("UPDATER_NAMESPACE", "")
	if namespace == "" {
		var err error
		if namespace, err = podNamespace(); err != nil {
			return nil, err
		}
	}
	if !helm.ValidNamespace(namespace) {
		return nil, fmt.Errorf("UPDATER_NAMESPACE %q isn't a namespace name", namespace)
	}
	gitops, err := strconv.ParseBool(env("UPDATER_GITOPS", "false"))
	if err != nil {
		return nil, fmt.Errorf("UPDATER_GITOPS must be true or false, not %q", os.Getenv("UPDATER_GITOPS"))
	}
	timeout, err := readyTimeout()
	if err != nil {
		return nil, err
	}
	client, err := kube.NewInCluster()
	if err != nil {
		return nil, err
	}
	runner, err := helm.NewRunner(env("UPDATER_HELM", "/usr/local/bin/helm"), namespace)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if helmVersion, err := runner.Version(ctx); err != nil {
		deps.logger.Warn("updater.helm_unavailable", "error", err.Error())
	} else {
		deps.logger.Info("updater.helm", "version", helmVersion)
	}
	return &kube.Backend{
		API:          client,
		Helm:         runner,
		Charts:       deps.source,
		Record:       deps.store.Update,
		Namespace:    namespace,
		Release:      release,
		GitOps:       gitops,
		StateDir:     deps.stateDir,
		ReadyTimeout: timeout,
		Poll:         5 * time.Second,
		Log:          deps.logger,
	}, nil
}
