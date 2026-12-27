package verify

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"crypto/x509"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"regexp"

	"github.com/quaresma870/perchtail/updater/internal/jsonstrict"
)

// The image every manifest must name: the updater installs nothing else.
const ImageRepository = "ghcr.io/quaresma870/perchtail"

// The release keys, copies of the agent's (a test checks they are equal):
// the primary, and the reserve a release switches to if the primary is lost.
//
//go:embed release_key.pub
var primaryKeyPEM []byte

//go:embed release_key_reserve.pub
var reserveKeyPEM []byte

// Key is one release key the updater trusts.
type Key struct {
	Name string // "primary" or "reserve"
	Key  ed25519.PublicKey
}

// Fingerprint is the SHA-256 of the key's raw bytes, in hex: what
// GET /v1/status lists, and what PerchTail compares with retired keys.
func (k Key) Fingerprint() string {
	sum := sha256.Sum256(k.Key)
	return hex.EncodeToString(sum[:])
}

func parseKey(raw []byte) (ed25519.PublicKey, error) {
	block, _ := pem.Decode(raw)
	if block == nil {
		return nil, errors.New("not a PEM block")
	}
	parsed, err := x509.ParsePKIXPublicKey(block.Bytes)
	if err != nil {
		return nil, err
	}
	key, ok := parsed.(ed25519.PublicKey)
	if !ok {
		return nil, errors.New("not an Ed25519 key")
	}
	return key, nil
}

// ReleaseKeys returns the embedded keys, primary first.
func ReleaseKeys() ([]Key, error) {
	return keysFrom(primaryKeyPEM, reserveKeyPEM)
}

func keysFrom(primary, reserve []byte) ([]Key, error) {
	key, err := parseKey(primary)
	if err != nil {
		return nil, fmt.Errorf("primary release key: %w", err)
	}
	keys := []Key{{Name: "primary", Key: key}}
	if len(bytes.TrimSpace(reserve)) == 0 {
		return keys, nil
	}
	key, err = parseKey(reserve)
	if err != nil {
		return nil, fmt.Errorf("reserve release key: %w", err)
	}
	return append(keys, Key{Name: "reserve", Key: key}), nil
}

// VerifySignature checks a detached Ed25519 signature over data with each
// key, and returns the name of the one that verifies.
func VerifySignature(data, sig []byte, keys []Key) (string, error) {
	if len(sig) != ed25519.SignatureSize {
		return "", errors.New("not an Ed25519 signature")
	}
	for _, k := range keys {
		if ed25519.Verify(k.Key, data, sig) {
			return k.Name, nil
		}
	}
	return "", errors.New("not signed with a PerchTail release key")
}

// Manifest is perchtail-image.json: exactly these three fields.
type Manifest struct {
	Version string `json:"version"`
	Image   string `json:"image"`
	Digest  string `json:"digest"`
}

var digestPattern = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

// ParseManifest reads perchtail-image.json strictly: an object with exactly
// version, image and digest, the version the one asked for, the image
// PerchTail's, and a SHA-256 digest.
func ParseManifest(raw []byte, version string) (Manifest, error) {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return Manifest{}, errors.New("the manifest isn't a JSON object")
	}
	if len(fields) != 3 {
		return Manifest{}, errors.New("the manifest must have exactly version, image and digest")
	}
	// Each key once and spelt exactly, and one value: encoding/json alone
	// takes a repeated key (the last wins) and keys in other cases.
	var m Manifest
	if err := jsonstrict.Decode(raw, &m); err != nil {
		return Manifest{}, fmt.Errorf("the manifest can't be read: %v", err)
	}
	if m.Version != version {
		return Manifest{}, fmt.Errorf("the manifest is for another version")
	}
	if m.Image != imageRepository {
		return Manifest{}, errors.New("the manifest names another image")
	}
	if !digestPattern.MatchString(m.Digest) {
		return Manifest{}, errors.New("the manifest's digest isn't sha256: and 64 hexadecimal digits")
	}
	return m, nil
}
