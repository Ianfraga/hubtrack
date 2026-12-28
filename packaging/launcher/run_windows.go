package main

import (
	"errors"
	"os"
	"os/exec"
	"os/signal"
)

func run(python string, args []string) error {
	signal.Ignore(os.Interrupt) // Ctrl+C reaches Python directly; wait for it to finish
	command := exec.Command(python, args[1:]...)
	command.Stdin, command.Stdout, command.Stderr = os.Stdin, os.Stdout, os.Stderr
	err := command.Run()
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		os.Exit(exit.ExitCode())
	}
	return err
}
