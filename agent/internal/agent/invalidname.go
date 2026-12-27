package agent

import (
	"fmt"
	"path/filepath"
	"runtime"
	"strings"
)

// InvalidNameError refuses a path asked for with a name this system can't
// accept: on Windows, a device name (CON, NUL.txt) or a name Windows calls
// invalid (ERROR_INVALID_NAME: one longer than 255 characters, or with a
// character such as ?). Answered with the code "invalid_name", never as a
// link leading out of the base path, which is what os.Root says of a device
// name. Err is what the system said, nil when it wasn't asked.
type InvalidNameError struct {
	Path string
	Err  error
}

func (e *InvalidNameError) Error() string {
	if e.Err != nil {
		return e.Err.Error()
	}
	return fmt.Sprintf("%s: not a valid name on Windows", e.Path)
}

func (e *InvalidNameError) Unwrap() error { return e.Err }

// windowsNames: whether device names are refused. A variable so tests can
// set it.
var windowsNames = runtime.GOOS == "windows"

// refuseDeviceName refuses relPath (already safe, IsSafeRelativePath) when
// one of its segments is a Windows device name, before anything is opened:
// those the server refuses on every Windows source, and any other os.Root
// would take for a path out of the base (filepath.IsLocal: CONIN$, COM¹).
func refuseDeviceName(relPath string) error {
	if !windowsNames {
		return nil
	}
	for _, segment := range strings.FieldsFunc(relPath, func(r rune) bool { return r == '/' || r == '\\' }) {
		if isWindowsDeviceName(segment) {
			return &InvalidNameError{Path: relPath}
		}
	}
	if !filepath.IsLocal(rootName(relPath)) {
		return &InvalidNameError{Path: relPath}
	}
	return nil
}

// isWindowsDeviceName mirrors backend/app/rules.py's is_windows_device_name:
// whatever the case, with or without an extension, trailing dots and spaces
// ignored.
func isWindowsDeviceName(segment string) bool {
	stem, _, _ := strings.Cut(strings.TrimRight(segment, ". "), ".")
	stem = strings.ToUpper(strings.TrimRight(stem, " "))
	switch stem {
	case "CON", "PRN", "AUX", "NUL":
		return true
	}
	return len(stem) == 4 && (stem[:3] == "COM" || stem[:3] == "LPT") && stem[3] >= '1' && stem[3] <= '9'
}

// openRefused is the error of opening relPath under the base path: an
// InvalidNameError when the system calls the name invalid. Only for the path
// asked for: the same error on the base path itself is a wrong configuration,
// not a path that isn't there.
func openRefused(relPath string, err error) error {
	if isErrorInvalidName(err) {
		return &InvalidNameError{Path: relPath, Err: err}
	}
	return err
}
