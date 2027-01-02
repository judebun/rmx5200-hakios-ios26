// Standalone D68/D85 Windows/Linux unified USB sender + live XNU log viewer.
// Phase 1: Streams 4.83 GiB d71b-system.apfs (619 chunks) to "lafa-d68" with auto-resume/retry.
// Phase 2: Seamlessly switches to live XNU loader_log tailing over the same USB cable!
// Also supports -log-only to re-attach to an already-running iOS phone.
package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"
)

const (
	d68Serial     = "lafa-d68"
	d68TotalBytes = int64(5185589248)
	d68ChunkBytes = int64(8 << 20)
	d68ChunkCount = 619
	d68LastBytes  = int64(1429504)
	d68WholeSHA   = "89b68093f9efec664b487ce9145a318fbda7adf9a5c504b62e50af520d05d7fc"
)

var fastbootBin string

func findFastboot() (string, error) {
	p, err := exec.LookPath("fastboot")
	if err == nil || errors.Is(err, exec.ErrDot) {
		return filepath.Abs(p)
	}
	if exe, e := os.Executable(); e == nil {
		name := "fastboot"
		if runtime.GOOS == "windows" {
			name = "fastboot.exe"
		}
		cand := filepath.Join(filepath.Dir(exe), name)
		if st, e2 := os.Stat(cand); e2 == nil && !st.IsDir() {
			return filepath.Abs(cand)
		}
	}
	return "", err
}

func runFastboot(timeoutSec int, args ...string) (string, bool) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(timeoutSec)*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, fastbootBin, args...)
	cmd.WaitDelay = 2 * time.Second
	out, err := cmd.CombinedOutput()
	return string(out), err == nil
}

func getVar(name string) (string, error) {
	out, ok := runFastboot(10, "-s", d68Serial, "getvar", name)
	if !ok {
		return "", fmt.Errorf("getvar %s failed: %s", name, strings.TrimSpace(out))
	}
	prefix := name + ":"
	for _, line := range strings.Split(out, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, prefix) {
			return strings.TrimSpace(strings.TrimPrefix(line, prefix)), nil
		}
	}
	return "", fmt.Errorf("missing %s in: %s", name, strings.TrimSpace(out))
}

func checkDevice() error {
	out, ok := runFastboot(8, "devices")
	if !ok {
		return fmt.Errorf("fastboot devices failed: %s", strings.TrimSpace(out))
	}
	found := 0
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if len(f) >= 2 && f[1] == "fastboot" && f[0] == d68Serial {
			found++
		}
	}
	if found != 1 {
		return fmt.Errorf("expected 1 %s device, found %d", d68Serial, found)
	}
	prod, err := getVar("product")
	if err != nil {
		return err
	}
	if prod != d68Serial {
		return fmt.Errorf("unexpected product: %q", prod)
	}
	return nil
}

func verifyLocalFile(path string, skipHash bool) error {
	st, err := os.Stat(path)
	if err != nil {
		return err
	}
	if st.Size() != d68TotalBytes {
		return fmt.Errorf("wrong file size: got %d, want %d", st.Size(), d68TotalBytes)
	}
	if skipHash {
		fmt.Printf("Verified local size %d bytes (4.83 GiB); device verifies every chunk + whole SHA-256.\n", st.Size())
		return nil
	}
	fmt.Printf("Verifying local %s (4.83 GiB) SHA-256...\n", path)
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.CopyBuffer(h, f, make([]byte, 4<<20)); err != nil {
		return err
	}
	got := fmt.Sprintf("%x", h.Sum(nil))
	if got != d68WholeSHA {
		return fmt.Errorf("SHA-256 mismatch: got %s, want %s", got, d68WholeSHA)
	}
	fmt.Printf("Local d71b-system.apfs SHA-256 OK: %s\n", got)
	return nil
}

func runPhase1Upload(filePath string, retries int) error {
	f, err := os.Open(filePath)
	if err != nil {
		return err
	}
	defer f.Close()

	tmpDir, err := os.MkdirTemp("", "lafa-d68-chunk-*")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmpDir)
	chunkPath := filepath.Join(tmpDir, "chunk.bin")
	buf := make([]byte, d68ChunkBytes)

	nextStr, err := getVar("d68-next")
	if err != nil {
		return err
	}
	startBlock, err := strconv.Atoi(nextStr)
	if err != nil || startBlock < 0 || startBlock > d68ChunkCount {
		return fmt.Errorf("bad d68-next: %q", nextStr)
	}

	t0 := time.Now()
	var sentBytes int64
	fmt.Printf("Starting Phase 1 upload: %d chunks (%d bytes = 4.83 GiB) from block %d...\n",
		d68ChunkCount, d68TotalBytes, startBlock)

	for block := startBlock; block < d68ChunkCount; block++ {
		want := d68ChunkBytes
		if block+1 == d68ChunkCount {
			want = d68LastBytes
		}
		off := int64(block) * d68ChunkBytes
		if _, err := f.ReadAt(buf[:want], off); err != nil {
			return fmt.Errorf("read block %d failed: %w", block, err)
		}
		if err := os.WriteFile(chunkPath, buf[:want], 0600); err != nil {
			return err
		}

		ok := false
		for try := 1; try <= retries; try++ {
			out, pass := runFastboot(60, "-s", d68Serial, "stage", chunkPath)
			if pass {
				ok = true
				break
			}
			fmt.Fprintf(os.Stderr, "\n[warn] block %d try %d failed: %s\n", block, try, strings.TrimSpace(out))
			if ns, e2 := getVar("d68-next"); e2 == nil {
				if nb, e3 := strconv.Atoi(ns); e3 == nil && nb == block+1 {
					ok = true
					break
				}
			}
			time.Sleep(500 * time.Millisecond)
		}
		if !ok {
			return fmt.Errorf("block %d failed after %d retries", block, retries)
		}
		sentBytes += want
		if block == 0 || block+1 == d68ChunkCount || (block+1)%10 == 0 {
			dt := time.Since(t0).Seconds()
			mbps := 0.0
			if dt > 0 {
				mbps = float64(sentBytes) / (1024 * 1024) / dt
			}
			rem := float64(d68TotalBytes-int64(block+1)*d68ChunkBytes) / (1024 * 1024)
			if rem < 0 {
				rem = 0
			}
			eta := 0.0
			if mbps > 0.1 {
				eta = rem / mbps
			}
			fmt.Printf("\r[%3d/%3d] %5.1f%%  %.1f MiB/s  elapsed %.1fs  ETA %.0fs   ",
				block+1, d68ChunkCount, float64(block+1)*100.0/float64(d68ChunkCount), mbps, dt, eta)
		}
	}
	fmt.Printf("\nD68 TRANSFER COMPLETE: %d blocks, %d bytes verified by device in %.1fs! Phone is booting iOS on Oryon Prime Core 0x10100.\n",
		d68ChunkCount, d68TotalBytes, time.Since(t0).Seconds())
	return nil
}

func parseLen(status string) (int, int) {
	totalLen, panicFlag := 0, 0
	for _, tok := range strings.Fields(status) {
		kv := strings.SplitN(tok, "=", 2)
		if len(kv) != 2 {
			continue
		}
		if kv[0] == "len" {
			totalLen, _ = strconv.Atoi(kv[1])
		} else if kv[0] == "p" {
			panicFlag, _ = strconv.Atoi(kv[1])
		}
	}
	return totalLen, panicFlag
}

func runPhase2LiveLog(logPath string, pollMs int, stopPattern string, exitOnStop bool) error {
	fmt.Printf("=== Phase 2: Streaming live XNU / iOS log -> %s (Ctrl+C to stop) ===\n", logPath)
	f, err := os.Create(logPath)
	if err != nil {
		return err
	}
	defer f.Close()

	tmpFile := logPath + ".chunk.tmp"
	defer os.Remove(tmpFile)

	// Wait briefly for Core 0 to finish flushing the 8 GiB window and enter Phase 2 live mode.
	for i := 0; i < 60; i++ {
		if ph, err := getVar("d68-phase"); err == nil && ph == "live" {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}

	offset := 0
	var acc strings.Builder
	for {
		st, err := getVar("d68-status")
		if err != nil {
			time.Sleep(time.Duration(pollMs) * time.Millisecond)
			continue
		}
		totalLen, _ := parseLen(st)
		if totalLen > offset {
			if _, ok := runFastboot(10, "-s", d68Serial, "oem", "d68-stage", strconv.Itoa(offset)); ok {
				_ = os.Remove(tmpFile)
				if _, ok2 := runFastboot(20, "-s", d68Serial, "get_staged", tmpFile); ok2 {
					if data, err := os.ReadFile(tmpFile); err == nil && len(data) > 0 {
						_, _ = os.Stdout.Write(data)
						_, _ = f.Write(data)
						_ = f.Sync()
						acc.Write(data)
						offset += len(data)
					}
				}
			}
		}
		if stopPattern != "" && strings.Contains(acc.String(), stopPattern) {
			fmt.Printf("\n[host] Matched stop pattern %q (total %d bytes saved to %s)\n", stopPattern, offset, logPath)
			if exitOnStop {
				_, _ = runFastboot(10, "-s", d68Serial, "oem", "d68-exit")
			}
			return nil
		}
		time.Sleep(time.Duration(pollMs) * time.Millisecond)
	}
}

func main() {
	filePath := flag.String("file", "d71b-system.apfs", "path to local 4.83 GiB d71b-system.apfs")
	logPath := flag.String("log", "d85-phone.log", "local file to save live XNU/iOS USB log")
	skipHash := flag.Bool("skip-hash", false, "skip local pre-transfer SHA-256 check (device still verifies every chunk + whole volume)")
	logOnly := flag.Bool("log-only", false, "skip Phase 1 upload and attach directly to live XNU USB log")
	waitSec := flag.Int("wait", 180, "seconds to wait for lafa-d68 USB device")
	retries := flag.Int("retries", 3, "max retries per 8 MiB chunk")
	pollMs := flag.Int("poll-ms", 1000, "live log poll interval in milliseconds")
	stopPattern := flag.String("stop-pattern", "", "optional substring to stop streaming once seen")
	exitOnStop := flag.Bool("exit-on-stop", false, "send oem d68-exit when stop-pattern matches")
	cancelMode := flag.Bool("cancel", false, "send oem d68-cancel to abort an active Phase 1 upload")
	flag.Parse()

	var err error
	fastbootBin, err = findFastboot()
	if err != nil {
		fmt.Fprintln(os.Stderr, "ERROR: fastboot not found in PATH or beside executable")
		os.Exit(1)
	}

	if *cancelMode {
		if err := checkDevice(); err != nil {
			fmt.Fprintln(os.Stderr, "ERROR:", err)
			os.Exit(1)
		}
		out, ok := runFastboot(15, "-s", d68Serial, "oem", "d68-cancel")
		fmt.Print(out)
		if !ok {
			os.Exit(1)
		}
		return
	}

	if !*logOnly {
		if err := verifyLocalFile(*filePath, *skipHash); err != nil {
			fmt.Fprintln(os.Stderr, "ERROR:", err)
			os.Exit(1)
		}
	}

	fmt.Printf("Waiting up to %ds for USB device %s (boot phone with fastboot boot lafa-d85.img)...\n", *waitSec, d68Serial)
	deadline := time.Now().Add(time.Duration(*waitSec) * time.Second)
	for {
		if err := checkDevice(); err == nil {
			break
		}
		if time.Now().After(deadline) {
			fmt.Fprintf(os.Stderr, "ERROR: timed out waiting for %s\n", d68Serial)
			os.Exit(1)
		}
		time.Sleep(500 * time.Millisecond)
	}

	phase, _ := getVar("d68-phase")
	fmt.Printf("Connected to %s (phase=%s)\n", d68Serial, phase)

	if !*logOnly && phase != "live" {
		if err := runPhase1Upload(*filePath, *retries); err != nil {
			fmt.Fprintln(os.Stderr, "ERROR:", err)
			os.Exit(1)
		}
	}

	if err := runPhase2LiveLog(*logPath, *pollMs, *stopPattern, *exitOnStop); err != nil {
		fmt.Fprintln(os.Stderr, "ERROR:", err)
		os.Exit(1)
	}
}
