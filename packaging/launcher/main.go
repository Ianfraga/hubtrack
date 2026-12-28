// Single-file launcher: carries a private Python runtime plus HubTrack, unpacks them once into the
// user's cache folder and runs them. Nothing is installed and the system Python is never touched.
package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

//go:embed payload.tar.gz
var payload []byte

const boot = "import sys; sys.path.insert(0, sys.argv.pop(1)); from hubtrack.__main__ import main; sys.argv[0] = 'hubtrack'; sys.exit(main())"

func main() {
	root, err := unpack()
	if err != nil {
		fmt.Fprintln(os.Stderr, "HubTrack could not start:", err)
		os.Exit(2)
	}
	python := filepath.Join(root, "python", "bin", "python3.12")
	if runtime.GOOS == "windows" {
		python = filepath.Join(root, "python", "python.exe")
	}
	// -I ignores PYTHONPATH, user site-packages and the current folder.
	args := append([]string{python, "-I", "-c", boot, filepath.Join(root, "app")}, os.Args[1:]...)
	if err := run(python, args); err != nil {
		fmt.Fprintln(os.Stderr, "HubTrack could not start:", err)
		os.Exit(2)
	}
}

func unpack() (string, error) {
	sum := sha256.Sum256(payload)
	base, err := os.UserCacheDir()
	if err != nil {
		return "", err
	}
	base = filepath.Join(base, "hubtrack")
	target := filepath.Join(base, "runtime-"+hex.EncodeToString(sum[:8]))
	if _, err := os.Stat(filepath.Join(target, "complete")); err == nil {
		return target, nil
	}
	if err := os.MkdirAll(base, 0o700); err != nil {
		return "", err
	}
	fmt.Fprintln(os.Stderr, "Preparing HubTrack for first use...")
	work, err := os.MkdirTemp(base, "unpack-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(work) // no-op after a successful rename
	if err := extract(work); err != nil {
		return "", err
	}
	if err := os.WriteFile(filepath.Join(work, "complete"), nil, 0o600); err != nil {
		return "", err
	}
	if err := os.Rename(work, target); err != nil {
		if _, done := os.Stat(filepath.Join(target, "complete")); done == nil {
			return target, nil // another copy finished first
		}
		return "", err
	}
	return target, nil
}

func extract(dir string) error {
	zipped, err := gzip.NewReader(bytes.NewReader(payload))
	if err != nil {
		return err
	}
	for reader := tar.NewReader(zipped); ; {
		entry, err := reader.Next()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		if !filepath.IsLocal(entry.Name) {
			return fmt.Errorf("unexpected path in payload: %s", entry.Name)
		}
		path := filepath.Join(dir, filepath.FromSlash(entry.Name))
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			return err
		}
		switch entry.Typeflag {
		case tar.TypeReg:
			file, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_EXCL, os.FileMode(entry.Mode).Perm())
			if err != nil {
				return err
			}
			_, err = io.Copy(file, reader)
			if closed := file.Close(); err == nil {
				err = closed
			}
			if err != nil {
				return err
			}
		case tar.TypeSymlink:
			if strings.Contains(entry.Linkname, "/") {
				return fmt.Errorf("unexpected link in payload: %s", entry.Name)
			}
			if err := os.Symlink(entry.Linkname, path); err != nil {
				return err
			}
		}
	}
}
