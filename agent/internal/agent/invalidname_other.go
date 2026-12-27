//go:build !windows

package agent

// isFilenameExceedsRange is Windows only (ERROR_FILENAME_EXCED_RANGE); the
// other systems say ENAMETOOLONG, which isPathTooLong already checks.
func isFilenameExceedsRange(error) bool {
	return false
}

// isErrorInvalidName is Windows only (ERROR_INVALID_NAME). A variable so
// tests can stand in for Windows.
var isErrorInvalidName = func(error) bool {
	return false
}
