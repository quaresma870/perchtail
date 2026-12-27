package verify

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"
)

// ReasonChart is a release whose Helm chart doesn't check out: missing from
// or repeated in SHA256SUMS, another checksum, or a package or Chart.yaml
// that can't be read or names something else.
const ReasonChart = "chart_invalid"

// Size limits of the chart's downloads and of what is read inside it.
const (
	maxSums         = 64 << 10
	maxChart        = 1 << 20
	maxChartYAML    = 64 << 10
	maxChartUnpack  = 32 << 20
	chartYAMLMember = "perchtail/Chart.yaml"
)

// Chart is a release's Helm chart, checked: its package's bytes, their
// SHA-256 in hex, and the release key that signed SHA256SUMS.
type Chart struct {
	Version      string
	SHA256       string
	Data         []byte
	VerifiedWith string
}

// ChartFile is the name of a version's chart package in a release.
func ChartFile(version string) string { return "perchtail-" + version + ".tgz" }

// Chart downloads SHA256SUMS and its signature for version from the
// release's fixed origin, checks the signature with the release keys, takes
// the chart package's checksum from the list, downloads the package, checks
// its checksum, and reads its Chart.yaml: the name perchtail, and version
// and appVersion the one asked for. version must already be canonical
// (CheckTarget).
func (s *Source) Chart(ctx context.Context, version string) (Chart, error) {
	base := s.ReleaseBase + "v" + version + "/"
	sums, err := s.get(ctx, base+"SHA256SUMS", maxSums, nil)
	if err != nil {
		return Chart{}, fail(ReasonDownload, fmt.Errorf("SHA256SUMS: %w", err))
	}
	sig, err := s.get(ctx, base+"SHA256SUMS.sig", maxSignature, nil)
	if err != nil {
		return Chart{}, fail(ReasonDownload, fmt.Errorf("SHA256SUMS.sig: %w", err))
	}
	key, err := VerifySignature(sums, sig, s.Keys)
	if err != nil {
		return Chart{}, fail(ReasonSignature, err)
	}
	name := ChartFile(version)
	listed, err := ParseSums(sums, name)
	if err != nil {
		return Chart{}, fail(ReasonChart, err)
	}
	data, err := s.get(ctx, base+name, maxChart, nil)
	if err != nil {
		return Chart{}, fail(ReasonDownload, fmt.Errorf("%s: %w", name, err))
	}
	sum := sha256.Sum256(data)
	if hex.EncodeToString(sum[:]) != listed {
		return Chart{}, fail(ReasonChart, errors.New("the chart package doesn't match its SHA256SUMS line"))
	}
	if err := checkChartYAML(data, version); err != nil {
		return Chart{}, fail(ReasonChart, err)
	}
	return Chart{Version: version, SHA256: listed, Data: data, VerifiedWith: key}, nil
}

var sumsLine = regexp.MustCompile(`^([0-9a-f]{64})  ([^/\s][^/\x00-\x1f]*)$`)

// ParseSums reads SHA256SUMS strictly, as sha256sum writes it: lines of 64
// lowercase hexadecimal digits, two spaces and a file name without a slash,
// each ending with a newline, no empty line. It returns the checksum of
// name, which must be listed exactly once.
func ParseSums(raw []byte, name string) (string, error) {
	if len(raw) == 0 || raw[len(raw)-1] != '\n' {
		return "", errors.New("SHA256SUMS doesn't end with a newline")
	}
	found := ""
	count := 0
	for _, line := range strings.Split(string(raw[:len(raw)-1]), "\n") {
		match := sumsLine.FindStringSubmatch(line)
		if match == nil {
			return "", errors.New("SHA256SUMS has a line that isn't a checksum and a file name")
		}
		if match[2] == name {
			found = match[1]
			count++
		}
	}
	switch count {
	case 0:
		return "", fmt.Errorf("SHA256SUMS doesn't list %s", name)
	case 1:
		return found, nil
	default:
		return "", fmt.Errorf("SHA256SUMS lists %s more than once", name)
	}
}

// checkChartYAML reads perchtail/Chart.yaml in the chart package: a
// regular file, listed once, of at most 64 KiB, whose top-level name is
// perchtail and version and appVersion are version. Links are never
// followed: an entry of that name that isn't a regular file is refused.
func checkChartYAML(data []byte, version string) error {
	unzipped, err := gzip.NewReader(bytes.NewReader(data))
	if err != nil {
		return errors.New("the chart package isn't gzip")
	}
	defer unzipped.Close()
	limited := &io.LimitedReader{R: unzipped, N: maxChartUnpack}
	archive := tar.NewReader(limited)
	var chartYAML []byte
	seen := false
	for {
		header, err := archive.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			if limited.N <= 0 {
				return errors.New("the chart package is too large once unpacked")
			}
			return errors.New("the chart package isn't a tar archive")
		}
		if header.Name != chartYAMLMember {
			continue
		}
		if seen {
			return errors.New("the chart package holds Chart.yaml more than once")
		}
		seen = true
		if header.Typeflag != tar.TypeReg {
			return errors.New("the chart's Chart.yaml isn't a regular file")
		}
		if header.Size > maxChartYAML {
			return errors.New("the chart's Chart.yaml is too large")
		}
		chartYAML, err = io.ReadAll(io.LimitReader(archive, maxChartYAML+1))
		if err != nil || int64(len(chartYAML)) > maxChartYAML {
			return errors.New("the chart's Chart.yaml can't be read")
		}
	}
	if !seen {
		return errors.New("the chart package has no perchtail/Chart.yaml")
	}
	fields, err := chartFields(chartYAML)
	if err != nil {
		return err
	}
	if fields["name"] != "perchtail" {
		return errors.New("the chart is another chart")
	}
	if fields["version"] != version || fields["appVersion"] != version {
		return errors.New("the chart is for another version")
	}
	return nil
}

// chartFields reads the top-level name, version and appVersion of a
// Chart.yaml: each once, a plain or quoted scalar on its key's line. It
// reads only these three keys, not YAML in general.
func chartFields(raw []byte) (map[string]string, error) {
	fields := map[string]string{}
	for _, line := range strings.Split(string(raw), "\n") {
		line = strings.TrimRight(line, "\r")
		key, value, ok := strings.Cut(line, ":")
		if !ok {
			continue
		}
		if key != "name" && key != "version" && key != "appVersion" {
			continue
		}
		if _, repeated := fields[key]; repeated {
			return nil, fmt.Errorf("the chart's Chart.yaml has %s more than once", key)
		}
		scalar, err := chartScalar(value)
		if err != nil {
			return nil, fmt.Errorf("the chart's %s can't be read", key)
		}
		fields[key] = scalar
	}
	for _, key := range []string{"name", "version", "appVersion"} {
		if _, ok := fields[key]; !ok {
			return nil, fmt.Errorf("the chart's Chart.yaml has no %s", key)
		}
	}
	return fields, nil
}

// chartScalar is the value after a key's colon: a single- or double-quoted
// string without escapes, or a plain word, with an optional comment after.
func chartScalar(value string) (string, error) {
	if value != "" && value[0] != ' ' && value[0] != '\t' {
		return "", errors.New("no space after the colon")
	}
	value = strings.TrimSpace(value)
	if value == "" {
		return "", errors.New("empty")
	}
	if quote := value[0]; quote == '"' || quote == '\'' {
		end := strings.IndexByte(value[1:], quote)
		if end < 0 {
			return "", errors.New("unterminated quote")
		}
		inner, rest := value[1:1+end], strings.TrimSpace(value[2+end:])
		if strings.ContainsAny(inner, "\\\"'") || (rest != "" && !strings.HasPrefix(rest, "#")) {
			return "", errors.New("not a simple quoted string")
		}
		return inner, nil
	}
	if before, _, ok := strings.Cut(value, " #"); ok {
		value = strings.TrimSpace(before)
	}
	if strings.ContainsAny(value, " \t\"'#") {
		return "", errors.New("not a plain word")
	}
	return value, nil
}
