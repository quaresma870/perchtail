// Package docker upgrades a PerchTail installed with Docker Compose: it
// finds the PerchTail container of the updater's own Compose project,
// replaces it with a faithful clone on the verified image, checks the new
// version, and rolls back to the previous container when it isn't ready.
//
// client.go is a minimal client of the Docker Engine API over its Unix
// socket, with the standard library only: the few calls the switch needs.
package docker

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// APIVersion is the Docker Engine API the client speaks (Docker Engine 25
// and later).
const APIVersion = "v1.44"

// maxAnswer bounds what is read from one answer of the Engine API.
const maxAnswer = 8 << 20

// maxExecOutput bounds what is kept of a command's output.
const maxExecOutput = 16 << 10

// ExecUser is who a command run in PerchTail's container runs as: the
// image's perchtail user, which PerchTail itself runs as, never root.
const ExecUser = "10001:10001"

// Client talks to the Docker Engine over its Unix socket.
type Client struct {
	http *http.Client
}

// NewClient returns a client of the Engine listening on the Unix socket at
// path.
func NewClient(path string) *Client {
	transport := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			var dialer net.Dialer
			return dialer.DialContext(ctx, "unix", path)
		},
		MaxIdleConns:          4,
		IdleConnTimeout:       30 * time.Second,
		ResponseHeaderTimeout: 2 * time.Minute,
	}
	return &Client{http: &http.Client{Transport: transport}}
}

// APIError is an answer of the Engine with an error status.
type APIError struct {
	Status  int
	Message string
}

func (e *APIError) Error() string {
	return fmt.Sprintf("docker: %d %s", e.Status, e.Message)
}

// IsNotFound reports whether err is the Engine's 404.
func IsNotFound(err error) bool {
	var apiErr *APIError
	return errors.As(err, &apiErr) && apiErr.Status == http.StatusNotFound
}

func (c *Client) do(ctx context.Context, method, path string, query url.Values, body any) (*http.Response, error) {
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		reader = bytes.NewReader(raw)
	}
	target := "http://docker/" + APIVersion + path
	if len(query) > 0 {
		target += "?" + query.Encode()
	}
	request, err := http.NewRequestWithContext(ctx, method, target, reader)
	if err != nil {
		return nil, err
	}
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	response, err := c.http.Do(request)
	if err != nil {
		return nil, err
	}
	if response.StatusCode >= 300 && response.StatusCode != http.StatusNotModified {
		defer response.Body.Close()
		raw, _ := io.ReadAll(io.LimitReader(response.Body, 4<<10))
		var message struct {
			Message string `json:"message"`
		}
		if json.Unmarshal(raw, &message) != nil || message.Message == "" {
			message.Message = strings.TrimSpace(string(raw))
		}
		return nil, &APIError{Status: response.StatusCode, Message: message.Message}
	}
	return response, nil
}

// call makes a request and decodes the answer into out, when out isn't nil.
func (c *Client) call(ctx context.Context, method, path string, query url.Values, body, out any) error {
	response, err := c.do(ctx, method, path, query, body)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if out == nil {
		_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, maxAnswer))
		return nil
	}
	return json.NewDecoder(io.LimitReader(response.Body, maxAnswer)).Decode(out)
}

// Summary is one container of a list.
type Summary struct {
	ID     string            `json:"Id"`
	Names  []string          `json:"Names"`
	Labels map[string]string `json:"Labels"`
	State  string            `json:"State"`
}

// Name is the container's name, without the leading slash.
func (s Summary) Name() string {
	if len(s.Names) == 0 {
		return ""
	}
	return strings.TrimPrefix(s.Names[0], "/")
}

// ListByLabels lists the containers, running or not, that carry every
// label given.
func (c *Client) ListByLabels(ctx context.Context, labels map[string]string) ([]Summary, error) {
	selectors := make([]string, 0, len(labels))
	for key, value := range labels {
		selectors = append(selectors, key+"="+value)
	}
	filters, err := json.Marshal(map[string][]string{"label": selectors})
	if err != nil {
		return nil, err
	}
	var out []Summary
	query := url.Values{"all": {"1"}, "filters": {string(filters)}}
	if err := c.call(ctx, http.MethodGet, "/containers/json", query, nil, &out); err != nil {
		return nil, err
	}
	return out, nil
}

// Inspect is a container's whole description, kept as it came so that a
// clone loses nothing the client doesn't know about.
func (c *Client) Inspect(ctx context.Context, id string) (map[string]any, error) {
	var out map[string]any
	if err := c.call(ctx, http.MethodGet, "/containers/"+url.PathEscape(id)+"/json", nil, nil, &out); err != nil {
		return nil, err
	}
	return out, nil
}

// InspectImage is an image's description.
func (c *Client) InspectImage(ctx context.Context, ref string) (map[string]any, error) {
	var out map[string]any
	if err := c.call(ctx, http.MethodGet, "/images/"+ref+"/json", nil, nil, &out); err != nil {
		return nil, err
	}
	return out, nil
}

// Stop stops a container, giving it timeout to stop on its own.
func (c *Client) Stop(ctx context.Context, id string, timeout time.Duration) error {
	query := url.Values{"t": {strconv.Itoa(int(timeout / time.Second))}}
	return c.call(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/stop", query, nil, nil)
}

// Rename renames a container.
func (c *Client) Rename(ctx context.Context, id, name string) error {
	query := url.Values{"name": {name}}
	return c.call(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/rename", query, nil, nil)
}

// Create creates a container from a body in the Engine's create format,
// and returns its id.
func (c *Client) Create(ctx context.Context, name string, body map[string]any) (string, error) {
	var out struct {
		ID string `json:"Id"`
	}
	query := url.Values{"name": {name}}
	if err := c.call(ctx, http.MethodPost, "/containers/create", query, body, &out); err != nil {
		return "", err
	}
	if out.ID == "" {
		return "", errors.New("docker: create answered no id")
	}
	return out.ID, nil
}

// Start starts a container.
func (c *Client) Start(ctx context.Context, id string) error {
	return c.call(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/start", nil, nil, nil)
}

// Remove removes a stopped container. Its volumes are kept, anonymous
// ones included.
func (c *Client) Remove(ctx context.Context, id string) error {
	query := url.Values{"v": {"0"}, "force": {"0"}}
	return c.call(ctx, http.MethodDelete, "/containers/"+url.PathEscape(id), query, nil, nil)
}

// Pull pulls an image named by repository@digest. The Engine streams the
// progress as JSON lines; a line with an error fails the pull.
func (c *Client) Pull(ctx context.Context, ref string) error {
	repository, digest, ok := strings.Cut(ref, "@")
	if !ok || !strings.HasPrefix(digest, "sha256:") {
		return fmt.Errorf("docker: pull needs repository@sha256:..., got %q", ref)
	}
	query := url.Values{"fromImage": {repository}, "tag": {digest}}
	response, err := c.do(ctx, http.MethodPost, "/images/create", query, nil)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	scanner := bufio.NewScanner(io.LimitReader(response.Body, 64<<20))
	scanner.Buffer(make([]byte, 64<<10), 1<<20)
	for scanner.Scan() {
		var line struct {
			Error string `json:"error"`
		}
		if json.Unmarshal(scanner.Bytes(), &line) == nil && line.Error != "" {
			return fmt.Errorf("docker: pull: %s", line.Error)
		}
	}
	return scanner.Err()
}

// Exec runs a command in a running container, as ExecUser, and returns its
// exit code and the start of its output.
func (c *Client) Exec(ctx context.Context, id string, cmd []string) (int, string, error) {
	var created struct {
		ID string `json:"Id"`
	}
	body := map[string]any{
		"AttachStdout": true, "AttachStderr": true, "Tty": true, "Cmd": cmd, "User": ExecUser,
	}
	if err := c.call(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/exec", nil, body, &created); err != nil {
		return 0, "", err
	}
	response, err := c.do(ctx, http.MethodPost, "/exec/"+url.PathEscape(created.ID)+"/start", nil,
		map[string]any{"Detach": false, "Tty": true})
	if err != nil {
		return 0, "", err
	}
	output, _ := io.ReadAll(io.LimitReader(response.Body, maxExecOutput))
	_, _ = io.CopyN(io.Discard, response.Body, 1<<20)
	_ = response.Body.Close()
	var inspected struct {
		Running  bool `json:"Running"`
		ExitCode int  `json:"ExitCode"`
	}
	if err := c.call(ctx, http.MethodGet, "/exec/"+url.PathEscape(created.ID)+"/json", nil, nil, &inspected); err != nil {
		return 0, "", err
	}
	if inspected.Running {
		return 0, "", errors.New("docker: the command is still running")
	}
	return inspected.ExitCode, string(output), nil
}
