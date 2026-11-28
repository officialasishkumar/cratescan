# Build environment for the dynamic phase: stock Rust image plus strace and buildtrace.
# `python3 -m cratescan dynamic` assembles the build context (this file, the buildtrace binary and its IP database).
ARG RUST_IMAGE=rust:1.100.0-bookworm
FROM ${RUST_IMAGE}
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends strace >/dev/null && rm -rf /var/lib/apt/lists/*
COPY buildtrace-linux /usr/local/bin/buildtrace
COPY ip2asn-combined.tsv.gz /root/.cache/buildtrace/ip2asn-combined.tsv.gz
ENV CARGO_TERM_COLOR=never CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=2
WORKDIR /tmp
