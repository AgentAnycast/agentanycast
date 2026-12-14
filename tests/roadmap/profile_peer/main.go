// Command profile_peer tests the published Private HTTP wire profile.
// It depends on libp2p and net/http, with no AgentAnycast package imports.
package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/libp2p/go-libp2p"
	"github.com/libp2p/go-libp2p/core/crypto"
	"github.com/libp2p/go-libp2p/core/host"
	"github.com/libp2p/go-libp2p/core/network"
	"github.com/libp2p/go-libp2p/core/peer"
	"github.com/libp2p/go-libp2p/core/protocol"
	circuit "github.com/libp2p/go-libp2p/p2p/protocol/circuitv2/client"
	"github.com/multiformats/go-multiaddr"
)

const profile protocol.ID = "/agentanycast/private-http/0.1.0"

func main() {
	if err := run(os.Args[1:]); err != nil {
		log.Fatal(err)
	}
}

func run(args []string) error {
	if len(args) < 2 {
		return errors.New("usage: profile_peer key|export|request|a2a keyfile ...")
	}
	if args[0] == "key" {
		key, _, err := crypto.GenerateEd25519Key(rand.Reader)
		if err != nil {
			return err
		}
		keyData, err := crypto.MarshalPrivateKey(key)
		if err != nil {
			return err
		}
		destination, err := os.OpenFile(args[1], os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			return err
		}
		_, writeErr := destination.Write(keyData)
		if err := errors.Join(writeErr, destination.Close()); err != nil {
			return err
		}
		id, err := peer.IDFromPrivateKey(key)
		if err == nil {
			fmt.Println(id)
		}
		return err
	}

	keyData, err := os.ReadFile(args[1])
	if err != nil {
		return err
	}
	key, err := crypto.UnmarshalPrivateKey(keyData)
	if err != nil {
		return err
	}
	listen := libp2p.NoListenAddrs
	if args[0] == "export" && len(args) == 4 {
		listen = libp2p.ListenAddrStrings("/ip4/127.0.0.1/tcp/0")
	}
	h, err := libp2p.New(libp2p.Identity(key), listen, libp2p.EnableRelay())
	if err != nil {
		return err
	}
	defer h.Close()
	switch args[0] {
	case "export":
		if len(args) != 4 && len(args) != 5 {
			return errors.New("usage: profile_peer export keyfile allowed-peer upstream [relay]")
		}
		return export(h, args[2], args[3], args[4:])
	case "request", "a2a":
		if len(args) != 6 {
			return errors.New("usage: profile_peer request keyfile peer method path credential")
		}
		return request(h, args[2], args[3], args[4], args[5], args[0] == "a2a")
	default:
		return fmt.Errorf("unknown command %q", args[0])
	}
}

func addressInfo(raw string) (*peer.AddrInfo, error) {
	address, err := multiaddr.NewMultiaddr(raw)
	if err != nil {
		return nil, err
	}
	return peer.AddrInfoFromP2pAddr(address)
}

func request(h host.Host, remote, method, path, credential string, a2a bool) error {
	destination, err := addressInfo(remote)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	ctx = network.WithAllowLimitedConn(ctx, "profile probe")
	// An owner can renew its reservation before the relay releases the
	// previous connection. Only dial setup is safe to repeat here.
	for {
		err := h.Connect(ctx, *destination)
		if err == nil {
			break
		}
		if !strings.Contains(remote, "/p2p-circuit/") {
			return err
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("relay connection unavailable: %w", err)
		case <-time.After(500 * time.Millisecond):
		}
	}
	stream, err := h.NewStream(ctx, destination.ID, profile)
	if err != nil {
		return err
	}
	defer stream.Close()
	if err := stream.SetDeadline(time.Now().Add(10 * time.Second)); err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, method, "http://profile.invalid"+path, nil)
	if err != nil {
		return err
	}
	req.Close = true
	req.Header.Set("Authorization", "Bearer "+credential)
	if method == http.MethodPost {
		req.Body = os.Stdin
		req.Header.Set("Content-Type", "text/plain")
		if a2a {
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("A2A-Version", "1.0")
		}
	}
	if err := req.Write(stream); err != nil {
		return err
	}
	res, err := http.ReadResponse(bufio.NewReader(stream), req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	payload, err := io.ReadAll(io.LimitReader(res.Body, 1<<20))
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{
		"status": res.StatusCode, "body": string(payload),
		"challenge": res.Header.Get("WWW-Authenticate"), "allow": res.Header.Get("Allow"),
		"connection": stream.Conn().RemoteMultiaddr().String(),
	})
}

func export(h host.Host, allowed, upstream string, relays []string) error {
	allowedPeer, err := peer.Decode(allowed)
	if err != nil {
		return err
	}
	target, err := url.Parse(upstream)
	if err != nil {
		return err
	}
	client := &http.Client{
		Timeout:       10 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	h.SetStreamHandler(profile, func(stream network.Stream) {
		defer stream.Close()
		if err := stream.SetDeadline(time.Now().Add(10 * time.Second)); err != nil {
			return
		}
		if err := forward(stream, allowedPeer, target, client); err != nil {
			log.Print(err)
		}
	})
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	var endpoint string
	if len(relays) == 1 {
		relayPeer, err := addressInfo(relays[0])
		if err != nil {
			return err
		}
		reserveContext, cancel := context.WithTimeout(ctx, 10*time.Second)
		_, err = circuit.Reserve(reserveContext, h, *relayPeer)
		cancel()
		if err != nil {
			return err
		}
		endpoint = relays[0] + "/p2p-circuit"
	} else {
		endpoint = h.Addrs()[0].String()
	}
	fmt.Printf("%s/p2p/%s\n", endpoint, h.ID())
	<-ctx.Done()
	return nil
}

func forward(stream network.Stream, allowed peer.ID, target *url.URL, client *http.Client) error {
	req, err := http.ReadRequest(bufio.NewReader(stream))
	if err != nil {
		return err
	}
	defer req.Body.Close()
	response := func(status int) *http.Response {
		return &http.Response{
			StatusCode: status, ProtoMajor: 1, ProtoMinor: 1, Request: req, Close: true,
			Body: io.NopCloser(strings.NewReader(http.StatusText(status))),
		}
	}
	if stream.Conn().RemotePeer() != allowed || req.URL.EscapedPath() != "/handoff" ||
		req.URL.IsAbs() || req.URL.Host != "" {
		return response(http.StatusForbidden).Write(stream)
	}
	switch req.Method {
	case http.MethodGet, http.MethodPost, http.MethodDelete:
	default:
		res := response(http.StatusMethodNotAllowed)
		res.Header = http.Header{"Allow": {"GET, POST, DELETE"}}
		return res.Write(stream)
	}
	endpoint := *target
	endpoint.RawQuery = req.URL.RawQuery
	outgoing, err := http.NewRequest(req.Method, endpoint.String(), req.Body)
	if err != nil {
		return err
	}
	outgoing.Header.Set("Authorization", req.Header.Get("Authorization"))
	outgoing.Header.Set("Content-Type", req.Header.Get("Content-Type"))
	for _, value := range req.Header.Values("A2A-Version") {
		outgoing.Header.Add("A2A-Version", value)
	}
	res, err := client.Do(outgoing)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	res.Close = true
	return res.Write(stream)
}
