// The PerchTail updater: the only component allowed to replace PerchTail's
// version. PerchTail asks it, over its API v1 and with a shared token, to
// prepare a version, switch and cancel (docs/updater.md); the updater checks
// the release itself and decides the image.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/sigstore/sigstore-go/pkg/root"
	"github.com/sigstore/sigstore-go/pkg/tuf"

	"github.com/quaresma870/perchtail/updater/internal/api"
	"github.com/quaresma870/perchtail/updater/internal/state"
	"github.com/quaresma870/perchtail/updater/internal/verify"
)

// Set at build time (-ldflags "-X main.version=...").
var version = "dev"

// backendDeps is what a backend is made with: the state folder, already
// created, the state file and the release checks.
type backendDeps struct {
	logger   *slog.Logger
	stateDir string
	store    *state.Store
	source   *verify.Source
}

// backends are the kinds of install this build can upgrade, by the name
// UPDATER_BACKEND gives.
var backends = map[string]func(deps backendDeps) (api.Backend, error){}

type config struct {
	listen   string
	stateDir string
	backend  string
	token    []byte
	// resetState is UPDATER_RESET_STATE: set aside a state file whose MAC
	// isn't right (docs/updater.md).
	resetState bool
}

func env(name, fallback string) string {
	if value := strings.TrimSpace(os.Getenv(name)); value != "" {
		return value
	}
	return fallback
}

func loadConfig() (config, error) {
	c := config{
		listen:   env("UPDATER_LISTEN", ":8080"),
		stateDir: env("UPDATER_STATE_DIR", "/var/lib/perchtail-updater"),
		backend:  env("UPDATER_BACKEND", "docker"),
	}
	reset, err := strconv.ParseBool(env("UPDATER_RESET_STATE", "false"))
	if err != nil {
		return c, fmt.Errorf("UPDATER_RESET_STATE must be true or false, not %q", os.Getenv("UPDATER_RESET_STATE"))
	}
	c.resetState = reset
	file := env("UPDATER_TOKEN_FILE", "")
	if file == "" {
		return c, errors.New("UPDATER_TOKEN_FILE must name the file holding the token PerchTail sends")
	}
	raw, err := os.ReadFile(file) // #nosec G304 -- the operator's UPDATER_TOKEN_FILE
	if err != nil {
		return c, fmt.Errorf("UPDATER_TOKEN_FILE can't be read: %w", err)
	}
	c.token = []byte(strings.TrimRight(string(raw), "\r\n"))
	if len(c.token) < 32 {
		return c, errors.New("the token must be at least 32 characters (openssl rand -base64 32)")
	}
	return c, nil
}

// trustedRoot is Sigstore's trusted root, from its TUF repository (the
// initial root is embedded in sigstore-go), cached in the state volume.
func trustedRoot(stateDir string) func(context.Context) (root.TrustedMaterial, error) {
	var (
		mu   sync.Mutex
		live *root.LiveTrustedRoot
	)
	return func(context.Context) (root.TrustedMaterial, error) {
		mu.Lock()
		defer mu.Unlock()
		if live != nil {
			return live, nil
		}
		options := tuf.DefaultOptions().WithCachePath(filepath.Join(stateDir, "tuf"))
		trusted, err := root.NewLiveTrustedRoot(options)
		if err != nil {
			return nil, err
		}
		live = trusted
		return live, nil
	}
}

func run(logger *slog.Logger) error {
	c, err := loadConfig()
	if err != nil {
		return err
	}
	makeBackend, ok := backends[c.backend]
	if !ok {
		return fmt.Errorf("UPDATER_BACKEND %q isn't one this build supports", c.backend)
	}
	if err := os.MkdirAll(c.stateDir, 0o700); err != nil {
		return err
	}
	// The state file's MAC is keyed by the token (state.StateKey).
	store, err := state.Open(c.stateDir, c.token, nil)
	if err != nil {
		return err
	}
	source, err := verify.NewSource(trustedRoot(c.stateDir))
	if err != nil {
		return err
	}
	backend, err := makeBackend(backendDeps{logger: logger, stateDir: c.stateDir, store: store, source: source})
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	server := &api.Server{
		Token:      c.token,
		Store:      store,
		Backend:    backend,
		Releases:   source,
		Keys:       source.Keys,
		Version:    version,
		TestBuild:  verify.TestBuild,
		ResetState: c.resetState,
		Log:        logger,
		Context:    ctx,
	}
	httpServer := &http.Server{
		Addr:              c.listen,
		Handler:           server.Handler(),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      30 * time.Second,
		MaxHeaderBytes:    16 << 10,
	}
	if verify.TestBuild {
		logger.Warn("updater.test_build",
			"message", "test build (updater_testkeys): trusts a test release key and doesn't check cosign signatures; never use it to upgrade a real install")
	}
	server.Resume()
	logger.Info("updater.started", "version", version, "backend", backend.Name(), "listen", c.listen)
	errs := make(chan error, 1)
	go func() { errs <- httpServer.ListenAndServe() }()
	select {
	case err := <-errs:
		return err
	case <-ctx.Done():
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_ = httpServer.Shutdown(shutdown)
	server.Wait()
	return nil
}

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(logger); err != nil {
		logger.Error("updater.stopped", "error", err.Error())
		os.Exit(1)
	}
}
