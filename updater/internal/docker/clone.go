package docker

import (
	"errors"
	"reflect"
	"strings"
)

// imageDefaults are the container settings an image gives when Compose
// doesn't set them. The Engine merges them into the container's Config, so
// a clone keeps only the ones that differ from the previous image's: the
// new image's own defaults then apply (its PATH, its labels, its command).
var imageDefaults = []string{
	"Cmd", "Entrypoint", "WorkingDir", "User", "Healthcheck", "ExposedPorts",
	"Volumes", "StopSignal", "OnBuild", "Shell",
}

// endpointFields are the settings of a network attachment that a create
// takes; the rest of an inspected endpoint is assigned by the Engine.
var endpointFields = []string{"IPAMConfig", "Links", "Aliases", "DriverOpts", "MacAddress"}

// CloneBody returns the body of a create for a container like the one
// inspected, on image instead of its own: the same settings, labels,
// environment, mounts, networks, restart policy and security options. The
// previous image's description (previousImage, an image inspect) tells
// which settings came from it and not from Compose.
func CloneBody(inspected, previousImage map[string]any, image string) (map[string]any, error) {
	config, ok := deepCopy(inspected["Config"]).(map[string]any)
	if !ok {
		return nil, errors.New("docker: the container has no Config")
	}
	hostConfig, ok := deepCopy(inspected["HostConfig"]).(map[string]any)
	if !ok {
		return nil, errors.New("docker: the container has no HostConfig")
	}
	imageConfig, _ := previousImage["Config"].(map[string]any)

	for _, key := range imageDefaults {
		if value, set := config[key]; set && imageConfig != nil && reflect.DeepEqual(value, imageConfig[key]) {
			delete(config, key)
		}
	}
	config["Env"] = withoutImageEnv(config["Env"], imageConfig["Env"])
	config["Labels"] = withoutImageLabels(config["Labels"], imageConfig["Labels"])
	// A hostname the Engine made up from the container's id would name the
	// previous container: the clone gets its own.
	if id, _ := inspected["Id"].(string); len(id) >= 12 && config["Hostname"] == id[:12] {
		delete(config, "Hostname")
	}
	config["Image"] = image

	body := config
	body["HostConfig"] = hostConfig
	endpoints := map[string]any{}
	if settings, ok := inspected["NetworkSettings"].(map[string]any); ok {
		if networks, ok := settings["Networks"].(map[string]any); ok {
			for name, raw := range networks {
				endpoint, _ := raw.(map[string]any)
				kept := map[string]any{}
				for _, field := range endpointFields {
					if value, set := endpoint[field]; set && value != nil && value != "" {
						kept[field] = deepCopy(value)
					}
				}
				// The Engine adds the container's short id as an alias: the
				// previous container's would pile up with every upgrade.
				if aliases, ok := kept["Aliases"].([]any); ok {
					own := []any{}
					for _, alias := range aliases {
						if id, _ := inspected["Id"].(string); len(id) >= 12 && alias == id[:12] {
							continue
						}
						own = append(own, alias)
					}
					kept["Aliases"] = own
				}
				endpoints[name] = kept
			}
		}
	}
	body["NetworkingConfig"] = map[string]any{"EndpointsConfig": endpoints}
	return body, nil
}

func withoutImageEnv(container, image any) any {
	entries, ok := container.([]any)
	if !ok {
		return container
	}
	fromImage := map[string]bool{}
	if list, ok := image.([]any); ok {
		for _, entry := range list {
			if text, ok := entry.(string); ok {
				fromImage[text] = true
			}
		}
	}
	kept := []any{}
	for _, entry := range entries {
		if text, ok := entry.(string); ok && fromImage[text] {
			continue
		}
		kept = append(kept, entry)
	}
	return kept
}

func withoutImageLabels(container, image any) any {
	labels, ok := container.(map[string]any)
	if !ok {
		return container
	}
	fromImage, _ := image.(map[string]any)
	kept := map[string]any{}
	for key, value := range labels {
		if imageValue, set := fromImage[key]; set && imageValue == value {
			continue
		}
		kept[key] = value
	}
	return kept
}

func deepCopy(value any) any {
	switch v := value.(type) {
	case map[string]any:
		out := make(map[string]any, len(v))
		for key, item := range v {
			out[key] = deepCopy(item)
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, item := range v {
			out[i] = deepCopy(item)
		}
		return out
	default:
		return v
	}
}

// containerName is an inspected container's name, without the leading
// slash.
func containerName(inspected map[string]any) string {
	name, _ := inspected["Name"].(string)
	return strings.TrimPrefix(name, "/")
}
