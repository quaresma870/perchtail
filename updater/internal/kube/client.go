// Package kube upgrades a PerchTail installed with its Helm chart on
// Kubernetes: it upgrades the chart's release to the verified chart and
// image with the helm binary, follows the new pod through the Kubernetes
// API, and rolls the release back when the new version isn't ready.
//
// client.go is a minimal, read-only client of the Kubernetes API, with the
// standard library only: the Deployment, ReplicaSets and pods of the
// release, read with the ServiceAccount's token.
package kube

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// ServiceAccountDir is where Kubernetes mounts the pod's ServiceAccount
// token, CA and namespace.
const ServiceAccountDir = "/var/run/secrets/kubernetes.io/serviceaccount"

// maxAnswer bounds what is read from one answer of the API.
const maxAnswer = 8 << 20

// Client reads the Kubernetes API.
type Client struct {
	// Base is the API server's URL, without a trailing slash.
	Base string
	// TokenFile is read again before every request, as Kubernetes rotates
	// bound ServiceAccount tokens.
	TokenFile string
	HTTP      *http.Client
}

// NewInCluster returns a client of the cluster the pod runs in: the API
// server from KUBERNETES_SERVICE_HOST and KUBERNETES_SERVICE_PORT, trusted
// with the ServiceAccount's CA only.
func NewInCluster() (*Client, error) {
	host := os.Getenv("KUBERNETES_SERVICE_HOST")
	port := os.Getenv("KUBERNETES_SERVICE_PORT")
	if host == "" || port == "" {
		return nil, errors.New("not running in a Kubernetes pod (KUBERNETES_SERVICE_HOST and KUBERNETES_SERVICE_PORT are unset)")
	}
	ca, err := os.ReadFile(filepath.Join(ServiceAccountDir, "ca.crt"))
	if err != nil {
		return nil, fmt.Errorf("the ServiceAccount's CA can't be read: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(ca) {
		return nil, errors.New("the ServiceAccount's CA isn't a PEM certificate")
	}
	return NewClient("https://"+net.JoinHostPort(host, port), filepath.Join(ServiceAccountDir, "token"), pool), nil
}

// NewClient returns a client of the API server at base, trusting roots.
func NewClient(base, tokenFile string, roots *x509.CertPool) *Client {
	transport := &http.Transport{
		TLSClientConfig:       &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12},
		MaxIdleConns:          4,
		IdleConnTimeout:       30 * time.Second,
		ResponseHeaderTimeout: 30 * time.Second,
	}
	return &Client{
		Base:      strings.TrimSuffix(base, "/"),
		TokenFile: tokenFile,
		HTTP:      &http.Client{Transport: transport, Timeout: time.Minute},
	}
}

// APIError is an answer of the API with an error status.
type APIError struct {
	Status int
}

func (e *APIError) Error() string { return fmt.Sprintf("kubernetes: %d", e.Status) }

func (c *Client) get(ctx context.Context, path string, query url.Values, out any) error {
	token, err := os.ReadFile(c.TokenFile)
	if err != nil {
		return fmt.Errorf("the ServiceAccount's token can't be read: %w", err)
	}
	target := c.Base + path
	if len(query) > 0 {
		target += "?" + query.Encode()
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return err
	}
	request.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
	request.Header.Set("Accept", "application/json")
	response, err := c.HTTP.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		// The answer's message is left out: only the status is kept.
		_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, maxAnswer))
		return &APIError{Status: response.StatusCode}
	}
	raw, err := io.ReadAll(io.LimitReader(response.Body, maxAnswer+1))
	if err != nil {
		return err
	}
	if len(raw) > maxAnswer {
		return errors.New("kubernetes: answer too large")
	}
	return json.Unmarshal(raw, out)
}

// Metadata is the part of an object's metadata the backend reads.
type Metadata struct {
	Name              string            `json:"name"`
	Namespace         string            `json:"namespace"`
	UID               string            `json:"uid"`
	Generation        int64             `json:"generation"`
	Labels            map[string]string `json:"labels"`
	Annotations       map[string]string `json:"annotations"`
	OwnerReferences   []OwnerReference  `json:"ownerReferences"`
	DeletionTimestamp *string           `json:"deletionTimestamp"`
}

// OwnerReference names the object that owns another.
type OwnerReference struct {
	Kind       string `json:"kind"`
	UID        string `json:"uid"`
	Controller bool   `json:"controller"`
}

// OwnedBy reports whether uid is the object's controller.
func (m Metadata) OwnedBy(uid string) bool {
	for _, owner := range m.OwnerReferences {
		if owner.Controller && owner.UID == uid {
			return true
		}
	}
	return false
}

// Condition is a condition of a Deployment or a pod.
type Condition struct {
	Type   string `json:"type"`
	Status string `json:"status"`
	Reason string `json:"reason"`
}

// Deployment is the part of a Deployment the backend reads.
type Deployment struct {
	Metadata Metadata `json:"metadata"`
	Status   struct {
		ObservedGeneration int64       `json:"observedGeneration"`
		Conditions         []Condition `json:"conditions"`
	} `json:"status"`
}

// ReplicaSet is the part of a ReplicaSet the backend reads.
type ReplicaSet struct {
	Metadata Metadata `json:"metadata"`
	Spec     struct {
		Template struct {
			Spec struct {
				Containers []struct {
					Name  string `json:"name"`
					Image string `json:"image"`
				} `json:"containers"`
			} `json:"spec"`
		} `json:"template"`
	} `json:"spec"`
}

// Image is the image the ReplicaSet's pods run in the named container.
func (rs *ReplicaSet) Image(container string) string {
	for _, c := range rs.Spec.Template.Spec.Containers {
		if c.Name == container {
			return c.Image
		}
	}
	return ""
}

// ContainerStatus is the part of a container's status the backend reads.
type ContainerStatus struct {
	Name         string `json:"name"`
	Ready        bool   `json:"ready"`
	RestartCount int    `json:"restartCount"`
	ImageID      string `json:"imageID"`
	State        struct {
		Waiting *struct {
			Reason string `json:"reason"`
		} `json:"waiting"`
	} `json:"state"`
}

// Pod is the part of a pod the backend reads.
type Pod struct {
	Metadata Metadata `json:"metadata"`
	Status   struct {
		Phase                 string            `json:"phase"`
		Conditions            []Condition       `json:"conditions"`
		ContainerStatuses     []ContainerStatus `json:"containerStatuses"`
		InitContainerStatuses []ContainerStatus `json:"initContainerStatuses"`
	} `json:"status"`
}

// API is the part of the Kubernetes API the backend uses (Client).
type API interface {
	Deployments(ctx context.Context, namespace, selector string) ([]Deployment, error)
	ReplicaSets(ctx context.Context, namespace, selector string) ([]ReplicaSet, error)
	Pods(ctx context.Context, namespace, selector string) ([]Pod, error)
}

func list[T any](ctx context.Context, c *Client, path, selector string) ([]T, error) {
	var answer struct {
		Items []T `json:"items"`
	}
	if err := c.get(ctx, path, url.Values{"labelSelector": {selector}}, &answer); err != nil {
		return nil, err
	}
	return answer.Items, nil
}

// Deployments lists the namespace's Deployments matching the label selector.
func (c *Client) Deployments(ctx context.Context, namespace, selector string) ([]Deployment, error) {
	return list[Deployment](ctx, c, "/apis/apps/v1/namespaces/"+url.PathEscape(namespace)+"/deployments", selector)
}

// ReplicaSets lists the namespace's ReplicaSets matching the label selector.
func (c *Client) ReplicaSets(ctx context.Context, namespace, selector string) ([]ReplicaSet, error) {
	return list[ReplicaSet](ctx, c, "/apis/apps/v1/namespaces/"+url.PathEscape(namespace)+"/replicasets", selector)
}

// Pods lists the namespace's pods matching the label selector.
func (c *Client) Pods(ctx context.Context, namespace, selector string) ([]Pod, error) {
	return list[Pod](ctx, c, "/api/v1/namespaces/"+url.PathEscape(namespace)+"/pods", selector)
}
