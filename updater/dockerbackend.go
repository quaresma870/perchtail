package main

import (
	"context"
	"fmt"
	"strconv"
	"time"

	"github.com/quaresma870/perchtail/updater/internal/api"
	"github.com/quaresma870/perchtail/updater/internal/docker"
)

func init() {
	backends["docker"] = newDockerBackend
}

// readyTimeout is PERCHTAIL_UPDATER_READY_TIMEOUT: the minutes a started
// version has to be ready, 15 by default, from 2 to 60.
func readyTimeout() (time.Duration, error) {
	raw := env("PERCHTAIL_UPDATER_READY_TIMEOUT", "15")
	minutes, err := strconv.Atoi(raw)
	if err != nil || minutes < 2 || minutes > 60 {
		return 0, fmt.Errorf("PERCHTAIL_UPDATER_READY_TIMEOUT must be a number of minutes from 2 to 60, not %q", raw)
	}
	return time.Duration(minutes) * time.Minute, nil
}

func newDockerBackend(deps backendDeps) (api.Backend, error) {
	logger, stateDir := deps.logger, deps.stateDir
	timeout, err := readyTimeout()
	if err != nil {
		return nil, err
	}
	engine := docker.NewClient(env("UPDATER_DOCKER_SOCKET", "/var/run/docker.sock"))
	project := env("UPDATER_COMPOSE_PROJECT", "")
	if project == "" {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		project, err = docker.ProjectOf(ctx, engine)
		if err != nil {
			return nil, err
		}
	}
	envFile := env("UPDATER_ENV_FILE", "/compose/.env")
	// A .env write the updater's stop cut short is finished before anything
	// else; it never stops the updater from starting.
	docker.FinishEnvWrite(stateDir, envFile, logger)
	return &docker.Backend{
		Engine:       engine,
		Project:      project,
		Service:      env("UPDATER_SERVICE", "perchtail"),
		EnvFile:      envFile,
		StateDir:     stateDir,
		Store:        deps.store,
		ReadyTimeout: timeout,
		Poll:         5 * time.Second,
		StopTimeout:  30 * time.Second,
		Log:          logger,
	}, nil
}
