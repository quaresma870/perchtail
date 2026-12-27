package verify

import (
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"strings"

	"github.com/sigstore/sigstore-go/pkg/root"
	sgverify "github.com/sigstore/sigstore-go/pkg/verify"
)

// The OIDC issuer of GitHub Actions: the only one whose certificates sign
// PerchTail images.
const Issuer = "https://token.actions.githubusercontent.com"

// The release workflow, run from a version tag or by hand from dev, main or
// a hotfix branch.
const workflow = "https://github.com/quaresma870/perchtail/.github/workflows/release.yml"

// IdentityPattern is the certificate identity a release image of version
// must be signed with.
func IdentityPattern(version string) string {
	return "^" + regexp.QuoteMeta(workflow) + `@refs/(tags/v` + regexp.QuoteMeta(version) +
		`|heads/(dev|main|hotfix/[A-Za-z0-9._/-]+))$`
}

// CosignPredicate is the predicate type of the statement `cosign sign`
// signs. The image's other bundles, such as its build provenance, are over
// the same digest but aren't its signature.
const CosignPredicate = "https://sigstore.dev/cosign/sign/v1"

// requireSCT asks for the certificate transparency timestamp Fulcio embeds
// in every certificate; the tests' virtual Sigstore has none.
var requireSCT = true

// VerifyImageSignature checks the keyless cosign signature of the image at
// digest: a Fulcio certificate issued to the release workflow by GitHub's
// OIDC issuer, logged in Rekor, on an in-toto statement whose subject is
// that digest and whose predicate type is CosignPredicate, as read from
// the verified statement. trusted is Sigstore's trusted root, from TUF.
func VerifyImageSignature(entity sgverify.SignedEntity, trusted root.TrustedMaterial, version, digest string) error {
	raw, ok := strings.CutPrefix(digest, "sha256:")
	if !ok {
		return errors.New("the digest isn't a sha256 digest")
	}
	sum, err := hex.DecodeString(raw)
	if err != nil || len(sum) != 32 {
		return errors.New("the digest isn't a sha256 digest")
	}
	options := []sgverify.VerifierOption{
		sgverify.WithTransparencyLog(1),
		sgverify.WithObserverTimestamps(1),
	}
	if requireSCT {
		options = append(options, sgverify.WithSignedCertificateTimestamps(1))
	}
	verifier, err := sgverify.NewVerifier(trusted, options...)
	if err != nil {
		return fmt.Errorf("the Sigstore trusted root can't be used: %w", err)
	}
	identity, err := sgverify.NewShortCertificateIdentity(Issuer, "", "", IdentityPattern(version))
	if err != nil {
		return err
	}
	result, err := verifier.Verify(entity, sgverify.NewPolicy(
		sgverify.WithArtifactDigest("sha256", sum),
		sgverify.WithCertificateIdentity(identity),
	))
	if err != nil {
		return fmt.Errorf("the image's cosign signature doesn't verify: %w", err)
	}
	if result.Statement == nil || result.Statement.GetPredicateType() != CosignPredicate {
		return errors.New("the bundle verifies but isn't a cosign signature")
	}
	return nil
}
