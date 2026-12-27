// Package state keeps the updater's attempts in a file of its own volume,
// so an attempt survives the updater's restart: the current or last
// attempt, and when the recent ones started (for the limit per 24 hours).
// The file carries an HMAC-SHA256 made with a key derived from the
// updater's token, so an attempt written into the volume by hand is never
// taken for one of the updater's.
package state

import (
	"crypto/hkdf"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// The states of an attempt (docs/updater.md).
const (
	Preparing   = "preparing"
	Ready       = "ready"
	Switching   = "switching"
	HealthCheck = "health_check"
	Succeeded   = "succeeded"
	RollingBack = "rolling_back"
	RolledBack  = "rolled_back"
	Failed      = "failed"
	Cancelled   = "cancelled"
)

// Active reports whether an attempt in this state is still running.
func Active(state string) bool {
	switch state {
	case Preparing, Ready, Switching, HealthCheck, RollingBack:
		return true
	}
	return false
}

// Attempt is one upgrade, from the request to its end.
type Attempt struct {
	ID         string     `json:"id"`
	Version    string     `json:"version"`
	State      string     `json:"state"`
	Step       string     `json:"step,omitempty"`
	StartedAt  time.Time  `json:"started_at"`
	FinishedAt *time.Time `json:"finished_at,omitempty"`
	Result     string     `json:"result,omitempty"`
	Reason     string     `json:"reason,omitempty"`
	Key        string     `json:"key,omitempty"`
	// What the switch needs once the release is verified: the image by
	// digest. Kept in the file, never sent by PerchTail.
	Image string `json:"image,omitempty"`
	// Chart is the name of the verified chart package kept in the state
	// folder, ChartSHA256 its SHA-256 as verified, checked again before it
	// is installed, and PreviousRevision the Helm release's revision before
	// the switch, for a backend that installs the chart. Absent otherwise,
	// and in a state file written before they existed.
	Chart            string `json:"chart,omitempty"`
	ChartSHA256      string `json:"chart_sha256,omitempty"`
	PreviousRevision int    `json:"previous_revision,omitempty"`
	// PreviousDigest is the digest of the image that ran before the switch,
	// which a rollback must bring back; absent in an attempt saved before
	// it existed.
	PreviousDigest string `json:"previous_digest,omitempty"`
}

// MaxPerDay is how many attempts may start in 24 hours.
const MaxPerDay = 5

// Installed is the release the updater installed last: the digest of its
// image, as verified, and its version. A backend that can't read the
// running version from somewhere PerchTail can't change reads it from here.
type Installed struct {
	Digest  string `json:"digest"`
	Version string `json:"version"`
}

type file struct {
	Attempt *Attempt    `json:"attempt"`
	Started []time.Time `json:"started"`
	// Absent in a state file written before it existed, or before the
	// first upgrade.
	Installed *Installed `json:"installed,omitempty"`
	// MAC is the HMAC-SHA256, in hex, of the file as json.Marshal writes
	// it with MAC empty. Absent in a state file written before it existed.
	MAC string `json:"mac"`
}

// Trust is what the state file read at the start can be trusted for.
type Trust string

const (
	// Signed: the MAC is right, or there was no state file yet.
	Signed Trust = "signed"
	// Unsigned: no MAC, from an earlier version, and no attempt under way.
	Unsigned Trust = "unsigned"
	// Untrusted: the MAC isn't right, from a change made by hand or a
	// token that changed, or there is no MAC and an attempt is under way.
	// Nothing is written until the state is reset.
	Untrusted Trust = "untrusted"
)

// macInfo is the HKDF info of the state key: it is used for nothing else.
const macInfo = "perchtail-updater-state-v1"

// StateKey is the key of the state file's MAC, derived from the updater's
// token with HKDF-SHA256 (no salt).
func StateKey(token []byte) ([]byte, error) {
	if len(token) == 0 {
		return nil, errors.New("the state key needs the updater's token")
	}
	return hkdf.Key(sha256.New, token, nil, macInfo, 32)
}

// Store is the state file, safe for concurrent use.
type Store struct {
	mu    sync.Mutex
	path  string
	data  file
	now   func() time.Time
	key   []byte
	trust Trust
	// droppedInstalled: the unsigned file read named an installed release,
	// which was dropped.
	droppedInstalled bool
}

// Open reads the state file in dir, or starts empty, and checks its MAC
// with the key derived from token (Trust says the result). Attempt starts
// in the future are dropped.
func Open(dir string, token []byte, now func() time.Time) (*Store, error) {
	if now == nil {
		now = time.Now
	}
	key, err := StateKey(token)
	if err != nil {
		return nil, err
	}
	s := &Store{path: filepath.Join(dir, "state.json"), now: now, key: key, trust: Signed}
	raw, err := os.ReadFile(s.path)
	if errors.Is(err, os.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(raw, &s.data); err != nil {
		return nil, errors.New("the state file can't be read")
	}
	switch {
	case s.data.MAC == "" && s.data.Attempt != nil && Active(s.data.Attempt.State):
		s.trust = Untrusted
	case s.data.MAC == "":
		s.trust = Unsigned
		// Nothing vouches for an unsigned installed release: it is never
		// read, nor signed with the rest.
		s.droppedInstalled = s.data.Installed != nil
		s.data.Installed = nil
	default:
		want, err := s.mac(s.data)
		got, decodeErr := hex.DecodeString(s.data.MAC)
		if err != nil || decodeErr != nil || !hmac.Equal(got, want) {
			s.trust = Untrusted
		}
	}
	// Starts in the future never count for the limit.
	cutoff := s.now()
	kept := s.data.Started[:0:0]
	for _, at := range s.data.Started {
		if !at.After(cutoff) {
			kept = append(kept, at)
		}
	}
	s.data.Started = kept
	return s, nil
}

// mac is the MAC of d, with its MAC field empty.
func (s *Store) mac(d file) ([]byte, error) {
	d.MAC = ""
	raw, err := json.Marshal(d)
	if err != nil {
		return nil, err
	}
	m := hmac.New(sha256.New, s.key)
	m.Write(raw)
	return m.Sum(nil), nil
}

// Trust is what the state file read at the start can be trusted for, or
// Signed once it was written again.
func (s *Store) Trust() Trust {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.trust
}

// ErrUntrusted is the answer to any change of an untrusted state.
var ErrUntrusted = errors.New("state_untrusted")

// Sign writes an unsigned state again, with its MAC, without its installed
// release: nothing vouches for it, and the running version is then read
// from the image's label. It says whether the state was signed and whether
// an installed release was dropped. Nothing for a signed state;
// ErrUntrusted for an untrusted one.
func (s *Store) Sign() (signed, droppedInstalled bool, err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	switch s.trust {
	case Signed:
		return false, false, nil
	case Untrusted:
		return false, false, ErrUntrusted
	}
	if err := s.save(); err != nil {
		return false, false, err
	}
	return true, s.droppedInstalled, nil
}

// Reset sets an untrusted state file aside (renamed
// state.json.untrusted-<time>, never removed) and starts a new, signed state. The attempt under way, if any, is passed to
// carry, whose answer (an ended attempt, or nil) is the new state's
// attempt; the starts of the last 24 hours and the installed release are
// not kept. It returns the name of the file set aside, and does nothing to
// a state it can trust.
func (s *Store) Reset(carry func(old Attempt) *Attempt) (string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.trust != Untrusted {
		return "", errors.New("the state can be trusted: it isn't reset")
	}
	stamp := s.now().UTC().Format("20060102T150405Z")
	aside := s.path + ".untrusted-" + stamp
	for n := 2; ; n++ {
		if _, err := os.Lstat(aside); errors.Is(err, os.ErrNotExist) {
			break
		}
		aside = fmt.Sprintf("%s.untrusted-%s-%d", s.path, stamp, n)
	}
	if err := os.Rename(s.path, aside); err != nil {
		return "", err
	}
	if err := os.Chmod(aside, 0o600); err != nil {
		return "", err
	}
	var attempt *Attempt
	if old := s.data.Attempt; old != nil && Active(old.State) && carry != nil {
		attempt = carry(*old)
	}
	s.data = file{Attempt: attempt}
	s.trust = Signed
	if err := s.save(); err != nil {
		return "", err
	}
	return filepath.Base(aside), nil
}

// save writes the state, with its MAC, atomically (0600). A state whose
// MAC wasn't right is never written: only Reset sets it aside.
func (s *Store) save() error {
	if s.trust == Untrusted {
		return ErrUntrusted
	}
	sum, err := s.mac(s.data)
	if err != nil {
		return err
	}
	s.data.MAC = hex.EncodeToString(sum)
	raw, err := json.MarshalIndent(s.data, "", "  ")
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(s.path), ".state-*.json")
	if err != nil {
		return err
	}
	name := tmp.Name()
	if _, err := tmp.Write(raw); err != nil {
		_ = tmp.Close()
		_ = os.Remove(name)
		return err
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		_ = os.Remove(name)
		return err
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(name)
		return err
	}
	if err := os.Rename(name, s.path); err != nil {
		return err
	}
	s.trust = Signed
	return nil
}

// Current returns a copy of the current or last attempt, or nil.
func (s *Store) Current() *Attempt {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.data.Attempt == nil {
		return nil
	}
	copied := *s.data.Attempt
	return &copied
}

// Installed returns the release the updater installed last, or nil; nil
// too when the state's MAC isn't right.
func (s *Store) Installed() *Installed {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.data.Installed == nil || s.trust == Untrusted {
		return nil
	}
	copied := *s.data.Installed
	return &copied
}

// RecordInstalled saves the release the updater has just installed.
func (s *Store) RecordInstalled(digest, version string) error {
	if digest == "" || version == "" {
		return errors.New("an installed release needs a digest and a version")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.trust == Untrusted {
		return ErrUntrusted
	}
	previous := s.data.Installed
	s.data.Installed = &Installed{Digest: digest, Version: version}
	if err := s.save(); err != nil {
		s.data.Installed = previous
		return err
	}
	return nil
}

func (s *Store) recent() []time.Time {
	now := s.now()
	cutoff := now.Add(-24 * time.Hour)
	kept := s.data.Started[:0:0]
	for _, at := range s.data.Started {
		if at.After(cutoff) && !at.After(now) {
			kept = append(kept, at)
		}
	}
	return kept
}

// AttemptsLeft is how many attempts may still start in the next 24 hours.
func (s *Store) AttemptsLeft() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return max(0, MaxPerDay-len(s.recent()))
}

// Errors of Begin.
var (
	ErrBusy        = errors.New("busy")
	ErrRateLimited = errors.New("rate_limited")
)

// Begin starts an attempt, unless one runs or the limit is reached.
func (s *Store) Begin(id, version string) (*Attempt, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.trust == Untrusted {
		return nil, ErrUntrusted
	}
	if s.data.Attempt != nil && Active(s.data.Attempt.State) {
		return nil, ErrBusy
	}
	recent := s.recent()
	if len(recent) >= MaxPerDay {
		return nil, ErrRateLimited
	}
	now := s.now().UTC()
	s.data.Started = append(recent, now)
	s.data.Attempt = &Attempt{ID: id, Version: version, State: Preparing, Step: "verify", StartedAt: now}
	if err := s.save(); err != nil {
		return nil, err
	}
	copied := *s.data.Attempt
	return &copied, nil
}

// Update changes the attempt id, if it is the current one, and saves.
func (s *Store) Update(id string, change func(*Attempt)) (*Attempt, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.trust == Untrusted {
		return nil, ErrUntrusted
	}
	if s.data.Attempt == nil || s.data.Attempt.ID != id {
		return nil, errors.New("not the current attempt")
	}
	change(s.data.Attempt)
	if !Active(s.data.Attempt.State) && s.data.Attempt.FinishedAt == nil {
		finished := s.now().UTC()
		s.data.Attempt.FinishedAt = &finished
		s.data.Attempt.Step = ""
	}
	if err := s.save(); err != nil {
		return nil, err
	}
	copied := *s.data.Attempt
	return &copied, nil
}
