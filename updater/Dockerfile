# The PerchTail updater's images (docs/updater.md): a static Go binary on a
# distroless base, run as a user other than root. Build them from this
# folder:
#   docker build -t perchtail-updater updater/
#   docker build --target kubernetes -t perchtail-updater-kubernetes updater/
# The first, the default target, is the Docker Compose updater; the second
# adds the helm binary for the Kubernetes backend.
# BUILD_TAGS stays empty for every published image; the upgrade test sets
# updater_testkeys to trust its own test keys.
FROM --platform=$BUILDPLATFORM golang:1.27@sha256:69a66737734b5ce5a8fd0d5f4a6f2cfa052d4c5771d9617947b0603680551deb AS build
ARG TARGETOS
ARG TARGETARCH
ARG VERSION=dev
ARG BUILD_TAGS=""
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH \
      go build -trimpath -tags "$BUILD_TAGS" -ldflags "-s -w -X main.version=$VERSION" \
      -o /out/perchtail-updater . \
    && mkdir -m 0700 /out/state

# Helm 3, the version and SHA-256 of each architecture's archive fixed here:
# the archive is checked before anything is taken from it.
FROM --platform=$BUILDPLATFORM golang:1.27@sha256:69a66737734b5ce5a8fd0d5f4a6f2cfa052d4c5771d9617947b0603680551deb AS helm
ARG TARGETARCH
RUN set -eu; \
    version=v3.22.2; \
    case "$TARGETARCH" in \
      amd64) sum=ceb5ab7ba9f8e973a79c23fe68b5932dbf4f943cb2de0679aaf54e68794a9ffd ;; \
      arm64) sum=1206981b10ab2ec836a94c9b9041712baf465d58bf89841d57366d4e04c80e7d ;; \
      *) echo "no helm for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --proto '=https' --tlsv1.2 -o /tmp/helm.tar.gz "https://get.helm.sh/helm-${version}-linux-${TARGETARCH}.tar.gz"; \
    echo "${sum}  /tmp/helm.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/helm.tar.gz -C /tmp "linux-${TARGETARCH}/helm"; \
    install -D -m 0755 "/tmp/linux-${TARGETARCH}/helm" /out/helm

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab AS kubernetes
COPY --from=build /out/perchtail-updater /usr/local/bin/perchtail-updater
COPY --from=helm /out/helm /usr/local/bin/helm
COPY --from=build --chown=65532:65532 /out/state /var/lib/perchtail-updater
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/perchtail-updater"]

# The default target, last: the Docker Compose updater, as before.
FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab AS docker
COPY --from=build /out/perchtail-updater /usr/local/bin/perchtail-updater
# A new volume mounted here starts with this folder's owner and mode.
COPY --from=build --chown=65532:65532 /out/state /var/lib/perchtail-updater
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/perchtail-updater"]
