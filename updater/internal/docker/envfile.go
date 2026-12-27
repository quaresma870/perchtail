package docker

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
)

// ImageVariable is the line of the Compose project's .env that names the
// PerchTail image; the overlay's `image: ${PERCHTAIL_IMAGE}` reads it.
const ImageVariable = "PERCHTAIL_IMAGE"

// maxEnvFile bounds the .env the updater rewrites.
const maxEnvFile = 1 << 20

// JournalName is the file, in the updater's state folder, that holds the
// .env being written until the write is over.
const JournalName = "env-write.json"

// envJournal is what JournalName holds: the .env's path and its whole new
// content.
type envJournal struct {
	Path    string `json:"path"`
	Content []byte `json:"content"`
}

// WriteImage sets PERCHTAIL_IMAGE=image in the .env file at path and leaves
// every other line as it was. The file is rewritten in place, so its owner,
// group and mode never change; the new content is first written to a
// journal in stateDir, so that a write cut short is finished at the next
// start (FinishEnvWrite). A file that doesn't exist yet is created with
// mode 0600.
func WriteImage(path, image, stateDir string) error {
	if strings.ContainsAny(image, "\r\n\"'$` ") {
		return fmt.Errorf("docker: refusing image %q in %s", image, path)
	}
	content, err := os.ReadFile(path) // #nosec G304 -- the operator's UPDATER_ENV_FILE
	switch {
	case errors.Is(err, os.ErrNotExist):
		content = nil
	case err != nil:
		return err
	case len(content) > maxEnvFile:
		return fmt.Errorf("docker: %s is larger than %d bytes", path, maxEnvFile)
	}
	updated := replaceImageLine(content, image)
	if err := writeJournal(stateDir, envJournal{Path: path, Content: updated}); err != nil {
		return fmt.Errorf("docker: the journal can't be written: %w", err)
	}
	if err := rewriteInPlace(path, updated); err != nil {
		return err
	}
	return removeJournal(stateDir)
}

// FinishEnvWrite finishes the .env write a journal left in stateDir, when
// the updater stopped in the middle of one, and deletes the journal. A
// journal that can't be read, or names another file than envFile, is left
// where it is and logged; it never stops the updater from starting.
func FinishEnvWrite(stateDir, envFile string, log *slog.Logger) {
	journalPath := filepath.Join(stateDir, JournalName)
	raw, err := os.ReadFile(journalPath) // #nosec G304 -- a file of the updater's own state folder
	if errors.Is(err, os.ErrNotExist) {
		return
	}
	var journal envJournal
	if err == nil {
		err = json.Unmarshal(raw, &journal)
	}
	if err == nil && (journal.Path == "" || journal.Path != envFile) {
		err = fmt.Errorf("it names %q, not UPDATER_ENV_FILE", journal.Path)
	}
	if err != nil {
		log.Error("updater.env_write_journal_unreadable", "journal", journalPath, "error", err.Error())
		return
	}
	if err := rewriteInPlace(journal.Path, journal.Content); err != nil {
		log.Error("updater.env_not_written", "error", err.Error())
		return
	}
	if err := removeJournal(stateDir); err != nil {
		log.Error("updater.env_write_journal_not_removed", "error", err.Error())
		return
	}
	log.Info("updater.env_write_resumed", "path", journal.Path)
}

// CheckEnvWritable tells, without changing anything, whether WriteImage
// could write: the .env opens for writing (or, missing, could be created in
// its folder) and the journal's folder takes a file.
func CheckEnvWritable(path, stateDir string) error {
	file, err := os.OpenFile(path, os.O_WRONLY, 0) // #nosec G304 -- the operator's UPDATER_ENV_FILE
	switch {
	case errors.Is(err, os.ErrNotExist):
		if err := canCreateIn(filepath.Dir(path)); err != nil {
			return err
		}
	case err != nil:
		return err
	default:
		if err := file.Close(); err != nil {
			return err
		}
	}
	return canCreateIn(stateDir)
}

func canCreateIn(dir string) error {
	probe, err := os.CreateTemp(dir, ".perchtail-updater-check-*")
	if err != nil {
		return err
	}
	name := probe.Name()
	closeErr := probe.Close()
	if err := os.Remove(name); err != nil {
		return err
	}
	return closeErr
}

// rewriteInPlace writes content over the file from its start, cuts it to
// that length and syncs it; the file keeps its owner, group and mode.
func rewriteInPlace(path string, content []byte) error {
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE, 0o600) // #nosec G304 -- the operator's UPDATER_ENV_FILE
	if err != nil {
		return err
	}
	if _, err := file.WriteAt(content, 0); err != nil {
		_ = file.Close()
		return err
	}
	if err := file.Truncate(int64(len(content))); err != nil {
		_ = file.Close()
		return err
	}
	if err := file.Sync(); err != nil {
		_ = file.Close()
		return err
	}
	return file.Close()
}

// writeJournal writes the journal through a temporary file renamed over
// it, in the updater's own folder, so that a journal is either whole or
// absent; the file and the folder are synced.
func writeJournal(stateDir string, journal envJournal) error {
	raw, err := json.Marshal(journal)
	if err != nil {
		return err
	}
	temporary, err := os.CreateTemp(stateDir, ".env-write-*.json")
	if err != nil {
		return err
	}
	name := temporary.Name()
	ok := false
	defer func() {
		if !ok {
			_ = os.Remove(name)
		}
	}()
	if err := temporary.Chmod(0o600); err != nil {
		_ = temporary.Close()
		return err
	}
	if _, err := temporary.Write(raw); err != nil {
		_ = temporary.Close()
		return err
	}
	if err := temporary.Sync(); err != nil {
		_ = temporary.Close()
		return err
	}
	if err := temporary.Close(); err != nil {
		return err
	}
	if err := os.Rename(name, filepath.Join(stateDir, JournalName)); err != nil {
		return err
	}
	ok = true
	return syncDir(stateDir)
}

func removeJournal(stateDir string) error {
	if err := os.Remove(filepath.Join(stateDir, JournalName)); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return syncDir(stateDir)
}

func syncDir(dir string) error {
	folder, err := os.Open(dir) // #nosec G304 -- the updater's own state folder
	if err != nil {
		return err
	}
	if err := folder.Sync(); err != nil {
		_ = folder.Close()
		return err
	}
	return folder.Close()
}

// replaceImageLine sets the PERCHTAIL_IMAGE line, in place when there is
// one (the first, a later one is removed), or appended. Line endings are
// kept.
func replaceImageLine(content []byte, image string) []byte {
	newline := []byte("\n")
	if bytes.Contains(content, []byte("\r\n")) {
		newline = []byte("\r\n")
	}
	line := []byte(ImageVariable + "=" + image)
	lines := bytes.SplitAfter(content, []byte("\n"))
	var out bytes.Buffer
	replaced := false
	for _, raw := range lines {
		if len(raw) == 0 {
			continue
		}
		key := bytes.TrimLeft(raw, " \t")
		key = bytes.TrimPrefix(key, []byte("export "))
		if bytes.HasPrefix(key, []byte(ImageVariable+"=")) {
			if replaced {
				continue
			}
			replaced = true
			out.Write(line)
			if bytes.HasSuffix(raw, []byte("\n")) {
				out.Write(newline)
			}
			continue
		}
		out.Write(raw)
	}
	if !replaced {
		if out.Len() > 0 && !bytes.HasSuffix(out.Bytes(), []byte("\n")) {
			out.Write(newline)
		}
		out.Write(line)
		out.Write(newline)
	}
	return out.Bytes()
}
