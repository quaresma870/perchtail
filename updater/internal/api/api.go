// Package api is the updater's HTTP API v1 (docs/updater.md): what
// PerchTail may ask, with a bearer token. PerchTail only ever sends a
// version; the updater reads the running version itself, checks the
// release, and decides the image.
package api

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/quaresma870/perchtail/updater/internal/jsonstrict"
	"github.com/quaresma870/perchtail/updater/internal/state"
	"github.com/quaresma870/perchtail/updater/internal/verify"
)

// MaxBody is the largest request body accepted.
const MaxBody = 1 << 10

// Backend swaps PerchTail's version on one kind of install.
type Backend interface {
	// Name is the install kind PerchTail compares with PERCHTAIL_INSTALL.
	Name() string
	// Install says whether this install can be upgraded by the updater, and
	// the reason when it can't; checked before an attempt starts. level is
	// the level at which the backend logs why it can't: DEBUG for a status
	// request, which PerchTail repeats, WARN before an attempt.
	Install(ctx context.Context, level slog.Level) (supported bool, reason string)
	// Current is the running PerchTail's version and image digest.
	Current(ctx context.Context) (version, digest string, err error)
	// Prepare gets the verified release ready, before anything stops: on
	// Docker, it pulls the image by digest. attempt is the attempt as saved,
	// with the image and key of verified.
	Prepare(ctx context.Context, attempt state.Attempt, verified verify.Verified) error
	// Switch stops PerchTail, starts the image, waits for it to be ready
	// with the expected version, and rolls back if it isn't. progress
	// reports each state and step on the way. It returns the final state
	// (succeeded, rolled_back or failed) and the reason.
	Switch(ctx context.Context, attempt state.Attempt, progress func(state, step string)) (string, string)
	// Resume finishes an attempt the updater's restart interrupted after
	// the switch started.
	Resume(ctx context.Context, attempt state.Attempt, progress func(state, step string)) (string, string)
}

// Releases checks a release before it is installed (verify.Source).
type Releases interface {
	Release(ctx context.Context, version string) (verify.Verified, error)
}

// Server answers the API.
type Server struct {
	Token    []byte
	Store    *state.Store
	Backend  Backend
	Releases Releases
	Keys     []verify.Key
	Version  string // the updater's own
	// TestBuild says, in GET /v1/status, that this is a test build.
	TestBuild bool
	// ResetState is UPDATER_RESET_STATE: at the start, a state whose MAC
	// isn't right, or an unsigned one with an attempt under way, is set
	// aside and a new one begun (Resume).
	ResetState bool
	Log        *slog.Logger
	// Context of the work started by requests: cancelled at shutdown.
	Context context.Context

	mu      sync.Mutex
	working sync.WaitGroup
}

// Handler is the API's routes.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/status", s.status)
	mux.HandleFunc("POST /v1/upgrades", s.start)
	mux.HandleFunc("POST /v1/upgrades/{id}/switch", s.switchTo)
	mux.HandleFunc("POST /v1/upgrades/{id}/cancel", s.cancel)
	return s.authorized(mux)
}

// Wait waits for the work started by requests to end.
func (s *Server) Wait() { s.working.Wait() }

func (s *Server) authorized(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		header := r.Header.Get("Authorization")
		token, ok := strings.CutPrefix(header, "Bearer ")
		if !ok || len(s.Token) == 0 || subtle.ConstantTimeCompare([]byte(token), s.Token) != 1 {
			answer(w, http.StatusUnauthorized, map[string]string{"error": "unauthorized"})
			return
		}
		next.ServeHTTP(w, r)
	})
}

func answer(w http.ResponseWriter, code int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(body)
}

func refuse(w http.ResponseWriter, code int, reason string) {
	answer(w, code, map[string]string{"error": reason})
}

// readBody reads a strict JSON body into v: at most MaxBody bytes, no
// unknown field, each key once and spelt exactly, one value.
func readBody(r *http.Request, v any) error {
	raw, err := io.ReadAll(io.LimitReader(r.Body, MaxBody+1))
	if err != nil || len(raw) > MaxBody {
		return errors.New("body too large")
	}
	if len(bytes.TrimSpace(raw)) == 0 {
		raw = []byte("{}")
	}
	return jsonstrict.Decode(raw, v)
}

type statusAnswer struct {
	UpdaterVersion  string         `json:"updater_version"`
	Backend         string         `json:"backend"`
	CurrentVersion  string         `json:"current_version"`
	CurrentDigest   string         `json:"current_digest"`
	Keys            []string       `json:"keys"`
	AttemptsLeft24h int            `json:"attempts_left_24h"`
	Install         installAnswer  `json:"install"`
	Attempt         *attemptAnswer `json:"attempt"`
	// Only in a test build (updater_testkeys).
	TestBuild bool `json:"test_build,omitempty"`
	// Only when the state file's MAC isn't right: nothing is resumed or
	// started until the state is reset (UPDATER_RESET_STATE).
	StateUntrusted bool `json:"state_untrusted,omitempty"`
}

// installAnswer says whether the install can be upgraded by the updater.
type installAnswer struct {
	Supported bool    `json:"supported"`
	Reason    *string `json:"reason"`
}

type attemptAnswer struct {
	ID         string  `json:"id"`
	Version    string  `json:"version"`
	State      string  `json:"state"`
	Step       *string `json:"step"`
	StartedAt  string  `json:"started_at"`
	FinishedAt *string `json:"finished_at"`
	Result     *string `json:"result"`
	Reason     *string `json:"reason"`
	Key        *string `json:"key"`
}

func optional(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func publicAttempt(a *state.Attempt) *attemptAnswer {
	if a == nil {
		return nil
	}
	out := &attemptAnswer{
		ID:        a.ID,
		Version:   a.Version,
		State:     a.State,
		Step:      optional(a.Step),
		StartedAt: a.StartedAt.UTC().Format("2006-01-02T15:04:05Z07:00"),
		Result:    optional(a.Result),
		Reason:    optional(a.Reason),
		Key:       optional(a.Key),
	}
	if a.FinishedAt != nil {
		finished := a.FinishedAt.UTC().Format("2006-01-02T15:04:05Z07:00")
		out.FinishedAt = &finished
	}
	return out
}

func (s *Server) status(w http.ResponseWriter, r *http.Request) {
	version, digest, err := s.Backend.Current(r.Context())
	if err != nil {
		s.Log.Warn("updater.current_unknown", "error", err.Error())
	}
	keys := make([]string, 0, len(s.Keys))
	for _, key := range s.Keys {
		keys = append(keys, key.Fingerprint())
	}
	supported, reason := s.Backend.Install(r.Context(), slog.LevelDebug)
	answer(w, http.StatusOK, statusAnswer{
		Install:         installAnswer{Supported: supported, Reason: optional(reason)},
		UpdaterVersion:  s.Version,
		Backend:         s.Backend.Name(),
		CurrentVersion:  version,
		CurrentDigest:   digest,
		Keys:            keys,
		AttemptsLeft24h: s.Store.AttemptsLeft(),
		Attempt:         publicAttempt(s.Store.Current()),
		TestBuild:       s.TestBuild,
		StateUntrusted:  s.untrusted(),
	})
}

// untrusted reports a state file whose MAC isn't right: no attempt is
// started, switched, cancelled or resumed.
func (s *Server) untrusted() bool { return s.Store.Trust() == state.Untrusted }

func newID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	h := hex.EncodeToString(b[:])
	return h[0:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:32]
}

func (s *Server) start(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Version string `json:"version"`
	}
	if err := readBody(r, &body); err != nil || body.Version == "" {
		refuse(w, http.StatusBadRequest, "invalid_body")
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.untrusted() {
		refuse(w, http.StatusConflict, stateUntrusted)
		return
	}
	// An install the updater can't upgrade is refused before anything is
	// downloaded.
	if supported, reason := s.Backend.Install(r.Context(), slog.LevelWarn); !supported {
		if reason == "" {
			reason = "unsupported_layout"
		}
		refuse(w, http.StatusConflict, reason)
		return
	}
	current, _, err := s.Backend.Current(r.Context())
	if err != nil {
		s.Log.Error("updater.current_unknown", "error", err.Error())
		refuse(w, http.StatusConflict, "current_unknown")
		return
	}
	target, refusal := verify.CheckTarget(body.Version, current)
	if refusal != "" {
		reason := string(refusal)
		if refusal == verify.NotARelease {
			reason = string(verify.NotFinal)
		}
		refuse(w, http.StatusConflict, reason)
		return
	}
	attempt, err := s.Store.Begin(newID(), target)
	switch {
	case errors.Is(err, state.ErrBusy):
		refuse(w, http.StatusConflict, "busy")
		return
	case errors.Is(err, state.ErrRateLimited):
		refuse(w, http.StatusConflict, "rate_limited")
		return
	case errors.Is(err, state.ErrUntrusted):
		refuse(w, http.StatusConflict, stateUntrusted)
		return
	case err != nil:
		s.Log.Error("updater.state_failed", "error", err.Error())
		refuse(w, http.StatusInternalServerError, "state_failed")
		return
	}
	s.Log.Info("updater.attempt", "attempt_id", attempt.ID, "state", attempt.State, "version", target)
	s.working.Add(1)
	go func() {
		defer s.working.Done()
		s.prepare(*attempt)
	}()
	answer(w, http.StatusAccepted, map[string]string{"id": attempt.ID})
}

// transition moves the attempt to a state, unless it was cancelled or
// ended meanwhile; it logs each change. false when it didn't move.
func (s *Server) transition(id, from, to, step string, change func(*state.Attempt)) bool {
	moved := false
	updated, err := s.Store.Update(id, func(a *state.Attempt) {
		if from != "" && a.State != from {
			return
		}
		a.State, a.Step = to, step
		if change != nil {
			change(a)
		}
		moved = true
	})
	if err != nil {
		s.Log.Error("updater.state_failed", "attempt_id", id, "error", err.Error())
		return false
	}
	if moved {
		s.Log.Info("updater.attempt", "attempt_id", id, "state", updated.State, "step", updated.Step,
			"reason", updated.Reason)
	}
	return moved
}

func (s *Server) end(id, from, final, reason string) bool {
	return s.transition(id, from, final, "", func(a *state.Attempt) {
		a.Result, a.Reason = final, reason
	})
}

func (s *Server) prepare(attempt state.Attempt) {
	ctx := s.Context
	verified, err := s.Releases.Release(ctx, attempt.Version)
	if err != nil {
		reason := verify.ReasonDownload
		var refusal *verify.Error
		if errors.As(err, &refusal) {
			reason = refusal.Reason
		}
		s.Log.Warn("updater.release_refused", "attempt_id", attempt.ID, "error", err.Error())
		s.end(attempt.ID, state.Preparing, state.Failed, reason)
		return
	}
	s.Log.Info("updater.release_verified", "attempt_id", attempt.ID, "version", verified.Version,
		"digest", verified.Digest, "key", verified.Key, "cosign", verified.Cosign)
	if !s.transition(attempt.ID, state.Preparing, state.Preparing, "download", func(a *state.Attempt) {
		a.Key, a.Image = verified.Key, verified.Image
	}) {
		return
	}
	prepared := s.Store.Current()
	if prepared == nil || prepared.ID != attempt.ID {
		return
	}
	if err := s.Backend.Prepare(ctx, *prepared, verified); err != nil {
		// A check the backend makes of its own (a chart) keeps its reason;
		// anything else is a failed pull.
		var refusal *verify.Error
		if errors.As(err, &refusal) {
			s.Log.Warn("updater.release_refused", "attempt_id", attempt.ID, "error", err.Error())
			s.end(attempt.ID, state.Preparing, state.Failed, refusal.Reason)
			return
		}
		s.Log.Warn("updater.pull_failed", "attempt_id", attempt.ID, "error", err.Error())
		s.end(attempt.ID, state.Preparing, state.Failed, "pull_failed")
		return
	}
	s.transition(attempt.ID, state.Preparing, state.Ready, "", nil)
}

func (s *Server) current(w http.ResponseWriter, r *http.Request) (*state.Attempt, bool) {
	if s.untrusted() {
		refuse(w, http.StatusConflict, stateUntrusted)
		return nil, false
	}
	attempt := s.Store.Current()
	if attempt == nil || attempt.ID != r.PathValue("id") {
		refuse(w, http.StatusNotFound, "not_found")
		return nil, false
	}
	if err := readBody(r, &struct{}{}); err != nil {
		refuse(w, http.StatusBadRequest, "invalid_body")
		return nil, false
	}
	return attempt, true
}

func (s *Server) switchTo(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	attempt, ok := s.current(w, r)
	if !ok {
		return
	}
	if attempt.State != state.Ready || !s.transition(attempt.ID, state.Ready, state.Switching, "stop", nil) {
		refuse(w, http.StatusConflict, "not_ready")
		return
	}
	switching := s.Store.Current()
	s.working.Add(1)
	go func() {
		defer s.working.Done()
		s.finish(*switching, s.Backend.Switch)
	}()
	answer(w, http.StatusAccepted, map[string]string{})
}

// finish runs the switch or its resumption and records how it ended. When
// the updater is stopped meanwhile (SIGINT, SIGTERM), nothing more is
// recorded: the attempt stays active, at the state and step it had
// reached, for Resume at the next start.
func (s *Server) finish(attempt state.Attempt, run func(context.Context, state.Attempt, func(string, string)) (string, string)) {
	progress := func(to, step string) {
		if s.Context.Err() != nil {
			return
		}
		if to == state.RollingBack {
			// rolling_back has no steps: the second value is why, the
			// attempt's reason from then on.
			s.transition(attempt.ID, "", to, "", func(a *state.Attempt) { a.Reason = step })
			return
		}
		s.transition(attempt.ID, "", to, step, nil)
	}
	final, reason := run(s.Context, attempt, progress)
	if s.Context.Err() != nil {
		s.Log.Warn("updater.attempt_left_for_resume", "attempt_id", attempt.ID)
		return
	}
	s.end(attempt.ID, "", final, reason)
}

func (s *Server) cancel(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	attempt, ok := s.current(w, r)
	if !ok {
		return
	}
	if attempt.State != state.Preparing && attempt.State != state.Ready {
		refuse(w, http.StatusConflict, "not_cancellable")
		return
	}
	if !s.end(attempt.ID, attempt.State, state.Cancelled, "cancelled") {
		refuse(w, http.StatusConflict, "not_cancellable")
		return
	}
	answer(w, http.StatusAccepted, map[string]string{})
}

// stateUntrusted is the refusal of anything that would change a state whose
// MAC isn't right.
const stateUntrusted = "state_untrusted"

// reasonInterrupted ends an attempt the updater can't continue.
const reasonInterrupted = "interrupted"

// Recoverer is a backend that can put back an install a switch left half
// done from the install alone, without the attempt: after a reset of the
// state, whose attempt is never trusted.
type Recoverer interface {
	RecoverPending(ctx context.Context)
}

var uuidPattern = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

// invalidAttempt is the first field of an attempt read from the state file
// that the updater would never have written, or "".
func invalidAttempt(a state.Attempt) string {
	if !uuidPattern.MatchString(a.ID) {
		return "id"
	}
	if v, ok := verify.ParseVersion(a.Version); !ok || !v.Final() || v.String() != a.Version {
		return "version"
	}
	if a.Chart != "" && (strings.ContainsAny(a.Chart, `/\`) || strings.Contains(a.Chart, "..")) {
		return "chart"
	}
	if a.PreviousRevision < 0 {
		return "previous_revision"
	}
	return ""
}

// reset sets aside, under UPDATER_RESET_STATE, an untrusted state: one whose
// MAC isn't right, or an unsigned one with an attempt under way. The attempt
// under way ends as failed, interrupted, in the new state, with only its id
// and version, when they are valid; a backend that can puts back a switch
// left half done from the install alone.
func (s *Server) reset() {
	if s.Store.Trust() != state.Untrusted {
		return
	}
	aside, err := s.Store.Reset(func(old state.Attempt) *state.Attempt {
		now := time.Now().UTC()
		ended := &state.Attempt{ID: newID(), State: state.Failed, Result: state.Failed,
			Reason: reasonInterrupted, StartedAt: now, FinishedAt: &now}
		if uuidPattern.MatchString(old.ID) {
			ended.ID = old.ID
		}
		if v, ok := verify.ParseVersion(old.Version); ok && v.String() == old.Version {
			ended.Version = old.Version
		}
		if !old.StartedAt.IsZero() && !old.StartedAt.After(now) {
			ended.StartedAt = old.StartedAt.UTC()
		}
		return ended
	})
	if err != nil {
		s.Log.Error("updater.state_failed", "error", err.Error())
		return
	}
	s.Log.Warn("updater.state_reset", "set_aside", aside)
	if recoverer, ok := s.Backend.(Recoverer); ok {
		s.working.Add(1)
		go func() {
			defer s.working.Done()
			recoverer.RecoverPending(s.Context)
		}()
	}
}

// Resume runs at the start. Under UPDATER_RESET_STATE, an untrusted state
// is reset first. An untrusted state (a MAC that isn't right, or no MAC with
// an attempt under way) is left as it is, and nothing is resumed. An
// unsigned state from an earlier version without an attempt under way is
// signed. An attempt with a field the updater would never have written ends
// interrupted. Otherwise, the attempt the state file holds is picked up: a
// preparation starts again, a ready attempt waits for the switch, and an
// attempt past the switch is finished by the backend.
func (s *Server) Resume() {
	if s.ResetState {
		s.Log.Warn("updater.state_reset_still_set",
			"message", "UPDATER_RESET_STATE is set: remove it now that the updater has started")
		s.reset()
	}
	switch s.Store.Trust() {
	case state.Untrusted:
		s.Log.Error("updater.state_untrusted",
			"message", "the state file can't be trusted: no upgrade is resumed or started until the state is reset (UPDATER_RESET_STATE)")
		return
	case state.Unsigned:
		if signed, dropped, err := s.Store.Sign(); err != nil {
			s.Log.Error("updater.state_failed", "error", err.Error())
		} else if signed {
			// The installed release of an unsigned file is never kept: the
			// running version then comes from the image's label.
			s.Log.Info("updater.state_signed", "installed_dropped", dropped)
		}
	}
	attempt := s.Store.Current()
	if attempt == nil || !state.Active(attempt.State) {
		return
	}
	if field := invalidAttempt(*attempt); field != "" {
		s.Log.Warn("updater.state_invalid", "field", field, "state", attempt.State)
		s.end(attempt.ID, "", state.Failed, reasonInterrupted)
		return
	}
	s.Log.Info("updater.resume", "attempt_id", attempt.ID, "state", attempt.State)
	switch attempt.State {
	case state.Preparing:
		s.transition(attempt.ID, state.Preparing, state.Preparing, "verify", nil)
		s.working.Add(1)
		go func() {
			defer s.working.Done()
			s.prepare(*attempt)
		}()
	case state.Ready:
	default:
		s.working.Add(1)
		go func() {
			defer s.working.Done()
			s.finish(*attempt, s.Backend.Resume)
		}()
	}
}
