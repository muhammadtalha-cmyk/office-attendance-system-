package main

import (
	"log"
	"net/http"
	"net/http/pprof"
)

// startPprof serves Go's profiler on its OWN mux and address (flag -pprof 127.0.0.1:6060). Off by default.
func startPprof(addr string) {
	if addr == "" {
		return
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/debug/pprof/", pprof.Index)
	mux.HandleFunc("/debug/pprof/cmdline", pprof.Cmdline)
	mux.HandleFunc("/debug/pprof/profile", pprof.Profile)
	mux.HandleFunc("/debug/pprof/symbol", pprof.Symbol)
	mux.HandleFunc("/debug/pprof/trace", pprof.Trace)
	go func() {
		log.Printf("pprof on http://%s/debug/pprof/", addr)
		log.Println(http.ListenAndServe(addr, mux))
	}()
}
