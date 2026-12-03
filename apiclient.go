package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

// APIClient talks to the attendance server's INTERNAL API (localhost + shared token). Never used inside the frame loop.
type APIClient struct {
	base  string
	token string
	hc    *http.Client
}

func NewAPIClient(base, token string) *APIClient {
	return &APIClient{base: strings.TrimRight(base, "/"), token: token, hc: &http.Client{Timeout: 5 * time.Second}}
}

// setInternalToken adds the shared secret (env MG_INTERNAL_TOKEN) to a request when one is configured.
func setInternalToken(req *http.Request) {
	if tok := os.Getenv("MG_INTERNAL_TOKEN"); tok != "" {
		req.Header.Set("X-Internal-Token", tok)
	}
}

// Get returns the body, the new ETag, and notModified=true on HTTP 304.
func (a *APIClient) Get(path, etag string) (body []byte, newETag string, notModified bool, err error) {
	req, err := http.NewRequest(http.MethodGet, a.base+path, nil)
	if err != nil {
		return nil, "", false, err
	}
	req.Header.Set("X-Internal-Token", a.token)
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}
	resp, err := a.hc.Do(req)
	if err != nil {
		return nil, "", false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotModified {
		return nil, etag, true, nil
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return nil, "", false, err
	}
	if resp.StatusCode != http.StatusOK {
		return nil, "", false, fmt.Errorf("GET %s: HTTP %d", path, resp.StatusCode)
	}
	return data, resp.Header.Get("ETag"), false, nil
}

// PostJSON posts v as JSON; any non-2xx status (e.g. 503 while the database is down) is an error so the caller retries.
func (a *APIClient) PostJSON(path string, v interface{}) error {
	buf, err := json.Marshal(v)
	if err != nil {
		return err
	}
	req, err := http.NewRequest(http.MethodPost, a.base+path, bytes.NewReader(buf))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Internal-Token", a.token)
	resp, err := a.hc.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	if resp.StatusCode/100 != 2 {
		return fmt.Errorf("POST %s: HTTP %d", path, resp.StatusCode)
	}
	return nil
}
