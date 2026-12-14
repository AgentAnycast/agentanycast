package main

import (
	"encoding/json"
	"testing"
)

func TestCorpus(t *testing.T) {
	var vectors []vector
	if err := json.Unmarshal(cases, &vectors); err != nil {
		t.Fatal(err)
	}
	want := map[string]int{"post": 201, "read": 200, "delete": 204, "challenge": 401, "unpaired": 403, "route": 403, "method": 405, "version": 201}
	for _, v := range vectors {
		if want[v.ID] != v.Status || v.Status == 0 || v.Upstream != (v.Status != 403 && v.Status != 405) {
			t.Fatalf("unexpected vector %+v", v)
		}
		delete(want, v.ID)
	}
	if len(want) > 0 {
		t.Fatal("missing required cases", want)
	}
}

func TestWireChecks(t *testing.T) {
	const addr = "/ip4/127.0.0.1/tcp/31001/p2p/fixture"
	v := vector{Method: "POST", Path: "/handoff", Command: "a2a", Status: 201, Upstream: true, Input: "hello"}
	received := observation{"POST", "/internal", "hello", "Bearer test", "application/json", "1.0"}
	ok := response{Status: 201, Body: evidence, Connection: addr}
	if err := check(v, ok, []observation{received}, "test", addr); err != nil {
		t.Fatal(err)
	}
	for _, change := range []func(*observation){
		func(r *observation) { r.auth = "Bearer other" },
		func(r *observation) { r.uri = "/internal?changed=true" },
		func(r *observation) { r.version = "" },
		func(r *observation) { r.body = "changed" },
	} {
		r := received
		change(&r)
		if check(v, ok, []observation{r}, "test", addr) == nil {
			t.Fatalf("accepted altered request %+v", r)
		}
	}
	for _, list := range [][]observation{nil, {received, received}} {
		if check(v, ok, list, "test", addr) == nil {
			t.Fatal("accepted missing or duplicate upstream call")
		}
	}
	v.Status = 403
	v.Upstream = false
	denied := response{Status: 403, Connection: addr}
	if check(v, denied, []observation{received}, "test", addr) == nil {
		t.Fatal("accepted upstream invocation before denial")
	}
	if err := check(v, denied, nil, "test", addr); err != nil {
		t.Fatal(err)
	}
}
