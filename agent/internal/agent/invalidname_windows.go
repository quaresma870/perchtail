//go:build windows

package agent

import (
	"errors"
	"syscall"
)

const (
	// errorInvalidName is ERROR_INVALID_NAME (123): "The filename, directory
	// name, or volume label syntax is incorrect."
	errorInvalidName syscall.Errno = 123
	// errorFilenameExcedRange is ERROR_FILENAME_EXCED_RANGE (206): "The
	// filename or extension is too long."
	errorFilenameExcedRange syscall.Errno = 206
)

func isFilenameExceedsRange(err error) bool {
	return errors.Is(err, errorFilenameExcedRange)
}

// isErrorInvalidName is a variable so tests can set it, as on other systems.
var isErrorInvalidName = func(err error) bool {
	return errors.Is(err, errorInvalidName)
}
