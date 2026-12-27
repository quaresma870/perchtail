package verify

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/sigstore/sigstore-go/pkg/bundle"
	"github.com/sigstore/sigstore-go/pkg/root"
	sgverify "github.com/sigstore/sigstore-go/pkg/verify"
)

// Why a release was refused, before PerchTail is stopped: the reasons of
// the updater's API.
const (
	ReasonSignature = "signature_invalid"
	ReasonCosign    = "cosign_invalid"
	ReasonManifest  = "manifest_invalid"
	ReasonDownload  = "download_failed"
)

// Error is a refusal with its reason.
type Error struct {
	Reason string
	Err    error
}

func (e *Error) Error() string { return e.Reason + ": " + e.Err.Error() }
func (e *Error) Unwrap() error { return e.Err }

func fail(reason string, err error) error { return &Error{Reason: reason, Err: err} }

// Size limits of what is downloaded.
const (
	maxManifest  = 64 << 10
	maxSignature = 4 << 10
)

// Fixed origins: the release downloads on GitHub and the image registry,
// with the hosts their redirects may go to.
const (
	ReleaseBase  = "https://github.com/quaresma870/perchtail/releases/download/"
	RegistryBase = "https://ghcr.io"
	imagePath    = "quaresma870/perchtail"
	bundleType   = "application/vnd.dev.sigstore.bundle.v0.3+json"
)

var redirectHosts = map[string]bool{
	"github.com":                           true,
	"objects.githubusercontent.com":        true,
	"release-assets.githubusercontent.com": true,
	"ghcr.io":                              true,
	"pkg-containers.githubusercontent.com": true,
}

// Verified is a release the updater may install.
type Verified struct {
	Version string
	Image   string // repository@digest
	Digest  string
	Key     string // which release key signed the manifest
	Cosign  string // CosignVerified, or CosignSkipped in a test build
}

// What became of the image's cosign signature in a Verified release.
const (
	CosignVerified = "verified"
	CosignSkipped  = "skipped"
)

// Source downloads and checks releases. The fields are fixed in
// production and pointed at test servers in the tests.
type Source struct {
	Client       *http.Client
	ReleaseBase  string
	RegistryBase string
	Keys         []Key
	Trusted      func(context.Context) (root.TrustedMaterial, error)
	// Signatures finds the image's Sigstore bundles; nil reads them from
	// the registry (imageBundles).
	Signatures func(ctx context.Context, digest string) ([]sgverify.SignedEntity, error)
}

// NewSource is the production source: GitHub's release downloads, ghcr.io,
// the embedded release keys, and Sigstore's trusted root from TUF.
func NewSource(trusted func(context.Context) (root.TrustedMaterial, error)) (*Source, error) {
	keys, err := ReleaseKeys()
	if err != nil {
		return nil, err
	}
	source := &Source{
		Client:       newClient(),
		ReleaseBase:  ReleaseBase,
		RegistryBase: RegistryBase,
		Keys:         keys,
		Trusted:      trusted,
	}
	if TestBuild {
		if err := testSource(source); err != nil {
			return nil, err
		}
	}
	return source, nil
}

func newClient() *http.Client {
	return &http.Client{
		Timeout: 60 * time.Second,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 5 {
				return errors.New("too many redirects")
			}
			if req.URL.Scheme != "https" || !redirectHosts[req.URL.Hostname()] {
				return fmt.Errorf("a redirect to %s isn't followed", req.URL.Hostname())
			}
			return nil
		},
	}
}

func (s *Source) get(ctx context.Context, rawURL string, limit int64, header http.Header) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return nil, err
	}
	for name, values := range header {
		req.Header[name] = values
	}
	resp, err := s.Client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, &statusError{resp.StatusCode}
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > limit {
		return nil, fmt.Errorf("larger than %d bytes", limit)
	}
	return data, nil
}

type statusError struct{ code int }

func (e *statusError) Error() string { return fmt.Sprintf("HTTP %d", e.code) }

// Release downloads perchtail-image.json and its signature for version,
// checks the signature with the release keys, reads the manifest strictly,
// and checks the image's cosign signature at the manifest's digest: one of
// the image's bundles must verify as it (VerifyImageSignature), whatever
// the others are. version must already be canonical (CheckTarget).
func (s *Source) Release(ctx context.Context, version string) (Verified, error) {
	base := s.ReleaseBase + "v" + version + "/"
	manifest, err := s.get(ctx, base+"perchtail-image.json", maxManifest, nil)
	if err != nil {
		return Verified{}, fail(ReasonDownload, fmt.Errorf("perchtail-image.json: %w", err))
	}
	sig, err := s.get(ctx, base+"perchtail-image.json.sig", maxSignature, nil)
	if err != nil {
		return Verified{}, fail(ReasonDownload, fmt.Errorf("perchtail-image.json.sig: %w", err))
	}
	key, err := VerifySignature(manifest, sig, s.Keys)
	if err != nil {
		return Verified{}, fail(ReasonSignature, err)
	}
	parsed, err := ParseManifest(manifest, version)
	if err != nil {
		return Verified{}, fail(ReasonManifest, err)
	}
	verified := Verified{
		Version: version,
		Image:   parsed.Image + "@" + parsed.Digest,
		Digest:  parsed.Digest,
		Key:     key,
	}
	if !cosignRequired {
		// A test build (TestBuild) only.
		verified.Cosign = CosignSkipped
		return verified, nil
	}
	find := s.Signatures
	if find == nil {
		find = s.imageBundles
	}
	entities, err := find(ctx, parsed.Digest)
	if err != nil {
		return Verified{}, fail(ReasonDownload, err)
	}
	trusted, err := s.Trusted(ctx)
	if err != nil {
		return Verified{}, fail(ReasonDownload, fmt.Errorf("Sigstore's trusted root: %w", err))
	}
	if err := verifyAny(entities, trusted, version, parsed.Digest); err != nil {
		return Verified{}, fail(ReasonCosign, err)
	}
	verified.Cosign = CosignVerified
	return verified, nil
}

// verifyAny passes when one of the bundles is the image's cosign
// signature; a stranger or broken bundle before it doesn't count.
func verifyAny(entities []sgverify.SignedEntity, trusted root.TrustedMaterial, version, digest string) error {
	if len(entities) == 0 {
		return errors.New("the image has no Sigstore signature")
	}
	var failures []error
	for _, entity := range entities {
		err := VerifyImageSignature(entity, trusted, version, digest)
		if err == nil {
			return nil
		}
		failures = append(failures, err)
	}
	return fmt.Errorf("none of the image's %d bundles is its cosign signature: %w", len(entities), errors.Join(failures...))
}

type descriptor struct {
	MediaType    string `json:"mediaType"`
	ArtifactType string `json:"artifactType"`
	Digest       string `json:"digest"`
	Size         int64  `json:"size"`
}

type ociManifest struct {
	MediaType    string       `json:"mediaType"`
	ArtifactType string       `json:"artifactType"`
	Manifests    []descriptor `json:"manifests"`
	Layers       []descriptor `json:"layers"`
}

// imageBundles finds the Sigstore bundles attached to the image at digest
// (cosign's signature, the build provenance): through the registry's
// referrers API, or the referrers tag (sha256-<hex>) of registries without
// it. A bundle that can't be downloaded or read is left out, so it can't
// hide the others; which one is the signature is decided by verifying them.
func (s *Source) imageBundles(ctx context.Context, digest string) ([]sgverify.SignedEntity, error) {
	token, err := s.registryToken(ctx)
	if err != nil {
		return nil, fmt.Errorf("the registry's token: %w", err)
	}
	auth := http.Header{"Authorization": {"Bearer " + token}}
	index := http.Header{
		"Authorization": {"Bearer " + token},
		"Accept":        {"application/vnd.oci.image.index.v1+json"},
	}
	base := s.RegistryBase + "/v2/" + imagePath
	raw, err := s.get(ctx, base+"/referrers/"+digest+"?artifactType="+url.QueryEscape(bundleType), maxManifest, index)
	var status *statusError
	if errors.As(err, &status) && status.code == http.StatusNotFound {
		raw, err = s.get(ctx, base+"/manifests/"+strings.Replace(digest, ":", "-", 1), maxManifest, index)
	}
	if err != nil {
		return nil, fmt.Errorf("the image's signatures: %w", err)
	}
	var list ociManifest
	if err := json.Unmarshal(raw, &list); err != nil {
		return nil, errors.New("the image's signatures can't be read")
	}
	var found []sgverify.SignedEntity
	var skipped []error
	for _, entry := range list.Manifests {
		if entry.ArtifactType != bundleType {
			continue
		}
		if len(found)+len(skipped) == maxBundles {
			break
		}
		one, err := s.oneBundle(ctx, base, token, auth, entry.Digest)
		if err != nil {
			skipped = append(skipped, err)
			continue
		}
		found = append(found, one)
	}
	if len(found) == 0 {
		return nil, fmt.Errorf("the image has no readable Sigstore bundle: %w", errors.Join(skipped...))
	}
	return found, nil
}

// maxBundles bounds how many of an image's bundles are downloaded.
const maxBundles = 16

func (s *Source) oneBundle(ctx context.Context, base, token string, auth http.Header, digest string) (*bundle.Bundle, error) {
	manifestRaw, err := s.getVerified(ctx, base+"/manifests/"+digest, digest, http.Header{
		"Authorization": {"Bearer " + token},
		"Accept":        {"application/vnd.oci.image.manifest.v1+json"},
	})
	if err != nil {
		return nil, err
	}
	var manifest ociManifest
	if err := json.Unmarshal(manifestRaw, &manifest); err != nil || len(manifest.Layers) != 1 {
		return nil, errors.New("a bundle's manifest can't be read")
	}
	layer := manifest.Layers[0]
	blob, err := s.getVerified(ctx, base+"/blobs/"+layer.Digest, layer.Digest, auth)
	if err != nil {
		return nil, err
	}
	var found bundle.Bundle
	if err := found.UnmarshalJSON(blob); err != nil {
		return nil, fmt.Errorf("a bundle can't be read: %w", err)
	}
	return &found, nil
}

// getVerified downloads content addressed by digest and checks it.
func (s *Source) getVerified(ctx context.Context, rawURL, digest string, header http.Header) ([]byte, error) {
	if !digestPattern.MatchString(digest) {
		return nil, errors.New("a signature descriptor has an invalid digest")
	}
	data, err := s.get(ctx, rawURL, maxManifest, header)
	if err != nil {
		return nil, err
	}
	sum := sha256.Sum256(data)
	if "sha256:"+hex.EncodeToString(sum[:]) != digest {
		return nil, errors.New("downloaded content doesn't match its digest")
	}
	return data, nil
}

func (s *Source) registryToken(ctx context.Context) (string, error) {
	raw, err := s.get(ctx, s.RegistryBase+"/token?scope=repository:"+imagePath+":pull", maxSignature, nil)
	if err != nil {
		return "", err
	}
	var answer struct {
		Token string `json:"token"`
	}
	if err := json.Unmarshal(raw, &answer); err != nil || answer.Token == "" {
		return "", errors.New("no token in the answer")
	}
	return answer.Token, nil
}
