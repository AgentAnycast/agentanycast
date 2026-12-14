// Command conformance drives two independent executables on loopback.
package main

import (
	"bufio"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

//go:embed cases.json
var cases []byte

type vector struct {
	ID, Command, Method, Path, Input string
	WrongToken, Foreign, Upstream    bool
	Status                           int
}
type response struct {
	Status                             int
	Body, Challenge, Allow, Connection string
}
type observation struct{ method, uri, body, auth, media, version string }
type fixture struct {
	mu   sync.Mutex
	seen []observation
}

const challenge = `Bearer realm="fixture"`
const evidence = "release evidence received"

func (f *fixture) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	data, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 4096))
	f.mu.Lock()
	f.seen = append(f.seen, observation{
		method: r.Method, uri: r.RequestURI, body: string(data),
		auth: r.Header.Get("Authorization"), media: r.Header.Get("Content-Type"),
		version: r.Header.Get("A2A-Version"),
	})
	f.mu.Unlock()
	if err != nil {
		w.WriteHeader(400)
		return
	}
	if r.Header.Get("Authorization") != "Bearer fixture-owner" {
		w.Header().Set("WWW-Authenticate", challenge)
		w.WriteHeader(401)
		return
	}
	switch r.Method {
	case "DELETE":
		w.WriteHeader(204)
		return
	case "POST":
		w.WriteHeader(201)
	}
	io.WriteString(w, evidence)
}

func (f *fixture) take() []observation {
	f.mu.Lock()
	defer f.mu.Unlock()
	result := f.seen
	f.seen = nil
	return result
}

func check(v vector, got response, seen []observation, token, address string) error {
	if v.Upstream {
		if len(seen) != 1 {
			return fmt.Errorf("expected one upstream call, got %d", len(seen))
		}
		r := seen[0]
		if r.method != v.Method || r.uri != "/internal"+strings.TrimPrefix(v.Path, "/handoff") || r.body != v.Input {
			return errors.New("upstream method, mapped path, query or body changed")
		}
		if r.auth != "Bearer "+token {
			return errors.New("credential not preserved")
		}
		if v.Command == "a2a" && (r.media != "application/json" || r.version != "1.0") {
			return errors.New("A2A version or media type missing")
		}
	} else if len(seen) != 0 {
		return errors.New("denied request reached upstream")
	}
	if got.Status != v.Status {
		return fmt.Errorf("expected HTTP %d, got %d", v.Status, got.Status)
	}
	transport, _, _ := strings.Cut(address, "/p2p/")
	if got.Connection != transport && got.Connection != address {
		return errors.New("expected direct loopback connection")
	}
	switch got.Status {
	case 200, 201:
		if got.Body != evidence {
			return errors.New("response body changed")
		}
	case 204:
		if got.Body != "" {
			return errors.New("unexpected response body")
		}
	case 401:
		if got.Challenge != challenge {
			return errors.New("missing authentication challenge")
		}
	case 405:
		if got.Allow != "GET, POST, DELETE" {
			return errors.New("incorrect Allow header")
		}
	}
	return nil
}

// This adapter is only needed when testing the preview daemon as the owner.
func configure(home, allowed, upstream string) (string, error) {
	data := fmt.Sprintf(`key_path = %q
store_path = %q
grpc_listen = %q
listen_addrs = ["/ip4/127.0.0.1/tcp/0"]
bootstrap_peers = []
enable_mdns = false
enable_relay_client = false
enable_hole_punching = false
[anycast]
auto_register = false
enable_dht = false
[anp]
enabled = false
[[private_http.exports]]
path = "/handoff"
upstream = %q
allowed_peers = [%q]
`, home+"/key", home+"/store", "unix://"+home+"/rpc.sock", upstream, allowed)
	path := filepath.Join(home, "node.toml")
	return path, os.WriteFile(path, []byte(data), 0600)
}

func invoke(ctx context.Context, exe, input string, args ...string) (string, error) {
	timed, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(timed, exe, args...)
	cmd.Stdin = strings.NewReader(input)
	cmd.Stderr = os.Stderr
	data, err := cmd.Output()
	return strings.TrimSpace(string(data)), err
}

type result struct {
	ID     string `json:"id"`
	Status int    `json:"status"`
	Calls  int    `json:"upstreamCalls"`
	Error  string `json:"error,omitempty"`
}

func run(caller, owner string, node bool, results *[]result) error {
	var vectors []vector
	if err := json.Unmarshal(cases, &vectors); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	home, err := os.MkdirTemp("/tmp", "aa-check-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(home)
	key, other := home+"/caller", home+"/other"
	allowed, err := invoke(ctx, caller, "", "key", key)
	if err != nil {
		return fmt.Errorf("caller identity: %w", err)
	}
	foreign, err := invoke(ctx, caller, "", "key", other)
	if err != nil {
		return fmt.Errorf("second identity: %w", err)
	}
	if allowed == "" || foreign == "" || allowed == foreign {
		return errors.New("expected two distinct peer IDs")
	}
	f := new(fixture)
	server := httptest.NewServer(f)
	defer server.Close()
	target := server.URL + "/internal"
	var args []string
	var ownerID string
	if node {
		config, err := configure(home, allowed, target)
		if err != nil {
			return err
		}
		args = []string{"-config", config}
	} else {
		ownerID, err = invoke(ctx, owner, "", "key", home+"/owner")
		if err != nil {
			return fmt.Errorf("owner identity: %w", err)
		}
		args = []string{"export", home + "/owner", allowed, target}
	}
	cmd := exec.CommandContext(ctx, owner, args...)
	pipe, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	cmd.Stderr = os.Stderr
	if err = cmd.Start(); err != nil {
		return err
	}
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	ready := make(chan string, 1)
	go func() {
		reader := bufio.NewReader(pipe)
		var addr string
		for {
			line, err := reader.ReadString('\n')
			if err != nil {
				break
			}
			if node && strings.HasPrefix(line, "PEER_ID=") {
				ownerID = strings.TrimSpace(strings.TrimPrefix(line, "PEER_ID="))
				continue
			}
			if node && !strings.HasPrefix(line, "LISTEN_ADDR=") {
				continue
			}
			addr = strings.TrimSpace(strings.TrimPrefix(line, "LISTEN_ADDR="))
			break
		}
		ready <- addr
		io.Copy(io.Discard, reader)
	}()
	var address string
	select {
	case address = <-ready:
	case <-time.After(15 * time.Second):
		return errors.New("owner startup timed out")
	}
	if !regexp.MustCompile(`^/ip4/127\.0\.0\.1/tcp/[0-9]+/p2p/[a-zA-Z0-9]+$`).MatchString(address) {
		return errors.New("expected a loopback peer address")
	}
	if ownerID == "" || !strings.HasSuffix(address, "/p2p/"+ownerID) {
		return errors.New("owner address does not match its generated identity")
	}
	failed := false
	for _, v := range vectors {
		credential := "fixture-owner"
		if v.WrongToken {
			credential = "wrong-token"
		}
		identity := key
		if v.Foreign {
			identity = other
		}
		raw, err := invoke(ctx, caller, v.Input, v.Command, identity, address, v.Method, v.Path, credential)
		var got response
		seen := f.take()
		if err == nil {
			err = json.Unmarshal([]byte(raw), &got)
		}
		if err == nil {
			err = check(v, got, seen, credential, address)
		}
		r := result{ID: v.ID, Status: got.Status, Calls: len(seen)}
		if err != nil {
			failed = true
			r.Error = err.Error()
		}
		*results = append(*results, r)
	}
	if failed || len(vectors) == 0 {
		return errors.New("conformance failed")
	}
	return nil
}

func main() {
	caller := flag.String("caller", "", "caller executable")
	owner := flag.String("owner", "", "owner executable")
	node := flag.Bool("node-owner", false, "configure owner as an AgentAnycast daemon")
	flag.Parse()
	if *caller == "" || *owner == "" || flag.NArg() != 0 {
		flag.Usage()
		os.Exit(2)
	}
	results := []result{}
	err := run(*caller, *owner, *node, &results)
	report := map[string]any{
		"profile": "/agentanycast/private-http/0.1.0", "transport": "direct",
		"vectorsSha256": fmt.Sprintf("%x", sha256.Sum256(cases)),
		"passed":        err == nil, "cases": results,
	}
	if err != nil {
		report["error"] = err.Error()
	}
	if json.NewEncoder(os.Stdout).Encode(report) != nil || err != nil {
		os.Exit(1)
	}
}
