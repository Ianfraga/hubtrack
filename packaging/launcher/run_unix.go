//go:build !windows

package main

import (
	"os"
	"syscall"
)

// The launcher becomes Python, so signals and exit codes need no forwarding.
func run(python string, args []string) error { return syscall.Exec(python, args, os.Environ()) }
