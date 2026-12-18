FROM scratch
ARG TARGETARCH
COPY --chmod=0555 vvp-collector-linux-${TARGETARCH} /vvp-collector
ENTRYPOINT ["/vvp-collector"]
