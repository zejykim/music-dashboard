//go:build !windows

package platform

import (
	"errors"
	"syscall"
)

// IsProcessAlive reports whether a process with the given PID currently exists.
// It returns true if signal 0 succeeds or fails with EPERM (process exists, owned by another user).
func IsProcessAlive(pid int) bool {
	if pid <= 0 {
		return false
	}
	err := syscall.Kill(pid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}
