//go:build windows

package platform

// IsProcessAlive reports whether a process with the given PID currently exists.
// Always returns false on Windows (POSIX runtime web.json integration is Linux-only).
func IsProcessAlive(pid int) bool {
	return false
}
