package verify

import (
	"errors"
	"fmt"
	"os"
	"strings"
)

// TestBuild is true only in a build with the updater_testkeys tag, made for
// the upgrade test and never published: it trusts the release key named by
// UPDATER_TEST_RELEASE_KEY_FILE instead of the embedded ones, downloads
// releases from UPDATER_TEST_RELEASE_BASE, takes the image repository
// UPDATER_TEST_IMAGE_REPOSITORY, and doesn't check the image's cosign
// signature. Everything else is the same as in a normal build.
var TestBuild = false

// cosignRequired is false only in a test build.
var cosignRequired = true

// imageRepository is the image every manifest must name.
var imageRepository = ImageRepository

// testSource applies a test build's settings to the production source.
func testSource(s *Source) error {
	file := strings.TrimSpace(os.Getenv("UPDATER_TEST_RELEASE_KEY_FILE"))
	base := strings.TrimSpace(os.Getenv("UPDATER_TEST_RELEASE_BASE"))
	repository := strings.TrimSpace(os.Getenv("UPDATER_TEST_IMAGE_REPOSITORY"))
	if file == "" || base == "" || repository == "" {
		return errors.New("a test build needs UPDATER_TEST_RELEASE_KEY_FILE, UPDATER_TEST_RELEASE_BASE and UPDATER_TEST_IMAGE_REPOSITORY")
	}
	raw, err := os.ReadFile(file) // #nosec G304 G703 -- the test's own key file, in a test build only
	if err != nil {
		return fmt.Errorf("UPDATER_TEST_RELEASE_KEY_FILE: %w", err)
	}
	key, err := parseKey(raw)
	if err != nil {
		return fmt.Errorf("UPDATER_TEST_RELEASE_KEY_FILE: %w", err)
	}
	s.Keys = []Key{{Name: "test", Key: key}}
	s.ReleaseBase = strings.TrimSuffix(base, "/") + "/"
	imageRepository = repository
	return nil
}
