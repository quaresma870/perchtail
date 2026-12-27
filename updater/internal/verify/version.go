// Package verify decides whether the updater may install a PerchTail
// release: the version rule, the signed image manifest (Ed25519 with the
// release keys) and the image's keyless cosign signature.
package verify

import (
	"fmt"
	"regexp"
	"strconv"
)

// A PerchTail version, as the release workflow makes them and as the agent
// and the server read them: X.Y.Z, X.Y.Z-rc.N or X.Y.Z-beta.N, with an
// optional leading "v".
var versionPattern = regexp.MustCompile(`^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(beta|rc)\.(\d{1,4}))?$`)

const (
	stageBeta = iota
	stageRC
	stageFinal
)

// Version is a parsed PerchTail version.
type Version struct {
	Major, Minor, Patch int
	stage, n            int
}

// ParseVersion reads a PerchTail version; false when v isn't one.
func ParseVersion(v string) (Version, bool) {
	m := versionPattern.FindStringSubmatch(v)
	if m == nil {
		return Version{}, false
	}
	var parsed Version
	parsed.Major, _ = strconv.Atoi(m[1])
	parsed.Minor, _ = strconv.Atoi(m[2])
	parsed.Patch, _ = strconv.Atoi(m[3])
	switch m[4] {
	case "beta":
		parsed.stage = stageBeta
	case "rc":
		parsed.stage = stageRC
	default:
		parsed.stage = stageFinal
		return parsed, true
	}
	parsed.n, _ = strconv.Atoi(m[5])
	return parsed, true
}

// Final reports whether the version is a final release.
func (v Version) Final() bool { return v.stage == stageFinal }

// String rebuilds the version from its numbers: what goes into a URL or a
// log line is made here, never copied from a request.
func (v Version) String() string {
	switch v.stage {
	case stageBeta:
		return fmt.Sprintf("%d.%d.%d-beta.%d", v.Major, v.Minor, v.Patch, v.n)
	case stageRC:
		return fmt.Sprintf("%d.%d.%d-rc.%d", v.Major, v.Minor, v.Patch, v.n)
	default:
		return fmt.Sprintf("%d.%d.%d", v.Major, v.Minor, v.Patch)
	}
}

// Newer reports whether v is a later release than other.
func (v Version) Newer(other Version) bool {
	a := [5]int{v.Major, v.Minor, v.Patch, v.stage, v.n}
	b := [5]int{other.Major, other.Minor, other.Patch, other.stage, other.n}
	for i := range a {
		if a[i] != b[i] {
			return a[i] > b[i]
		}
	}
	return false
}

// Refusal is why a requested version isn't installed: the codes of the
// updater's API.
type Refusal string

const (
	NotARelease Refusal = "not_a_release"
	NotFinal    Refusal = "not_final"
	NotNewer    Refusal = "not_newer"
	MajorChange Refusal = "major_change"
)

// CheckTarget applies the rule to a requested version and the version that
// runs, which the updater reads itself. It returns the canonical target.
func CheckTarget(requested, current string) (string, Refusal) {
	target, ok := ParseVersion(requested)
	if !ok {
		return "", NotARelease
	}
	if !target.Final() {
		return "", NotFinal
	}
	running, ok := ParseVersion(current)
	if !ok {
		return "", NotNewer
	}
	if target.Major != running.Major {
		return "", MajorChange
	}
	if !target.Newer(running) {
		return "", NotNewer
	}
	return target.String(), ""
}
